"""Duplicate detection for incoming draft quotes (policy rule 11)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from ridgeline.domain.models import DraftLine, DraftQuote


@dataclass(frozen=True, slots=True)
class PriorDraft:
    """A draft already received, as much as duplicate detection needs."""

    draft_id: str
    rfq_id: str
    line_fingerprint: str
    received_at: datetime


def line_fingerprint(lines: Sequence[DraftLine]) -> str:
    """Same parts, quantities and units give the same fingerprint, whatever the line order.

    Descriptions and extraction confidence are ignored: a re-extraction of the same RFQ
    can word a line differently and still be the same request.
    """
    canonical = sorted(
        (line.part_number.strip().upper(), line.quantity, line.unit.strip().upper())
        for line in lines
    )
    return hashlib.sha256(json.dumps(canonical).encode()).hexdigest()


def find_duplicate(
    draft: DraftQuote, prior: Iterable[PriorDraft], window: timedelta
) -> PriorDraft | None:
    """Rule 11: same rfq_id and same lines as a draft received within `window` before it.

    Returns the earliest matching draft, so a third copy points at the original.
    """
    fingerprint = line_fingerprint(draft.lines)
    matches = [
        p
        for p in prior
        if p.draft_id != draft.draft_id
        and p.rfq_id == draft.rfq_id
        and p.line_fingerprint == fingerprint
        and timedelta(0) <= draft.created_at - p.received_at <= window
    ]
    return min(matches, key=lambda p: p.received_at, default=None)
