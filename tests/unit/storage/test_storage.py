import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from ridgeline.domain.models import ApprovalKind, ApprovalStep, DecisionStatus
from ridgeline.storage.audit_repository import SYSTEM, AuditRepository
from ridgeline.storage.database import connect, init_schema
from ridgeline.storage.quote_repository import QuoteRecord, QuoteRepository

CHICAGO = ZoneInfo("America/Chicago")
NOW = datetime(2026, 10, 12, 9, 30, tzinfo=CHICAGO)
STEPS = (
    ApprovalStep(1, ApprovalKind.APPROVAL, "U04", "regional_manager", "U02"),
    ApprovalStep(2, ApprovalKind.FINAL_APPROVAL, "S01", "quote_specialist"),
)


@pytest.fixture
def conn(tmp_path):
    connection = connect(tmp_path / "test.db")
    init_schema(connection)
    yield connection
    connection.close()


def record(draft_id="DQ-1", rfq="RFQ-1", at=NOW, status="pending_approval", **extra):
    return QuoteRecord(
        draft_id=draft_id,
        rfq_id=rfq,
        customer_id="C1",
        received_at=at,
        line_fingerprint="abc",
        status=status,
        result={"draft_id": draft_id, "status": status},
        net_total=Decimal("47652.80"),
        effective_discount=Decimal("0.0500"),
        **extra,
    )


def test_schema_can_be_applied_twice(conn):
    init_schema(conn)


def test_quote_round_trips_with_exact_decimals_and_utc_times(conn):
    with conn:
        assert QuoteRepository(conn).add(record(), STEPS, NOW) is True

    stored = QuoteRepository(conn).get("DQ-1")

    assert stored.net_total == Decimal("47652.80")
    assert stored.received_at == NOW
    assert stored.received_at.tzinfo == UTC
    assert stored.result == {"draft_id": "DQ-1", "status": "pending_approval"}


def test_approval_requests_are_stored_in_order_and_pending(conn):
    with conn:
        QuoteRepository(conn).add(record(), STEPS, NOW)

    requests = QuoteRepository(conn).approval_requests("DQ-1")

    assert [(r.sequence, r.kind, r.approver_id) for r in requests] == [
        (1, ApprovalKind.APPROVAL, "U04"),
        (2, ApprovalKind.FINAL_APPROVAL, "S01"),
    ]
    assert requests[0].delegated_from == "U02"
    assert {r.status for r in requests} == {DecisionStatus.PENDING}


def test_adding_the_same_draft_twice_is_a_no_op(conn):
    repo = QuoteRepository(conn)
    with conn:
        repo.add(record(), STEPS, NOW)
    with conn:
        assert repo.add(record(status="duplicate"), STEPS, NOW) is False

    assert repo.get("DQ-1").status == "pending_approval"
    assert len(repo.approval_requests("DQ-1")) == 2


def test_prior_drafts_filters_by_rfq_and_time(conn):
    repo = QuoteRepository(conn)
    with conn:
        repo.add(record("DQ-old", at=NOW - timedelta(hours=30)), (), NOW)
        repo.add(record("DQ-new", at=NOW - timedelta(hours=2)), (), NOW)
        repo.add(record("DQ-other", rfq="RFQ-9", at=NOW), (), NOW)

    prior = repo.prior_drafts("RFQ-1", since=NOW - timedelta(hours=24))

    assert [p.draft_id for p in prior] == ["DQ-new"]


def test_list_quotes_filters_by_status(conn):
    repo = QuoteRepository(conn)
    with conn:
        repo.add(record("DQ-1"), (), NOW)
        repo.add(record("DQ-2", status="duplicate", duplicate_of="DQ-1"), (), NOW)

    assert [q.draft_id for q in repo.list_quotes()] == ["DQ-1", "DQ-2"]
    assert [q.draft_id for q in repo.list_quotes("duplicate")] == ["DQ-2"]


def test_duplicate_must_point_at_a_stored_quote(conn):
    with pytest.raises(sqlite3.IntegrityError), conn:
        QuoteRepository(conn).add(record("DQ-2", duplicate_of="DQ-missing"), (), NOW)


def test_audit_records_who_what_when_and_before_after(conn):
    audit = AuditRepository(conn)
    with conn:
        audit.record(
            actor="U04",
            action="approve",
            entity_type="quote",
            entity_id="DQ-1",
            at=NOW,
            field="status",
            before="pending_approval",
            after="approved",
            details={"comment": "ok"},
        )

    (entry,) = audit.for_entity("quote", "DQ-1")

    assert (entry.actor, entry.action, entry.field) == ("U04", "approve", "status")
    assert (entry.before, entry.after) == ("pending_approval", "approved")
    assert entry.occurred_at == NOW
    assert entry.details == {"comment": "ok"}


@pytest.mark.parametrize(
    "statement", ["UPDATE audit_log SET actor = 'someone'", "DELETE FROM audit_log"]
)
def test_audit_log_is_append_only(conn, statement):
    with conn:
        AuditRepository(conn).record(
            actor=SYSTEM, action="received", entity_type="quote", entity_id="DQ-1", at=NOW
        )

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute(statement)


def test_naive_timestamps_are_rejected(conn):
    with pytest.raises(ValueError, match="UTC offset"):
        AuditRepository(conn).record(
            actor=SYSTEM,
            action="received",
            entity_type="quote",
            entity_id="DQ-1",
            at=datetime(2026, 10, 12, 9, 30),
        )
