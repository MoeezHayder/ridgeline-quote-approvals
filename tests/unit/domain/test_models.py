import json
from decimal import Decimal

import pytest

from ridgeline.config import PROJECT_ROOT
from ridgeline.domain.models import DraftQuote

DRAFTS_PATH = PROJECT_ROOT / "data" / "draft_quotes.json"


@pytest.fixture
def raw_drafts():
    return json.loads(DRAFTS_PATH.read_text())["drafts"]


def test_every_sample_draft_parses(raw_drafts):
    drafts = [DraftQuote.from_dict(raw) for raw in raw_drafts]

    assert len(drafts) == len(raw_drafts)
    assert all(draft.lines for draft in drafts)
    assert all(draft.created_at.tzinfo is not None for draft in drafts)


def test_draft_fields_are_typed(raw_drafts):
    draft = DraftQuote.from_dict(raw_drafts[0])

    assert draft.draft_id == "DQ-24101"
    assert draft.proposed_discount_pct == Decimal("8")
    assert draft.lines[0].part_number == "RL104165"
    assert draft.lines[0].quantity == 30
    assert draft.lines[0].extraction_confidence == 0.97
    assert draft.note is None


def test_missing_field_names_the_draft_and_field(raw_drafts):
    raw = dict(raw_drafts[0])
    del raw["customer_id"]

    with pytest.raises(ValueError, match="DQ-24101.*customer_id"):
        DraftQuote.from_dict(raw)


def test_created_at_without_offset_is_rejected(raw_drafts):
    raw = dict(raw_drafts[0], created_at="2026-10-12T08:05:00")

    with pytest.raises(ValueError, match="UTC offset"):
        DraftQuote.from_dict(raw)
