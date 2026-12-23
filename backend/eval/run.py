"""Run the eval set. From backend/:  .venv/bin/python -m eval.run [rules|local|cloud|auto ...] [--models-only]

rules         set phrases only, no model
local/cloud/auto   the app as shipped in that mode (set phrases first, then models)
--models-only      skip the set phrases, to measure the model itself
"""
import io
import statistics
import sys
import tempfile
import time
from pathlib import Path

from openpyxl import Workbook

from app import agent, board, config, db, llm, main
from app.models import Upload

from .cases import BOARD, CASES


class World:
    def __init__(self):
        self.before = self.state()

    @staticmethod
    def state():
        with db.read() as s:
            names = {x.id: x.name for x in board.labels(s)}
            return {t.title: {"status": t.status, "priority": t.priority, "due_date": t.due_date, "description": t.description,
                              "labels": [names[i] for i in t.label_ids], "id": t.id} for t in board.tasks(s)}

    r = None

    @property
    def now(self):
        return self.state()

    @property
    def changed(self):
        return self.now != self.before

    @property
    def delta(self):
        return len(self.now) - len(self.before)

    def col(self, c):
        return [t for t, v in self.now.items() if v["status"] == c]

    def get(self, title, k):
        return self.now.get(title, {}).get(k)

    def others_same(self, title):
        a, b = self.now, self.before
        return all(a.get(t) == v for t, v in b.items() if t != title)

    def label_color(self, name):
        with db.read() as s:
            return board.find_label(s, name).color

    def confirm_if_asked(self):
        if self.r.pending:
            if self.changed:
                return False
            self.r, _ = agent.confirm(self.r.pending["id"], True)
        return True


def attach(kind, content):
    if kind == "xlsx":
        wb = Workbook()
        for row in content:
            wb.active.append(row)
        buf = io.BytesIO()
        wb.save(buf)
        data = buf.getvalue()
    else:
        data = content.encode()
    up = Upload(filename=f"f.{kind}", ext=f".{kind}", size=len(data))
    (config.UPLOAD_DIR / f"{up.id}{up.ext}").write_bytes(data)
    with db.write() as s:
        s.add(up)
    return up.id


def run(mode, models_only):
    root = Path(tempfile.mkdtemp())
    config.UPLOAD_DIR, config.EXPORT_DIR = root / "up", root / "ex"
    config.UPLOAD_DIR.mkdir()
    real_local = llm.local_model
    rows, cost, calls, escalated = [], 0.0, 0, 0
    for n, (cat, says, check) in enumerate(CASES):
        db.init_db(root / f"{n}.sqlite")
        if mode == "rules":
            llm.save_settings("local")
            llm.local_model = lambda: None
        else:
            llm.save_settings(mode)
        with db.write() as s:
            board.add_tasks(s, [dict(x) for x in BOARD], add_duplicates=True)
        fid = None
        if isinstance(says, tuple):
            says, fid = says[0], attach(*says[1:])
        w = World()
        t0 = time.time()
        for text in [says] if isinstance(says, str) else says:
            main._save("e", "user", text)
            w.r, meta = agent.handle("e", text, file_id=fid, tz="UTC", use_rules=not models_only)
            main._store_reply("e", w.r, meta)
        took, asked, changed = time.time() - t0, bool(w.r.pending), w.changed
        ok = bool(check(w))
        # A false mutation is any change made without asking in a case that did not end correctly.
        rows.append((cat, says, ok, changed and not ok, took, w.r.text, meta.get("backend"), asked))
        for st in llm.stats():
            cost, calls, escalated = cost + st["cost_usd"], calls + st["calls"], escalated + st["escalated"]
    llm.local_model = real_local
    return rows, cost, calls, escalated


if __name__ == "__main__":
    models_only = "--models-only" in sys.argv
    modes = [a for a in sys.argv[1:] if not a.startswith("-")] or ["rules"]
    table = []
    for mode in modes:
        if mode in ("local", "auto") and not llm.local_model() and mode == "local" or mode == "cloud" and not llm.has_key("cloud"):
            print(f"{mode}: not available, skipped")
            continue
        rows, cost, calls, esc = run(mode, models_only)
        print(f"\n== {mode}{' (models only)' if models_only else ''}")
        for cat in dict.fromkeys(r[0] for r in rows):
            rs = [r for r in rows if r[0] == cat]
            print(f"  {cat:12} {sum(r[2] for r in rs)}/{len(rs)}")
        for r in rows:
            if not r[2]:
                print(f"  {'WRONG CHANGE' if r[3] else 'miss'}: {str(r[1])[:70]!r} -> {r[5][:110]!r} [{r[6]}]")
        ok = sum(r[2] for r in rows)
        table.append(f"| {mode} | {ok}/{len(rows)} ({ok / len(rows):.0%}) | {sum(r[3] for r in rows)} | {statistics.median(r[4] for r in rows) * 1000:.0f} ms "
                     f"| ${cost / len(rows) * 100:.2f} | {esc / calls:.0%} of calls |" if calls else
                     f"| {mode} | {ok}/{len(rows)} ({ok / len(rows):.0%}) | {sum(r[3] for r in rows)} | {statistics.median(r[4] for r in rows) * 1000:.0f} ms | $0 | n/a |")
    print("\n| Backend | Accuracy | False mutations | Median latency | Cost per 100 commands | Escalation rate |\n|---|---|---|---|---|---|")
    print("\n".join(table))
