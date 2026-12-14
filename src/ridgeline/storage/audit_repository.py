"""Append-only audit log persistence (policy rule 12)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ridgeline.storage.database import from_db_time, to_db_time

SYSTEM = "system"


@dataclass(frozen=True, slots=True)
class AuditEntry:
    id: int
    occurred_at: datetime
    actor: str
    action: str
    entity_type: str
    entity_id: str
    field: str | None
    before: str | None
    after: str | None
    details: dict[str, Any]


class AuditRepository:
    """Records who did what, when, with before and after values.

    There are no update or delete methods, and database triggers reject both.
    Callers own the transaction, so an audit row commits together with the change it
    describes.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def record(
        self,
        *,
        actor: str,
        action: str,
        entity_type: str,
        entity_id: str,
        at: datetime,
        field: str | None = None,
        before: object = None,
        after: object = None,
        details: dict[str, Any] | None = None,
    ) -> int:
        cursor = self._conn.execute(
            """
            INSERT INTO audit_log (occurred_at, actor, action, entity_type, entity_id, field,
                                   before_value, after_value, details)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                to_db_time(at),
                actor,
                action,
                entity_type,
                entity_id,
                field,
                None if before is None else str(before),
                None if after is None else str(after),
                json.dumps(details or {}, sort_keys=True, default=str),
            ),
        )
        return int(cursor.lastrowid or 0)

    def for_entity(self, entity_type: str, entity_id: str) -> list[AuditEntry]:
        rows = self._conn.execute(
            "SELECT * FROM audit_log WHERE entity_type = ? AND entity_id = ? ORDER BY id",
            (entity_type, entity_id),
        )
        return [_entry(row) for row in rows]

    def all(self) -> list[AuditEntry]:
        return [_entry(row) for row in self._conn.execute("SELECT * FROM audit_log ORDER BY id")]


def _entry(row: sqlite3.Row) -> AuditEntry:
    return AuditEntry(
        id=row["id"],
        occurred_at=from_db_time(row["occurred_at"]),
        actor=row["actor"],
        action=row["action"],
        entity_type=row["entity_type"],
        entity_id=row["entity_id"],
        field=row["field"],
        before=row["before_value"],
        after=row["after_value"],
        details=json.loads(row["details"] or "{}"),
    )
