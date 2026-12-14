"""Use case: process draft quotes end to end (price, check stock, route, persist)."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol

from ridgeline.adapters.reporting_repository import ReportingRepository
from ridgeline.adapters.stock_client import StockApiError
from ridgeline.domain.checks import check_quote
from ridgeline.domain.duplicates import find_duplicate, line_fingerprint
from ridgeline.domain.models import (
    ApprovalStep,
    DraftQuote,
    Flag,
    PricedQuote,
    RoutingDecision,
    RoutingStatus,
    StockReading,
)
from ridgeline.domain.policy import ApprovalPolicy
from ridgeline.domain.pricing import business_date, price_quote
from ridgeline.domain.routing import approval_steps, route_quote
from ridgeline.storage.audit_repository import SYSTEM, AuditRepository
from ridgeline.storage.quote_repository import QuoteRecord, QuoteRepository

logger = logging.getLogger(__name__)

QUOTE = "quote"


class StockLookup(Protocol):
    def get_stock(self, part_numbers: Iterable[str]) -> Mapping[str, StockReading | None]: ...


@dataclass(frozen=True, slots=True)
class InvalidDraft:
    """A draft we could not read; reported in the output instead of stopping the batch."""

    draft_id: str
    error: str


@dataclass(slots=True)
class BatchResult:
    processed_at: datetime
    policy_time: datetime
    stock_status: str  # "ok" or "unavailable"
    results: list[dict[str, Any]] = field(default_factory=list)
    invalid: list[InvalidDraft] = field(default_factory=list)
    already_processed: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for result in self.results:
            counts[result["status"]] = counts.get(result["status"], 0) + 1
        if self.invalid:
            counts["invalid"] = len(self.invalid)
        return dict(sorted(counts.items()))


class QuoteService:
    """Prices, checks, routes and stores draft quotes.

    `policy_time` is the "now" the approval policy is evaluated at (PROCESSING_TIME, or
    the real clock). `clock` is the wall clock used for audit and storage timestamps.
    """

    def __init__(
        self,
        *,
        reporting: ReportingRepository,
        stock: StockLookup,
        policy: ApprovalPolicy,
        conn: sqlite3.Connection,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._reporting = reporting
        self._stock = stock
        self._policy = policy
        self._conn = conn
        self._quotes = QuoteRepository(conn)
        self._audit = AuditRepository(conn)
        self._clock = clock

    def process(
        self, raw_drafts: Sequence[Mapping[str, Any]], policy_time: datetime | None = None
    ) -> BatchResult:
        now = policy_time or self._clock()
        batch = BatchResult(processed_at=self._clock(), policy_time=now, stock_status="ok")

        drafts: list[DraftQuote] = []
        for raw in raw_drafts:
            try:
                drafts.append(DraftQuote.from_dict(raw))
            except (ValueError, TypeError) as exc:
                draft_id = str(raw.get("draft_id", "<unknown>"))
                logger.error("Skipping unreadable draft %s: %s", draft_id, exc)
                batch.invalid.append(InvalidDraft(draft_id, str(exc)))

        # Oldest first, so an original is always stored before its duplicate.
        drafts.sort(key=lambda d: (d.created_at, d.draft_id))
        stock = self._lookup_stock(drafts, batch)

        for draft in drafts:
            stored = self._quotes.get(draft.draft_id)
            if stored is not None:
                batch.already_processed.append(draft.draft_id)
                batch.results.append(stored.result)
                continue
            batch.results.append(self._process_one(draft, stock, now))

        logger.info("Processed %d drafts: %s", len(batch.results), batch.summary())
        return batch

    def _lookup_stock(
        self, drafts: Sequence[DraftQuote], batch: BatchResult
    ) -> Mapping[str, StockReading | None] | None:
        parts = [line.part_number for draft in drafts for line in draft.lines]
        if not parts:
            return {}
        try:
            return self._stock.get_stock(parts)
        except StockApiError as exc:
            # Do not guess stock. Every quote gets a STOCK_UNAVAILABLE flag instead.
            logger.error("Stock API unavailable, quotes will be held for review: %s", exc)
            batch.stock_status = "unavailable"
            return None

    def _process_one(
        self,
        draft: DraftQuote,
        stock: Mapping[str, StockReading | None] | None,
        now: datetime,
    ) -> dict[str, Any]:
        prior = self._quotes.prior_drafts(
            draft.rfq_id, since=draft.created_at - self._policy.duplicate_window
        )
        original = find_duplicate(draft, prior, self._policy.duplicate_window)

        priced: PricedQuote | None = None
        if original is not None:
            decision = RoutingDecision(
                draft_id=draft.draft_id,
                status=RoutingStatus.DUPLICATE,
                duplicate_of=original.draft_id,
                reasons=(
                    f"same rfq_id and lines as {original.draft_id} received "
                    f"{original.received_at.isoformat()}; no second approval request",
                ),
            )
        else:
            today = business_date(now, self._policy.business_timezone)
            priced = price_quote(draft, self._reporting, today)
            flags = check_quote(priced, stock, self._reporting.metadata, self._policy, now)
            decision = route_quote(
                priced,
                flags,
                self._reporting.get_customer(draft.customer_id),
                self._reporting,
                self._policy,
                today,
            )

        steps = approval_steps(decision, self._policy.specialist_role)
        result = serialize_result(draft, priced, decision, steps, stock)
        record = QuoteRecord(
            draft_id=draft.draft_id,
            rfq_id=draft.rfq_id,
            customer_id=draft.customer_id,
            received_at=draft.created_at,
            line_fingerprint=line_fingerprint(draft.lines),
            status=decision.status.value,
            result=result,
            duplicate_of=decision.duplicate_of,
            list_total=priced.list_total if priced else None,
            net_total=priced.net_total if priced else None,
            effective_discount=priced.effective_discount if priced else None,
        )

        stamp = self._clock()
        with self._conn:  # quote, approval requests and audit rows commit together
            self._quotes.add(record, steps, stamp)
            self._audit.record(
                actor=SYSTEM,
                action="quote_received",
                entity_type=QUOTE,
                entity_id=draft.draft_id,
                at=stamp,
                details={"rfq_id": draft.rfq_id, "prepared_by": draft.prepared_by},
            )
            self._audit.record(
                actor=SYSTEM,
                action="duplicate_detected" if original else "quote_routed",
                entity_type=QUOTE,
                entity_id=draft.draft_id,
                at=stamp,
                field="status",
                before=None,
                after=decision.status.value,
                details={
                    "tier": decision.tier,
                    "approver_id": decision.approver_id,
                    "delegated_from": decision.delegated_from,
                    "duplicate_of": decision.duplicate_of,
                    "flags": [flag.code.value for flag in decision.flags],
                },
            )
        return result


# --- Output --------------------------------------------------------------------


def _money(value: Decimal) -> str:
    return f"{value:.2f}"


def _flag(flag: Flag) -> dict[str, Any]:
    return {"code": flag.code.value, "line": flag.line, "message": flag.message}


def serialize_result(
    draft: DraftQuote,
    priced: PricedQuote | None,
    decision: RoutingDecision,
    steps: Sequence[ApprovalStep],
    stock: Mapping[str, StockReading | None] | None,
) -> dict[str, Any]:
    """The routing result for one draft, as written to routing_results.json and the API."""
    result: dict[str, Any] = {
        "draft_id": draft.draft_id,
        "rfq_id": draft.rfq_id,
        "customer_id": draft.customer_id,
        "received_at": draft.created_at.isoformat(),
        "prepared_by": draft.prepared_by,
        "status": decision.status.value,
        "duplicate_of": decision.duplicate_of,
        "tier": decision.tier,
        "approver": {
            "id": decision.approver_id,
            "role": decision.approver_role,
            "delegated_from": decision.delegated_from,
        },
        "specialist_id": decision.specialist_id,
        "approval_steps": [
            {
                "sequence": step.sequence,
                "kind": step.kind.value,
                "approver_id": step.approver_id,
                "approver_role": step.approver_role,
                "delegated_from": step.delegated_from,
            }
            for step in steps
        ],
        "flags": [_flag(flag) for flag in decision.flags],
        "reasons": list(decision.reasons),
    }
    if priced is None:
        return result

    result["totals"] = {
        "list_total": _money(priced.list_total),
        "net_total": _money(priced.net_total),
        "proposed_discount_pct": str(draft.proposed_discount_pct),
        "effective_discount_pct": f"{priced.effective_discount * 100:.2f}",
    }
    result["lines"] = [
        {
            "line": line.draft_line.line,
            "part_number": line.draft_line.part_number,
            "quantity": line.draft_line.quantity,
            "unit": line.draft_line.unit,
            "extraction_confidence": line.draft_line.extraction_confidence,
            "price_source": line.price_source.value,
            "list_price": _money(line.list_price),
            "unit_price": _money(line.unit_price),
            "net_unit_price": _money(line.net_unit_price),
            "net_total": _money(line.net_total),
            "stock": _stock(stock, line.draft_line.part_number),
        }
        for line in priced.lines
    ]
    return result


def _stock(stock: Mapping[str, StockReading | None] | None, part: str) -> dict[str, Any] | None:
    if stock is None:
        return None  # stock API unavailable
    reading = stock.get(part)
    if reading is None:
        return {"found": False}
    return {
        "found": True,
        "total_on_hand": reading.total_on_hand,
        "warehouses": dict(reading.warehouses),
        "as_of": reading.as_of.isoformat(),
    }
