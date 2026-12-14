"""Checks that flag problems on a quote before it is routed (policy rules 8-10)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta

from ridgeline.domain.models import ExportMetadata, Flag, FlagCode, PricedQuote, StockReading
from ridgeline.domain.policy import ApprovalPolicy


def check_quote(
    quote: PricedQuote,
    stock: Mapping[str, StockReading | None] | None,
    export: ExportMetadata,
    policy: ApprovalPolicy,
    now: datetime,
) -> tuple[Flag, ...]:
    """Every flag that sends this quote to a specialist before routing.

    `stock` maps part number to its reading, or to None when the stock API does not
    know the part. Pass `stock=None` when the stock API could not be reached at all.
    Pricing flags already on the quote are included.
    """
    flags = list(quote.flags)

    export_age = now - export.exported_at
    if export_age > policy.max_export_age:
        flags.append(
            Flag(
                FlagCode.STALE_REPORTING_EXPORT,
                f"reporting export is {_hours(export_age)} old "
                f"(limit {_hours(policy.max_export_age)})",
            )
        )

    if stock is None:
        flags.append(Flag(FlagCode.STOCK_UNAVAILABLE, "stock API unavailable; stock not checked"))

    for priced in quote.lines:
        line = priced.draft_line
        if line.extraction_confidence < policy.min_extraction_confidence:
            flags.append(
                Flag(
                    FlagCode.LOW_EXTRACTION_CONFIDENCE,
                    f"extraction confidence {line.extraction_confidence} is below "
                    f"{policy.min_extraction_confidence}",
                    line.line,
                )
            )
        if stock is not None:
            flags.extend(_stock_flags(line.line, line.part_number, stock, policy, now))

    return tuple(flags)


def _stock_flags(
    line: int,
    part_number: str,
    stock: Mapping[str, StockReading | None],
    policy: ApprovalPolicy,
    now: datetime,
) -> list[Flag]:
    reading = stock.get(part_number)
    if reading is None:
        message = f"{part_number} not found in the stock API"
        return [Flag(FlagCode.NOT_FOUND_IN_STOCK_API, message, line)]

    flags = []
    if reading.total_on_hand <= 0:
        message = f"{part_number} is out of stock in all warehouses"
        flags.append(Flag(FlagCode.OUT_OF_STOCK, message, line))

    age = now - reading.as_of
    if age > policy.max_stock_age:
        message = (
            f"stock reading for {part_number} is {_hours(age)} old "
            f"(as of {reading.as_of.isoformat()}, limit {_hours(policy.max_stock_age)})"
        )
        flags.append(Flag(FlagCode.STALE_STOCK_READING, message, line))
    return flags


def _hours(delta: timedelta) -> str:
    hours = delta.total_seconds() / 3600
    return f"{hours:g}h"
