"""Progress summary, stale cards, what to pull next, and blocked cards. No model is connected."""
from datetime import timedelta

import pytest
from sqlmodel import select

from app import board, db
from app.agent import validate
from app.dates import today_in
from app.models import ActionLog, Task, now


def age(title, days, done=False):
    """Pretend everything that happened to a card so far happened `days` ago."""
    then = now() - timedelta(days=days)
    with db.write() as s:
        t = next(t for t in board.tasks(s) if t.title == title)
        t.created_at = then
        t.completed_at = then if t.status == "done" else None
        s.add(t)
        for log in s.exec(select(ActionLog)):
            if t.id in log.payload_after["tasks"]:
                log.created_at = then
                s.add(log)


def each(seed, *items):
    for i in items:
        seed(i)


@pytest.mark.parametrize("say", ["Summarise the last weeks progress", "summarize last week's progress", "can you summarise last week’s progress?",
                                 "what did I finish last week?", "weekly summary", "show tasks completed in the last 7 days", "how was last week"])
def test_summary_counts_only_the_period(chat, seed, say):
    each(seed, {"title": "Old win", "status": "done"}, {"title": "New win", "status": "done"}, {"title": "Ongoing", "status": "in_progress"}, "Idea")
    age("Old win", 20)
    age("Idea", 20)
    r = chat.say(say)
    assert chat.meta["backend"] == "rules" and r.kind == "read"
    assert "Finished: 1\n• New win" in r.text and "Old win" not in r.text
    assert "• Ongoing" in r.text and "New cards added: 2" in r.text and "1 in progress" in r.text


def test_summary_longer_period_and_undone_moves(chat, seed):
    each(seed, {"title": "Old win", "status": "done"}, "Idea")
    age("Old win", 20)
    assert "Old win" in chat.say("summarise progress for the last 4 weeks").text
    assert "Old win" not in chat.say("summarise the last 2 weeks").text
    chat.say("move idea to in progress")
    chat.say("undo")
    r = chat.say("summarise this week")
    assert "Started, not finished yet: none" in r.text


def test_yesterday(chat, seed):
    each(seed, {"title": "A win", "status": "done"}, {"title": "B win", "status": "done"})
    age("A win", 1)
    r = chat.say("what did I finish yesterday?")
    assert "A win" in r.text and "B win" not in r.text


@pytest.mark.parametrize("say", ["Find stale tasks that are long pending in backlog", "show stale tasks", "which tasks have been in backlog for more than 2 weeks?",
                                 "find tasks older than 14 days"])
def test_stale(chat, seed, say):
    each(seed, "Ancient", "Fresh", "Older", {"title": "Doing", "status": "in_progress"})
    age("Ancient", 40)
    age("Older", 14)
    age("Doing", 50)
    r = chat.say(say)
    assert chat.meta["backend"] == "rules"
    assert r.text.index("Ancient (40 days") < r.text.index("Older (14 days")
    assert "Fresh" not in r.text and "Doing" not in r.text
    assert "Ancient" in chat.say("show tasks older than 30 days in backlog").text and "Older" not in chat.last.text
    assert "Doing" in chat.say("stale tasks in progress").text


def test_stale_counts_from_entering_the_column(chat, seed):
    seed({"title": "Returned", "status": "todo"})
    age("Returned", 60)
    chat.say("move returned to backlog")
    assert "Nothing has been in Backlog for 14 days" in chat.say("find stale tasks").text
    age("Returned", 60)
    chat.say("rename returned to comeback")  # editing a card does not make it fresh
    assert "comeback (60 days" in chat.say("find stale tasks").text


@pytest.mark.parametrize("say", ["what tasks can i pull next from backlog", "what should I work on next?", "what's next?", "suggest tasks to pull from backlog",
                                 "which task should I pick up next"])
def test_next_follows_the_board_order(chat, seed, say):
    today = today_in("Asia/Kolkata")
    each(seed, "Plain", {"title": "High", "priority": "high"}, {"title": "Late", "due_date": today - timedelta(days=2)},
         {"title": "Stuck", "priority": "urgent", "labels": ["blocked"]}, {"title": "Planned", "status": "todo", "priority": "urgent"})
    r = chat.say(say)
    assert chat.meta["backend"] == "rules"
    assert [x.split(" (")[0] for x in r.text.splitlines()[1:4]] == ["1. #1 Plain", "2. #2 High", "3. #3 Late"]
    assert "Stuck" not in r.text and "Planned" not in r.text and "1 blocked card left out" in r.text and "overdue" in r.text


def test_blocked_cards_move_to_review(chat, seed, on_board, task):
    each(seed, "Budget", "Slides", "Taxes", {"title": "Shipped", "status": "done", "labels": ["blocked"]})
    chat.say("mark budget as blocked")
    chat.say("slides is blocked")
    assert task("Budget")[1] == ["blocked"] and "red" in {x.color for x in task("Budget")[2].values()}
    listed = chat.say("what's blocked?").text
    assert "Budget" in listed and "Slides" in listed and "Shipped" not in listed
    assert chat.say("Move all blocked cards to review").kind == "change"
    assert sorted(on_board("review")) == ["Budget", "Slides"] and on_board("done") == ["Shipped"]
    assert "already in Review" in chat.say("move the blocked tasks to review").text
    chat.say("undo")
    assert not on_board("review") and len(on_board("backlog")) == 3
    chat.say("unblock budget")
    assert task("Budget")[1] == []
    assert chat.say("unblock budget").kind == "read"


def test_moving_many_blocked_cards_asks_first(chat, seed, on_board):
    seed(*[{"title": f"job {i}", "labels": ["blocked"]} for i in range(6)])
    assert chat.say("move all blocked cards to review").kind == "pending" and not on_board("review")
    chat.say("yes")
    assert len(on_board("review")) == 6


def test_no_blocked_cards(chat, seed, on_board):
    seed("Budget")
    assert "nothing was moved" in chat.say("move all blocked cards to review").text and not on_board("review")


def test_move_by_priority_and_label(chat, seed, on_board):
    each(seed, {"title": "A", "priority": "urgent"}, {"title": "B", "labels": ["finance"]}, "C")
    chat.say("move all urgent tasks to to do")
    chat.say("move all finance cards to review")
    assert on_board("todo") == ["A"] and on_board("review") == ["B"] and on_board("backlog") == ["C"]


def test_review_is_a_column_but_still_a_word(chat, seed, on_board):
    chat.say("add this task: review budget")
    chat.say("create a task called code review")
    assert on_board("backlog") == ["review budget", "code review"]
    chat.say("move review budget to in review")
    assert on_board("review") == ["review budget"]
    assert "review budget" in chat.say("what's in review?").text
    chat.say("finish code review")
    assert on_board("done") == ["code review"]
    chat.say("move all review tasks to done")
    assert len(on_board("done")) == 2


@pytest.mark.parametrize("say", ["what's in progress?", "is weekly report done?", "weekly report is done", "find weekly report", "what's pending?",
                                 "add this task: summarise last week's progress", "what is due this week?"])
def test_new_phrases_do_not_swallow_old_ones(chat, seed, say):
    seed({"title": "Weekly report", "status": "in_progress"})
    assert "Progress for" not in chat.say(say).text and "Suggested next" not in chat.last.text


def test_old_board_gains_the_review_column(tmp_path):
    from app.models import ColumnStyle
    with db.write() as s:
        s.delete(s.get(ColumnStyle, "review"))
    db.init_db(tmp_path / "k.sqlite")
    with db.read() as s:
        assert board.snapshot(s)["columns"]["review"] == "purple"


def test_models_can_pass_days():
    assert validate("stale_tasks", '{"days": 30}') == {"days": 30}
