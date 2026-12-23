"""The chatbot's tools. Rules and models both go through this class, so every safety check
(clear match, duplicates, confirmation for bulk and delete) applies whoever is asking.
"""
import re
from dataclasses import dataclass, field
from datetime import timedelta

from rapidfuzz import fuzz
from sqlmodel import select

from . import board, config, db, exports, llm, matching, parsing
from .dates import month_first, parse_due, pretty, today_in, zone
from .models import ARCHIVABLE, BLOCKED, PALETTE, STATUS_NAMES, PendingAction, Setting, Upload, new_id, now


@dataclass
class Result:
    text: str
    kind: str = "read"  # read | change | pending | error | export | filter
    data: object = None
    ids: list[str] = field(default_factory=list)
    pending: dict | None = None
    download: dict | None = None
    filter: dict | None = None
    used_cloud: bool = False


def q(title: str) -> str:
    return f"“{title if len(title) <= 80 else title[:79] + '…'}”"


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def snooze(status):
    """Stop offering to archive a column for a while."""
    with db.write() as s:
        s.merge(Setting(key=f"archive_snooze_{status}", value=(now() + timedelta(hours=config.ARCHIVE_SNOOZE_H)).isoformat()))


NEAREST = {"chartreuse": "green", "lime": "green", "olive": "green", "mint": "green", "emerald": "green", "cyan": "teal",
           "turquoise": "teal", "aqua": "teal", "navy": "blue", "indigo": "blue", "sky": "blue", "violet": "purple",
           "lavender": "purple", "magenta": "pink", "rose": "pink", "crimson": "red", "maroon": "red", "scarlet": "red",
           "gold": "yellow", "amber": "orange", "coral": "orange", "brown": "orange", "peach": "orange"}


class Toolbox:
    def __init__(self, conversation_id: str, message="", *, file_id=None, tz=None, history="", trusted=False, turn_id=None):
        self.conv, self.message, self.file_id, self.tz = conversation_id, message, file_id, tz
        self.history = history
        self.trusted = trusted      # True for rules and confirmed actions, False for model-chosen calls
        self.turn_id = turn_id or new_id()
        self.today, self.us = today_in(tz), month_first(tz)
        self.lookups: dict[str, list | None] = {}  # task id -> None if safe, or the tied candidates
        self.model_edits = 0
        self.used_cloud = False

    @property
    def _by(self):
        return {"actor": "bot", "turn_id": self.turn_id}

    # ---------- proposals ----------

    def _propose(self, kind, tool, args, text, ui) -> Result:
        with db.write() as s:
            for old in s.exec(select(PendingAction).where(PendingAction.conversation_id == self.conv, PendingAction.status == "open")):
                old.status = "superseded"
                s.add(old)
            p = PendingAction(conversation_id=self.conv, kind=kind, tool=tool, args=args, ui=ui)
            s.add(p)
            s.flush()
            return Result(text, "pending", pending={"id": p.id, "kind": kind, **ui})

    def _confirm(self, tool, args, text, *, yes="Confirm", no="Cancel", danger=False, preview=None, toggles=None) -> Result:
        return self._propose("confirm", tool, args, text, {"confirm_label": yes, "cancel_label": no, "danger": danger,
                                                           "preview": preview, "toggles": toggles or []})

    def _choose(self, tool, args, key, text, options) -> Result:
        return self._propose("choose", tool, {**args, "_key": key}, text, {"options": options})

    # ---------- finding the task someone means ----------

    def _options(self, candidates, n=3):
        return [{"id": t.id, "label": t.title, "detail": f"#{t.number}, {STATUS_NAMES[t.status]}"} for t, _ in candidates[:n]]

    def _resolve(self, tool, args, *, skip_done=False, create_in=None):
        """Returns a task id, or a Result that asks the user."""
        if tid := args.get("task_id"):
            return self._check_model_pick(tool, args) or tid
        query = (args.get("query") or "").strip().strip("\"'“”‘’").strip()
        rest = {k: v for k, v in args.items() if k != "query"}
        if not query:
            return Result("Which task do you mean?", "error")
        with db.read() as s:
            rows = board.tasks(s)
        m = matching.find(query, rows)
        if skip_done and not m.clear:
            open_ = matching.find(query, [t for t in rows if t.status != "done"])
            m = open_ if open_.candidates else m
        if m.clear:
            return m.top.id
        if not m.candidates:
            if create_in and len(query) <= config.MAX_TITLE:
                return self._confirm("add_task", {"title": query, "status": create_in, "add_duplicate": True},
                                     f"I couldn't find a task matching {q(query)}. Create it in {STATUS_NAMES[create_in]}?",
                                     yes="Create it", no="No thanks")
            return Result(f"I couldn't find a task matching {q(query)}. Nothing was changed.", "error")
        if len(m.candidates) == 1:
            t = m.candidates[0][0]
            return self._choose(tool, rest, "task_id", f"The closest match to {q(query)} is {q(t.title)}. Is that the one?",
                                self._options(m.candidates))
        return self._choose(tool, rest, "task_id", f"More than one task could match {q(query)}. Which one?",
                            self._options(m.candidates))

    def _check_model_pick(self, tool, args):
        """A model may only act on a task it looked up, and only when the lookup was unambiguous."""
        tid = args["task_id"]
        if self.trusted:
            return None
        if tid not in self.lookups:
            return Result("Unknown task_id. Call find_tasks first and use an id it returns.", "error", data={"retry": True})
        tied = self.lookups[tid]
        if tied:
            return self._choose(tool, args, "task_id", "More than one task could match. Which one?", self._options(tied))
        self.model_edits += 1
        if self.model_edits > config.CONFIRM_ABOVE:
            return Result(f"Stopped after {config.CONFIRM_ABOVE} changes. For more, ask for one bulk change so it can be previewed.", "error")
        return None

    def find_tasks(self, query, status=None) -> Result:
        """Read-only lookup for models. Also records which ids are safe to act on."""
        with db.read() as s:
            rows = board.tasks(s, status)
        m = matching.find(query, rows)
        clear = m.clear and self._grounded(query)
        for t, _ in m.candidates:
            self.lookups[t.id] = m.candidates
        if clear:
            self.lookups[m.top.id] = None
        data = {"clear_match": clear, "matches": [{"task_id": t.id, "number": t.number, "title": t.title, "status": t.status, "score": sc}
                                                  for t, sc in m.candidates[:5]]}
        return Result("No matching task." if not m.candidates else f"{len(m.candidates)} found.", data=data)

    def _grounded(self, query) -> bool:
        """The words a model searched for must come from the conversation, not from the board snapshot."""
        said = matching.norm(self.message + " " + self.history).split()
        words = [w for w in matching.norm(query).split() if w not in matching.STOP]
        return bool(words) and all(any(fuzz.ratio(w, x) >= 75 for x in said) for w in words)

    # ---------- adding ----------

    def add_task(self, title, status="backlog", description=None, due_date=None, priority=None, labels=None,
                 add_duplicate=False) -> Result:
        title = " ".join(str(title or "").split()).strip("\"“”").strip()
        if not title:
            return Result("What should the task be called?", "error")
        item = parsing.finish_item({"title": title, "description": description, "priority": priority, "labels": labels or []}, [])
        if due_date:
            d = parse_due(due_date, self.today, self.us)
            if not d:
                return Result(f"I couldn't read {q(str(due_date))} as a date. Try something like “Friday” or “14 Dec”.", "error")
            item["due_date"] = d.isoformat()
        with db.write() as s:
            dup = next((t for t in board.tasks(s) if matching.dedupe_key(t.title) == matching.dedupe_key(title)), None)
            if not dup or add_duplicate:
                r = board.add_tasks(s, [item], status=status, source="chat", add_duplicates=True, **self._by)
                if r["failed"]:
                    return Result(r["failed"][0]["reason"], "error")
                t = r["added"][0]
        if dup and not add_duplicate:
            args = {"title": title, "status": status, "description": description, "due_date": item.get("due_date"),
                    "priority": priority, "labels": labels, "add_duplicate": True}
            return self._confirm("add_task", args, f"There is already a task called {q(dup.title)} in {STATUS_NAMES[dup.status]}. Add a second one?",
                                 yes="Add anyway", no="Skip")
        bits = []
        if t.priority != "none":
            bits.append(f"{t.priority} priority")
        if t.due_date:
            bits.append(f"due {pretty(t.due_date)}")
        if labels:
            bits.append("label " + ", ".join(labels))
        return Result(f"Added {q(t.title)} to {STATUS_NAMES[status]}" + (f" ({', '.join(bits)})" if bits else "") + ".",
                      "change", ids=[t.id])

    def add_parsed(self, p: parsing.Parsed, ins: parsing.Instruction | None, source: str) -> Result:
        """Shared end of all three bulk sources: preview and confirm, or commit."""
        ins = ins or parsing.Instruction()
        column = ins.column or "backlog"
        defaults = {"priority": ins.priority, "labels": ins.labels, "due_date": ins.due_date}

        def dress(items):
            out = []
            for it in items:
                it = dict(it)
                it["priority"] = it.get("priority") or defaults["priority"]
                it["due_date"] = it.get("due_date") or defaults["due_date"]
                it["labels"] = list(dict.fromkeys([*(it.get("labels") or []), *defaults["labels"]]))
                if ins.column:
                    it.pop("status", None)  # an explicitly named column wins over the sheet's own
                out.append(it)
            return out

        if p.variants:
            opts = [{"id": str(i), "label": lab, "detail": " · ".join(x["title"] for x in items)}
                    for i, (lab, items) in enumerate(p.variants)]
            return self._choose("commit_tasks", {"variants": [dress(x) for _, x in p.variants], "status": column, "source": source},
                                "variant", "Should I split that up?", opts)
        items = dress(p.items)
        if not items:
            return Result("I didn't find any tasks in that. Nothing was added.", "error")
        if len(items) == 1 and not p.force_preview and source == "chat_list":
            it = items[0]
            return self.add_task(it["title"], column, it.get("description"), it.get("due_date"), it.get("priority"), it.get("labels"))
        with db.read() as s:
            have = {matching.dedupe_key(t.title) for t in board.tasks(s)}
        on_board = repeats = 0
        seen = set()
        for it in items:
            k = matching.dedupe_key(it["title"])
            if it["title"]:
                on_board += k in have
                repeats += k in seen and k not in have
                seen.add(k)
        blanks = sum(not it["title"] for it in items)
        toggles = []
        if any(it.get("checked") for it in items) and not ins.column:
            toggles.append({"key": "checked_done", "label": f"Put {plural(sum(bool(i.get('checked')) for i in items), 'ticked item')} in Done"})
        if any(it.get("heading_status") for it in items) and not ins.column:
            names = list(dict.fromkeys(STATUS_NAMES[i["heading_status"]] for i in items if i.get("heading_status")))
            toggles.append({"key": "use_headings", "label": f"Use the headings as columns ({', '.join(names)})"})
        dups = on_board + repeats
        if dups and dups < len(items):
            toggles.append({"key": "add_duplicates", "label": f"Also add the {plural(dups, 'duplicate')}"})
        args = {"items": items, "status": column, "source": source, "label_colors": p.label_colors}
        if len(items) <= config.CONFIRM_ABOVE and not (dups or blanks or toggles or p.force_preview):
            return self.commit_tasks(**args)
        own_columns = any(it.get("status") for it in items)
        where = "each row's own column" if own_columns else STATUS_NAMES[column]
        text = [f"Found {plural(len(items), 'task')} for {where}."]
        if on_board:
            text.append(f"{on_board} already on the board.")
        if repeats:
            text.append(f"{repeats} repeated in the list.")
        if blanks:
            text.append(f"{blanks} without a title, which can't be added.")
        yes = "Add all" if len(items) > 1 else "Add"
        if dups == len(items) - blanks and dups:
            args["add_duplicates"], yes = True, "Add anyway"
        elif dups or blanks:
            yes = f"Add {len(items) - dups - blanks}"
        return self._confirm("commit_tasks", args, "\n".join([" ".join(text), *p.notes[:6]]), yes=yes, toggles=toggles,
                             preview={"items": [it["title"] or "(no title)" for it in items[:5]], "more": max(0, len(items) - 5)})

    def commit_tasks(self, items=None, status="backlog", source="chat_list", label_colors=None, add_duplicates=False,
                     checked_done=False, use_headings=False, variants=None, variant=None) -> Result:
        if variants is not None:
            items = variants[int(variant)]
        for it in items:
            if use_headings and it.get("heading_status"):
                it["status"] = it["heading_status"]
            if checked_done and it.get("checked"):
                it["status"] = "done"
        with db.write() as s:
            r = board.add_tasks(s, items, status=status, source=source, add_duplicates=add_duplicates,
                                label_colors=label_colors, **self._by)
        added, skipped, failed = r["added"], r["skipped"], r["failed"]
        where = {t.status for t in added}
        text = f"Added {len(added)}" + (f" to {STATUS_NAMES[where.pop()]}" if len(where) == 1 else "")
        text += f", skipped {plural(len(skipped), 'duplicate')}, {len(failed)} failed."
        if failed:
            text += "\nFailed: " + "; ".join(f"{f['title']} ({f['reason'].rstrip('.')})" for f in failed[:10])
            text += f" and {len(failed) - 10} more." if len(failed) > 10 else "."
        return Result(text, "change" if added else "read", ids=[t.id for t in added],
                      data={"found": r["found"], "added": len(added), "skipped": len(skipped), "failed": len(failed)})

    def add_list(self, ins: parsing.Instruction, p: parsing.Parsed) -> Result:
        """A list typed or pasted in chat."""
        if p.prose:
            p = self._from_prose(p)
        return self.add_parsed(p, ins, "chat_list")

    def add_tasks_from_attachment(self, instruction: parsing.Instruction | dict | None = None, column=None, title_column=None,
                                  sheet=None, file_id=None) -> Result:
        ins = parsing.Instruction(**instruction) if isinstance(instruction, dict) else (instruction or parsing.Instruction())
        ins.column = ins.column or column
        fid = file_id or self.file_id
        with db.read() as s:
            up = s.get(Upload, fid) if fid else None
        path = config.UPLOAD_DIR / f"{up.id}{up.ext}" if up else None
        if not path or not path.exists():
            return Result("Please attach the file first, using the + button.", "error")
        data = path.read_bytes()
        again = {"instruction": vars(ins), "title_column": title_column, "sheet": sheet, "file_id": fid}
        try:
            if up.ext == ".xlsx":
                p = parsing.parse_xlsx(data, self.today, self.us, sheet, title_column)
            elif up.ext in (".csv", ".tsv"):
                p = parsing.parse_csv(data, self.today, self.us, title_column)
            else:
                p = parsing.parse_text_file(data, self.today, self.us)
        except parsing.ParseError as e:
            return Result(str(e), "error")
        if p.sheets:
            return self._choose("add_tasks_from_attachment", again, "sheet", f"{q(up.filename)} has several sheets. Which one?",
                                [{"id": n, "label": n} for n in p.sheets[:12]])
        if p.columns:
            guess = self._map_column(p)
            if not guess:
                return self._choose("add_tasks_from_attachment", again, "title_column", "Which column holds the task titles?",
                                    [{"id": c, "label": c, "detail": next((r[i] for r in p.sample_rows[1:] if r[i]), "")[:60]}
                                     for i, c in enumerate(p.columns[:12])])
            return self._mapped(guess, again)
        if p.prose:
            p = self._from_prose(p)
        source = "import_text" if up.ext in (".txt", ".md") else "import_xlsx"
        return self.add_parsed(p, ins, source)

    def _mapped(self, guess, again):
        r = self.add_tasks_from_attachment(**{**again, "title_column": guess})
        if r.kind != "error":
            r.text = f"Using the {q(guess)} column for titles.\n{r.text}"
        return r

    def _map_column(self, p) -> str | None:
        def check(v):
            if v["title_column"] not in p.columns:
                raise ValueError("unknown column")
            return v["title_column"]
        got = llm.ask_json('Which spreadsheet column holds the task titles? Answer {"title_column": "<exact header>"} or '
                           '{"title_column": null} if unclear.', "\n".join(" | ".join(r) for r in [p.columns, *p.sample_rows]), check)
        if got:
            self.used_cloud |= got[1] != "local"
        return got[0] if got else None

    def _from_prose(self, p: parsing.Parsed) -> parsing.Parsed:
        def check(v):
            out = [x.strip() for x in v["tasks"] if isinstance(x, str) and x.strip()]
            if not out:
                raise ValueError("no tasks")
            return out
        got = None
        if len(p.raw_text) <= 20_000:
            got = llm.ask_json('List every separate thing to do that the document mentions, as short task titles in its own words. '
                               'Do not invent or merge any. Answer {"tasks": ["..."]}.', p.raw_text, check)
        if not got:
            p.notes.append("This reads like prose and no model was able to pick out tasks, so each line becomes one task.")
            return p
        self.used_cloud |= got[1] != "local"
        notes = ["Picked out of prose by a model, so please check the list."]
        return parsing.Parsed(items=[parsing.finish_item({"title": t}, notes) for t in got[0]], notes=notes, force_preview=True)

    # ---------- changing ----------

    def move_task(self, task_id=None, status=None, query=None) -> Result:
        args = {"task_id": task_id, "query": query, "status": status}
        tid = self._resolve("move_task", args, skip_done=status == "done", create_in=status)
        if isinstance(tid, Result):
            return tid
        with db.write() as s:
            t = board._get(s, tid)
            if t.status == status:
                return Result(f"{q(t.title)} is already in {STATUS_NAMES[status]}.")
            t = board.update_tasks(s, [tid], {"status": status}, **self._by)[0]
        return Result(f"Moved {q(t.title)} to {STATUS_NAMES[status]}.", "change", ids=[t.id])

    def mark_done(self, task_id=None, query=None) -> Result:
        return self.move_task(task_id, "done", query)

    def update_task(self, task_id=None, query=None, title=None, description=None, due_date=None, priority=None,
                    label=None, remove_label=None) -> Result:
        args = {k: v for k, v in locals().items() if k != "self" and v is not None}
        fields: dict = {}
        if title is not None:
            fields["title"] = board.clean_title(title.strip("\"“”"))
        if description is not None:
            fields["description"] = description
        if priority is not None:
            fields["priority"] = board.check_priority(priority)
        if due_date is not None:
            if str(due_date).strip().lower() in ("", "none", "null"):
                fields["due_date"] = None
            else:
                fields["due_date"] = parse_due(due_date, self.today, self.us)
                if not fields["due_date"]:
                    return Result(f"I couldn't read {q(str(due_date))} as a date. Try something like “Friday” or “14 Dec”.", "error")
        if not fields and not label and not remove_label:
            return Result("What should I change about it?", "error")
        tid = self._resolve("update_task", args)
        if isinstance(tid, Result):
            return tid
        with db.write() as s:
            old = board._get(s, tid).title
            if remove_label and not (fields or label):
                lab = board.find_label(s, remove_label)
                if not lab or lab.id not in board._get(s, tid).label_ids:
                    return Result(f"{q(old)} isn't labelled {remove_label}. Nothing was changed.")
            t = board.update_tasks(s, [tid], fields, add_label=label, remove_label=remove_label, **self._by)[0]
        did = []
        if "title" in fields:
            did.append(f"renamed to {q(t.title)}")
        if "priority" in fields:
            did.append("priority cleared" if t.priority == "none" else f"priority set to {t.priority}")
        if "due_date" in fields:
            did.append(f"due {pretty(t.due_date)}" if t.due_date else "due date removed")
        if "description" in fields:
            did.append("description updated")
        if label:
            did.append(f"labelled {label.strip().lstrip('#')}")
        if remove_label:
            did.append(f"label {remove_label} removed")
        return Result(f"{q(old)}: {', '.join(did)}.", "change", ids=[t.id])

    def set_priority(self, task_id=None, priority=None, query=None) -> Result:
        return self.update_task(task_id, query, priority=priority)

    def label_task(self, task_id=None, label=None, query=None) -> Result:
        return self.update_task(task_id, query, label=label)

    def set_label_color(self, label, color) -> Result:
        color = color.strip().lower()
        if color not in PALETTE:
            near = NEAREST.get(color)
            hint = f" The nearest is {near}." if near else ""
            return Result(f"I can't use {q(color)}.{hint} Label colors are {', '.join(PALETTE)}.", "error")
        with db.write() as s:
            lab = board.set_label_color(s, label, color, **self._by)
        return Result(f"The {lab.name} label is now {color}.", "change")

    def bulk_update(self, task_ids=None, status=None, priority=None, label=None, confirmed=False) -> Result:
        """Same change to several cards. Above the limit it needs a yes."""
        with db.read() as s:
            rows = [t for t in board.tasks(s) if t.id in set(task_ids or [])]
        if not self.trusted and any(i not in self.lookups for i in task_ids or []):
            return Result("Unknown task ids. Call list_tasks first.", "error", data={"retry": True})
        if status:
            board.check_status(status)
            rows = [t for t in rows if t.status != status]
        if priority:
            board.check_priority(priority)
        if not (status or priority or label):
            return Result("What should I change about them?", "error")
        if not rows:
            return Result("There is nothing to change.")
        what = " and ".join(x for x in (f"move to {STATUS_NAMES[status]}" if status else "", f"set priority to {priority}" if priority else "",
                                        f"label as {label}" if label else "") if x)
        ids = [t.id for t in rows]
        if len(rows) > config.CONFIRM_ABOVE and not confirmed:
            return self._confirm("bulk_update", {"task_ids": ids, "status": status, "priority": priority, "label": label, "confirmed": True},
                                 f"This will change {len(rows)} tasks: {what}. Go ahead?", yes=f"Change {len(rows)}",
                                 preview={"items": [t.title for t in rows[:5]], "more": max(0, len(rows) - 5)})
        fields = {k: v for k, v in {"status": status, "priority": priority}.items() if v}
        with db.write() as s:
            board.update_tasks(s, ids, fields, add_label=label, **self._by)
        return Result(f"Changed {plural(len(rows), 'task')}: {what}.", "change", ids=ids)

    def mark_many(self, titles: list[str], status="done") -> Result:
        """'mark these as done:' plus a list of names."""
        with db.read() as s:
            rows = board.tasks(s)
        clear, unclear = [], []
        for name in titles:
            m = matching.find(name, [t for t in rows if t.status != status])
            (clear.append(m.top) if m.clear else unclear.append(name))
        clear = list({t.id: t for t in clear}.values())
        if not clear:
            return Result(f"I couldn't match any of those {len(titles)} to a single open task. Nothing was changed.", "error")
        if not unclear:
            return self.bulk_update([t.id for t in clear], status=status)
        return self._confirm("bulk_update", {"task_ids": [t.id for t in clear], "status": status, "confirmed": True},
                             f"I matched {len(clear)} of {len(titles)}. No single match for: {', '.join(q(x) for x in unclear[:5])}.\n"
                             f"Move the {len(clear)} I found to {STATUS_NAMES[status]}?", yes=f"Move {len(clear)}",
                             preview={"items": [t.title for t in clear[:5]], "more": max(0, len(clear) - 5)})

    def delete_task(self, task_id=None, query=None, task_ids=None, confirmed=False) -> Result:
        if not task_ids:
            tid = self._resolve("delete_task", {"task_id": task_id, "query": query})
            if isinstance(tid, Result):
                return tid
            task_ids = [tid]
        if not (confirmed and self.trusted):
            with db.read() as s:
                rows = [t for t in board.tasks(s) if t.id in set(task_ids)]
            if not rows:
                return Result("There is nothing to delete.")
            one = len(rows) == 1
            return self._confirm("delete_task", {"task_ids": [t.id for t in rows], "confirmed": True},
                                 f"Delete {q(rows[0].title)} from {STATUS_NAMES[rows[0].status]}?" if one else f"Delete {len(rows)} tasks?",
                                 yes="Delete" if one else f"Delete {len(rows)}", no="Keep", danger=True,
                                 preview=None if one else {"items": [t.title for t in rows[:5]], "more": max(0, len(rows) - 5)})
        with db.write() as s:
            gone = board.delete_tasks(s, task_ids, **self._by)
        if not gone:
            return Result("Those tasks are already gone.")
        return Result(f"Deleted {q(gone[0].title) if len(gone) == 1 else plural(len(gone), 'task')}. Say “undo” to bring "
                      f"{'it' if len(gone) == 1 else 'them'} back.", "change")

    def delete_where(self, status=None) -> Result:
        with db.read() as s:
            ids = [t.id for t in board.tasks(s, status)]
        return self.delete_task(task_ids=ids) if ids else Result("There is nothing to delete.")

    def move_where(self, from_status, status) -> Result:
        with db.read() as s:
            ids = [t.id for t in board.tasks(s, from_status)]
        return self.bulk_update(ids, status=status)

    def move_matching(self, status, label=None, priority=None, due=None) -> Result:
        """'move all blocked cards to review'. Finished cards stay where they are."""
        words = " ".join(x for x in (priority, due and {"overdue": "overdue", "today": "due today"}[due], label and f"labelled {q(label)}") if x)
        with db.read() as s:
            lab = board.find_label(s, label) if label else None
            rows = [t for t in board.tasks(s) if t.status != "done"
                    and (not label or lab and lab.id in t.label_ids) and (not priority or t.priority == priority)
                    and (not due or t.due_date and (t.due_date < self.today if due == "overdue" else t.due_date == self.today))]
        if not rows:
            tip = " To block one, say “mark prepare doc as blocked”." if label == BLOCKED else ""
            return Result(f"No unfinished cards are {words}, so nothing was moved.{tip}")
        if all(t.status == status for t in rows):
            return Result(f"Every unfinished card that is {words} is already in {STATUS_NAMES[status]}.")
        return self.bulk_update([t.id for t in rows], status=status)

    def undo_last(self) -> Result:
        with db.write() as s:
            r = board.undo_last(s)
        if not r:
            return Result("There is nothing of mine to undo.")
        bits = [f"removed {plural(r['removed'], 'added task')}" if r["removed"] else "",
                f"brought back {plural(r['restored'], 'task')}" if r["restored"] else "",
                f"reverted {plural(r['reverted'], 'change')}" if r["reverted"] else ""]
        text = "Undone: " + (", ".join(b for b in bits if b) or "nothing was left to revert") + "."
        if r["kept"]:
            text += " Edits made since then were kept."
        return Result(text, "change", ids=r["ids"])

    # ---------- archive ----------

    def _archive(self, rows, *, why="", ask=True, column=None, yes=None, text=None) -> Result:
        """Show the cards, then archive them on a yes. One card the user named goes straight away."""
        ids = [t.id for t in rows]
        if not ask and len(rows) <= config.CONFIRM_ABOVE:
            return self.archive_tasks(task_ids=ids, confirmed=True)
        where = {t.status for t in rows}
        text = text or f"Archive {plural(len(rows), 'card')}{why}" + (f" from {STATUS_NAMES[rows[0].status]}" if len(where) == 1 else "") + "?"
        return self._confirm("archive_tasks", {"task_ids": ids, "confirmed": True, "column": column}, text, yes=yes or f"Archive {len(rows)}",
                             no="Not now" if column else "Cancel",
                             preview={"items": [f"#{t.number} {t.title}" for t in rows[:60]], "more": max(0, len(rows) - 60)})

    def archive_tasks(self, query=None, task_ids=None, task_id=None, status=None, confirmed=False, column=None) -> Result:
        if task_id:
            task_ids = [task_id]
        with db.read() as s:
            rows = board.tasks(s)
        if not task_ids:
            return self._archive_named(query, status, rows)
        if not self.trusted and any(i not in self.lookups for i in task_ids):
            return Result("Unknown task ids. Call find_tasks or list_tasks first.", "error", data={"retry": True})
        rows = [t for t in rows if t.id in set(task_ids)]
        ready = [t for t in rows if t.status in ARCHIVABLE]
        if not ready:
            return self._cannot_archive(rows[0]) if rows else Result("Those cards are no longer on the board.")
        if not self.trusted:
            return self._archive(ready)
        if len(ready) > config.CONFIRM_ABOVE and not confirmed:
            return self._archive(ready)
        with db.write() as s:
            gone = board.archive_tasks(s, [t.id for t in ready], **self._by)
            left = len(board.tasks(s, column)) if column else 0
        if column and left > config.ARCHIVE_ABOVE:
            snooze(column)  # the rest are new or important: do not ask again straight away
        what = f"#{gone[0].number} {q(gone[0].title)}" if len(gone) == 1 else plural(len(gone), "card")
        skipped = len(rows) - len(ready)
        return Result(f"Archived {what}." + (f" {STATUS_NAMES[column]} now has {plural(left, 'card')}." if column else "")
                      + (f" {plural(skipped, 'card')} outside Backlog and Done stayed on the board." if skipped else "")
                      + " Say “undo” to bring " + ("it" if len(gone) == 1 else "them") + " back.", "change")

    def _cannot_archive(self, t):
        return Result(f"#{t.number} {q(t.title)} is in {STATUS_NAMES[t.status]}. Only Backlog and Done cards can be archived. Nothing was changed.", "error")

    def _several(self, query, rows):
        """'#4, #7 and budgeting' -> (cards, names without a single match). One name gives ([card], []) only when it is clear."""
        query = query.strip().strip("\"“”").strip()
        m = matching.find(query, rows)
        if m.clear:
            return [m.top], []
        nums = r"#?\d+"
        parts = re.findall(r"\d+", query) if re.fullmatch(rf"{nums}(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+|\s+){nums})+", query) else \
            [x.strip(" \"“”") for x in re.split(r"\s*[,;\n]\s*(?:and\s+)?|\s+and\s+", query) if x.strip(" \"“”")]
        if len(parts) < 2:
            return [], [query]
        found, missing = {}, []
        for x in parts:
            t = matching.numbered(x, rows) if re.fullmatch(nums, x) else None
            hit = matching.find(x, rows) if not t else None
            t = t or (hit.top if hit.clear else None)
            if t:
                found[t.id] = t
            else:
                missing.append(x)
        return list(found.values()), missing

    def _archive_named(self, query, status, rows):
        near = [t for t in rows if t.status in ([status] if status else ARCHIVABLE)]
        found, missing = self._several(query or "", near)
        if found and not missing:
            return self._archive(found, ask=False)
        if found:
            return self._archive(found, text=f"I found {len(found)} of those. No single match for: {', '.join(q(x) for x in missing[:5])}.\n"
                                             f"Archive the {len(found)} I found?")
        m = matching.find(query or "", near)
        if m.candidates:
            return self._choose("archive_tasks", {}, "task_id", f"Which card should I archive for {q(query)}?", self._options(m.candidates, 5))
        other = matching.find(query or "", rows)
        if other.clear:
            return self._cannot_archive(other.top)
        return Result(f"I couldn't find a card matching {q(query or '')} in {STATUS_NAMES[status] if status else 'Backlog or Done'}. Nothing was changed.", "error")

    def archive_slice(self, status="backlog", pick="bottom", count=1) -> Result:
        """'the bottom ten in backlog'. Bottom and top are places on the board; oldest is time in the column."""
        if status not in ARCHIVABLE:
            return Result("Only Backlog and Done cards can be archived. Nothing was changed.", "error")
        with db.read() as s:
            rows = board.tasks(s, status)
            if pick == "oldest":
                since = self._since(s, rows)
                rows.sort(key=lambda t: since[t.id])
        count = max(1, int(count))
        rows = rows[-count:] if pick == "bottom" else rows[:count]
        if not rows:
            return Result(f"{STATUS_NAMES[status]} is empty.")
        return self._archive(rows, text=f"Archive {'the ' + pick + ' ' + plural(len(rows), 'card')} from {STATUS_NAMES[status]}?")

    def archive_older(self, status="backlog", days=config.STALE_DAYS) -> Result:
        with db.read() as s:
            rows = board.tasks(s, status)
            age = self._ages(s, rows)
        rows = [t for t in rows if age[t.id] >= days]
        if not rows:
            return Result(f"Nothing has been in {STATUS_NAMES[status]} for {plural(days, 'day')} or more.")
        return self._archive(rows, why=f" that have been there {plural(days, 'day')} or more")

    def archive_all(self, status) -> Result:
        with db.read() as s:
            rows = board.tasks(s, status)
        return self._archive(rows) if rows else Result(f"{STATUS_NAMES[status]} is empty.")

    def show_archive(self, query=None, status=None) -> Result:
        with db.read() as s:
            rows = board.archived(s, status)
        if query:
            rows = [t for t, _ in matching.find(query, rows).candidates]
        data = {"count": len(rows), "tasks": [{"number": t.number, "title": t.title, "from": t.status} for t in rows[:50]]}
        if not rows:
            return Result(f"Nothing in the archive matches {q(query)}." if query else "The archive is empty.", data=data)
        lines = [f"In the archive ({len(rows)}):"]
        for t in rows[:15]:
            when = f"finished {pretty(self._day(t.completed_at))}" if t.completed_at else f"from {STATUS_NAMES[t.status]}"
            lines.append(f"• #{t.number} {t.title} ({when}, archived {pretty(self._day(t.archived_at))})")
        if len(rows) > 15:
            lines.append(f"and {len(rows) - 15} more. Say “export the archive” for the full list.")
        return Result("\n".join(lines), data=data)

    def restore_tasks(self, query=None, task_id=None, status=None) -> Result:
        with db.read() as s:
            rows = board.archived(s)
        found, missing = ([t for t in rows if t.id == task_id], []) if task_id else self._several(query or "", rows)
        if not found or missing:
            m = matching.find(query or "", rows)
            if m.candidates and not found:
                return self._choose("restore_tasks", {"status": status}, "task_id", f"Which archived card is {q(query)}?", self._options(m.candidates, 5))
            return Result(f"I couldn't find {', '.join(q(x) for x in missing) or 'that card'} in the archive. Nothing was changed.", "error")
        with db.write() as s:
            back = board.restore_tasks(s, [t.id for t in found], status, **self._by)
        if len(back) == 1:
            return Result(f"Restored #{back[0].number} {q(back[0].title)} to the bottom of {STATUS_NAMES[back[0].status]}.", "change", ids=[back[0].id])
        return Result(f"Restored {plural(len(back), 'card')}.", "change", ids=[t.id for t in back])

    def export_archive(self) -> Result:
        d = exports.create("archive", tz=self.tz)
        if not d["tasks"]:
            return Result("The archive is empty, so there is nothing to export.")
        return Result(f"Exported {plural(d['tasks'], 'archived card')} to {d['filename']}.", "export", download=d)

    def offer_archive(self) -> Result | None:
        """The question asked when Backlog or Done has grown too long."""
        for status in ARCHIVABLE:
            with db.read() as s:
                rows = board.tasks(s, status)
                snoozed = s.get(Setting, f"archive_snooze_{status}")
                since = self._since(s, rows)
            if len(rows) <= config.ARCHIVE_ABOVE or snoozed and snoozed.value > now().isoformat():
                continue
            need, where = len(rows) - config.ARCHIVE_DOWN_TO, STATUS_NAMES[status]
            head = f"{where} has {len(rows)} cards."
            if status == "done":
                rows.sort(key=lambda t: since[t.id])
                return self._archive(rows[:need], column=status, text=f"{head} Archive the {need} that were finished longest ago?")
            fresh = now() - timedelta(days=config.ARCHIVE_KEEP_DAYS)
            picks = [t for t in rows if since[t.id] < fresh and t.priority != "urgent" and not t.due_date][-need:]
            if not picks:
                return self._archive(rows[-need:], column=status, text=f"{head} They are all new, urgent or have a due date. "
                                                                       f"Archive the bottom {need} anyway?")
            rest = "" if len(picks) == need else " The others are new, urgent or have a due date, so they would stay."
            return self._archive(picks, column=status, text=f"{head} Archive the {plural(len(picks), 'lowest card')}, from the bottom up?{rest}")
        return None

    # ---------- reading ----------

    def list_tasks(self, status=None, due=None, priority=None, label=None) -> Result:
        with db.read() as s:
            rows = board.tasks(s, None if status == "open" else status)
            names = {x.id: x.name for x in board.labels(s)}
            lab = board.find_label(s, label) if label else None
        if status == "open":
            rows = [t for t in rows if t.status != "done"]
        if priority:
            rows = [t for t in rows if t.priority == priority]
        if label:
            rows = [t for t in rows if lab and lab.id in t.label_ids]
        if due:
            rows = [t for t in rows if t.due_date and t.status != "done" and
                    {"overdue": t.due_date < self.today, "today": t.due_date == self.today,
                     "soon": self.today <= t.due_date <= self.today + timedelta(days=3)}[due]]
        for t in rows:
            self.lookups.setdefault(t.id, None)
        data = {"count": len(rows), "tasks": [{"task_id": t.id, "number": t.number, "title": t.title, "status": t.status, "priority": t.priority,
                                               "due": t.due_date.isoformat() if t.due_date else None,
                                               "labels": [names[i] for i in t.label_ids if i in names]} for t in rows[:100]]}
        what = STATUS_NAMES.get(status) or ("Not done yet" if status == "open" else "Tasks")
        tags = [x for x in (priority, {"overdue": "overdue", "today": "due today", "soon": "due within 3 days"}.get(due), label) if x]
        head = what + (f", {', '.join(tags)}" if tags else "")
        if not rows:
            return Result(f"{head}: nothing here.", data=data)
        lines = []
        for t in rows[:15]:
            extra = [] if status in STATUS_NAMES else [STATUS_NAMES[t.status]]
            extra += [t.priority] if t.priority != "none" and not priority else []
            extra += [f"due {pretty(t.due_date)}"] if t.due_date and t.status != "done" else []
            lines.append(f"• #{t.number} {t.title}" + (f" ({', '.join(extra)})" if extra else ""))
        if len(rows) > 15:
            lines.append(f"and {len(rows) - 15} more")
        return Result(f"{head} ({len(rows)}):\n" + "\n".join(lines), data=data)

    def describe_task(self, query=None, task_id=None) -> Result:
        with db.read() as s:
            rows, names = board.tasks(s), {x.id: x.name for x in board.labels(s)}
        found = [t for t in rows if t.id == task_id] if task_id else [t for t, _ in matching.find(query, rows).candidates[:5]]
        if not found:
            return Result(f"I couldn't find a task matching {q(query)}.", "error")
        lines = []
        for t in found:
            bits = [f"{t.priority} priority" if t.priority != "none" else "", f"due {pretty(t.due_date)}" if t.due_date else "",
                    "labelled " + ", ".join(names[i] for i in t.label_ids if i in names) if t.label_ids else ""]
            lines.append(", ".join([f"#{t.number} {q(t.title)} is in {STATUS_NAMES[t.status]}", *(b for b in bits if b)]) + ".")
        return Result("\n".join(lines), data={"matches": len(found)})

    # ---------- planning ----------

    def _day(self, dt):
        return dt.astimezone(zone(self.tz)).date()

    def progress_summary(self, days=7, start=None, end=None) -> Result:
        """What was finished, started and added in a period, then where the board stands. Read from the log, no model."""
        end = end or self.today
        start = start or end - timedelta(days=max(1, min(int(days), 366)) - 1)
        with db.read() as s:
            every, moves, lab = board.everything(s), board.status_changes(s), board.find_label(s, BLOCKED)
        rows = [t for t in every if not t.archived_at]

        def inside(dt):
            return bool(dt) and start <= self._day(dt) <= end
        begun = {tid for tid, st, at in moves if st in ("in_progress", "review") and inside(at)}
        finished = sorted((t for t in every if t.status == "done" and inside(t.completed_at)), key=lambda t: t.completed_at)
        started = [t for t in rows if t.status in ("in_progress", "review") and t.id in begun]
        added = [t for t in every if inside(t.created_at)]
        lines = [f"Progress for {pretty(start)}" + (f" to {pretty(end)}" if end != start else "") + ":"]
        for name, group in (("Finished", finished), ("Started, not finished yet", started)):
            lines.append(f"{name}: {len(group) or 'none'}")
            lines += [f"• {t.title}" + (" (in review)" if t.status == "review" else "") for t in group[:10]]
            lines += [f"and {len(group) - 10} more"] if len(group) > 10 else []
        lines.append(f"New cards added: {len(added) or 'none'}")
        open_ = [t for t in rows if t.status != "done"]
        standing = {"in progress": sum(t.status == "in_progress" for t in open_), "in review": sum(t.status == "review" for t in open_),
               "blocked": sum(bool(lab) and lab.id in t.label_ids for t in open_),
               "overdue": sum(bool(t.due_date) and t.due_date < self.today for t in open_)}
        lines.append("Right now: " + (", ".join(f"{n} {k}" for k, n in standing.items() if n) or "nothing in progress, blocked or overdue") + ".")
        return Result("\n".join(lines), data={"from": start.isoformat(), "to": end.isoformat(), "finished": [t.title for t in finished[:50]],
                                              "started": [t.title for t in started[:50]], "added": len(added), "now": standing})

    def _since(self, s, rows) -> dict:
        """When each card entered the column it is in now."""
        where, since = {t.id: t.status for t in rows}, {t.id: t.created_at for t in rows}
        for tid, st, at in board.status_changes(s):
            if where.get(tid) == st:
                since[tid] = at
        return since

    def _ages(self, s, rows) -> dict[str, int]:
        return {tid: max(0, (self.today - self._day(at)).days) for tid, at in self._since(s, rows).items()}

    def stale_tasks(self, days=config.STALE_DAYS, status="backlog") -> Result:
        board.check_status(status)
        days = max(1, int(days))
        with db.read() as s:
            rows = board.tasks(s, status)
            age = self._ages(s, rows)
        rows.sort(key=lambda t: -age[t.id])
        stale = [t for t in rows if age[t.id] >= days]
        for t in stale:
            self.lookups.setdefault(t.id, None)
        data = {"count": len(stale), "tasks": [{"task_id": t.id, "title": t.title, "days": age[t.id]} for t in stale[:50]]}
        where = STATUS_NAMES[status]
        if not rows:
            return Result(f"{where} is empty.", data=data)
        if not stale:
            return Result(f"Nothing has been in {where} for {plural(days, 'day')} or more. The oldest is {q(rows[0].title)}, "
                          f"there for {plural(age[rows[0].id], 'day')}.", data=data)
        lines = [f"In {where} for {plural(days, 'day')} or more ({len(stale)}):"]
        for t in stale[:15]:
            extra = [plural(age[t.id], "day")] + ([f"{t.priority} priority"] if t.priority != "none" else [])
            lines.append(f"• #{t.number} {t.title} ({', '.join(extra)})")
        if len(stale) > 15:
            lines.append(f"and {len(stale) - 15} more")
        return Result("\n".join(lines), data=data)

    def suggest_next(self, status="backlog", limit=5) -> Result:
        """The top of a column, in the order it has on the board: that order is the priority. Blocked cards are left out."""
        board.check_status(status)
        with db.read() as s:
            rows, lab = board.tasks(s, status), board.find_label(s, BLOCKED)
            busy = len(board.tasks(s, "in_progress"))
            age = self._ages(s, rows)
        ready = [t for t in rows if not (lab and lab.id in t.label_ids)]
        held = len(rows) - len(ready)
        where = STATUS_NAMES[status]
        if not ready:
            return Result(f"Everything in {where} is blocked." if held else f"{where} is empty, so there is nothing to pull.")
        lines = [f"Next from the top of {where}:"]
        for i, t in enumerate(ready[:limit], 1):
            self.lookups.setdefault(t.id, None)
            why = []
            if t.due_date:
                why.append(("overdue, was due " if t.due_date < self.today else "due ") + ("today" if t.due_date == self.today else pretty(t.due_date)))
            if t.priority != "none":
                why.append(f"{t.priority} priority")
            if age[t.id] >= config.STALE_DAYS or not why:
                why.append(f"waiting {plural(age[t.id], 'day')}" if age[t.id] else "added today")
            lines.append(f"{i}. #{t.number} {t.title} ({', '.join(why)})")
        pressing = [t for t in ready[limit:] if t.priority == "urgent" or t.due_date and t.due_date <= self.today + timedelta(days=3)]
        if pressing:
            lines.append("Further down, but urgent or due soon:")
            for t in pressing[:5]:
                self.lookups.setdefault(t.id, None)
                due = t.due_date and t.due_date <= self.today + timedelta(days=3)
                lines.append(f"• #{t.number} {t.title} ({('overdue' if t.due_date < self.today else 'due ' + pretty(t.due_date)) if due else 'urgent'})")
        notes = [f"{plural(held, 'blocked card')} left out."] if held else []
        notes += [f"You already have {busy} in progress."] if busy else []
        return Result("\n".join(lines + ([" ".join(notes)] if notes else [])),
                      data={"tasks": [{"task_id": t.id, "title": t.title} for t in ready[:limit]]})

    def filter_board(self, priority=None, due=None, label=None, clear=False) -> Result:
        if clear or not (priority or due or label):
            return Result("Showing every task.", "filter", filter={})
        if label:
            with db.read() as s:
                lab = board.find_label(s, label)
            if not lab:
                return Result(f"There is no label called {q(label)}.", "error")
            label = lab.name
        f = {k: v for k, v in {"priority": priority, "due": due, "label": label}.items() if v}
        n = self.list_tasks(**f).data["count"]
        words = {"overdue": "overdue", "today": "due today", "soon": "due within 3 days"}
        desc = " ".join(x for x in (priority or "", words.get(due, "")) if x)
        return Result(f"Showing {n} {desc + ' ' if desc else ''}task{'' if n == 1 else 's'}" + (f" labelled {label}" if label else "")
                      + ". Say “show all” to clear the filter.", "filter", filter=f)

    def export_board_excel(self, status=None, label=None) -> Result:
        d = exports.create("xlsx", tz=self.tz, status=status, label=label)
        return Result(f"Exported {plural(d['tasks'], 'task')} to {d['filename']}.", "export", download=d)

    def export_board_csv(self, status=None, label=None) -> Result:
        d = exports.create("csv", tz=self.tz, status=status, label=label)
        return Result(f"Exported {plural(d['tasks'], 'task')} to {d['filename']}.", "export", download=d)

    def export_database(self, include_history=True, include_chat=False) -> Result:
        d = exports.create("sqlite", tz=self.tz, include_history=include_history, include_chat=include_chat)
        extra = ("" if include_history else " without change history") + (" with chat history" if include_chat else "")
        return Result(f"Exported {plural(d['tasks'], 'task')} to {d['filename']}{extra}.", "export", download=d)
