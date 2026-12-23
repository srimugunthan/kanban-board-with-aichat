"""Card numbers, the archive (database and Excel copy), and the offer made when a column is too long."""
import json
import sqlite3
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlmodel import select

from app import agent, board, config, db, exports, main
from app.models import ActionLog, Task, now


def numbers(status="backlog"):
    with db.read() as s:
        return [t.number for t in board.tasks(s, status)]


def stored():
    with db.read() as s:
        return sorted(t.number for t in board.archived(s))


def excel(sheet="Backlog"):
    return [r[0].value for r in load_workbook(exports.archive_file())[sheet].iter_rows(min_row=2)] if exports.archive_file().exists() else []


def backdate(days, only=None):
    """Move cards and their history into the past; spread by a minute so the order is known."""
    with db.write() as s:
        for i, t in enumerate(s.exec(select(Task).order_by(Task.number))):
            if only is None or t.number in only:
                t.created_at = now() - timedelta(days=days) + timedelta(minutes=i)
                t.completed_at = t.created_at if t.status == "done" else None
                s.add(t)
        for log in s.exec(select(ActionLog)):
            if only is None:
                s.delete(log)


def test_same_name_different_numbers(chat, seed, on_board):
    seed("Weekly report", "Weekly report")
    assert numbers() == [1, 2]
    r = chat.say("finish weekly report")
    assert r.kind == "pending" and [o["detail"] for o in r.pending["options"]] == ["#1, Backlog", "#2, Backlog"]
    chat.say("finish #2")
    assert numbers() == [1] and numbers("done") == [2]
    chat.say("archive #2")
    chat.say("archive #1")
    assert stored() == [1, 2] and excel() == [1] and excel("Done") == [2]


def test_numbers_are_never_reused(chat, seed):
    seed("a1", "b1")
    chat.say("delete #2")
    chat.click()
    seed("c1")
    assert numbers() == [1, 3]
    chat.say("undo")
    assert sorted(numbers()) == [1, 2, 3]


@pytest.mark.parametrize("say", ["move the bottom ten in the backlog to archival store", "archive the bottom 10 in backlog", "archive bottom ten backlog tasks",
                                 "move bottom ten tasks in backlog to the archive", "archive the last 10 cards"])
def test_bottom_ten(chat, seed, say):
    seed(*[f"job {chr(97 + i)}" for i in range(14)])
    r = chat.say(say)
    assert r.kind == "pending" and len(r.pending["preview"]["items"]) == 10 and not stored()  # shown before anything moves
    chat.click()
    assert numbers() == [1, 2, 3, 4] and stored() == list(range(5, 15)) and sorted(excel()) == stored()
    chat.say("undo")
    assert numbers() == list(range(1, 15)) and not stored() and excel() == []


def test_bottom_means_priority_not_age(chat, seed):
    added = seed("x", "y", "z")
    with db.write() as s:
        board.update_tasks(s, [added[0].id], {"position": 2})
    chat.say("archive the bottom card in backlog")
    chat.click()
    assert stored() == [1]
    chat.say("archive the oldest one in backlog")
    chat.click()
    assert stored() == [1, 2]


@pytest.mark.parametrize("say,gone", [("archive #1, #3 and #4", [1, 3, 4]), ("move alpha and gamma to archival store", [1, 3]), ("move task 2 to the archive", [2]),
                                      ("archive these:\n- alpha\n- delta", [1, 4]), ("move alpha in backlog to archival store", [1]), ("archive beta", [2])])
def test_certain_tasks(chat, seed, say, gone):
    seed("alpha", "beta", "gamma", "delta")
    assert chat.say(say).kind == "change"
    assert stored() == gone


def test_unclear_names_ask(chat, seed):
    seed("Weekly report", "Audit report", "Taxes")
    assert chat.say("archive report").kind == "pending" and not stored()
    assert chat.say("archive taxes and dentist").kind == "pending" and not stored()
    chat.click()
    assert stored() == [3]
    assert chat.say("archive dentist").kind == "error"


def test_only_backlog_and_done(chat, seed):
    seed("alpha", status="in_progress")
    assert "Only Backlog and Done" in chat.say("archive alpha").text and not stored()
    assert "Only Backlog and Done" in chat.say("archive all in progress tasks").text


def test_done_column(chat, seed):
    seed(*[f"win {i}" for i in range(8)], status="done")
    backdate(40, only=[1, 2, 3])
    with db.write() as s:
        for log in s.exec(select(ActionLog)):
            s.delete(log)
    r = chat.say("archive done tasks older than 30 days")
    assert [x.split()[0] for x in r.pending["preview"]["items"]] == ["#1", "#2", "#3"]
    chat.click()
    assert sorted(excel("Done")) == [1, 2, 3]
    assert "Finished: 8" in chat.say("summarise the last 3 months").text  # archived wins still count
    chat.say("archive all done tasks")
    chat.click()
    assert not numbers("done")


def test_find_restore_export(chat, seed, on_board):
    seed("Book flights", "Taxes", "Other")
    chat.say("archive book flights")
    chat.say("archive taxes")
    assert "flights" not in chat.say("what's in backlog?").text
    assert "#1 Book flights" in chat.say("show the archive").text and "#2" in chat.last.text
    r = chat.say("find flights in archive")
    assert "#1" in r.text and "#2" not in r.text
    assert chat.say("export the archive to excel").download["tasks"] == 2
    assert chat.say("restore flights").ids and numbers() == [3, 1] and excel() == [2]
    chat.say("move #2 from the archive to to do")
    assert numbers("todo") == [2] and not stored()
    assert chat.say("restore flights").kind == "error"


def test_archived_cards_do_not_get_in_the_way(chat, seed, on_board):
    seed("Budget draft", "Budget")
    chat.say("archive #1")
    assert chat.say("finish budget draft").kind != "change" or on_board("done") == ["Budget"]
    assert chat.say("add this task: budget draft").kind == "change"  # only the board counts as a duplicate
    assert len(stored()) == 1


def test_archive_word_in_titles_and_negation(chat, seed, on_board):
    chat.say("add this task: archive old emails")
    assert on_board("backlog") == ["archive old emails"]
    chat.say("finish archive old emails")
    assert on_board("done") == ["archive old emails"]
    seed("alpha")
    chat.say("don't archive alpha")
    chat.say("archive everything except alpha")
    assert not stored()


# ---------- the offer ----------

def test_offer_for_backlog(chat, seed):
    seed(*[f"job {i}" for i in range(50)])
    backdate(30)
    assert agent.nudge("t") is None  # 50 is fine
    seed({"title": "just added"})
    with db.write() as s:
        t = board.tasks(s, "backlog")[48]
        t.priority = "urgent"
        s.add(t)
    r = chat.last = agent.nudge("t")
    main._store_reply("t", r, {})
    picked = [int(x.split()[0][1:]) for x in r.pending["preview"]["items"]]
    assert picked == [39, 40, 41, 42, 43, 44, 45, 46, 47, 48, 50]  # from the bottom, without the urgent and the new one
    assert agent.nudge("t") is None and not stored()               # asked once, nothing moved yet
    assert "now has 40 cards" in chat.click().text
    assert sorted(excel()) == picked and agent.nudge("t") is None


def test_not_now_is_remembered(chat, seed):
    seed(*[f"job {i}" for i in range(60)])
    backdate(30)
    chat.last = agent.nudge("t")
    chat.click(approve=False)
    assert agent.nudge("t") is None and agent.nudge("another conversation") is None and not stored()


def test_offer_when_everything_is_new(seed):
    seed(*[f"job {i}" for i in range(60)])
    r = agent.nudge("t")
    assert "all new" in r.text and len(r.pending["preview"]["items"]) == 20 and not stored()


def test_offer_for_done_takes_the_earliest_finished(seed):
    seed(*[f"win {i}" for i in range(55)], status="done")
    backdate(5)
    with db.write() as s:  # whatever order they were dragged into
        board.update_tasks(s, [board.tasks(s, "done")[0].id], {"position": 54})
    r = agent.nudge("t")
    assert len(r.pending["preview"]["items"]) == 15 and r.pending["preview"]["items"][0].startswith("#1 ")


# ---------- storage ----------

def test_api(seed):
    with TestClient(main.app, base_url="http://localhost") as api:
        for i in range(52):
            api.post("/tasks", json={"title": f"t{i}"})
        assert api.get("/board").json()["archive_above"] == 50
        m = api.post("/chat/nudge", json={"conversation_id": "c"}).json()["message"]
        assert api.post("/chat/nudge", json={"conversation_id": "c"}).json()["message"] is None
        out = api.post("/chat/confirm", json={"pending_action_id": m["pending"]["id"], "approve": True}).json()
        assert len(out["board"]["tasks"]) == 40
        assert api.get("/export/archive").content[:2] == b"PK"
        with db.read() as s:
            gone = board.archived(s)[0].id
        assert api.patch(f"/tasks/{gone}", json={"title": "x"}).status_code == 400


def test_excel_failure_does_not_lose_cards(chat, seed, monkeypatch):
    seed("alpha")
    monkeypatch.setattr(db, "on_archive", lambda: 1 / 0)
    assert chat.say("archive alpha").kind == "change" and stored() == [1]
    exports.sync_archive()  # runs at every start
    assert excel() == [1]


def test_upgrade_keeps_everything_and_backs_up(tmp_path, chat):
    f = tmp_path / "old" / "kanban.sqlite"
    db.init_db(f)
    with db.write() as s:
        board.add_tasks(s, [{"title": "first"}, {"title": "second", "labels": ["work"]}], actor="bot", turn_id="x")
        board.delete_tasks(s, [board.tasks(s)[1].id], actor="bot", turn_id="y")
        board.add_tasks(s, [{"title": "third"}])
    db._engine.dispose()
    con = sqlite3.connect(f)  # turn it back into a version 1 file
    con.execute("DROP INDEX ix_task_number")
    con.execute("DROP INDEX ix_task_archived_at")
    con.execute("ALTER TABLE task DROP COLUMN number")
    con.execute("ALTER TABLE task DROP COLUMN archived_at")
    con.execute("DELETE FROM meta WHERE key = 'next_number'")
    for i, before, after in con.execute("SELECT id, payload_before, payload_after FROM actionlog").fetchall():
        strip = lambda x: json.dumps({**json.loads(x), "tasks": {k: v and {a: b for a, b in v.items() if a not in ("number", "archived_at")}
                                                                for k, v in json.loads(x)["tasks"].items()}})
        con.execute("UPDATE actionlog SET payload_before = ?, payload_after = ? WHERE id = ?", (strip(before), strip(after), i))
    con.commit()
    con.close()
    db.init_db(f)
    assert numbers() == [1, 2]
    assert len(list((tmp_path / "old" / "backups").iterdir())) == 1
    with db.write() as s:
        assert board.undo_last(s)["restored"] == 1  # a deletion from before the upgrade
    assert sorted(numbers()) == [1, 2, 3]
    db.init_db(f)
    assert len(list((tmp_path / "old" / "backups").iterdir())) == 1
