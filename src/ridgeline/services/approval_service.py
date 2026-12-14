"""Use case: approve or reject a routed quote and record the decision."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from ridgeline.domain.models import DecisionStatus, RoutingStatus
from ridgeline.storage.audit_repository import AuditRepository
from ridgeline.storage.quote_repository import ApprovalRequest, QuoteRecord, QuoteRepository

APPROVED = "approved"
REJECTED = "rejected"
FINAL_STATUSES = frozenset({APPROVED, REJECTED, RoutingStatus.DUPLICATE.value})
QUOTE = "quote"


class ApprovalError(Exception):
    """Base for errors the API turns into HTTP responses."""


class QuoteNotFound(ApprovalError):
    pass


class ApprovalConflict(ApprovalError):
    """The action does not fit the quote's current state (wrong approver, already decided)."""


class ApprovalService:
    """Applies approve / reject decisions one step at a time, in sequence order.

    Only the approver assigned to the current pending step may act. Every decision and
    every quote status change is written to the audit log in the same transaction.
    """

    def __init__(
        self, conn: sqlite3.Connection, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._conn = conn
        self._quotes = QuoteRepository(conn)
        self._audit = AuditRepository(conn)
        self._clock = clock

    def list_quotes(self, status: str | None = None) -> list[dict[str, Any]]:
        summaries = []
        for quote in self._quotes.list_quotes(status):
            current = _current_step(self._quotes.approval_requests(quote.draft_id))
            summaries.append(
                {
                    "draft_id": quote.draft_id,
                    "rfq_id": quote.rfq_id,
                    "customer_id": quote.customer_id,
                    "status": quote.status,
                    "net_total": None if quote.net_total is None else f"{quote.net_total:.2f}",
                    "duplicate_of": quote.duplicate_of,
                    "waiting_on": _step_view(current) if current else None,
                }
            )
        return summaries

    def get_quote(self, draft_id: str) -> dict[str, Any]:
        quote = self._require(draft_id)
        requests = self._quotes.approval_requests(draft_id)
        current = _current_step(requests)
        return {
            **quote.result,
            "status": quote.status,
            "waiting_on": _step_view(current) if current else None,
            "approval_requests": [_step_view(r) for r in requests],
            "audit": [
                {**asdict(entry), "occurred_at": entry.occurred_at.isoformat()}
                for entry in self._audit.for_entity(QUOTE, draft_id)
            ],
        }

    def approve(self, draft_id: str, approver_id: str, comment: str | None = None) -> dict:
        return self._decide(draft_id, approver_id, DecisionStatus.APPROVED, comment)

    def reject(self, draft_id: str, approver_id: str, comment: str | None = None) -> dict:
        return self._decide(draft_id, approver_id, DecisionStatus.REJECTED, comment)

    def _decide(
        self, draft_id: str, approver_id: str, decision: DecisionStatus, comment: str | None
    ) -> dict[str, Any]:
        now = self._clock()
        with self._conn:
            quote = self._require(draft_id)
            if quote.status == RoutingStatus.DUPLICATE.value:
                raise ApprovalConflict(
                    f"{draft_id} is a duplicate of {quote.duplicate_of} and needs no approval"
                )
            if quote.status in FINAL_STATUSES:
                raise ApprovalConflict(f"{draft_id} is already {quote.status}")

            requests = self._quotes.approval_requests(draft_id)
            current = _current_step(requests)
            if current is None:
                raise ApprovalConflict(f"{draft_id} has no pending approval step")
            if current.approver_id is None:
                raise ApprovalConflict(
                    f"step {current.sequence} ({current.kind.value}) has no approver assigned"
                )
            if current.approver_id != approver_id:
                raise ApprovalConflict(
                    f"{draft_id} is waiting on {current.approver_id} "
                    f"({current.kind.value}), not {approver_id}"
                )
            if not self._quotes.decide_request(current.id, decision, approver_id, comment, now):
                raise ApprovalConflict(f"step {current.sequence} was decided by someone else")

            self._audit.record(
                actor=approver_id,
                action=decision.value,
                entity_type=QUOTE,
                entity_id=draft_id,
                at=now,
                field=f"approval_step_{current.sequence}.status",
                before=DecisionStatus.PENDING.value,
                after=decision.value,
                details={"kind": current.kind.value, "comment": comment},
            )

            new_status = _status_after(requests, current, decision)
            if new_status != quote.status:
                self._quotes.set_status(draft_id, new_status, now)
                self._audit.record(
                    actor=approver_id,
                    action="status_changed",
                    entity_type=QUOTE,
                    entity_id=draft_id,
                    at=now,
                    field="status",
                    before=quote.status,
                    after=new_status,
                )
        return self.get_quote(draft_id)

    def _require(self, draft_id: str) -> QuoteRecord:
        quote = self._quotes.get(draft_id)
        if quote is None:
            raise QuoteNotFound(f"no quote {draft_id}")
        return quote


def _current_step(requests: list[ApprovalRequest]) -> ApprovalRequest | None:
    """The first pending step; steps run strictly in sequence."""
    return next((r for r in requests if r.status is DecisionStatus.PENDING), None)


def _status_after(
    requests: list[ApprovalRequest],
    decided: ApprovalRequest,
    decision: DecisionStatus,
) -> str:
    if decision is DecisionStatus.REJECTED:
        return REJECTED
    remaining = [r for r in requests if r.id != decided.id and r.status is DecisionStatus.PENDING]
    if not remaining:
        return APPROVED  # the specialist's final approval was the last step (rule 1)
    # Specialist review done: the quote is now waiting on its normal approvers.
    return RoutingStatus.PENDING_APPROVAL.value


def _step_view(request: ApprovalRequest) -> dict[str, Any]:
    return {
        "sequence": request.sequence,
        "kind": request.kind.value,
        "approver_id": request.approver_id,
        "approver_role": request.approver_role,
        "delegated_from": request.delegated_from,
        "status": request.status.value,
        "decided_by": request.decided_by,
        "decided_at": request.decided_at.isoformat() if request.decided_at else None,
        "comment": request.comment,
    }
