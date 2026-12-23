import io
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app import config, main


@pytest.fixture
def api():
    with TestClient(main.app, base_url="http://localhost") as c:
        yield c


def ask(api, text, **kw):
    r = api.post("/chat", json={"message": text, "conversation_id": "c", **kw})
    events = [(b.split("\n")[0][7:], json.loads(b.split("data: ", 1)[1])) for b in r.text.strip().split("\n\n")]
    return events, events[-1][1]


def test_crud(api):
    t = api.post("/tasks", json={"title": " Hello  world ", "due_date": "2027-01-01"}).json()
    assert t["title"] == "Hello world"
    assert api.patch(f"/tasks/{t['id']}", json={"status": "done", "position": 0, "due_date": None}).json()["completed_at"]
    assert api.get("/tasks?status=done").json()[0]["due_date"] is None
    assert api.post("/tasks", json={"title": "  "}).status_code == 400
    assert api.patch(f"/tasks/{t['id']}", json={"status": "nope"}).status_code == 400
    assert api.delete(f"/tasks/{t['id']}").status_code == 204
    assert api.delete(f"/tasks/{t['id']}").status_code == 404


def test_chat_stream_upload_confirm(api):
    up = api.post("/uploads", files={"file": ("a.txt", "\n".join(f"thing {i}" for i in range(8)))}).json()
    events, msg = ask(api, "add these", file_id=up["file_id"])
    assert msg["pending"] and "".join(e[1]["text"] for e in events if e[0] == "token") == msg["text"]
    r = api.post("/chat/confirm", json={"pending_action_id": msg["pending"]["id"], "approve": True}).json()
    assert len(r["board"]["tasks"]) == 8 and len(r["ids"]) == 8
    hist = api.get("/chat/history?conversation_id=c").json()
    assert [m["role"] for m in hist] == ["user", "bot", "bot"] and hist[1]["pending"] is None and hist[0]["file"] == "a.txt"


def test_upload_limits(api):
    assert api.post("/uploads", files={"file": ("a.exe", b"x")}).status_code == 415
    assert api.post("/uploads", files={"file": ("a.txt", b"")}).status_code == 400
    assert api.post("/uploads", files={"file": ("a.txt", b"x" * (5 * 1024 * 1024 + 1))}).status_code == 413


def test_excel_export(api):
    for t in ["=1+1", "@x", "ok"]:
        api.post("/tasks", json={"title": t, "description": "d" * 40_000, "priority": "urgent"})
    wb = load_workbook(io.BytesIO(api.get("/export/xlsx").content))
    assert wb.sheetnames == ["Board", "Tasks", "Labels", "Legend"]
    ws = wb["Tasks"]
    assert ws.max_row == 4 and ws["A2"].value == "=1+1" and ws["A2"].data_type == "s"
    assert len(ws["B2"].value) == 32_767 and ws.freeze_panes == "A2" and ws.auto_filter.ref == "A1:K4"
    assert ws["D2"].fill.start_color.rgb.endswith("F8C0BC") and ws.conditional_formatting


def test_csv_export(api):
    import csv
    for t, st in [("=1+1", "todo"), ("Café, \"quoted\"", "backlog"), ("finished", "done")]:
        api.post("/tasks", json={"title": t, "status": st, "priority": "urgent", "due_date": "2027-01-02", "description": "line one\nline two"})
    r = api.get("/export/csv")
    assert r.headers["content-type"].startswith("text/csv") and r.headers["content-disposition"].endswith('.csv"')
    assert r.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0][:4] == ["Number", "Title", "Description", "Status"]
    assert [x[3] for x in rows[1:]] == ["Backlog", "To Do", "Done"]  # board order
    assert rows[1][1] == "Café, \"quoted\"" and rows[1][2] == "line one\nline two" and rows[2][1] == "'=1+1"  # never a formula
    assert rows[1][4] == "Urgent" and rows[1][6] == "2027-01-02" and rows[3][9] and not rows[1][9]
    assert len(list(csv.reader(io.StringIO(api.get("/export/csv?status=done").content.decode("utf-8-sig"))))) == 2
    _, msg = ask(api, "export the board as a csv")
    assert msg["download"]["filename"].endswith(".csv") and msg["download"]["tasks"] == 3
    _, msg = ask(api, "export only done tasks to csv")
    assert msg["download"]["tasks"] == 1


def test_empty_export(api):
    assert load_workbook(io.BytesIO(api.get("/export/xlsx").content))["Board"]["A2"].value == "No tasks to show."


@pytest.mark.parametrize("hist,chat", [(True, False), (False, True)])
def test_sqlite_export(api, tmp_path, hist, chat):
    ask(api, "add this task: secretword one")
    ask(api, "chatonlyphrase hello")
    data = api.get(f"/export/sqlite?include_history={hist}&include_chat={chat}").content
    f = tmp_path / "out.sqlite"
    f.write_bytes(data)
    con = sqlite3.connect(f)
    tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert con.execute("select count(*) from task").fetchone()[0] == 1
    assert (con.execute("select count(*) from actionlog").fetchone()[0] > 0) == hist
    assert ("chatmessage" in tables) == chat and not tables & {"setting", "pendingaction", "upload", "modelcall", "exportlog"}
    assert (b"chatonlyphrase" in data) == chat  # nothing left behind in free pages
    assert dict(con.execute("select key, value from meta"))["schema_version"] == str(config.SCHEMA_VERSION)


def test_chat_export_link(api):
    _, msg = ask(api, "export the board to excel")
    assert api.get(msg["download"]["url"]).status_code == 200
    assert api.get("/export/download/nope").status_code == 410


def test_access_control(api, monkeypatch):
    assert api.post("/undo", headers={"Origin": "http://evil.example"}).status_code == 403
    assert api.get("/tasks", headers={"Host": "evil.example"}).status_code == 403
    monkeypatch.setattr(config, "APP_TOKEN", "s3cret")
    assert api.get("/export/sqlite").status_code == 401
    assert api.get("/tasks", headers={"Authorization": "Bearer s3cret"}).status_code == 200
