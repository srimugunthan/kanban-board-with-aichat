"""Database tables and shared enums."""
import uuid
from datetime import date, datetime, timezone
from enum import Enum
from typing import Any, Optional

from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel


def new_id() -> str:
    return str(uuid.uuid4())


def now() -> datetime:
    return datetime.now(timezone.utc)


class Status(str, Enum):
    backlog = "backlog"
    todo = "todo"
    in_progress = "in_progress"
    review = "review"
    done = "done"


class Priority(str, Enum):
    none = "none"
    low = "low"
    medium = "medium"
    high = "high"
    urgent = "urgent"


STATUSES = [s.value for s in Status]
PRIORITIES = [p.value for p in Priority]
STATUS_NAMES = {"backlog": "Backlog", "todo": "To Do", "in_progress": "In Progress", "review": "Review", "done": "Done"}

# A card is blocked when it carries this label; there is no separate field.
BLOCKED = "blocked"
ARCHIVABLE = ("backlog", "done")

# Order matters: new labels take the next unused color.
PALETTE = ["blue", "purple", "teal", "pink", "orange", "green", "yellow", "red"]
COLUMN_COLORS = ["gray", "amber", *PALETTE]
DEFAULT_COLUMN_COLORS = {"backlog": "gray", "todo": "blue", "in_progress": "amber", "review": "purple", "done": "green"}


class Task(SQLModel, table=True):
    id: str = Field(default_factory=new_id, primary_key=True)
    number: Optional[int] = Field(default=None, unique=True, index=True)  # what people see and type: #42. Never reused.
    title: str
    description: Optional[str] = None
    status: str = Field(default="backlog", index=True)
    position: int = 0
    due_date: Optional[date] = None
    priority: str = "none"
    label_ids: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    tags: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    source: str = "ui"
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)
    completed_at: Optional[datetime] = None
    archived_at: Optional[datetime] = Field(default=None, index=True)  # set: off the board, in the archive


class Label(SQLModel, table=True):
    id: str = Field(default_factory=new_id, primary_key=True)
    name: str
    color: str


class ColumnStyle(SQLModel, table=True):
    status: str = Field(primary_key=True)
    color: str


class ActionLog(SQLModel, table=True):
    id: str = Field(default_factory=new_id, primary_key=True)
    seq: int = Field(index=True)
    turn_id: Optional[str] = Field(default=None, index=True)  # all bot actions of one request undo together
    action: str
    payload_before: Any = Field(default=None, sa_column=Column(JSON))
    payload_after: Any = Field(default=None, sa_column=Column(JSON))
    actor: str
    undone: bool = False
    created_at: datetime = Field(default_factory=now)


class Meta(SQLModel, table=True):
    key: str = Field(primary_key=True)
    value: str


# ---- Operational tables. Never part of a default database export. ----

class Setting(SQLModel, table=True):
    key: str = Field(primary_key=True)
    value: str


class ChatMessage(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    conversation_id: str = Field(index=True)
    role: str
    text: str
    extra: Any = Field(default=None, sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=now)


class PendingAction(SQLModel, table=True):
    """A change the bot proposed and the user has not approved yet."""
    id: str = Field(default_factory=new_id, primary_key=True)
    conversation_id: str = Field(index=True)
    kind: str  # confirm | choose
    tool: str
    args: Any = Field(default=None, sa_column=Column(JSON))
    ui: Any = Field(default=None, sa_column=Column(JSON))
    status: str = "open"  # open | approved | cancelled | superseded
    created_at: datetime = Field(default_factory=now)


class Upload(SQLModel, table=True):
    id: str = Field(default_factory=new_id, primary_key=True)
    filename: str
    ext: str
    size: int
    created_at: datetime = Field(default_factory=now)


class ModelCall(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=now)
    backend: str
    model: str
    tier: str
    latency_ms: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    valid: bool = True
    escalated: bool = False
    reason: Optional[str] = None


class ExportLog(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=now)
    kind: str
    rows: int
