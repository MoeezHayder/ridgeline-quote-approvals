"""Persistence for processed quotes and their routing results."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from ridgeline.domain.duplicates import PriorDraft
from ridgeline.domain.models import ApprovalKind, ApprovalStep, DecisionStatus
from ridgeline.storage.database import from_db_time, to_db_time


@dataclass(frozen=True, slots=True)
class QuoteRecord:
    draft_id: str
    rfq_id: str
    customer_id: str
    received_at: datetime
    line_fingerprint: str
    status: str
    result: dict[str, Any]  # the routing result as it is written to routing_results.json
    duplicate_of: str | None = None
    list_total: Decimal | None = None
    net_total: Decimal | None = None
    effective_discount: Decimal | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    id: int
    draft_id: str
    sequence: int
    kind: ApprovalKind
    approver_id: str | None
    approver_role: str | None
    delegated_from: str | None
    status: DecisionStatus
    decided_by: str | None
    decided_at: datetime | None
    comment: str | None


class QuoteRepository:
    """Reads and writes quotes and approval requests. Callers own the transaction."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def add(self, quote: QuoteRecord, steps: Sequence[ApprovalStep], now: datetime) -> bool:
        """Insert a quote and its approval requests. Returns False if the draft is already
        stored, so processing the same file twice never creates a second request.
        """
        stamp = to_db_time(now)
        cursor = self._conn.execute(
            """
            INSERT INTO quotes (draft_id, rfq_id, customer_id, received_at, line_fingerprint,
                                status, duplicate_of, list_total, net_total, effective_discount,
                                result, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (draft_id) DO NOTHING
            """,
            (
                quote.draft_id,
                quote.rfq_id,
                quote.customer_id,
                to_db_time(quote.received_at),
                quote.line_fingerprint,
                quote.status,
                quote.duplicate_of,
                _text(quote.list_total),
                _text(quote.net_total),
                _text(quote.effective_discount),
                json.dumps(quote.result, sort_keys=True),
                stamp,
                stamp,
            ),
        )
        if cursor.rowcount == 0:
            return False
        self._conn.executemany(
            """
            INSERT INTO approval_requests (draft_id, sequence, kind, approver_id, approver_role,
                                           delegated_from, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    quote.draft_id,
                    step.sequence,
                    step.kind.value,
                    step.approver_id,
                    step.approver_role,
                    step.delegated_from,
                    DecisionStatus.PENDING.value,
                    stamp,
                )
                for step in steps
            ],
        )
        return True

    def get(self, draft_id: str) -> QuoteRecord | None:
        row = self._conn.execute("SELECT * FROM quotes WHERE draft_id = ?", (draft_id,)).fetchone()
        return _quote(row) if row else None

    def list_quotes(self, status: str | None = None) -> list[QuoteRecord]:
        if status is None:
            rows = self._conn.execute("SELECT * FROM quotes ORDER BY received_at, draft_id")
        else:
            rows = self._conn.execute(
                "SELECT * FROM quotes WHERE status = ? ORDER BY received_at, draft_id", (status,)
            )
        return [_quote(row) for row in rows]

    def prior_drafts(self, rfq_id: str, since: datetime) -> list[PriorDraft]:
        """Drafts with this rfq_id received at or after `since`, for duplicate detection."""
        rows = self._conn.execute(
            """
            SELECT draft_id, rfq_id, line_fingerprint, received_at FROM quotes
            WHERE rfq_id = ? AND received_at >= ?
            ORDER BY received_at
            """,
            (rfq_id, to_db_time(since)),
        )
        return [
            PriorDraft(
                row["draft_id"],
                row["rfq_id"],
                row["line_fingerprint"],
                from_db_time(row["received_at"]),
            )
            for row in rows
        ]

    def set_status(self, draft_id: str, status: str, now: datetime) -> None:
        self._conn.execute(
            "UPDATE quotes SET status = ?, updated_at = ? WHERE draft_id = ?",
            (status, to_db_time(now), draft_id),
        )

    def decide_request(
        self,
        request_id: int,
        status: DecisionStatus,
        decided_by: str,
        comment: str | None,
        now: datetime,
    ) -> bool:
        """Record a decision on a pending request. Returns False if it was no longer
        pending, so two people acting at once cannot both win.
        """
        cursor = self._conn.execute(
            """
            UPDATE approval_requests
            SET status = ?, decided_by = ?, decided_at = ?, comment = ?
            WHERE id = ? AND status = ?
            """,
            (
                status.value,
                decided_by,
                to_db_time(now),
                comment,
                request_id,
                DecisionStatus.PENDING.value,
            ),
        )
        return cursor.rowcount == 1

    def approval_requests(self, draft_id: str) -> list[ApprovalRequest]:
        rows = self._conn.execute(
            "SELECT * FROM approval_requests WHERE draft_id = ? ORDER BY sequence", (draft_id,)
        )
        return [_request(row) for row in rows]


def _text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _decimal(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


def _quote(row: sqlite3.Row) -> QuoteRecord:
    return QuoteRecord(
        draft_id=row["draft_id"],
        rfq_id=row["rfq_id"],
        customer_id=row["customer_id"],
        received_at=from_db_time(row["received_at"]),
        line_fingerprint=row["line_fingerprint"],
        status=row["status"],
        result=json.loads(row["result"]),
        duplicate_of=row["duplicate_of"],
        list_total=_decimal(row["list_total"]),
        net_total=_decimal(row["net_total"]),
        effective_discount=_decimal(row["effective_discount"]),
        created_at=from_db_time(row["created_at"]),
        updated_at=from_db_time(row["updated_at"]),
    )


def _request(row: sqlite3.Row) -> ApprovalRequest:
    return ApprovalRequest(
        id=row["id"],
        draft_id=row["draft_id"],
        sequence=row["sequence"],
        kind=ApprovalKind(row["kind"]),
        approver_id=row["approver_id"],
        approver_role=row["approver_role"],
        delegated_from=row["delegated_from"],
        status=DecisionStatus(row["status"]),
        decided_by=row["decided_by"],
        decided_at=from_db_time(row["decided_at"]) if row["decided_at"] else None,
        comment=row["comment"],
    )
