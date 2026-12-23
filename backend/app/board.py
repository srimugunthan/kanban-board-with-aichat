"""Board service: the only code that changes tasks and labels.

The UI endpoints and the chatbot tools both call these functions, so logging,
validation and undo live in exactly one place.
"""
from collections import Counter
from datetime import date, datetime

from sqlalchemy import func
from sqlmodel import Session, select

from . import config
from .matching import dedupe_key
from .models import (ARCHIVABLE, BLOCKED, COLUMN_COLORS, PALETTE, PRIORITIES, STATUSES, ActionLog, ColumnStyle, Label, Meta, STATUS_NAMES, Task, now)


class BoardError(ValueError):
    """A request the board refuses, with a message fit for the user."""


# ---------- reads ----------

def tasks(s: Session, status: str | None = None) -> list[Task]:
    """The cards on the board. Archived ones are only in archived() and everything()."""
    q = select(Task).where(Task.archived_at == None).order_by(Task.position, Task.created_at)  # noqa: E711
    if status:
        q = q.where(Task.status == status)
    rows = list(s.exec(q))
    return sorted(rows, key=lambda t: STATUSES.index(t.status))


def archived(s: Session, status: str | None = None) -> list[Task]:
    """Most recently archived first."""
    q = select(Task).where(Task.archived_at != None).order_by(Task.archived_at.desc(), Task.number.desc())  # noqa: E711
    return list(s.exec(q.where(Task.status == status) if status else q))


def everything(s: Session) -> list[Task]:
    return tasks(s) + archived(s)


def labels(s: Session) -> list[Label]:
    return list(s.exec(select(Label).order_by(Label.name)))


def find_label(s: Session, name: str) -> Label | None:
    key = name.strip().lstrip("#").casefold()
    return next((x for x in labels(s) if x.name.casefold() == key), None)


def snapshot(s: Session) -> dict:
    return {
        "tasks": [t.model_dump(mode="json") for t in tasks(s)],
        "labels": [x.model_dump(mode="json") for x in labels(s)],
        "columns": {c.status: c.color for c in s.exec(select(ColumnStyle))},
        "archive_above": config.ARCHIVE_ABOVE,
    }


def status_changes(s: Session) -> list[tuple[str, str, datetime]]:
    """Every time a card entered a column: (task id, column, when), oldest first. Undone moves do not count."""
    out = []
    for log in s.exec(select(ActionLog).where(ActionLog.undone == False).order_by(ActionLog.seq)):  # noqa: E712
        before = log.payload_before["tasks"]
        for tid, new in log.payload_after["tasks"].items():
            if new and (not before.get(tid) or before[tid]["status"] != new["status"]
                        or before[tid].get("archived_at") and not new.get("archived_at")):
                out.append((tid, new["status"], log.created_at))
    return out


# ---------- logging ----------

def _snap(obj):
    return obj.model_dump(mode="json") if obj is not None else None


class _Change:
    """Collects before/after images of every row an action touches."""

    def __init__(self, s, action, actor, turn_id):
        self.s, self.action, self.actor, self.turn_id = s, action, actor, turn_id
        self.before = {"tasks": {}, "labels": {}}
        self.after = {"tasks": {}, "labels": {}}

    def pre(self, kind, obj_id, obj):
        self.before[kind].setdefault(obj_id, _snap(obj))

    def post(self, kind, obj_id, obj):
        self.after[kind][obj_id] = _snap(obj)

    def save(self):
        self.s.flush()
        seq = (self.s.exec(select(func.max(ActionLog.seq))).one() or 0) + 1
        self.s.add(ActionLog(seq=seq, action=self.action, actor=self.actor, turn_id=self.turn_id,
                             payload_before=self.before, payload_after=self.after))
        self.s.flush()


# ---------- validation ----------

def clean_title(title) -> str:
    title = " ".join(str(title or "").split())
    if not title:
        raise BoardError("A task needs a title.")
    if len(title) > config.MAX_TITLE:
        raise BoardError(f"That title is too long (limit {config.MAX_TITLE} characters).")
    return title


def check_status(v):
    if v not in STATUSES:
        raise BoardError(f"Unknown column '{v}'. Columns are: {', '.join(STATUSES)}.")
    return v


def check_priority(v):
    if v not in PRIORITIES:
        raise BoardError(f"Unknown priority '{v}'. Use one of: {', '.join(PRIORITIES)}.")
    return v


def _get(s, task_id) -> Task:
    t = s.get(Task, task_id)
    if not t:
        raise BoardError("That task no longer exists.")
    return t


def _next_number(s) -> int:
    """Numbers only go up, so a deleted card's number never comes back on another card."""
    m = s.get(Meta, "next_number")
    n = int(m.value) if m else (s.exec(select(func.max(Task.number))).one() or 0) + 1
    m = m or Meta(key="next_number", value="")
    m.value = str(n + 1)
    s.add(m)
    s.flush()
    return n


# ---------- ordering ----------

def _renumber(s, status, insert: Task | None = None, index: int | None = None):
    rows = [t for t in tasks(s, status) if insert is None or t.id != insert.id]
    if insert is not None:
        index = len(rows) if index is None else max(0, min(index, len(rows)))
        rows.insert(index, insert)
    for i, t in enumerate(rows):
        if t.position != i:
            t.position = i
            s.add(t)


def _set_status(t: Task, status: str):
    if status == "done" and t.status != "done":
        t.completed_at = now()
    elif status != "done":
        t.completed_at = None
    t.status = status


# ---------- labels ----------

def _ensure_label(s, name, ch: _Change, color=None) -> Label:
    name = " ".join(name.strip().lstrip("#").split())[:40]
    if not name:
        raise BoardError("A label needs a name.")
    if found := find_label(s, name):
        return found
    if not color and name.casefold() == BLOCKED:
        color = "red"
    used = Counter(x.color for x in labels(s))
    # First unused palette color, then the least used one.
    color = color if color in PALETTE else min(PALETTE, key=lambda c: (used[c], PALETTE.index(c)))
    lab = Label(name=name, color=color)
    ch.pre("labels", lab.id, None)
    s.add(lab)
    s.flush()
    ch.post("labels", lab.id, lab)
    return lab


def create_label(s, name, color=None, *, actor="user", turn_id=None) -> Label:
    if color and color not in PALETTE:
        raise BoardError(f"'{color}' is not in the palette: {', '.join(PALETTE)}.")
    ch = _Change(s, "add_label", actor, turn_id)
    lab = _ensure_label(s, name, ch, color)
    if ch.after["labels"]:
        ch.save()
    return lab


def set_label_color(s, name, color, *, actor="user", turn_id=None) -> Label:
    lab = find_label(s, name)
    if not lab:
        raise BoardError(f"There is no label called '{name}'.")
    if color not in PALETTE:
        raise BoardError(f"'{color}' is not in the palette: {', '.join(PALETTE)}.")
    ch = _Change(s, "update_label", actor, turn_id)
    ch.pre("labels", lab.id, lab)
    lab.color = color
    s.add(lab)
    ch.post("labels", lab.id, lab)
    ch.save()
    return lab


def set_column_color(s, status, color) -> None:
    check_status(status)
    if color not in COLUMN_COLORS:
        raise BoardError(f"Unknown color '{color}'.")
    row = s.get(ColumnStyle, status)
    row.color = color
    s.add(row)


# ---------- tasks ----------

def add_tasks(s, items: list[dict], *, status="backlog", source="ui", actor="user", turn_id=None,
              add_duplicates=False, label_colors: dict | None = None) -> dict:
    """Add many cards in the caller's transaction, as one undoable action.

    Every item ends up in exactly one of added / skipped / failed. If the numbers do not
    reconcile with what was passed in, this raises and the whole transaction rolls back.
    """
    check_status(status)
    ch = _Change(s, "add" if len(items) == 1 else "add_many", actor, turn_id)
    existing = tasks(s)
    before_count = s.exec(select(func.count()).select_from(Task)).one()
    seen = {dedupe_key(t.title) for t in existing}
    next_pos = {st: sum(t.status == st for t in existing) for st in STATUSES}
    added, skipped, failed = [], [], []
    for it in items:
        raw = it.get("title")
        try:
            title = clean_title(raw)
            st = check_status(it.get("status") or status)
            prio = check_priority(it.get("priority") or "none")
            due = it.get("due_date")
            due = date.fromisoformat(due) if isinstance(due, str) else due
        except ValueError as e:
            failed.append({"title": str(raw or "(no title)")[:80], "reason": str(e)})
            continue
        key = dedupe_key(title)
        if key in seen and not add_duplicates:
            skipped.append(title)
            continue
        seen.add(key)
        lab_ids = []
        for name in it.get("labels") or []:
            lab = _ensure_label(s, name, ch, (label_colors or {}).get(name.casefold()))
            if lab.id not in lab_ids:
                lab_ids.append(lab.id)
        t = Task(number=_next_number(s), title=title, description=it.get("description") or None, status=st, position=next_pos[st],
                 due_date=due, priority=prio, label_ids=lab_ids, source=source,
                 completed_at=now() if st == "done" else None)
        next_pos[st] += 1
        ch.pre("tasks", t.id, None)
        s.add(t)
        ch.post("tasks", t.id, t)
        added.append(t)
    s.flush()
    after_count = s.exec(select(func.count()).select_from(Task)).one()
    if len(added) + len(skipped) + len(failed) != len(items) or after_count - before_count != len(added):
        raise RuntimeError("The number of cards added does not match the number of items found. Nothing was changed.")
    if added:
        ch.save()
    return {"found": len(items), "added": added, "skipped": skipped, "failed": failed}


EDITABLE = {"title", "description", "status", "position", "due_date", "priority", "label_ids", "tags"}


def update_tasks(s, task_ids: list[str], fields: dict, *, add_label=None, remove_label=None,
                 actor="user", turn_id=None) -> list[Task]:
    """Apply the same edit to one or more cards as one undoable action."""
    fields = {k: v for k, v in fields.items() if k in EDITABLE}
    if "title" in fields:
        fields["title"] = clean_title(fields["title"])
    if "status" in fields:
        check_status(fields["status"])
    if "priority" in fields:
        check_priority(fields["priority"])
    if isinstance(fields.get("due_date"), str):
        try:
            fields["due_date"] = date.fromisoformat(fields["due_date"])
        except ValueError:
            raise BoardError("That due date is not valid.")
    if "label_ids" in fields:
        known = {x.id for x in labels(s)}
        fields["label_ids"] = [i for i in dict.fromkeys(fields["label_ids"] or []) if i in known]
    position = fields.pop("position", None)
    moving = "status" in fields or position is not None
    ch = _Change(s, "move" if moving and len(fields) <= 1 and not add_label else "update", actor, turn_id)
    out = []
    for tid in dict.fromkeys(task_ids):
        t = _get(s, tid)
        if t.archived_at:
            raise BoardError(f"#{t.number} is in the archive. Restore it first.")
        ch.pre("tasks", t.id, t)
        old_status = t.status
        for k, v in fields.items():
            if k == "status":
                _set_status(t, v)
            else:
                setattr(t, k, v)
        if add_label:
            lab = _ensure_label(s, add_label, ch)
            if lab.id not in t.label_ids:
                t.label_ids = [*t.label_ids, lab.id]
        if remove_label and (lab := find_label(s, remove_label)):
            t.label_ids = [i for i in t.label_ids if i != lab.id]
        t.updated_at = now()
        s.add(t)
        s.flush()
        if t.status != old_status or position is not None:
            _renumber(s, t.status, t, position)
            if t.status != old_status:
                _renumber(s, old_status)
        ch.post("tasks", t.id, t)
        out.append(t)
    ch.save()
    return out


def delete_tasks(s, task_ids: list[str], *, actor="user", turn_id=None) -> list[Task]:
    ch = _Change(s, "delete", actor, turn_id)
    gone = []
    for tid in dict.fromkeys(task_ids):
        t = s.get(Task, tid)
        if not t:
            continue
        ch.pre("tasks", t.id, t)
        ch.post("tasks", t.id, None)
        _touches_archive(s, t)
        s.delete(t)
        gone.append(t)
    s.flush()
    if gone:
        for st in {t.status for t in gone}:
            _renumber(s, st)
        ch.save()
    return gone


# ---------- archive ----------

def _touches_archive(s, t):
    if t.archived_at:
        s.info["archive_changed"] = True  # db.write() rewrites the Excel copy after the commit


def archive_tasks(s, task_ids: list[str], *, actor="user", turn_id=None) -> list[Task]:
    """Take cards off the board. They keep their id, number, dates and column."""
    rows = [_get(s, i) for i in dict.fromkeys(task_ids)]
    for t in rows:
        if t.status not in ARCHIVABLE:
            raise BoardError(f"#{t.number} is in {STATUS_NAMES[t.status]}. Only Backlog and Done cards can be archived.")
    rows = sorted((t for t in rows if not t.archived_at), key=lambda t: t.position)  # top first, so undo can put them back in order
    if rows:
        ch, at = _Change(s, "archive", actor, turn_id), now()
        for t in rows:
            ch.pre("tasks", t.id, t)
            t.archived_at = at
            s.add(t)
            ch.post("tasks", t.id, t)
            _touches_archive(s, t)
        s.flush()
        for st in {t.status for t in rows}:
            _renumber(s, st)
        ch.save()
    return rows


def restore_tasks(s, task_ids: list[str], status=None, *, actor="user", turn_id=None) -> list[Task]:
    """Back to the bottom of the column a card came from, or of another one."""
    if status:
        check_status(status)
    rows = [t for t in (_get(s, i) for i in dict.fromkeys(task_ids)) if t.archived_at]
    if rows:
        ch = _Change(s, "restore", actor, turn_id)
        for t in rows:
            ch.pre("tasks", t.id, t)
            _touches_archive(s, t)
            t.archived_at = None
            if status:
                _set_status(t, status)
            s.add(t)
            s.flush()
            _renumber(s, t.status, t)
            ch.post("tasks", t.id, t)
        ch.save()
    return rows


# ---------- undo ----------

def _task_from(snap: dict) -> Task:
    d = dict(snap)
    d["due_date"] = date.fromisoformat(d["due_date"]) if d["due_date"] else None
    for k in ("created_at", "updated_at", "completed_at", "archived_at"):
        d[k] = datetime.fromisoformat(d[k]) if d.get(k) else None
    return Task(**d)


def undo_last(s) -> dict | None:
    """Revert everything the bot did for its most recent request that is not yet undone.

    Only fields the bot changed go back, and only where they still hold the bot's value,
    so edits you made by hand afterwards survive.
    """
    last = s.exec(select(ActionLog).where(ActionLog.actor == "bot", ActionLog.undone == False)  # noqa: E712
                  .order_by(ActionLog.seq.desc())).first()
    if not last:
        return None
    rows = [last]
    if last.turn_id:
        rows = list(s.exec(select(ActionLog).where(
            ActionLog.turn_id == last.turn_id, ActionLog.actor == "bot", ActionLog.undone == False)  # noqa: E712
            .order_by(ActionLog.seq.desc())))
    ids, removed, restored, reverted, kept = set(), 0, 0, 0, 0
    for log in rows:
        before, after = log.payload_before, log.payload_after
        for tid, old in before["tasks"].items():
            new, cur = after["tasks"].get(tid), s.get(Task, tid)
            if old is None:                      # the bot added it
                if cur:
                    st = cur.status
                    _touches_archive(s, cur)
                    s.delete(cur)
                    s.flush()
                    _renumber(s, st)
                    removed += 1
            elif new is None:                    # the bot deleted it
                if not cur:
                    t = _task_from(old)
                    t.number = t.number or _next_number(s)  # deleted before cards had numbers
                    _touches_archive(s, t)
                    known = {x.id for x in labels(s)}
                    t.label_ids = [i for i in t.label_ids if i in known]
                    s.add(t)
                    s.flush()
                    if not t.archived_at:
                        _renumber(s, t.status, t, old["position"])
                    restored += 1
                    ids.add(tid)
            elif cur:                            # the bot edited it
                cur_snap, old_task = _snap(cur), _task_from(old)
                changed = [k for k in old if k not in ("updated_at", "position", "completed_at") and old[k] != new[k]]
                mine = [k for k in changed if cur_snap[k] == new[k]]
                kept += len(changed) - len(mine)
                from_status = cur.status
                _touches_archive(s, cur)
                for k in mine:
                    setattr(cur, k, getattr(old_task, k))
                if "status" in mine:
                    cur.completed_at = old_task.completed_at
                cur.updated_at = now()
                s.add(cur)
                s.flush()
                _touches_archive(s, cur)
                if "status" in mine or "archived_at" in mine:
                    if not cur.archived_at:
                        _renumber(s, cur.status, cur, old["position"])
                    _renumber(s, from_status)
                if mine:
                    reverted += 1
                    ids.add(tid)
        for lid, old in before["labels"].items():
            cur = s.get(Label, lid)
            if not cur:
                continue
            if old is None:
                if not any(lid in t.label_ids for t in everything(s)):
                    s.delete(cur)
            elif cur.color == after["labels"][lid]["color"]:
                cur.color = old["color"]
                s.add(cur)
                reverted += 1
        log.undone = True
        s.add(log)
    s.flush()
    return {"removed": removed, "restored": restored, "reverted": reverted, "kept": kept, "ids": list(ids)}
