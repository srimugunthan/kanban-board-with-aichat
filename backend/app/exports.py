"""Excel, CSV and SQLite exports. Read-only, no model involved."""
import csv
import io
import os
import re
import sqlite3
import time
from datetime import datetime

from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import board, config, db
from .dates import today_in, zone
from .models import STATUS_NAMES, STATUSES, ExportLog, new_id, now

# Same hues as frontend/src/theme.css, as solid fills with readable dark text.
HEX = {"gray": "D5D9E0", "blue": "BFD8FB", "amber": "FBDFA6", "green": "BCE6CB", "red": "F8C0BC", "orange": "FCD0AE",
       "yellow": "F8EBA0", "teal": "B2E5E3", "purple": "DACBF8", "pink": "F9C6DE"}
PRIORITY_HEX = {"urgent": HEX["red"], "high": HEX["orange"], "medium": HEX["yellow"], "low": "CBD5E3"}
CELL_MAX = 32_767
ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _fill(hex_):
    return PatternFill("solid", start_color=hex_, end_color=hex_)


def _text(ws, row, col, value):
    """Write user text so a spreadsheet can never run it as a formula."""
    value = ILLEGAL.sub("", str(value or ""))
    if len(value) > CELL_MAX:
        mark = "… [shortened, full text is in the SQLite export]"
        value = value[:CELL_MAX - len(mark)] + mark
    c = ws.cell(row=row, column=col)
    c.value = value
    if value:
        c.data_type = "s"
    if value[:1] in "=+-@":
        c.quotePrefix = True
    return c


def _widths(ws, widths):
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w


def _local(dt, tz):
    return dt.astimezone(tz).replace(tzinfo=None) if dt else None


def _rows(s, status, label):
    rows = board.tasks(s, status)
    labs = {x.id: x for x in board.labels(s)}
    if label:
        lab = board.find_label(s, label)
        if not lab:
            raise board.BoardError(f"There is no label called '{label}'.")
        rows = [t for t in rows if lab.id in t.label_ids]
    if len(rows) > config.MAX_EXPORT_TASKS:
        raise board.BoardError(f"That is more than {config.MAX_EXPORT_TASKS:,} tasks. Export one column at a time.")
    return rows, labs


def _csv_text(value) -> str:
    """User text for a CSV cell: one line safe for spreadsheets, never run as a formula."""
    value = ILLEGAL.sub("", str(value or ""))
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def build_csv(s, status=None, label=None, tz_name=None) -> tuple[bytes, int]:
    """One row per card, in board order (column, then position). UTF-8 with a BOM so Excel reads accents correctly."""
    tz = zone(tz_name)
    rows, labs = _rows(s, status, label)
    rank = {st: i for i, st in enumerate(STATUSES)}
    rows = sorted(rows, key=lambda t: (rank[t.status], t.position))
    when = lambda dt: f"{_local(dt, tz):%Y-%m-%d %H:%M}" if dt else ""  # noqa: E731
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["Number", "Title", "Description", "Status", "Priority", "Labels", "Due date", "Created", "Updated", "Finished", "Source"])
    for t in rows:
        w.writerow([t.number or "", _csv_text(t.title), _csv_text(t.description), STATUS_NAMES[t.status], t.priority.capitalize(),
                    _csv_text(", ".join(labs[i].name for i in t.label_ids if i in labs)),
                    t.due_date.isoformat() if t.due_date else "", when(t.created_at), when(t.updated_at), when(t.completed_at), t.source or ""])
    return buf.getvalue().encode("utf-8-sig"), len(rows)


def build_xlsx(s, status=None, label=None, tz_name=None) -> tuple[bytes, int]:
    tz = zone(tz_name)
    rows, labs = _rows(s, status, label)
    colors = board.snapshot(s)["columns"]
    wb = Workbook()
    bold, wrap = Font(bold=True), Alignment(wrap_text=True, vertical="top")

    ws = wb.active
    ws.title = "Board"
    for c, st in enumerate(STATUSES, 1):
        cell = ws.cell(row=1, column=c, value=STATUS_NAMES[st])
        cell.font, cell.fill = bold, _fill(HEX[colors[st]])
        for r, t in enumerate((t for t in rows if t.status == st), 2):
            _text(ws, r, c, t.title).alignment = wrap
    if not rows:
        ws.cell(row=2, column=1, value="No tasks to show.")
    _widths(ws, [36] * len(STATUSES))
    ws.freeze_panes = "A2"

    ws = wb.create_sheet("Tasks")
    heads = ["Title", "Description", "Status", "Priority", "Labels", "Due date", "Created", "Updated", "Source", "Number", "Finished"]
    for c, h in enumerate(heads, 1):
        cell = ws.cell(row=1, column=c, value=h)
        cell.font, cell.fill = bold, _fill("E7EAF0")
    for r, t in enumerate(rows, 2):
        _text(ws, r, 1, t.title).alignment = wrap
        _text(ws, r, 2, t.description).alignment = wrap
        ws.cell(row=r, column=3, value=STATUS_NAMES[t.status]).fill = _fill(HEX[colors[t.status]])
        p = ws.cell(row=r, column=4, value=t.priority.capitalize())
        if t.priority in PRIORITY_HEX:
            p.fill = _fill(PRIORITY_HEX[t.priority])
        _text(ws, r, 5, ", ".join(labs[i].name for i in t.label_ids if i in labs))
        ws.cell(row=r, column=6, value=t.due_date).number_format = "yyyy-mm-dd"
        for c, v in ((7, t.created_at), (8, t.updated_at)):
            ws.cell(row=r, column=c, value=_local(v, tz)).number_format = "yyyy-mm-dd hh:mm"
        ws.cell(row=r, column=9, value=t.source)
        ws.cell(row=r, column=10, value=t.number)
        ws.cell(row=r, column=11, value=_local(t.completed_at, tz)).number_format = "yyyy-mm-dd hh:mm"
    last = len(rows) + 1
    ws.auto_filter.ref = f"A1:K{last}"
    ws.freeze_panes = "A2"
    _widths(ws, [42, 50, 13, 11, 22, 12, 17, 17, 13, 9, 17])
    if rows:
        live = 'AND($F2<>"",$C2<>"Done",'
        rng = f"F2:F{last}"
        for rule, color in (("$F2<TODAY())", "red"), ("$F2=TODAY())", "orange"), ("$F2<=TODAY()+3)", "yellow")):
            ws.conditional_formatting.add(rng, FormulaRule(formula=[live + rule], fill=_fill(HEX[color]), stopIfTrue=True))

    ws = wb.create_sheet("Labels")
    for c, h in enumerate(["Label", "Color"], 1):
        ws.cell(row=1, column=c, value=h).font = bold
    for r, lab in enumerate(labs.values(), 2):
        _text(ws, r, 1, lab.name)
        ws.cell(row=r, column=2, value=lab.color).fill = _fill(HEX[lab.color])
    _widths(ws, [28, 14])
    ws.freeze_panes = "A2"

    ws = wb.create_sheet("Legend")
    legend = [("Columns", None)] + [(STATUS_NAMES[x], HEX[colors[x]]) for x in STATUSES]
    legend += [("Priorities", None)] + [(k.capitalize(), v) for k, v in PRIORITY_HEX.items()]
    legend += [("Due dates", None), ("Overdue", HEX["red"]), ("Due today", HEX["orange"]), ("Due within 3 days", HEX["yellow"])]
    for r, (name, color) in enumerate(legend, 1):
        cell = ws.cell(row=r, column=1, value=name)
        if color:
            cell.fill = _fill(color)
        else:
            cell.font = bold
    ws.cell(row=len(legend) + 2, column=1, value=f"Exported {datetime.now(tz):%Y-%m-%d %H:%M}, {len(rows)} tasks")
    _widths(ws, [34])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), len(rows)


def build_archive_xlsx(s, tz_name=None) -> tuple[bytes, int]:
    """One sheet per archived column. Always built whole from the database, so it cannot drift or hold a card twice."""
    tz, names, total = zone(tz_name), {x.id: x.name for x in board.labels(s)}, 0
    wb = Workbook()
    wb.remove(wb.active)
    for status in ("done", "backlog"):
        rows = board.archived(s, status)
        total += len(rows)
        ws = wb.create_sheet(STATUS_NAMES[status])
        heads = ["Number", "Title", "Description", "Priority", "Labels", "Due date", "Created", "Finished", "Archived"]
        for c, h in enumerate(heads, 1):
            cell = ws.cell(row=1, column=c, value=h)
            cell.font, cell.fill = Font(bold=True), _fill("E7EAF0")
        for r, t in enumerate(rows, 2):
            ws.cell(row=r, column=1, value=t.number)
            _text(ws, r, 2, t.title).alignment = Alignment(wrap_text=True, vertical="top")
            _text(ws, r, 3, t.description)
            ws.cell(row=r, column=4, value=t.priority.capitalize())
            _text(ws, r, 5, ", ".join(names[i] for i in t.label_ids if i in names))
            ws.cell(row=r, column=6, value=t.due_date).number_format = "yyyy-mm-dd"
            for c, v in ((7, t.created_at), (8, t.completed_at), (9, t.archived_at)):
                ws.cell(row=r, column=c, value=_local(v, tz)).number_format = "yyyy-mm-dd hh:mm"
        ws.auto_filter.ref = f"A1:I{len(rows) + 1}"
        ws.freeze_panes = "A2"
        _widths(ws, [9, 42, 50, 11, 22, 12, 17, 17, 17])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), total


def archive_file():
    return db.path.parent / "archive" / "kanban-archive.xlsx"


def sync_archive():
    """Rewrite the Excel copy of the archive. A reader sees the old file or the new one, never half of one."""
    f = archive_file()
    with db.read() as s:
        data, n = build_archive_xlsx(s)
    if not n and not f.exists():
        return
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, f)


db.on_archive = sync_archive


# Operational tables that must not leave the machine in a database export.
PRIVATE_TABLES = ["setting", "pendingaction", "upload", "modelcall", "exportlog"]


def build_sqlite(path, include_history=True, include_chat=False) -> int:
    """Consistent snapshot through SQLite's backup API, then strip what is private."""
    src = db.engine().raw_connection()
    dst = sqlite3.connect(path)
    try:
        src.driver_connection.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
        for t in PRIVATE_TABLES + ([] if include_chat else ["chatmessage"]):
            dst.execute(f"DROP TABLE IF EXISTS {t}")
        if not include_history:
            dst.execute("DELETE FROM actionlog")
        for k, v in {"exported_at": now().isoformat(timespec="seconds"), "app_version": config.APP_VERSION,
                     "schema_version": str(config.SCHEMA_VERSION), "includes_history": str(include_history).lower(),
                     "includes_chat": str(include_chat).lower()}.items():
            dst.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (k, v))
        dst.commit()
        dst.execute("VACUUM")  # otherwise dropped rows survive in free pages
        return dst.execute("SELECT COUNT(*) FROM task").fetchone()[0]
    finally:
        dst.close()
        src.close()


# ---------- files behind short-lived links ----------

_links: dict[str, dict] = {}


def sweep():
    """Drop expired exports, including files left over from an earlier run."""
    config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - config.EXPORT_TTL_S
    for k in [k for k, v in _links.items() if v["at"] < cutoff]:
        _links.pop(k, None)
    for f in config.EXPORT_DIR.iterdir():
        if f.stat().st_mtime < cutoff:
            f.unlink(missing_ok=True)


def create(kind: str, *, tz=None, status=None, label=None, include_history=True, include_chat=False) -> dict:
    """Build the file now, so the link always matches the board at the moment it was asked for."""
    sweep()
    token = new_id()
    path = config.EXPORT_DIR / f"{token}.{ {'sqlite': 'sqlite', 'csv': 'csv'}.get(kind, 'xlsx') }"
    day = today_in(tz).isoformat()
    if kind == "csv":
        with db.read() as s:
            data, n = build_csv(s, status, label, tz)
        path.write_bytes(data)
        name = f"kanban-board-{day}.csv"
    elif kind == "xlsx":
        with db.read() as s:
            data, n = build_xlsx(s, status, label, tz)
        path.write_bytes(data)
        name = f"kanban-board-{day}.xlsx"
    elif kind == "archive":
        with db.read() as s:
            data, n = build_archive_xlsx(s, tz)
        path.write_bytes(data)
        name = f"kanban-archive-{day}.xlsx"
    else:
        n = build_sqlite(path, include_history, include_chat)
        name = f"kanban-{day}.sqlite"
    os.chmod(path, 0o600)
    with db.write() as s:
        s.add(ExportLog(kind=kind, rows=n))
    _links[token] = {"path": path, "name": name, "at": time.time()}
    return {"url": f"/export/download/{token}", "filename": name, "tasks": n, "size": path.stat().st_size}


def lookup(token: str) -> dict | None:
    sweep()
    return _links.get(token)
