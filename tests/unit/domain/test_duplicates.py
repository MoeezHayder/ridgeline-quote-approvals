import json
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from ridgeline.config import PROJECT_ROOT
from ridgeline.domain.duplicates import PriorDraft, find_duplicate, line_fingerprint
from ridgeline.domain.models import DraftLine, DraftQuote

CHICAGO = ZoneInfo("America/Chicago")
RECEIVED = datetime(2026, 10, 12, 8, 0, tzinfo=CHICAGO)
WINDOW = timedelta(hours=24)


def lines(*items):
    return tuple(
        DraftLine(i, part, "desc", qty, "EA", 0.97) for i, (part, qty) in enumerate(items, start=1)
    )


def draft(draft_id="DQ-2", rfq="RFQ-1", items=(("RL1", 5), ("RL2", 3)), at=RECEIVED):
    return DraftQuote(draft_id, rfq, "C1", at, "S01", Decimal("0"), lines(*items))


def prior(draft_id="DQ-1", rfq="RFQ-1", items=(("RL1", 5), ("RL2", 3)), at=RECEIVED):
    return PriorDraft(draft_id, rfq, line_fingerprint(lines(*items)), at)


def test_fingerprint_ignores_line_order_and_descriptions():
    a = lines(("RL1", 5), ("RL2", 3))
    b = tuple(
        DraftLine(n, line.part_number, "other words", line.quantity, "ea", 0.5)
        for n, line in enumerate(reversed(a), start=1)
    )

    assert line_fingerprint(a) == line_fingerprint(b)


def test_same_rfq_and_lines_within_window_is_a_duplicate():
    original = prior()

    assert find_duplicate(draft(at=RECEIVED + timedelta(hours=1)), [original], WINDOW) == original


@pytest.mark.parametrize(
    ("hours_later", "duplicate"), [(0, True), (24, True), (24.001, False), (-1, False)]
)
def test_window_is_the_24_hours_after_the_original(hours_later, duplicate):
    incoming = draft(at=RECEIVED + timedelta(hours=hours_later))

    assert (find_duplicate(incoming, [prior()], WINDOW) is not None) is duplicate


@pytest.mark.parametrize(
    "changed",
    [
        {"rfq": "RFQ-2"},
        {"items": (("RL1", 6), ("RL2", 3))},  # different quantity
        {"items": (("RL1", 5),)},  # a line dropped
    ],
)
def test_different_rfq_or_lines_is_not_a_duplicate(changed):
    assert find_duplicate(draft(**changed), [prior()], WINDOW) is None


def test_a_draft_is_not_a_duplicate_of_itself():
    assert find_duplicate(draft(draft_id="DQ-1"), [prior(draft_id="DQ-1")], WINDOW) is None


def test_third_copy_points_at_the_original():
    first = prior("DQ-1", at=RECEIVED)
    second = prior("DQ-2", at=RECEIVED + timedelta(hours=1))
    third = draft("DQ-3", at=RECEIVED + timedelta(hours=2))

    assert find_duplicate(third, [second, first], WINDOW) == first


def test_sample_resubmission_is_a_duplicate():
    raw = json.loads((PROJECT_ROOT / "data" / "draft_quotes.json").read_text())["drafts"]
    by_id = {d["draft_id"]: DraftQuote.from_dict(d) for d in raw}
    original = by_id["DQ-24102"]
    seen = PriorDraft(
        original.draft_id, original.rfq_id, line_fingerprint(original.lines), original.created_at
    )

    assert find_duplicate(by_id["DQ-24110"], [seen], WINDOW) == seen
