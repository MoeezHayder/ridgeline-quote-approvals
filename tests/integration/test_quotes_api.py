import json
from datetime import datetime

import pytest

from ridgeline.adapters.reporting_repository import ReportingRepository
from ridgeline.config import PROJECT_ROOT, load_policy
from ridgeline.services.quote_service import QuoteService
from ridgeline.storage.database import connect
from tests.fakes import FixtureStock

POLICY_TIME = "2026-10-12T09:30:00-05:00"


@pytest.fixture
def processed(app, settings):
    """The sample drafts processed into the test database, as `make process` would."""
    drafts = json.loads((PROJECT_ROOT / "data" / "draft_quotes.json").read_text())["drafts"]
    conn = connect(settings.db_path)
    try:
        QuoteService(
            reporting=ReportingRepository.from_directory(settings.reporting_data_dir),
            stock=FixtureStock(),
            policy=load_policy(settings.rules_path),
            conn=conn,
        ).process(drafts, datetime.fromisoformat(POLICY_TIME))
    finally:
        conn.close()


def decide(client, draft_id, action, approver_id, comment=None):
    body = {"approver_id": approver_id}
    if comment:
        body["comment"] = comment
    return client.post(f"/quotes/{draft_id}/{action}", json=body)


def test_list_and_get_quotes(client, processed):
    quotes = client.get("/quotes").get_json()["quotes"]
    duplicates = client.get("/quotes?status=duplicate").get_json()["quotes"]
    detail = client.get("/quotes/DQ-24106").get_json()

    assert len(quotes) == 10
    assert [q["draft_id"] for q in duplicates] == ["DQ-24110"]
    assert detail["waiting_on"]["approver_id"] == "U04"
    assert detail["waiting_on"]["delegated_from"] == "U02"
    assert [a["action"] for a in detail["audit"]] == ["quote_received", "quote_routed"]


def test_manager_then_specialist_approve_in_order(client, processed):
    # The specialist cannot sign off before the backup manager.
    early = decide(client, "DQ-24106", "approve", "S03")
    assert early.status_code == 409
    assert "waiting on U04" in early.get_json()["message"]

    manager = decide(client, "DQ-24106", "approve", "U04", "ok for Kowalski")
    assert manager.status_code == 200
    assert manager.get_json()["status"] == "pending_approval"
    assert manager.get_json()["waiting_on"]["approver_id"] == "S03"

    final = decide(client, "DQ-24106", "approve", "S03")
    body = final.get_json()
    assert final.status_code == 200
    assert body["status"] == "approved"
    assert body["waiting_on"] is None
    assert [(a["actor"], a["action"], a["before"], a["after"]) for a in body["audit"][2:]] == [
        ("U04", "approved", "pending", "approved"),
        ("S03", "approved", "pending", "approved"),
        ("S03", "status_changed", "pending_approval", "approved"),
    ]

    again = decide(client, "DQ-24106", "approve", "S03")
    assert again.status_code == 409
    assert "already approved" in again.get_json()["message"]


def test_reject_ends_the_quote(client, processed):
    response = decide(client, "DQ-24101", "reject", "S01", "customer withdrew")

    assert response.get_json()["status"] == "rejected"
    assert decide(client, "DQ-24101", "approve", "S01").status_code == 409


def test_flagged_quote_needs_specialist_review_first(client, processed):
    review = decide(client, "DQ-24107", "approve", "S01", "list price is correct")

    assert review.get_json()["status"] == "pending_approval"
    assert review.get_json()["waiting_on"]["approver_id"] == "U01"


def test_duplicate_cannot_be_approved(client, processed):
    response = decide(client, "DQ-24110", "approve", "S02")

    assert response.status_code == 409
    assert "duplicate of DQ-24102" in response.get_json()["message"]


@pytest.mark.parametrize(
    ("path", "body", "status"),
    [
        ("/quotes/DQ-99999/approve", {"approver_id": "S01"}, 404),
        ("/quotes/DQ-24101/approve", {}, 400),
        ("/quotes/DQ-24101/approve", {"approver_id": "  "}, 400),
    ],
)
def test_bad_requests_get_json_errors(client, processed, path, body, status):
    response = client.post(path, json=body)

    assert response.status_code == status
    assert response.is_json


def test_unknown_quote_is_404(client, processed):
    response = client.get("/quotes/DQ-99999")

    assert response.status_code == 404
    assert response.get_json()["error"] == "not_found"
