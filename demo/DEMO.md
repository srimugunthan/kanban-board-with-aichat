# Demo script

About 12 minutes. Every line in a box is something to type into the chat (or paste, for the multi-line ones). Each was rehearsed against the demo board, and the replies are what you will see.

## Before you start

```
backend/.venv/bin/python demo/seed.py
KANBAN_DATA_DIR=demo-data ./start_kanban.sh
```

The first command builds a separate demo board with a few weeks of history, so stale cards, last week's progress and the archive have something to show. Your real board in `data/` is not touched. Run it again to reset the demo to the start.

For quick replies, quit Ollama before the demo (`pkill -f "ollama serve"`). Every command below works without a model. With Ollama running, only the deliberately unclear sentence in step 9 waits about 15 seconds for the local model before answering.

Keep the chat panel open: the archive offer in step 7 appears there.

## 1. The board (1 min)

Point out, without typing:
- Five columns: Backlog, To Do, In Progress, Review, Done. The dot in a column header changes its color.
- Every card has a permanent number such as **#9**. Two cards with the same name stay separate.
- Priority marks (`!!` urgent, `!` high), due-date chips (red for overdue on Audit report, orange or yellow for soon), colored labels.
- Done shows the 15 most recently finished cards. Click **Show all 18** at the bottom of it.

## 2. Adding by chat (1 min)

```
add this task: file taxes, urgent, due Friday, label finance
```
One sentence sets the title, priority, due date and label.

```
add these to backlog:
- call the bank
- renew car insurance
- fix bike
```
A pasted list becomes one card per line.

## 3. Moving, finishing and safety (2 min)

```
move prepare doc to in progress
```
```
budgeting is done
```
```
finish report
```
Two cards match, so it asks which one instead of guessing. Click one of the buttons.

```
add this task: book flights
```
That card already exists, so it asks before adding a duplicate. Click **Skip**.

## 4. Editing and labels (1 min)

```
make #9 urgent
```
Cards can be named by their number.

```
set due date of renew passport to next Friday
```
```
label call the bank as finance
```
```
make the finance label green
```
```
rename fix bike to repair bike
```

## 5. Asking and filtering (1 min)

```
what's in progress?
```
```
is weekly report done?
```
```
show only urgent
```
The board filters to urgent cards. Then:
```
show all
```

## 6. Blocked cards and planning (2 min)

```
mark prepare doc as blocked
```
```
what's blocked?
```
```
move all blocked cards to review
```
Both blocked cards move to Review.

```
summarise last week's progress
```
What was finished, what was started, how many cards were added, and where the board stands now.

```
find stale tasks in backlog
```
Cards that have been in Backlog for 14 days or more, oldest first.

```
what can I pull next from backlog?
```
It follows the board's own order, because the top of Backlog is the highest priority, and lists urgent or due-soon cards further down separately. Drag a card to the top of Backlog and ask again to show it follows you.

## 7. Importing a file and the archive (2 min)

Click **+ File**, choose `demo/tasks.xlsx`, and type:
```
add these to backlog
```
It shows a preview of the 8 tasks. Click **Add all**.

Backlog now has more than 50 cards, so the chat offers by itself to archive the 16 lowest ones, from the bottom up. It leaves out cards that are new, urgent or have a due date. Click **Archive 16**. ("Not now" would keep it quiet for a day.)

```
move the bottom two in the backlog to archival store
```
It shows the two cards first. Click **Archive 2**.

```
archive research crm tools
```
```
show the archive
```
```
find crm in archive
```
```
restore #46
```
The card goes back to the bottom of Backlog.

## 8. Exports and undo (1 min)

```
export the board to excel
```
```
export the board as a csv
```
```
export the archive
```
```
download the sqlite file
```
Each reply has a download button. The Excel file has color-coded columns, priorities and due dates. The CSV has one plain row per card, in board order. Also show the **Export** menu at the top, which offers the same files.

The archive is also kept up to date in `demo-data/archive/kanban-archive.xlsx`, with one sheet for Done and one for Backlog.

```
delete repair bike
```
Deleting always asks first. Click **Delete**, then:
```
undo
```
The card comes back.

## 9. When it doesn't understand (30 s)

```
i want the sqlite file backed up, download it locally
```
It changes nothing and lists what it can do. With a cloud model connected, sentences like this one are understood too.

## 10. Drag and drop (30 s)

Drag a card between columns and within a column. Click a card to open it, change its description, and save. Changes made by hand are never undone by the chat's `undo`.

## If something goes wrong

- Reset everything: stop the server with Ctrl+C, run `backend/.venv/bin/python demo/seed.py`, and start again.
- A command did the wrong thing: type `undo`.
- The archive offer did not appear: make sure the chat panel is open, then add one more card.
