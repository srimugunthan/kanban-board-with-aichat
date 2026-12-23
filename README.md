# Kanban board with AI chat

A kanban board you can run by typing. The chat turns plain English, pasted lists, spreadsheets and text files into board changes, and the board still works by drag and drop.


https://github.com/user-attachments/assets/2355bc59-2352-4ab0-b4dd-6243f1cd5a1b


## Demo


## Start

```
./start_kanban.sh
```

The first run installs what it needs, then opens the board at http://localhost:8000. Press Ctrl+C to stop. Your board is kept in `data/`.

Needs Python 3.11+ (or [uv](https://docs.astral.sh/uv/)) and Node.js 20+. Options: `--port 9000`, `--no-open`, `--rebuild`.

## What you can type

| | |
|---|---|
| Add | `add this task: file taxes, urgent, due Friday, label finance` |
| Add many | `add these to backlog:` then a list, or attach an `.xlsx`, `.csv`, `.txt` or `.md` file |
| Finish, move | `budgeting is done`, `move "prepare doc" to in progress`, `move all to do tasks to done` |
| Change | `make budgeting urgent`, `set due date of prepare doc to 20 Dec`, `rename X to Y` |
| Plan | `summarise last week's progress`, `find stale tasks in backlog`, `tasks older than 30 days in backlog`, `what can I pull next from backlog?` |
| Blocked | `mark prepare doc as blocked`, `unblock prepare doc`, `what's blocked?`, `move all blocked cards to review` |
| Archive | `archive the bottom ten in backlog`, `move #42 to archival store`, `archive done tasks older than 30 days`, `show the archive`, `find budgeting in archive`, `restore #42`, `export the archive` |
| Labels | `label prepare doc as work`, `make the work label green` |
| Look | `what's in progress?`, `is budgeting done?`, `show only urgent tasks`, `show all` |
| Export | `export the board to excel`, `export only done tasks to excel`, `export the board as csv`, `download the sqlite file` |
| Fix | `undo`, `delete prepare doc` |

"Last week" means the last 7 days including today; "this week" starts on Monday. A card is stale after 14 days in one column (`STALE_DAYS` in `backend/app/config.py`). Blocked is an ordinary label named `blocked`, so you can also set it by editing a card.

Every card has a permanent number such as `#42`, which works anywhere a name does and tells apart cards with the same name. The order inside a column is its priority, so `what can I pull next?` starts from the top of Backlog.

In a list, a line can carry its own details: `- call bank !high #finance due Friday`.

The bot asks before it deletes anything, changes more than 5 cards, adds a duplicate, or acts on a name that fits several cards. `undo` reverts its whole last request, and keeps edits you made by hand since.

## The archive

When Backlog or Done passes 50 cards, the chat offers to archive enough to bring it down to 40. Nothing moves until you agree, and "Not now" is remembered for a day. For Backlog it picks from the bottom and leaves out cards that are less than 7 days old, urgent, or have a due date. For Done it picks the ones finished longest ago.

Archived cards stay in `data/kanban.sqlite` and still count in progress summaries. `data/archive/kanban-archive.xlsx` is a copy with one sheet each for Done and Backlog. It is rebuilt after every change to the archive, so anything you edit in it is overwritten. The limits are the `ARCHIVE_` settings in `backend/app/config.py`.

## Connecting a language model (optional)

The commands above are matched by rules and need no model. A model handles looser wording and tasks buried in prose.

- **Cloud**: copy `.env.example` to `.env`, set `ANTHROPIC_API_KEY`, and restart.
- **Local**: run [Ollama](https://ollama.com) with a model that supports tool calling, for example `ollama pull qwen2.5:7b-instruct` (about 5 GB, and it wants 16 GB of memory). If that one is missing, the first installed model with tool support is used.

Choose Auto, Local only or Cloud only in the chat's Model menu. In Auto, simple requests go to the local model first and fall through to the cloud if its answer is unusable. "Private board" stops Auto from ever using the cloud. Replies that used the cloud say so. Models and timeouts are in `backend/router.yaml`.

## How it works

```
React page --> FastAPI --> rules, or a model via LiteLLM --> tools.py --> board.py --> SQLite
                  \------------------ buttons and drag and drop -------/
```

- `board.py` is the only code that changes tasks. It logs every change, which is what makes undo work.
- `tools.py` holds the safety checks: clear match, duplicates, confirmation. Rules and models both go through it, so no model can skip them.
- `parsing.py` reads files and lists on the server. A model never retypes your items, and an import whose counts do not add up is rolled back.
- `rules.py` matches set phrases, `agent.py` runs the model loop, `llm.py` picks the backend, `exports.py` writes the files.

API docs are at `/docs` while the server runs, and model usage is at `/router/stats`.

## Tests and evaluation

```
cd backend
uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/python -m pytest -q
.venv/bin/python -m eval.run rules local cloud auto     # add --models-only to skip the rules
```

EVAL_TABLE

For frontend work, run the start script and, in another terminal, `cd frontend && npm run dev`.

## Running it on a server

```
docker build -t kanban .
docker run -p 8080:8080 -v kanban-data:/data -e KANBAN_APP_TOKEN=choose-a-long-secret kanban
```

There is no login, so the server refuses requests from other machines unless `KANBAN_APP_TOKEN` is set. The page asks for that token once.

See [deploy_steps.md](deploy_steps.md) for Google Cloud, including which option keeps your data.
