import json
from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from ridgeline.adapters.reporting_repository import ReportingRepository
from ridgeline.config import PROJECT_ROOT
from ridgeline.domain.models import (
    ContractPrice,
    Customer,
    DraftLine,
    DraftQuote,
    FlagCode,
    PriceSource,
    Product,
)
from ridgeline.domain.pricing import (
    business_date,
    effective_discount,
    price_line,
    price_quote,
    select_unit_price,
)

TODAY = date(2026, 10, 12)
CHICAGO = ZoneInfo("America/Chicago")
PRODUCT = Product("RL1", "Widget", "EA", Decimal("100.00"), "active")


def contract(price, valid_from, valid_to):
    return ContractPrice("C1", "RL1", Decimal(price), valid_from, valid_to)


def line(part="RL1", quantity=10, number=1):
    return DraftLine(number, part, "Widget", quantity, "EA", 0.97)


def draft(lines, discount="0", customer_id="C1"):
    return DraftQuote(
        draft_id="DQ-1",
        rfq_id="RFQ-1",
        customer_id=customer_id,
        created_at=datetime(2026, 10, 12, 8, 0, tzinfo=CHICAGO),
        prepared_by="S01",
        proposed_discount_pct=Decimal(discount),
        lines=tuple(lines),
    )


class FakeCatalog:
    def __init__(self, products=(PRODUCT,), contracts=(), customers=("C1",)):
        self.products = {p.part_number: p for p in products}
        self.contracts = contracts
        self.customers = {c: Customer(c, "Test", "West", "contract") for c in customers}

    def get_product(self, part_number):
        return self.products.get(part_number)

    def get_customer(self, customer_id):
        return self.customers.get(customer_id)

    def contract_prices_for(self, customer_id, part_number):
        key = (customer_id, part_number)
        return [c for c in self.contracts if (c.customer_id, c.part_number) == key]


# --- Rule 3: contract price when valid today, else list ----------------------


@pytest.mark.parametrize(
    ("valid_from", "valid_to"),
    [
        (date(2026, 10, 12), date(2026, 12, 31)),  # starts today
        (date(2026, 1, 1), date(2026, 10, 12)),  # ends today
    ],
)
def test_contract_valid_on_its_boundary_days_is_used(valid_from, valid_to):
    price, source, flags = select_unit_price(
        PRODUCT, [contract("90.00", valid_from, valid_to)], TODAY
    )

    assert (price, source, flags) == (Decimal("90.00"), PriceSource.CONTRACT, ())


def test_no_contract_uses_list_price():
    assert select_unit_price(PRODUCT, [], TODAY) == (Decimal("100.00"), PriceSource.LIST, ())


def test_future_contract_uses_list_price_without_flag():
    future = contract("90.00", date(2026, 11, 1), date(2026, 12, 31))

    assert select_unit_price(PRODUCT, [future], TODAY) == (Decimal("100.00"), PriceSource.LIST, ())


def test_newest_valid_contract_wins():
    older = contract("95.00", date(2026, 1, 1), date(2026, 12, 31))
    newer = contract("90.00", date(2026, 6, 1), date(2026, 12, 31))

    price, source, _ = select_unit_price(PRODUCT, [older, newer], TODAY)

    assert (price, source) == (Decimal("90.00"), PriceSource.CONTRACT)


# --- Rule 4: expired contract -> list price and flag -------------------------


def test_contract_that_ended_yesterday_falls_back_to_list_and_flags():
    expired = contract("90.00", date(2026, 1, 1), date(2026, 10, 11))

    price, source, flags = select_unit_price(PRODUCT, [expired], TODAY)

    assert (price, source) == (Decimal("100.00"), PriceSource.LIST)
    assert [f.code for f in flags] == [FlagCode.EXPIRED_CONTRACT_PRICE]


def test_valid_contract_beats_an_expired_one_without_flag():
    expired = contract("80.00", date(2025, 1, 1), date(2025, 12, 31))
    valid = contract("90.00", date(2026, 1, 1), date(2026, 12, 31))

    assert select_unit_price(PRODUCT, [expired, valid], TODAY)[2] == ()


# --- Rule 5: proposed discount on top of the line price -----------------------


def test_discount_applies_on_top_of_contract_price():
    valid = contract("90.00", date(2026, 1, 1), date(2026, 12, 31))

    priced = price_line(line(quantity=10), PRODUCT, [valid], Decimal("10"), TODAY)

    assert priced.unit_price == Decimal("90.00")
    assert priced.net_unit_price == Decimal("81.00")
    assert priced.net_total == Decimal("810.00")
    assert priced.list_total == Decimal("1000.00")


def test_net_unit_price_rounds_half_up_to_cents():
    product = Product("RL1", "Widget", "EA", Decimal("10.05"), "active")

    priced = price_line(line(quantity=3), product, [], Decimal("50"), TODAY)

    assert priced.net_unit_price == Decimal("5.03")  # 5.025 rounds up
    assert priced.net_total == Decimal("15.09")


# --- Rule 6: effective discount against list ----------------------------------


def test_effective_discount_includes_contract_savings():
    catalog = FakeCatalog(contracts=[contract("90.00", date(2026, 1, 1), date(2026, 12, 31))])

    quote = price_quote(draft([line(quantity=10)], discount="10"), catalog, TODAY)

    assert quote.net_total == Decimal("810.00")
    assert quote.list_total == Decimal("1000.00")
    assert quote.effective_discount == Decimal("0.19")


def test_effective_discount_is_not_rounded():
    assert effective_discount(Decimal("849.99"), Decimal("1000.00")) == Decimal("0.15001")


def test_effective_discount_of_empty_quote_is_zero():
    assert effective_discount(Decimal("0"), Decimal("0")) == Decimal("0")


# --- Lines and quotes we cannot price cleanly ---------------------------------


def test_unknown_part_is_flagged_and_left_out_of_totals():
    quote = price_quote(draft([line(), line(part="RL404", number=2)]), FakeCatalog(), TODAY)

    unknown = quote.lines[1]
    assert [f.code for f in unknown.flags] == [FlagCode.UNKNOWN_PART]
    assert unknown.flags[0].line == 2
    assert quote.list_total == Decimal("1000.00")


def test_discontinued_part_is_flagged_with_its_replacement():
    old = Product("RL1", "Widget", "EA", Decimal("100.00"), "discontinued", "RL2")

    priced = price_line(line(), old, [], Decimal("0"), TODAY)

    assert [f.code for f in priced.flags] == [FlagCode.DISCONTINUED_PART]
    assert "RL2" in priced.flags[0].message


def test_unknown_customer_gets_list_prices_and_a_quote_flag():
    catalog = FakeCatalog(
        contracts=[contract("90.00", date(2026, 1, 1), date(2026, 12, 31))], customers=()
    )

    quote = price_quote(draft([line()]), catalog, TODAY)

    assert quote.lines[0].price_source is PriceSource.LIST
    assert FlagCode.UNKNOWN_CUSTOMER in [f.code for f in quote.flags]


@pytest.mark.parametrize("discount", ["-5", "100", "150"])
def test_out_of_range_discount_is_flagged_and_not_applied(discount):
    quote = price_quote(draft([line()], discount=discount), FakeCatalog(), TODAY)

    assert FlagCode.INVALID_DISCOUNT in [f.code for f in quote.flags]
    assert quote.net_total == quote.list_total


# --- "Today" is the business day in Central time ------------------------------


def test_business_date_uses_central_time():
    late_evening_central = datetime(2026, 10, 12, 4, 30, tzinfo=UTC)  # 23:30 Oct 11 CDT

    assert business_date(late_evening_central, CHICAGO) == date(2026, 10, 11)


# --- Sample data --------------------------------------------------------------


def test_sample_expired_contract_is_flagged():
    repo = ReportingRepository.from_directory(PROJECT_ROOT / "data" / "reporting_db")
    raw = json.loads((PROJECT_ROOT / "data" / "draft_quotes.json").read_text())["drafts"]
    dq_24107 = DraftQuote.from_dict(next(d for d in raw if d["draft_id"] == "DQ-24107"))

    quote = price_quote(dq_24107, repo, TODAY)

    expired = [f for f in quote.flags if f.code is FlagCode.EXPIRED_CONTRACT_PRICE]
    assert [f.line for f in expired] == [1]  # RL171482, contract ended 2025-12-31
    assert quote.lines[0].price_source is PriceSource.LIST
