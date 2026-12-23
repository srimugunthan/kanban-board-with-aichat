import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    """Every test gets its own empty board and no models unless it asks for them."""
    from app import config, db, llm
    for k, v in {"DATA_DIR": tmp_path, "DB_PATH": tmp_path / "k.sqlite", "UPLOAD_DIR": tmp_path / "up",
                 "EXPORT_DIR": tmp_path / "ex", "APP_TOKEN": ""}.items():
        monkeypatch.setattr(config, k, v)
    (tmp_path / "up").mkdir()
    monkeypatch.setattr(llm, "local_model", lambda: None)
    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    db.init_db(tmp_path / "k.sqlite")
    yield


class Chat:
    """Talks to the agent the way the API does, and keeps the conversation."""

    def __init__(self, conv="t"):
        self.conv, self.last, self.meta = conv, None, None

    def say(self, text, file_id=None, **kw):
        from app import agent, main
        main._save(self.conv, "user", text)
        self.last, self.meta = agent.handle(self.conv, text, file_id=file_id, tz="Asia/Kolkata", **kw)
        main._store_reply(self.conv, self.last, self.meta)
        return self.last

    def click(self, approve=True, choice=None, **options):
        from app import agent, main
        self.last, _ = agent.confirm(self.last.pending["id"], approve, choice, options, "Asia/Kolkata")
        main._store_reply(self.conv, self.last, {})
        return self.last

    def attach(self, name, data):
        from app import config, db
        from app.models import Upload
        data = data.encode() if isinstance(data, str) else data
        up = Upload(filename=name, ext=Path(name).suffix, size=len(data))
        (config.UPLOAD_DIR / f"{up.id}{up.ext}").write_bytes(data)
        with db.write() as s:
            s.add(up)
        return up.id


@pytest.fixture
def chat():
    return Chat()


@pytest.fixture
def on_board():
    def get(status=None):
        from app import board, db
        with db.read() as s:
            return [t.title for t in board.tasks(s, status)]
    return get


@pytest.fixture
def task():
    def get(title):
        from app import board, db
        with db.read() as s:
            t = next(t for t in board.tasks(s) if t.title == title)
            names = {x.id: x for x in board.labels(s)}
            return t, [names[i].name for i in t.label_ids], names
    return get


@pytest.fixture
def seed():
    def add(*items, **kw):
        from app import board, db
        with db.write() as s:
            return board.add_tasks(s, [{"title": i} if isinstance(i, str) else i for i in items], add_duplicates=True, **kw)["added"]
    return add
