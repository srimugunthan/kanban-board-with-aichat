"""Paths, limits and environment settings."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

APP_VERSION = "1.0.0"
SCHEMA_VERSION = 2

DATA_DIR = Path(os.getenv("KANBAN_DATA_DIR", ROOT / "data"))
DB_PATH = DATA_DIR / "kanban.sqlite"
UPLOAD_DIR = DATA_DIR / "uploads"
EXPORT_DIR = DATA_DIR / "exports"
ROUTER_CONFIG = Path(os.getenv("KANBAN_ROUTER_CONFIG", ROOT / "backend" / "router.yaml"))
FRONTEND_DIST = ROOT / "frontend" / "dist"

# Optional. When set, every API call needs this token (use it for any non-local deploy).
APP_TOKEN = os.getenv("KANBAN_APP_TOKEN", "").strip()

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_UNZIPPED_BYTES = 100 * 1024 * 1024
MAX_IMPORT_ITEMS = 1000
MAX_EXPORT_TASKS = 50_000
MAX_TITLE = 200
CONFIRM_ABOVE = 5  # bulk changes touching more than this many cards need confirmation
STALE_DAYS = 14  # a card this long in one column counts as stale
ARCHIVE_ABOVE = 50  # when Backlog or Done has more cards than this, the chat offers to archive...
ARCHIVE_DOWN_TO = 40  # ...enough to bring it down to this
ARCHIVE_KEEP_DAYS = 7  # the offer leaves Backlog cards newer than this alone
ARCHIVE_SNOOZE_H = 24  # how long 'Not now' lasts
EXPORT_TTL_S = 600
UPLOAD_TTL_S = 24 * 3600
