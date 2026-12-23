"""SQLite engine, schema creation and the single write lock."""
import logging
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from . import config
from .models import DEFAULT_COLUMN_COLORS, ColumnStyle, Meta

_engine = None
path = None            # the open database file; the archive's Excel copy lives next to it
on_archive = None      # set by exports.py: rewrites that Excel copy
log = logging.getLogger("kanban")
# Positions and undo depend on read-then-write sequences, so writers take turns.
write_lock = threading.RLock()


def _upgrade(file):
    """Version 1 to 2: card numbers and the archive. Copies the database first; all of it happens or none."""
    if not file.exists():
        return
    con = sqlite3.connect(file, timeout=15, isolation_level=None)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(task)")}
        if not cols or {"number", "archived_at"} <= cols:
            return
        folder = file.parent / "backups"
        folder.mkdir(exist_ok=True)
        copy = sqlite3.connect(folder / f"{file.stem}-before-v2-{datetime.now():%Y%m%d-%H%M%S}.sqlite")
        con.backup(copy)
        copy.close()
        con.execute("BEGIN IMMEDIATE")
        con.execute("ALTER TABLE task ADD COLUMN number INTEGER")
        con.execute("ALTER TABLE task ADD COLUMN archived_at DATETIME")
        rows = con.execute("SELECT id FROM task ORDER BY created_at, rowid").fetchall()
        con.executemany("UPDATE task SET number = ? WHERE id = ?", [(i, r[0]) for i, r in enumerate(rows, 1)])
        con.execute("CREATE UNIQUE INDEX ix_task_number ON task (number)")
        con.execute("CREATE INDEX ix_task_archived_at ON task (archived_at)")
        con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '2')")
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def init_db(file=None):
    global _engine, path
    path = file or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    if _engine is not None:
        _engine.dispose()
    _upgrade(path)
    _engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False, "timeout": 15})

    @event.listens_for(_engine, "connect")
    def _pragmas(conn, _):
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")

    SQLModel.metadata.create_all(_engine)
    with Session(_engine) as s:
        for status, color in DEFAULT_COLUMN_COLORS.items():
            if not s.get(ColumnStyle, status):
                s.add(ColumnStyle(status=status, color=color))
        if not s.get(Meta, "schema_version"):
            s.add(Meta(key="schema_version", value=str(config.SCHEMA_VERSION)))
        s.commit()
    return _engine


def engine():
    return _engine


@contextmanager
def read():
    with Session(_engine, expire_on_commit=False) as s:
        yield s


@contextmanager
def write():
    """One transaction: commits on success, rolls back on any exception."""
    with write_lock, Session(_engine, expire_on_commit=False) as s:
        try:
            yield s
            s.commit()
            if s.info.pop("archive_changed", False) and on_archive:
                try:
                    on_archive()
                except Exception:  # the cards are safe in the database; the copy is rebuilt on the next change or start
                    log.exception("could not write the archive's Excel file")
        except BaseException:
            s.rollback()
            raise
