"""Build a demo board with a few weeks of history, in demo-data/ (your real board in data/ is not touched).

    backend/.venv/bin/python demo/seed.py           # then: KANBAN_DATA_DIR=demo-data ./start_kanban.sh
Running it again starts the demo board over.
"""
import os
import shutil
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "demo-data"
os.environ["KANBAN_DATA_DIR"] = str(DATA)
sys.path.insert(0, str(ROOT / "backend"))

from openpyxl import Workbook  # noqa: E402
from sqlmodel import delete, select  # noqa: E402

from app import board, db  # noqa: E402
from app.dates import today_in  # noqa: E402
from app.models import ActionLog, Task, now  # noqa: E402

today = today_in(None)
# (title, column, days ago it was added, extras)
CARDS = [
    ("Weekly report", "in_progress", 3, {"priority": "high", "labels": ["work"]}),
    ("Audit report", "todo", 9, {"labels": ["work"], "due": -2}),
    ("Prepare doc", "todo", 5, {"priority": "urgent", "due": 1}),
    ("Renew passport", "todo", 20, {"labels": ["personal"]}),
    ("Vendor contract review", "review", 6, {"labels": ["work"]}),
    ("Budgeting for Q1", "in_progress", 12, {"labels": ["finance"]}),
    ("Book flights", "backlog", 2, {"priority": "high", "labels": ["personal"]}),
    ("Fix login bug", "backlog", 4, {"priority": "urgent", "labels": ["work"], "due": 3}),
    ("Write onboarding guide", "backlog", 48, {"labels": ["work"]}),
    ("Research CRM tools", "backlog", 61, {}),
    ("Clean up shared drive", "backlog", 35, {}),
    ("Plan team offsite", "backlog", 27, {"labels": ["work"]}),
    ("Update LinkedIn profile", "backlog", 19, {"labels": ["personal"]}),
    *[(f"Backlog idea {i}", "backlog", 15 + i, {}) for i in range(1, 38)],
    ("Ship v1.2 release", "done", 30, {"done": 2}),
    ("Team offsite budget", "done", 25, {"done": 4, "labels": ["finance"]}),
    ("Customer survey", "done", 20, {"done": 5}),
    ("Pay rent", "done", 10, {"done": 1, "labels": ["personal"]}),
    *[(f"Finished task {i}", "done", 60, {"done": 9 + i}) for i in range(1, 15)],
]
BLOCKED = {"Budgeting for Q1", "Renew passport"}


def main():
    shutil.rmtree(DATA, ignore_errors=True)
    db.init_db(DATA / "kanban.sqlite")
    with db.write() as s:
        for title, col, ago, x in CARDS:
            labels = x.get("labels", []) + (["blocked"] if title in BLOCKED else [])
            due = today + timedelta(days=x["due"]) if "due" in x else None
            t = board.add_tasks(s, [{"title": title, "status": col, "priority": x.get("priority"), "labels": labels, "due_date": due}],
                                add_duplicates=True)["added"][0]
            t.created_at = now() - timedelta(days=ago)
            t.completed_at = now() - timedelta(days=x["done"]) if "done" in x else None
            s.add(t)
        s.exec(delete(ActionLog))  # the history starts here, so "undo" only undoes what you do in the demo
    wb = Workbook()
    wb.active.append(["Task", "Priority", "Due date", "Labels"])
    for row in [("Draft Q2 roadmap", "high", None, "work"), ("Order new laptop", None, None, None), ("Renew gym membership", "low", None, "personal"),
                ("Prepare board meeting slides", "urgent", today + timedelta(days=4), "work"), ("Book dentist appointment", None, None, "personal"),
                ("Review insurance policy", None, None, "finance"), ("Organise team lunch", None, None, None), ("Archive old emails", "low", None, None)]:
        wb.active.append(list(row))
    wb.save(ROOT / "demo" / "tasks.xlsx")
    with db.read() as s:
        counts = {c: len(board.tasks(s, c)) for c in ("backlog", "todo", "in_progress", "review", "done")}
    print(f"Demo board ready in {DATA}: {counts}. Import file: demo/tasks.xlsx")
    print("Start it with:  KANBAN_DATA_DIR=demo-data ./start_kanban.sh")


if __name__ == "__main__":
    main()
