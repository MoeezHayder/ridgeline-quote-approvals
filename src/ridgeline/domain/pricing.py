"""Pricing: resolve the unit price and totals for each quote line (policy rules 2-6)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Protocol
from zoneinfo import ZoneInfo

from ridgeline.domain.models import (
    ContractPrice,
    Customer,
    DraftLine,
    DraftQuote,
    Flag,
    FlagCode,
    PricedLine,
    PricedQuote,
    PriceSource,
    Product,
)

CENTS = Decimal("0.01")
ZERO = Decimal("0")
HUNDRED = Decimal("100")


class PriceCatalog(Protocol):
    """Where prices come from. ReportingRepository satisfies this."""

    def get_product(self, part_number: str) -> Product | None: ...

    def get_customer(self, customer_id: str) -> Customer | None: ...

    def contract_prices_for(
        self, customer_id: str, part_number: str
    ) -> Sequence[ContractPrice]: ...


def business_date(moment: datetime, timezone: ZoneInfo) -> date:
    """The calendar day `moment` falls on in the business timezone."""
    return moment.astimezone(timezone).date()


def to_cents(amount: Decimal) -> Decimal:
    return amount.quantize(CENTS, rounding=ROUND_HALF_UP)


def select_unit_price(
    product: Product, contracts: Sequence[ContractPrice], today: date
) -> tuple[Decimal, PriceSource, tuple[Flag, ...]]:
    """Rule 3: a contract price valid today wins; otherwise the list price.

    Rule 4: if the customer only has expired contract prices for this part, use the
    list price and flag it. If several contract rows are valid, the newest one wins.
    """
    valid = [c for c in contracts if c.valid_from <= today <= c.valid_to]
    if valid:
        newest = max(valid, key=lambda c: c.valid_from)
        return newest.contract_price, PriceSource.CONTRACT, ()

    expired = [c for c in contracts if c.valid_to < today]
    if expired:
        last = max(expired, key=lambda c: c.valid_to)
        flag = Flag(
            FlagCode.EXPIRED_CONTRACT_PRICE,
            f"contract price {last.contract_price} expired on {last.valid_to.isoformat()}; "
            f"using list price {product.list_price}",
        )
        return product.list_price, PriceSource.LIST, (flag,)

    return product.list_price, PriceSource.LIST, ()


def price_line(
    line: DraftLine,
    product: Product | None,
    contracts: Sequence[ContractPrice],
    discount_pct: Decimal,
    today: date,
) -> PricedLine:
    """Price one line. Rule 5: the proposed discount applies on top of the line price."""
    if product is None:
        message = f"{line.part_number} is not in the reporting export"
        flag = Flag(FlagCode.UNKNOWN_PART, message, line.line)
        return PricedLine(line, ZERO, ZERO, PriceSource.LIST, ZERO, ZERO, ZERO, (flag,))

    unit_price, source, flags = select_unit_price(product, contracts, today)
    if product.status != "active":
        replacement = f"; replaced by {product.replaced_by}" if product.replaced_by else ""
        message = f"{line.part_number} is {product.status}{replacement}"
        flags += (Flag(FlagCode.DISCONTINUED_PART, message),)
    if line.quantity <= 0:
        flags += (Flag(FlagCode.INVALID_QUANTITY, f"quantity {line.quantity} is not positive"),)

    net_unit_price = to_cents(unit_price * (1 - discount_pct / HUNDRED))
    return PricedLine(
        draft_line=line,
        list_price=product.list_price,
        unit_price=unit_price,
        price_source=source,
        net_unit_price=net_unit_price,
        list_total=to_cents(product.list_price * line.quantity),
        net_total=net_unit_price * line.quantity,
        flags=tuple(Flag(f.code, f.message, line.line) for f in flags),
    )


def effective_discount(net_total: Decimal, list_total: Decimal) -> Decimal:
    """Rule 6: 1 - (net total / total at list price). Not rounded, so tier boundaries are exact."""
    if list_total <= 0:
        return ZERO
    return 1 - net_total / list_total


def price_quote(draft: DraftQuote, catalog: PriceCatalog, today: date) -> PricedQuote:
    """Price every line of a draft. Prices only come from the catalog (rule 2)."""
    quote_flags: list[Flag] = []
    discount_pct = draft.proposed_discount_pct
    if not ZERO <= discount_pct < HUNDRED:
        quote_flags.append(
            Flag(FlagCode.INVALID_DISCOUNT, f"proposed discount {discount_pct}% is out of range")
        )
        discount_pct = ZERO

    customer = catalog.get_customer(draft.customer_id)
    if customer is None:
        quote_flags.append(
            Flag(FlagCode.UNKNOWN_CUSTOMER, f"{draft.customer_id} is not in the reporting export")
        )

    lines = tuple(
        price_line(
            line,
            catalog.get_product(line.part_number),
            catalog.contract_prices_for(draft.customer_id, line.part_number) if customer else (),
            discount_pct,
            today,
        )
        for line in draft.lines
    )
    list_total = sum((line.list_total for line in lines), ZERO)
    net_total = sum((line.net_total for line in lines), ZERO)
    return PricedQuote(
        draft=draft,
        lines=lines,
        list_total=list_total,
        net_total=net_total,
        effective_discount=effective_discount(net_total, list_total),
        flags=tuple(quote_flags) + tuple(f for line in lines for f in line.flags),
    )
