"""SQLite connection management for this service's own database."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
MEMORY = ":memory:"


def connect(path: Path | str) -> sqlite3.Connection:
    """Open the service database. Use `with conn:` around writes to commit them atomically."""
    if str(path) != MEMORY:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if str(path) != MEMORY:
        conn.execute("PRAGMA journal_mode = WAL")  # readers do not block the writer
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    """Create tables if they do not exist. Safe to run on every start."""
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))


def to_db_time(moment: datetime) -> str:
    """Store times in UTC so text comparison matches time order."""
    if moment.tzinfo is None:
        raise ValueError(f"timestamp must include a UTC offset: {moment}")
    return moment.astimezone(UTC).isoformat()


def from_db_time(value: str) -> datetime:
    return datetime.fromisoformat(value)
