"""Commands through the rules path: no model is connected in these tests."""
from datetime import timedelta

import pytest

from app import board, db
from app.dates import today_in


def test_headline_commands(chat, seed, on_board):
    seed("Budgeting for Q1")
    assert chat.say("add this task: prepare doc").kind == "change"
    assert "prepare doc" in on_board("backlog")
    chat.say("mark this task as finished: budgeting")
    assert on_board("done") == ["Budgeting for Q1"]
    chat.say('move "prepare doc" to in progress')
    assert on_board("in_progress") == ["prepare doc"]
    assert "prepare doc" in chat.say("what's in progress?").text


def test_ambiguous_asks_and_changes_nothing(chat, seed, on_board):
    seed("Weekly report", "Audit report")
    r = chat.say("finish report")
    assert r.kind == "pending" and len(r.pending["options"]) == 2 and not on_board("done")
    chat.say("the second one")
    assert on_board("done") == ["Audit report"]


def test_exact_title_wins_over_partial(chat, seed, on_board):
    seed("Report", "Report draft")
    chat.say("finish report")
    assert on_board("done") == ["Report"]


def test_similar_numbers_are_not_confused(chat, seed):
    seed("Budget Q1", "Budget Q2")
    assert "Budget Q2" in chat.say("finish budget q2").text
    assert chat.say("finish budget q3").kind != "change"


def test_missing_task(chat, seed, on_board):
    seed("Budgeting")
    r = chat.say("finish the dentist task")
    assert "couldn't find" in r.text and not on_board("done")
    chat.click(approve=False)
    assert on_board() == ["Budgeting"]


def test_duplicate_add_asks(chat, seed, on_board):
    seed("Prepare doc")
    assert chat.say("add this task: prepare doc").kind == "pending"
    assert len(on_board()) == 1
    chat.say("yes")
    assert len(on_board()) == 2


def test_inline_attributes(chat, task):
    chat.say("add this task: file taxes, urgent, due Friday, label finance")
    t, labels, _ = task("file taxes")
    assert t.priority == "urgent" and labels == ["finance"] and t.due_date.weekday() == 4


def test_urgent_prefix(chat, task):
    chat.say("add this task: urgent: call bank")
    assert task("call bank")[0].priority == "urgent"


def test_colors(chat, seed, task):
    seed({"title": "budgeting"})
    chat.say("make budgeting urgent")
    chat.say("label budgeting as finance")
    chat.say("make the finance label green")
    t, labels, names = task("budgeting")
    assert t.priority == "urgent" and labels == ["finance"]
    assert [x.color for x in names.values()] == ["green"]
    r = chat.say("make the finance label chartreuse")
    assert r.kind == "error" and "green" in r.text


def test_delete_always_confirms(chat, seed, on_board):
    seed("a one", "b two")
    assert chat.say("delete everything").kind == "pending" and len(on_board()) == 2
    chat.say("no")
    assert len(on_board()) == 2
    chat.say("delete a one")
    chat.say("yes")
    assert on_board() == ["b two"]
    chat.say("undo")
    assert sorted(on_board()) == ["a one", "b two"]


def test_yes_does_not_answer_an_older_question(chat, seed, on_board):
    seed("a one")
    chat.say("delete a one")
    chat.say("what's in backlog?")
    chat.say("yes")
    assert on_board() == ["a one"]


def test_double_confirm_runs_once(chat, seed):
    from app import agent
    seed("x one")
    pid = chat.say("add x one").pending["id"]
    agent.confirm(pid, True)
    assert agent.confirm(pid, True)[0].kind == "error"
    with db.read() as s:
        assert len(board.tasks(s)) == 2


def test_pronoun(chat, seed, on_board):
    seed("alpha")
    chat.say("add this task: beta")
    chat.say("mark it as done")
    assert on_board("done") == ["beta"]


def test_undo_keeps_later_manual_edits(chat, seed, task):
    t = seed("alpha")[0]
    chat.say("move alpha to in progress")
    with db.write() as s:
        board.update_tasks(s, [t.id], {"title": "alpha renamed"})
    chat.say("undo")
    got = task("alpha renamed")[0]
    assert got.status == "backlog"


def test_undo_does_not_touch_user_actions(chat, seed, on_board):
    seed("mine")
    assert "nothing" in chat.say("undo").text.lower()
    assert on_board() == ["mine"]


def test_bulk_move_confirms_above_five(chat, seed, on_board):
    seed(*[f"job {w}" for w in "abcdefg"], status="todo")
    assert chat.say("move all to do tasks to done").kind == "pending" and not on_board("done")
    chat.click()
    assert len(on_board("done")) == 7
    chat.say("undo")
    assert len(on_board("todo")) == 7


def test_filters(chat, seed):
    seed({"title": "late", "due_date": today_in("Asia/Kolkata") - timedelta(days=2)}, {"title": "hot", "priority": "urgent"})
    assert chat.say("show overdue tasks").filter == {"due": "overdue"}
    assert chat.say("show only urgent tasks").filter == {"priority": "urgent"}
    assert chat.say("show all").filter == {}


@pytest.mark.parametrize("text", ["plan my wedding", "don't delete alpha", "add task: call bank and mark alpha as done", "hello"])
def test_unknown_changes_nothing(chat, seed, on_board, text):
    seed("alpha")
    assert chat.say(text).kind == "error"
    assert on_board("backlog") == ["alpha"]


def test_positions_stay_dense(seed):
    a, b, c = seed("a1", "b1", "c1")
    with db.write() as s:
        board.update_tasks(s, [c.id], {"position": 0})
        board.update_tasks(s, [a.id], {"status": "done", "position": 0})
    with db.read() as s:
        assert [(t.title, t.position) for t in board.tasks(s)] == [("c1", 0), ("b1", 1), ("a1", 0)]


def test_unrecognised_request_lists_what_is_supported(chat, seed, on_board):
    seed("alpha")
    r = chat.say("i want the sqlite file backed up, download it locally")
    assert r.kind == "error" and not r.download and on_board("backlog") == ["alpha"]
    for phrase in ("download the sqlite file", "summarise last week's progress", "move X to review", "undo"):
        assert phrase in r.text
