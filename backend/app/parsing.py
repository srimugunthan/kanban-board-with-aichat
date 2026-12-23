"""Turn sheets, text files and chat lists into candidate tasks. No model involved.

Every parser returns a Parsed. Anything left out of `items` is mentioned in `notes`,
so the preview can tell the user about it.
"""
import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime

from openpyxl import load_workbook

from . import config
from .dates import parse_due


class ParseError(ValueError):
    """The input cannot be read; the message is shown to the user."""


@dataclass
class Parsed:
    items: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    force_preview: bool = False
    prose: bool = False                                   # no list structure: a model may do better
    raw_text: str = ""
    sheets: list[str] | None = None                       # set when the user must pick a sheet
    columns: list[str] | None = None                      # set when the user must pick the title column
    sample_rows: list[list[str]] | None = None
    label_colors: dict = field(default_factory=dict)
    variants: list[tuple[str, list[dict]]] | None = None  # several possible splits of one line


# ---------- vocabulary ----------

COLUMN_WORDS = r"(?:back[\s-]?log|to[\s-]?dos?|in[\s-]?progress|doing|wip|(?:(?:in|under)[\s-])?review|done|finished|completed?)"
PRIO_WORDS = r"(?:urgent|critical|high|medium|normal|low)"


def to_status(text) -> str | None:
    k = re.sub(r"[\s_-]+", "", str(text or "").casefold())
    k = re.sub(r"(column|list|lane)$", "", k)
    return {"backlog": "backlog", "todo": "todo", "todos": "todo", "notstarted": "todo", "open": "todo",
            "inprogress": "in_progress", "doing": "in_progress", "wip": "in_progress", "started": "in_progress",
            "review": "review", "inreview": "review", "underreview": "review",
            "done": "done", "finished": "done", "complete": "done", "completed": "done", "closed": "done"}.get(k)


def to_priority(text) -> str | None:
    k = str(text or "").strip().casefold()
    k = re.sub(r"\s*priority\s*", "", k)
    return {"urgent": "urgent", "critical": "urgent", "highest": "urgent", "p0": "urgent", "high": "high", "p1": "high",
            "medium": "medium", "med": "medium", "normal": "medium", "p2": "medium", "low": "low", "lowest": "low",
            "p3": "low", "none": "none", "no": "none"}.get(k)


# ---------- attributes inside one task's text ----------

def _attribute(seg: str, today, us) -> dict | None:
    """'urgent' / 'high priority' / 'due Friday' / 'label finance' as a whole segment, else None."""
    s = seg.strip().strip(".").strip()
    if m := re.fullmatch(rf"(?:with |at )?(?:priority:? )?({PRIO_WORDS})(?: priority)?", s, re.I):
        return {"priority": to_priority(m[1])}
    if m := re.fullmatch(r"(?:is )?(?:due(?: date)?:?|by|deadline:?) (.+)", s, re.I):
        d = parse_due(m[1], today, us)
        return {"due_date": d.isoformat()} if d else None
    if m := re.fullmatch(r"(?:with )?(?:the )?(?:labell?(?:ed)?s?|tag(?:ged)?s?):? (?:as |with )?([\w&/ -]{1,60}(?:,[\w&/ -]+)*)", s, re.I):
        return {"labels": [x.strip() for x in re.split(r",|\band\b|&", m[1]) if x.strip()]}
    return None


def _merge(attrs: dict, new: dict):
    for k, v in new.items():
        if k == "labels":
            attrs["labels"] = attrs.get("labels", []) + [x for x in v if x.casefold() not in
                                                         {y.casefold() for y in attrs.get("labels", [])}]
        else:
            attrs.setdefault(k, v)


def extract_attributes(text: str, today: date, us=False) -> dict:
    """Pull priority, due date and labels out of a task line; the rest is the title."""
    attrs: dict = {}
    s = text.strip()
    if m := re.match(r"^(urgent|critical|high priority|medium priority|low priority)\s*[:!-]\s+(?=\S)", s, re.I):
        _merge(attrs, {"priority": to_priority(m[1])})
        s = s[m.end():]

    def bang(m):
        _merge(attrs, {"priority": to_priority(m[1])})
        return " "

    def tag(m):
        _merge(attrs, {"labels": [m[1]]})
        return " "
    stripped = re.sub(r"(?<!\S)!(urgent|high|medium|low)(?!\S)", bang, s, flags=re.I)
    stripped = re.sub(r"(?<!\S)#([A-Za-z][\w-]*)(?!\S)", tag, stripped)
    s = " ".join(stripped.split()) if stripped != s else s
    while "," in s:  # trailing ", urgent, due Friday, label finance"
        head, seg = s.rsplit(",", 1)
        got = _attribute(re.sub(r"^\s*and ", "", seg), today, us)
        if not got or not head.strip():
            break
        _merge(attrs, got)
        s = head.strip()
    if m := re.search(r"\s+\(?(due(?: date)?:? (?:on |by )?[^()]{3,30})\)?$", s, re.I):  # trailing "due Friday"
        if got := _attribute(m[1], today, us):
            _merge(attrs, got)
            s = s[:m.start()].rstrip(" ,-")
    return {"title": s.strip(), **attrs}


def finish_item(item: dict, notes: list) -> dict:
    """Apply the title limit without losing any text."""
    title = " ".join(str(item.get("title") or "").split())
    if len(title) > config.MAX_TITLE:
        full = title
        title = title[:config.MAX_TITLE - 1].rstrip() + "…"
        item["description"] = full + ("\n\n" + item["description"] if item.get("description") else "")
        notes.append(f"Shortened a very long title; the full text is in its description: “{title[:50]}…”")
    item["title"] = title
    return item


def _limit(n):
    if n > config.MAX_IMPORT_ITEMS:
        raise ParseError(f"That has {n:,} items. The limit is {config.MAX_IMPORT_ITEMS:,} at a time, so please split it up.")


# ---------- list structure ----------

MARK = re.compile(r"^(?:[-*+•‣◦▪–—]\s+|\(?\d{1,3}[.)](?=\D)\s*|[a-zA-Z]\)\s+)")
BOX = re.compile(r"^\[( |x|X|✓|)\]\s*")


def strip_marker(line: str) -> tuple[str, bool, bool | None]:
    """Returns (text, had a marker, checked)."""
    s = line.strip()
    m = MARK.match(s)
    if m:
        s = s[m.end():]
    checked = None
    if b := BOX.match(s):
        checked = b[1].strip() != ""
        s = s[b.end():]
    return s.strip(), bool(m or checked is not None), checked


def _indent(line: str) -> int:
    return len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip())


def parse_lines(lines: list[str], today, us=False, *, markdown=False, skip_unmarked=False) -> Parsed:
    """One task per line. Indented lines describe the task above them."""
    p = Parsed()
    rows = [ln.rstrip() for ln in lines if ln.strip()]
    if not rows:
        return p
    base = min(_indent(r) for r in rows)
    marked = sum(strip_marker(r)[1] for r in rows)
    heading, ignored, subs, headings = None, [], 0, 0
    for r in rows:
        if markdown and re.fullmatch(r"\s*([-*_]\s*){3,}", r):
            continue  # horizontal rule
        if markdown and (m := re.match(r"^\s{0,3}#{1,6}\s+(.*)", r)):
            heading = to_status(re.sub(r"[^\w\s-]", "", m[1]).strip())
            headings += 1
            continue
        text, has_mark, checked = strip_marker(r)
        if not re.search(r"\w", text) and not any(ord(c) > 0x2190 for c in text):
            if text or has_mark:
                ignored.append(r.strip())
            continue
        if p.items and _indent(r) >= base + 2:
            prev = p.items[-1]
            line = (f"[{'x' if checked else ' '}] " if checked is not None else "- " if has_mark else "") + text
            prev["description"] = (prev["description"] + "\n" if prev.get("description") else "") + line
            subs += 1
            continue
        if skip_unmarked and marked >= 2 and not has_mark:
            ignored.append(text)
            continue
        item = extract_attributes(text, today, us)
        if not item["title"]:
            item = {"title": text}
        if checked:
            item["checked"] = True
        if heading:
            item["heading_status"] = heading
        p.items.append(finish_item(item, p.notes))
    _limit(len(p.items))
    if subs:
        p.notes.append(f"{subs} indented line{'s' if subs > 1 else ''} will go into the description of the task above.")
    if headings:
        p.notes.append(f"{headings} heading{'s' if headings > 1 else ''} not added as tasks.")
    if ignored:
        shown = ", ".join(f"“{x[:40]}”" for x in ignored[:3])
        p.notes.append(f"Left out {len(ignored)} line{'s' if len(ignored) > 1 else ''} that did not look like a task: {shown}"
                       + (" and more." if len(ignored) > 3 else "."))
        p.force_preview = True
    return p


def is_prose(text: str) -> bool:
    rows = [r for r in text.splitlines() if r.strip()]
    if not rows or any(strip_marker(r)[1] for r in rows):
        return False
    long = [r for r in rows if len(r) > 100 or len(re.findall(r"[.!?](?:\s|$)", r)) >= 2]
    return len(long) >= max(1, len(rows) / 2)


# ---------- files ----------

def decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def parse_text_file(data: bytes, today, us=False) -> Parsed:
    if b"\x00" in data[:4096] and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise ParseError("That does not look like a text file.")
    text = decode(data)
    p = parse_lines(text.splitlines(), today, us, markdown=True)
    p.raw_text = text
    if is_prose(text):
        p.prose = p.force_preview = True
    return p


HEADERS = {
    "title": {"task", "title", "name", "task name", "task title", "todo", "to do", "item", "summary", "subject", "activity", "tasks"},
    "description": {"description", "notes", "note", "details", "comments", "comment", "desc"},
    "due_date": {"due", "due date", "deadline", "due by", "date due", "target date"},
    "status": {"status", "column", "state", "stage"},
    "priority": {"priority", "prio", "importance"},
    "labels": {"label", "labels", "tag", "tags", "category", "categories"},
}


def _header_key(cell) -> str | None:
    k = re.sub(r"[\s_]+", " ", str(cell or "").strip().casefold()).rstrip(":*").strip()
    return next((f for f, names in HEADERS.items() if k in names), None)


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.date().isoformat() if not (v.hour or v.minute) else v.isoformat(" ")
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def rows_to_items(rows: list[list], today, us=False, title_column: str | None = None) -> Parsed:
    p = Parsed()
    rows = [list(r) for r in rows]
    first = next((i for i, r in enumerate(rows) if any(_cell(c) for c in r)), None)
    if first is None:
        return p
    head_i, mapping = None, {}
    for i in range(first, min(first + 10, len(rows))):
        keys = [_header_key(c) for c in rows[i]]
        if "title" in keys or (title_column and title_column in [_cell(c) for c in rows[i]]):
            head_i = i
            for col, k in enumerate(keys):
                if k and k not in mapping:
                    mapping[k] = col
            break
    used_cols = sorted({c for r in rows[first:] for c, v in enumerate(r) if _cell(v)})
    if title_column:
        if head_i is None:
            head_i = first
            mapping = {k: c for c, k in reversed(list(enumerate(_header_key(x) for x in rows[first]))) if k}
        names = [_cell(c) for c in rows[head_i]]
        if title_column in names:
            mapping["title"] = names.index(title_column)
        elif m := re.fullmatch(r"Column (\d+)", title_column):
            mapping["title"] = int(m[1]) - 1
            if not any(_header_key(x) for x in rows[first]):
                head_i = first - 1  # generated names: there is no header row
        else:
            raise ParseError(f"There is no column called “{title_column}”.")
        for k in [k for k, c in mapping.items() if k != "title" and c == mapping["title"]]:
            del mapping[k]
    elif "title" not in mapping:
        if len(used_cols) == 1:
            mapping, head_i = {"title": used_cols[0]}, first - 1
        else:
            head = [_cell(c) for c in rows[first]]
            headerish = len([h for h in head if h]) == len(used_cols) and all(len(h) < 40 for h in head)
            p.columns = [head[c] if headerish else f"Column {c + 1}" for c in used_cols]
            p.sample_rows = [[_cell(r[c]) if c < len(r) else "" for c in used_cols] for r in rows[first:first + 4]]
            return p
    bad_dates = bad_status = 0
    data_rows = [r for r in rows[head_i + 1:] if any(_cell(c) for c in r)]
    _limit(len(data_rows))
    for r in data_rows:
        def get(k):
            c = mapping.get(k)
            return r[c] if c is not None and c < len(r) else None
        item: dict = {"title": _cell(get("title"))}
        if d := _cell(get("description")):
            item["description"] = d
        if _cell(get("due_date")):
            due = parse_due(get("due_date"), today, us)
            if due:
                item["due_date"] = due.isoformat()
            else:
                bad_dates += 1
        if v := _cell(get("status")):
            st = to_status(v)
            if st:
                item["status"] = st
            else:
                bad_status += 1
        if (v := _cell(get("priority"))) and (pr := to_priority(v)):
            item["priority"] = pr
        if v := _cell(get("labels")):
            item["labels"] = [x.strip() for x in re.split(r"[,;]", v) if x.strip()]
        p.items.append(finish_item(item, p.notes))
    if bad_dates:
        p.notes.append(f"{bad_dates} due date{'s' if bad_dates > 1 else ''} could not be read and will be left empty.")
    if bad_status:
        p.notes.append(f"{bad_status} row{'s have' if bad_status > 1 else ' has'} a status I don't recognise; the target column will be used.")
    return p


def parse_csv(data: bytes, today, us=False, title_column=None) -> Parsed:
    text = decode(data)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    try:
        rows = list(csv.reader(io.StringIO(text), dialect))
    except csv.Error as e:
        raise ParseError(f"That CSV could not be read ({e}).")
    return rows_to_items(rows, today, us, title_column)


def parse_xlsx(data: bytes, today, us=False, sheet=None, title_column=None) -> Parsed:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > config.MAX_UNZIPPED_BYTES:
                raise ParseError("That workbook is too large once unpacked.")
        wb = load_workbook(io.BytesIO(data), data_only=True)
    except ParseError:
        raise
    except Exception:
        raise ParseError("That Excel file could not be opened. It may be damaged or password protected.")
    filled = [ws for ws in wb.worksheets if any(c is not None for r in ws.iter_rows(values_only=True) for c in r)]
    if not filled:
        return Parsed()
    ours = {"Board", "Tasks", "Labels", "Legend"} <= set(wb.sheetnames)
    if sheet:
        ws = next((w for w in filled if w.title == sheet), None)
        if not ws:
            raise ParseError(f"There is no sheet called “{sheet}”.")
    elif ours:
        ws = wb["Tasks"]
    elif len(filled) > 1:
        return Parsed(sheets=[w.title for w in filled])
    else:
        ws = filled[0]
    p = rows_to_items([list(r) for r in ws.iter_rows(values_only=True)], today, us, title_column)
    if ours:
        p.label_colors = {str(r[0]).casefold(): str(r[1]).casefold()
                          for r in wb["Labels"].iter_rows(min_row=2, values_only=True) if r and r[0] and len(r) > 1 and r[1]}
    hidden = sum(1 for i, d in ws.row_dimensions.items() if d.hidden and i <= ws.max_row)
    if hidden and p.items:
        p.notes.append(f"{hidden} hidden row{'s are' if hidden > 1 else ' is'} included.")
    return p


# ---------- chat lists ----------

_POLITE = r"(?:(?:please|pls|hey|hi|ok|okay|can you|could you|would you|i want to|i need to|i'd like to)[,\s]+)*"
ADD_VERB = re.compile(rf"^{_POLITE}(?:add|create|put|import|insert|include|append|load|upload)\b", re.I)
OTHER_VERB = re.compile(rf"^{_POLITE}(?:mark|move|delete|remove|finish|complete|set|label|tag|rename|make|change|undo|export|show|list|what|which)\b", re.I)
_FILLER = (r"\b(?:add|create|put|import|insert|include|append|load|upload|please|pls|hey|hi|ok|okay|can|could|would|you|i|want|need|"
           r"these|this|those|the|following|new|a|an|some|all|my|tasks?|items?|cards?|things?|stuff|lists?|from|of|it|them|below|above|"
           r"here|are|is|as|with|and|for|called|named|titled|me|"
           r"attached|attachment|files?|text|txt|excel|sheets?|spreadsheet|csv|xlsx|markdown|md|uploaded|in|to|into|"
           r"rows?|lines?|every|each|board|on|kanban|columns?|priority|\d+)\b")
FILE_WORDS = re.compile(r"\b(attached|attachment|file|excel|sheet|spreadsheet|csv|xlsx|txt)\b", re.I)


@dataclass
class Instruction:
    column: str | None = None
    priority: str | None = None
    labels: list[str] = field(default_factory=list)
    due_date: str | None = None
    plural: bool = False
    singular: bool = False
    residual: str = ""


def parse_instruction(head: str, today, us=False) -> Instruction:
    """Read 'add these to backlog as high priority with label work'."""
    ins, s = Instruction(), " " + head.strip() + " "
    ins.plural = bool(re.search(r"\b(tasks|items|cards|todos|to-dos|these|those|them|following|list|things|all)\b", s, re.I))
    ins.singular = not ins.plural and bool(re.search(r"\b(task|item|card|this|todo|a to[\s-]do)\b", s, re.I))
    if m := re.search(r",?\s+due (.+?)\s*$", s, re.I):
        if d := parse_due(m[1], today, us):
            ins.due_date = d.isoformat()
            s = s[:m.start()] + " "
    if m := re.search(r"\s(?:with |and |under )*(?:the )?(?:labell?(?:ed)?|tag(?:ged)?)s? (?:as |with )?"
                      r"(\"[^\"]+\"|[\w-]+)((?:\s*(?:,|and)\s*[\w-]+(?=\s*(?:,|and\b|$)))*)", s, re.I):
        ins.labels = [x.strip(' "') for x in re.split(r",|\band\b", m[1] + m[2]) if x.strip(' "')]
        s = s[:m.start()] + " " + s[m.end():]
    if m := re.search(rf"\s(?:as |with |at |and )*(?:({PRIO_WORDS})(?: priority)?|priority ({PRIO_WORDS}))(?=[\s,])", s, re.I):
        ins.priority = to_priority(m[1] or m[2])
        s = s[:m.start()] + " " + s[m.end():]
    if m := (re.search(rf"\s(?:to|in|into|under|on|onto|as) (?:the |my )?({COLUMN_WORDS})(?: column| list| lane)?(?=[\s,.]|$)", s, re.I)
             or re.search(r"\s(to[\s-]?do)\s", s, re.I)):
        ins.column = to_status(m[1])
        s = s[:m.start()] + " " + s[m.end():]
    ins.residual = " ".join(re.sub(r"[,.:;]", " ", re.sub(_FILLER, " ", s, flags=re.I)).split())
    return ins


def _inline_numbered(s: str) -> list[str] | None:
    """'1. call bank 2. finish slides', only when numbers really count up from 1."""
    marks = []
    for m in re.finditer(r"(?:^|(?<=\s))\(?(\d{1,3})[.)]\s*(?=\D)", s):
        if int(m[1]) == len(marks) + 1:
            marks.append(m)
    if len(marks) < 2 or s[:marks[0].start()].strip():
        return None
    return [s[a.end():(marks[i + 1].start() if i + 1 < len(marks) else len(s))].strip(" ,;")
            for i, a in enumerate(marks)]


def _inline_bullets(s: str) -> list[str] | None:
    parts = re.split(r"(?:^|\s)[•*-]\s+", s)
    return [x.strip(" ,;") for x in parts[1:]] if len(parts) > 2 and not parts[0].strip() else None


def split_one_line(body: str, ins: Instruction, today, us=False) -> Parsed:
    """A list on one line. Where the commas could belong to one task, offer variants instead of guessing."""
    def build(parts):
        items, notes = [], []
        for x in parts:
            x = x.strip()
            if not x:
                continue
            attr = _attribute(x, today, us)
            if attr and items:  # 'file taxes, urgent, due Friday'
                _merge(items[-1], attr)
            else:
                items.append(finish_item(extract_attributes(x, today, us), notes))
        return items

    body = body.strip()
    if parts := (_inline_numbered(body) or _inline_bullets(body)):
        return Parsed(items=build(parts))
    if ";" in body:
        return Parsed(items=build(body.split(";")))
    quoted = re.findall(r"[\"“]([^\"”]+)[\"”]", body)
    if len(quoted) >= 2 and not re.sub(r"[\"“][^\"”]+[\"”]|\band\b|[\s,&]", "", body):
        return Parsed(items=build(quoted))
    whole = build([body])
    if ins.singular or "," not in body:
        # 'add tasks: prepare doc and book flights' could be one or two
        if ins.plural and "," not in body and (pair := build(re.split(r"\s+and\s+", body))) and len(pair) > 1:
            return Parsed(variants=[(f"{len(pair)} tasks", pair), ("1 task", whole)])
        return Parsed(items=whole)
    segs = [x for x in (y.strip() for y in body.split(",")) if x]
    oxford = bool(re.match(r"and\s", segs[-1], re.I))
    segs[-1] = re.sub(r"^and\s+", "", segs[-1], flags=re.I)
    split = build(segs)
    if len(split) == 1:
        return Parsed(items=split if len(whole[0]["title"]) > len(split[0]["title"]) else whole)
    joined = not oxford and re.search(r"\s+and\s+", segs[-1])
    if ins.plural and not joined:
        return Parsed(items=split)
    variants = []
    if joined:
        more = build(segs[:-1] + re.split(r"\s+and\s+", segs[-1], maxsplit=1))
        variants.append((f"{len(more)} tasks", more))
    variants.append((f"{len(split)} tasks", split))
    if not ins.plural:
        variants.append(("1 task", whole))
    return Parsed(variants=variants)


def parse_chat_add(message: str, today, us=False) -> tuple[Instruction, Parsed] | None:
    """Split an 'add ...' message into its instruction and its items; None if it is not a list/colon form."""
    lines = [x for x in message.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return None
    if len([x for x in lines if x.strip()]) > 1:
        force = False
        if ADD_VERB.match(lines[0].strip()):
            head, colon, tail = lines[0].partition(":")
            ins = parse_instruction(head, today, us)
            body = ([tail.strip()] if tail.strip() else []) + lines[1:]
            if ins.residual:  # the first line itself names a task
                text = re.sub(ADD_VERB, "", lines[0].strip()).strip()
                ins = Instruction(plural=True)
                body, force = [text] + lines[1:], True
            elif tail.strip() and ins.singular:
                force = True
            numbered = _inline_numbered(tail.strip()) if tail.strip() else None
            if numbered:
                body = numbered + lines[1:]
        elif ADD_VERB.match(lines[-1].strip()) and not parse_instruction(lines[-1].rstrip(" :."), today, us).residual:
            ins, body = parse_instruction(lines[-1].rstrip(" :."), today, us), lines[:-1]
        elif sum(strip_marker(x)[1] for x in lines) >= 2 and not OTHER_VERB.match(lines[0].strip()):
            ins, body, force = Instruction(plural=True), lines, True
        else:
            return None
        text = "\n".join(body)
        p = parse_lines(body, today, us, skip_unmarked=True)
        p.raw_text = text
        if is_prose(text):
            p.prose = p.force_preview = True
        p.force_preview |= force
        return ins, p
    line = lines[0].strip()
    if not ADD_VERB.match(line):
        return None
    head, colon, tail = line.partition(":")
    if colon and tail.strip():
        ins = parse_instruction(head, today, us)
        if not ins.residual:
            tail = tail.strip()
            if not ins.column and not re.search(r"[,;]|^\W*1[.)]", tail):
                tail, ins.column = trailing_column(tail)
            p = split_one_line(tail, ins, today, us)
            p.raw_text = tail
            return ins, p
    return None


def trailing_column(s: str) -> tuple[str, str | None]:
    """'prepare doc to in progress' -> ('prepare doc', 'in_progress')."""
    m = re.search(rf"\s+(?:to|in|into|under) (?:the |my )?({COLUMN_WORDS})(?: column| list| lane)?[.!]?$", s, re.I)
    return (s[:m.start()].strip(), to_status(m[1])) if m else (s, None)
