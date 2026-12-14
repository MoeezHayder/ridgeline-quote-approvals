from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from ridgeline.config import PROJECT_ROOT, load_policy
from ridgeline.domain.checks import check_quote
from ridgeline.domain.models import (
    DraftLine,
    DraftQuote,
    ExportMetadata,
    Flag,
    FlagCode,
    PricedLine,
    PricedQuote,
    PriceSource,
    StockReading,
)

POLICY = load_policy(PROJECT_ROOT / "config" / "rules.yaml")
CHICAGO = ZoneInfo("America/Chicago")
NOW = datetime(2026, 10, 12, 9, 30, tzinfo=CHICAGO)
FRESH_EXPORT = ExportMetadata("test", NOW - timedelta(hours=8), ())


def priced_quote(*confidences, part="RL1"):
    lines = tuple(
        DraftLine(i, part, "Widget", 1, "EA", confidence)
        for i, confidence in enumerate(confidences, start=1)
    )
    draft = DraftQuote("DQ-1", "RFQ-1", "C1", NOW, "S01", Decimal("0"), lines)
    one = Decimal("1")
    priced = tuple(PricedLine(line, one, one, PriceSource.LIST, one, one, one) for line in lines)
    return PricedQuote(draft, priced, one, one, Decimal("0"))


def reading(total=10, age_hours=1, part="RL1"):
    return StockReading(part, {"DAL": total, "PHX": 0}, NOW - timedelta(hours=age_hours))


def codes(flags):
    return [f.code for f in flags]


def check(quote, stock=None, export=FRESH_EXPORT):
    if stock is None:
        stock = {"RL1": reading()}
    return check_quote(quote, stock, export, POLICY, NOW)


# --- Rule 8: extraction confidence --------------------------------------------


@pytest.mark.parametrize(("confidence", "flagged"), [(0.84, True), (0.85, False), (0.97, False)])
def test_confidence_below_cutoff_is_flagged(confidence, flagged):
    flags = check(priced_quote(confidence))

    assert (FlagCode.LOW_EXTRACTION_CONFIDENCE in codes(flags)) is flagged


def test_low_confidence_flag_names_the_line():
    flags = check(priced_quote(0.97, 0.62))

    assert [(f.code, f.line) for f in flags] == [(FlagCode.LOW_EXTRACTION_CONFIDENCE, 2)]


# --- Rule 9: out of stock or unknown to the stock API -------------------------


def test_zero_in_every_warehouse_is_out_of_stock():
    assert codes(check(priced_quote(0.97), {"RL1": reading(total=0)})) == [FlagCode.OUT_OF_STOCK]


def test_stock_in_one_warehouse_is_not_out_of_stock():
    assert check(priced_quote(0.97), {"RL1": reading(total=1)}) == ()


def test_part_unknown_to_stock_api_is_flagged():
    flags = check(priced_quote(0.97), {"RL1": None})

    assert codes(flags) == [FlagCode.NOT_FOUND_IN_STOCK_API]


def test_stock_api_down_flags_the_quote_once():
    flags = check_quote(priced_quote(0.97, 0.97), None, FRESH_EXPORT, POLICY, NOW)

    assert codes(flags) == [FlagCode.STOCK_UNAVAILABLE]
    assert flags[0].line is None


# --- Rule 10: stale data ------------------------------------------------------


@pytest.mark.parametrize(("age_hours", "flagged"), [(24, False), (24.01, True), (50, True)])
def test_stock_reading_older_than_24_hours_is_flagged(age_hours, flagged):
    flags = check(priced_quote(0.97), {"RL1": reading(age_hours=age_hours)})

    assert (FlagCode.STALE_STOCK_READING in codes(flags)) is flagged


@pytest.mark.parametrize(("age_hours", "flagged"), [(36, False), (36.01, True)])
def test_export_older_than_36_hours_is_flagged(age_hours, flagged):
    export = ExportMetadata("test", NOW - timedelta(hours=age_hours), ())

    flags = check(priced_quote(0.97), export=export)

    assert (FlagCode.STALE_REPORTING_EXPORT in codes(flags)) is flagged


def test_sample_export_is_fresh_at_processing_time():
    sample_export = ExportMetadata("sample", datetime(2026, 10, 11, 2, 0, tzinfo=CHICAGO), ())

    assert check(priced_quote(0.97), export=sample_export) == ()  # 31.5 hours old


def test_pricing_flags_are_kept():
    base = priced_quote(0.97)
    expired = Flag(FlagCode.EXPIRED_CONTRACT_PRICE, "expired", 1)
    with_flag = PricedQuote(
        base.draft, base.lines, base.list_total, base.net_total, base.effective_discount, (expired,)
    )

    assert check(with_flag) == (expired,)
