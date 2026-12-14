import json
from datetime import UTC, datetime

import pytest

from ridgeline.adapters.reporting_repository import ReportingRepository
from ridgeline.adapters.stock_client import StockUnavailableError
from ridgeline.config import PROJECT_ROOT, load_policy
from ridgeline.domain.models import StockReading
from ridgeline.services.quote_service import QuoteService
from ridgeline.storage.audit_repository import AuditRepository
from ridgeline.storage.database import connect, init_schema
from ridgeline.storage.quote_repository import QuoteRepository

DATA = PROJECT_ROOT / "data"
POLICY_TIME = datetime.fromisoformat("2026-10-12T09:30:00-05:00")
WALL_CLOCK = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


class FixtureStock:
    """The stock API's own fixture, served without HTTP."""

    def __init__(self):
        raw = json.loads((DATA / "stock_fixture.json").read_text())
        self.items = {
            part: StockReading(part, item["warehouses"], datetime.fromisoformat(item["as_of"]))
            for part, item in raw.items()
        }
        self.calls = 0

    def get_stock(self, part_numbers):
        self.calls += 1
        return {part: self.items.get(part) for part in part_numbers}


class DownStock:
    def get_stock(self, part_numbers):
        raise StockUnavailableError("stock API unavailable after 4 attempts: HTTP 503")


@pytest.fixture(scope="module")
def reporting():
    return ReportingRepository.from_directory(DATA / "reporting_db")


@pytest.fixture
def conn(tmp_path):
    connection = connect(tmp_path / "test.db")
    init_schema(connection)
    yield connection
    connection.close()


@pytest.fixture
def drafts():
    return json.loads((DATA / "draft_quotes.json").read_text())["drafts"]


def service(reporting, conn, stock=None):
    return QuoteService(
        reporting=reporting,
        stock=stock or FixtureStock(),
        policy=load_policy(PROJECT_ROOT / "config" / "rules.yaml"),
        conn=conn,
        clock=lambda: WALL_CLOCK,
    )


def by_id(batch):
    return {r["draft_id"]: r for r in batch.results}


def test_processes_every_sample_draft(reporting, conn, drafts):
    batch = service(reporting, conn).process(drafts, POLICY_TIME)

    assert len(batch.results) == 10
    assert batch.stock_status == "ok"
    assert batch.invalid == []


def test_resubmitted_draft_is_a_duplicate_without_approval_requests(reporting, conn, drafts):
    results = by_id(service(reporting, conn).process(drafts, POLICY_TIME))

    assert results["DQ-24110"]["status"] == "duplicate"
    assert results["DQ-24110"]["duplicate_of"] == "DQ-24102"
    assert QuoteRepository(conn).approval_requests("DQ-24110") == []


def test_out_of_office_manager_is_replaced_by_backup(reporting, conn, drafts):
    dq_24106 = by_id(service(reporting, conn).process(drafts, POLICY_TIME))["DQ-24106"]

    assert dq_24106["approver"] == {
        "id": "U04",
        "role": "regional_manager",
        "delegated_from": "U02",
    }
    assert [s["kind"] for s in dq_24106["approval_steps"]] == ["approval", "final_approval"]


def test_stock_problems_hold_quotes_for_review(reporting, conn, drafts):
    results = by_id(service(reporting, conn).process(drafts, POLICY_TIME))

    def codes(draft_id):
        return {f["code"] for f in results[draft_id]["flags"]}

    assert "not_found_in_stock_api" in codes("DQ-24103")  # RL120374
    assert "out_of_stock" in codes("DQ-24108")  # RL110322
    assert "stale_stock_reading" in codes("DQ-24104")  # RL107944 read on Oct 10
    assert results["DQ-24108"]["status"] == "needs_specialist_review"


def test_stock_api_down_holds_every_quote_instead_of_failing(reporting, conn, drafts):
    batch = service(reporting, conn, stock=DownStock()).process(drafts, POLICY_TIME)

    assert batch.stock_status == "unavailable"
    routed = [r for r in batch.results if r["status"] != "duplicate"]
    assert all(r["status"] == "needs_specialist_review" for r in routed)
    assert all("stock_unavailable" in {f["code"] for f in r["flags"]} for r in routed)


def test_processing_twice_does_not_create_second_requests(reporting, conn, drafts):
    first = service(reporting, conn).process(drafts, POLICY_TIME)
    second = service(reporting, conn).process(drafts, POLICY_TIME)

    assert second.results == first.results
    assert len(second.already_processed) == 10
    assert len(QuoteRepository(conn).approval_requests("DQ-24106")) == 2


def test_every_draft_is_audited(reporting, conn, drafts):
    service(reporting, conn).process(drafts, POLICY_TIME)

    entries = AuditRepository(conn).for_entity("quote", "DQ-24110")

    assert [(e.actor, e.action) for e in entries] == [
        ("system", "quote_received"),
        ("system", "duplicate_detected"),
    ]
    assert (entries[1].field, entries[1].before, entries[1].after) == ("status", None, "duplicate")
    assert entries[1].occurred_at == WALL_CLOCK


def test_unreadable_draft_is_reported_not_fatal(reporting, conn, drafts):
    broken = {"draft_id": "DQ-BAD", "lines": []}

    batch = service(reporting, conn).process([*drafts, broken], POLICY_TIME)

    assert [d.draft_id for d in batch.invalid] == ["DQ-BAD"]
    assert len(batch.results) == 10
