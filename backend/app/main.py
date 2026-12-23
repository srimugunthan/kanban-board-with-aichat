"""HTTP API. Thin: every mutation goes through board.py."""
import hmac
import json
import logging
import os
import queue
import re
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlmodel import select

from . import agent, board, config, db, exports, llm
from .models import ChatMessage, PendingAction, Upload
from .tools import Result

log = logging.getLogger("kanban")
_nudging = threading.Lock()  # two open tabs must not ask twice
EXTENSIONS = {".xlsx", ".csv", ".tsv", ".txt", ".md"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", *filter(None, os.getenv("KANBAN_ALLOWED_HOSTS", "").split(","))}


def _clean_uploads():
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    for f in config.UPLOAD_DIR.iterdir():
        if f.stat().st_mtime < time.time() - config.UPLOAD_TTL_S:
            f.unlink(missing_ok=True)


@asynccontextmanager
async def lifespan(app):
    db.init_db()
    exports.sync_archive()
    _clean_uploads()
    exports.sweep()
    yield


app = FastAPI(title="Kanban with AI chat", version=config.APP_VERSION, lifespan=lifespan)


@app.middleware("http")
async def guard(request: Request, call_next):
    """Token check when one is set; otherwise accept only this machine, and never another website."""
    path = request.url.path
    origin = request.headers.get("origin")
    if origin and request.method != "GET" and urlsplit(origin).netloc != request.headers.get("host"):
        return JSONResponse({"detail": "Cross-site request refused."}, 403)
    if config.APP_TOKEN:
        public = path == "/health" or path.startswith(("/assets/", "/export/download/")) or path in ("/", "/index.html", "/favicon.svg")
        given = request.headers.get("authorization", "").removeprefix("Bearer ")
        if not public and not hmac.compare_digest(given.encode(), config.APP_TOKEN.encode()):
            return JSONResponse({"detail": "Access token required."}, 401)
    elif (request.url.hostname or "") not in LOCAL_HOSTS:
        return JSONResponse({"detail": "Set KANBAN_APP_TOKEN to use this app from another machine."}, 403)
    return await call_next(request)


@app.exception_handler(board.BoardError)
async def board_error(_, e):
    return JSONResponse({"detail": str(e)}, 400)


@app.get("/health")
def health():
    return {"ok": True, "app": "kanban-chat", "version": config.APP_VERSION}


# ---------- board ----------

class TaskIn(BaseModel):
    title: str
    description: str | None = None
    status: str = "backlog"
    due_date: str | None = None
    priority: str = "none"
    label_ids: list[str] = []
    tags: list[str] = []


class TaskPatch(BaseModel):
    title: str | None = None
    description: str | None = None
    status: str | None = None
    position: int | None = None
    due_date: str | None = None
    priority: str | None = None
    label_ids: list[str] | None = None
    tags: list[str] | None = None


class LabelIn(BaseModel):
    name: str
    color: str | None = None


class ColorIn(BaseModel):
    color: str


@app.get("/board")
def get_board():
    with db.read() as s:
        return board.snapshot(s)


@app.get("/tasks")
def list_tasks(status: str | None = None):
    with db.read() as s:
        return board.tasks(s, board.check_status(status) if status else None)


@app.post("/tasks", status_code=201)
def create_task(body: TaskIn):
    with db.write() as s:
        r = board.add_tasks(s, [body.model_dump()], status=body.status, add_duplicates=True)
        if r["failed"]:
            raise board.BoardError(r["failed"][0]["reason"])
        t = r["added"][0]
        if body.label_ids or body.tags:
            known = {x.id for x in board.labels(s)}
            t.label_ids, t.tags = [i for i in body.label_ids if i in known], body.tags
            s.add(t)
        return t


@app.patch("/tasks/{task_id}")
def patch_task(task_id: str, body: TaskPatch):
    fields = body.model_dump(exclude_unset=True)
    for k in ("title", "status", "priority", "position", "label_ids", "tags"):  # null means "leave alone" for these
        if k in fields and fields[k] is None:
            del fields[k]
    if fields.get("due_date") == "":
        fields["due_date"] = None
    with db.write() as s:
        if not s.get(board.Task, task_id):
            raise HTTPException(404, "That task no longer exists.")
        return board.update_tasks(s, [task_id], fields)[0]


@app.delete("/tasks/{task_id}", status_code=204)
def remove_task(task_id: str):
    with db.write() as s:
        if not board.delete_tasks(s, [task_id]):
            raise HTTPException(404, "That task no longer exists.")


@app.post("/labels", status_code=201)
def add_label(body: LabelIn):
    with db.write() as s:
        return board.create_label(s, body.name, body.color)


@app.patch("/labels/{name}")
def recolor_label(name: str, body: ColorIn):
    with db.write() as s:
        return board.set_label_color(s, name, body.color)


@app.patch("/columns/{status}")
def recolor_column(status: str, body: ColorIn):
    with db.write() as s:
        board.set_column_color(s, status, body.color)
    return {"status": status, "color": body.color}


@app.post("/undo")
def undo():
    with db.write() as s:
        return board.undo_last(s) or {"nothing": True}


# ---------- files ----------

@app.post("/uploads", status_code=201)
def upload(file: UploadFile = File(...)):
    _clean_uploads()
    name = Path(file.filename or "file").name[:200]
    ext = Path(name).suffix.lower()
    if ext == ".xls":
        raise HTTPException(415, "Old .xls files are not supported. Please save it as .xlsx first.")
    if ext not in EXTENSIONS:
        raise HTTPException(415, "Please attach an .xlsx, .csv, .txt or .md file.")
    data = file.file.read(config.MAX_UPLOAD_BYTES + 1)
    if len(data) > config.MAX_UPLOAD_BYTES:
        raise HTTPException(413, "That file is over the 5 MB limit.")
    if not data:
        raise HTTPException(400, "That file is empty.")
    up = Upload(filename=name, ext=ext, size=len(data))
    (config.UPLOAD_DIR / f"{up.id}{ext}").write_bytes(data)
    with db.write() as s:
        s.add(up)
    return {"file_id": up.id, "filename": name, "size": up.size}


def _tz(v: str | None) -> str | None:
    return v if v and re.fullmatch(r"[A-Za-z0-9_+\-/]{1,64}", v) else None


@app.get("/export/xlsx")
def export_xlsx(status: str | None = None, label: str | None = None, x_timezone: str | None = Header(None)):
    return _download(exports.create("xlsx", tz=_tz(x_timezone), status=board.check_status(status) if status else None, label=label))


@app.get("/export/csv")
def export_csv(status: str | None = None, label: str | None = None, x_timezone: str | None = Header(None)):
    return _download(exports.create("csv", tz=_tz(x_timezone), status=board.check_status(status) if status else None, label=label))


@app.get("/export/sqlite")
def export_sqlite(include_history: bool = True, include_chat: bool = False, x_timezone: str | None = Header(None)):
    return _download(exports.create("sqlite", tz=_tz(x_timezone), include_history=include_history, include_chat=include_chat))


@app.get("/export/archive")
def export_archive(x_timezone: str | None = Header(None)):
    return _download(exports.create("archive", tz=_tz(x_timezone)))


@app.get("/export/download/{token}")
def export_download(token: str):
    if not exports.lookup(token):
        return Response("This download link has expired. Please export again.", 410, media_type="text/plain")
    return _download({"url": f"/{token}"})


def _download(d):
    f = exports.lookup(d["url"].rsplit("/", 1)[1])
    mime = {"xlsx": exports.XLSX_MIME, "csv": "text/csv; charset=utf-8"}.get(f["name"].rsplit(".", 1)[-1], "application/vnd.sqlite3")
    return FileResponse(f["path"], filename=f["name"], media_type=mime, headers={"Cache-Control": "no-store"})


# ---------- settings ----------

class SettingsIn(BaseModel):
    mode: str | None = Field(None, pattern="^(local|cloud|auto)$")
    private_board: bool | None = None


@app.get("/settings")
def get_settings():
    return llm.status()


@app.patch("/settings")
def patch_settings(body: SettingsIn):
    llm.save_settings(body.mode, body.private_board)
    return llm.status()


@app.get("/router/stats")
def router_stats():
    return llm.stats()


# ---------- chat ----------

class ChatIn(BaseModel):
    message: str = Field("", max_length=200_000)
    file_id: str | None = None
    conversation_id: str = Field(min_length=1, max_length=64)


class NudgeIn(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=64)


class ConfirmIn(BaseModel):
    pending_action_id: str
    approve: bool
    choice: str | None = None
    options: dict[str, bool] = {}


def _save(conv, role, text, extra=None) -> dict:
    with db.write() as s:
        m = ChatMessage(conversation_id=conv, role=role, text=text, extra=extra)
        s.add(m)
        s.flush()
        return {"id": m.id, "role": role, "text": text, **(extra or {})}


def _store_reply(conv, r: Result, meta: dict) -> dict:
    extra = {"kind": r.kind, "ids": r.ids, "pending": r.pending, "download": r.download, "filter": r.filter,
             "backend": meta.get("backend"), "sent_to_cloud": bool(meta.get("sent_to_cloud"))}
    return _save(conv, "bot", r.text, extra)


def _sse(event, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.post("/chat")
def chat(body: ChatIn, x_timezone: str | None = Header(None)):
    if not body.message.strip() and not body.file_id:
        raise HTTPException(400, "Type a message or attach a file.")
    tz, events = _tz(x_timezone), queue.Queue()
    fname = None
    if body.file_id:
        with db.read() as s:
            up = s.get(Upload, body.file_id)
            fname = up.filename if up else None
    _save(body.conversation_id, "user", body.message, {"file": fname} if fname else None)

    def work():
        try:
            r, meta = agent.handle(body.conversation_id, body.message, file_id=body.file_id, tz=tz,
                                   on_status=lambda t: events.put(("status", {"text": t})))
        except Exception:
            log.exception("chat request failed")
            r, meta = Result("Something went wrong on the server, and nothing was changed.", "error"), {}
        events.put(("result", (r, meta)))
    threading.Thread(target=work, daemon=True).start()

    def stream():
        while True:
            kind, payload = events.get()
            if kind == "status":
                yield _sse("status", payload)
                continue
            r, meta = payload
            msg = _store_reply(body.conversation_id, r, meta)
            for piece in re.findall(r"\S+\s*", r.text):
                yield _sse("token", {"text": piece})
            if r.kind == "change":
                yield _sse("board", {"board": get_board(), "ids": r.ids})
            yield _sse("message", msg)
            return
    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.post("/chat/confirm")
def chat_confirm(body: ConfirmIn, x_timezone: str | None = Header(None)):
    r, conv = agent.confirm(body.pending_action_id, body.approve, body.choice, body.options, _tz(x_timezone))
    if not conv:
        raise HTTPException(404, r.text)
    msg = _store_reply(conv, r, {"backend": "rules", "sent_to_cloud": r.used_cloud})
    return {"message": msg, "board": get_board(), "ids": r.ids}


@app.post("/chat/nudge")
def chat_nudge(body: NudgeIn, x_timezone: str | None = Header(None)):
    """Called by the page when a column passes the limit. Answers with a chat message, or nothing."""
    with _nudging:
        r = agent.nudge(body.conversation_id, _tz(x_timezone))
        return {"message": _store_reply(body.conversation_id, r, {"backend": "rules"}) if r else None}


@app.get("/chat/history")
def chat_history(conversation_id: str):
    with db.read() as s:
        rows = list(s.exec(select(ChatMessage).where(ChatMessage.conversation_id == conversation_id)
                           .order_by(ChatMessage.id.desc()).limit(100)))[::-1]
        open_ = {p.id for p in s.exec(select(PendingAction).where(PendingAction.conversation_id == conversation_id, PendingAction.status == "open"))}
    out = []
    cutoff = time.time() - config.EXPORT_TTL_S
    for m in rows:
        x = dict(m.extra or {})
        if x.get("pending") and x["pending"]["id"] not in open_:
            x["pending"] = None
        if x.get("download") and m.created_at.timestamp() < cutoff:
            x["download"] = None
        x["filter"] = None
        out.append({"id": m.id, "role": m.role, "text": m.text, **x})
    return out


if config.FRONTEND_DIST.exists():
    app.mount("/", StaticFiles(directory=config.FRONTEND_DIST, html=True), name="ui")
