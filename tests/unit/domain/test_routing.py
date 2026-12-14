from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from ridgeline.config import PROJECT_ROOT, load_policy
from ridgeline.domain.models import (
    Approver,
    Customer,
    DraftQuote,
    Flag,
    FlagCode,
    PricedQuote,
    RoutingDecision,
    RoutingStatus,
)
from ridgeline.domain.routing import (
    approval_steps,
    is_out_of_office,
    resolve_available,
    route_quote,
    select_tier,
)

POLICY = load_policy(PROJECT_ROOT / "config" / "rules.yaml")
TODAY = date(2026, 10, 12)
WEST = Customer("C1", "West Co", "West", "contract")
CENTRAL = Customer("C2", "Central Co", "Central", "contract")


def approver(approver_id, role, region="ALL", backup=None, ooo=None):
    start, end = ooo or (None, None)
    return Approver(approver_id, approver_id, role, region, backup, start, end)


class FakeDirectory:
    def __init__(self, *approvers):
        self.by_id = {a.approver_id: a for a in approvers}

    def get_approver(self, approver_id):
        return self.by_id.get(approver_id)

    def approvers_with_role(self, role, region=None):
        return [
            a
            for a in self.by_id.values()
            if a.role == role and (region is None or a.region in (region, "ALL"))
        ]


OFF_TODAY = (date(2026, 10, 12), date(2026, 10, 16))
DIRECTORY = FakeDirectory(
    approver("U01", "regional_manager", "West", backup="U04"),
    approver("U02", "regional_manager", "Central", backup="U04", ooo=OFF_TODAY),
    approver("U04", "sales_operations_director", backup="U05"),
    approver("U05", "vp_sales"),
    approver("S01", "quote_specialist", backup="S02"),
    approver("S02", "quote_specialist", backup="S01"),
)


def quote(net_total, discount, prepared_by="S01"):
    draft = DraftQuote(
        draft_id="DQ-1",
        rfq_id="RFQ-1",
        customer_id="C1",
        created_at=datetime(2026, 10, 12, 8, 0, tzinfo=ZoneInfo("America/Chicago")),
        prepared_by=prepared_by,
        proposed_discount_pct=Decimal("0"),
        lines=(),
    )
    net, eff = Decimal(net_total), Decimal(discount)
    return PricedQuote(draft, (), net / (1 - eff) if eff < 1 else net, net, eff)


def route(q, customer=WEST, flags=(), directory=DIRECTORY):
    return route_quote(q, flags, customer, directory, POLICY, TODAY)


# --- Tier boundaries ----------------------------------------------------------


@pytest.mark.parametrize(
    ("net_total", "discount", "tier"),
    [
        ("24999.99", "0.15", "specialist_only"),  # 15% or less AND under $25,000
        ("24999.99", "0.15001", "regional_manager"),  # just over 15%
        ("25000.00", "0", "regional_manager"),  # $25,000 or more
        ("1000", "0.25", "regional_manager"),  # up to 25%
        ("1000", "0.25001", "vp_sales"),  # over 25%
        ("100000", "0.30", "vp_sales"),  # VP wins over the total rule
    ],
)
def test_tier_boundaries(net_total, discount, tier):
    selected = select_tier(POLICY.approval_tiers, Decimal(net_total), Decimal(discount))

    assert selected.name == tier


# --- Who approves -------------------------------------------------------------


def test_specialist_only_goes_to_the_preparing_specialist():
    decision = route(quote("1000", "0.05"))

    assert decision.status is RoutingStatus.PENDING_APPROVAL
    assert (decision.tier, decision.approver_id, decision.specialist_id) == (
        "specialist_only",
        "S01",
        "S01",
    )


def test_regional_manager_is_picked_by_customer_region():
    decision = route(quote("1000", "0.20"), customer=WEST)

    assert (decision.approver_id, decision.approver_role) == ("U01", "regional_manager")
    assert decision.specialist_id == "S01"  # rule 1: specialist still signs off


def test_out_of_office_manager_routes_to_backup():
    decision = route(quote("30000", "0.05"), customer=CENTRAL)

    assert decision.approver_id == "U04"
    assert decision.delegated_from == "U02"
    assert any("out of office" in r for r in decision.reasons)


def test_vp_for_discount_over_25_percent():
    decision = route(quote("1000", "0.30"))

    assert (decision.tier, decision.approver_id) == ("vp_sales", "U05")


def test_out_of_office_specialist_hands_over_to_backup():
    directory = FakeDirectory(
        approver("S01", "quote_specialist", backup="S02", ooo=OFF_TODAY),
        approver("S02", "quote_specialist", backup="S01"),
    )

    decision = route(quote("1000", "0.05"), directory=directory)

    assert (decision.specialist_id, decision.approver_id) == ("S02", "S02")
    assert decision.delegated_from == "S01"


# --- Holds for specialist review ----------------------------------------------


def test_any_flag_holds_the_quote_for_specialist_review():
    flag = Flag(FlagCode.LOW_EXTRACTION_CONFIDENCE, "low", 1)

    decision = route(quote("1000", "0.20"), flags=[flag])

    assert decision.status is RoutingStatus.NEEDS_SPECIALIST_REVIEW
    assert decision.approver_id == "U01"  # the planned route is still shown
    assert decision.flags == (flag,)


def test_unknown_customer_cannot_be_routed_by_region():
    decision = route(quote("1000", "0.20"), customer=None)

    assert decision.status is RoutingStatus.NEEDS_SPECIALIST_REVIEW
    assert decision.approver_id is None


def test_unknown_preparer_needs_review():
    decision = route(quote("1000", "0.05", prepared_by="X99"))

    assert decision.status is RoutingStatus.NEEDS_SPECIALIST_REVIEW
    assert decision.specialist_id is None


# --- Out of office and backup chains ------------------------------------------


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2026, 10, 11), False),
        (date(2026, 10, 12), True),
        (date(2026, 10, 16), True),
        (date(2026, 10, 17), False),
    ],
)
def test_out_of_office_dates_are_inclusive(day, expected):
    assert is_out_of_office(approver("U02", "regional_manager", ooo=OFF_TODAY), day) is expected


def test_backup_chain_is_followed_past_an_absent_backup():
    directory = FakeDirectory(
        approver("A", "regional_manager", backup="B", ooo=OFF_TODAY),
        approver("B", "sales_operations_director", backup="C", ooo=OFF_TODAY),
        approver("C", "vp_sales"),
    )

    available, delegated_from = resolve_available(directory.by_id["A"], directory, TODAY)

    assert (available.approver_id, delegated_from) == ("C", "A")


def test_backup_loop_with_everyone_out_returns_none():
    directory = FakeDirectory(
        approver("A", "quote_specialist", backup="B", ooo=OFF_TODAY),
        approver("B", "quote_specialist", backup="A", ooo=OFF_TODAY),
    )

    assert resolve_available(directory.by_id["A"], directory, TODAY) == (None, "A")


# --- Approval steps -----------------------------------------------------------


def kinds(steps):
    return [(s.sequence, s.kind.value, s.approver_id) for s in steps]


def test_specialist_only_needs_one_final_sign_off():
    decision = route(quote("1000", "0.05"))

    assert kinds(approval_steps(decision, POLICY.specialist_role)) == [(1, "final_approval", "S01")]


def test_manager_tier_needs_manager_then_specialist():
    decision = route(quote("30000", "0.05"), customer=CENTRAL)

    steps = approval_steps(decision, POLICY.specialist_role)

    assert kinds(steps) == [(1, "approval", "U04"), (2, "final_approval", "S01")]
    assert steps[0].delegated_from == "U02"


def test_flagged_quote_starts_with_specialist_review():
    flag = Flag(FlagCode.LOW_EXTRACTION_CONFIDENCE, "low", 1)
    decision = route(quote("1000", "0.30"), flags=[flag])

    assert kinds(approval_steps(decision, POLICY.specialist_role)) == [
        (1, "specialist_review", "S01"),
        (2, "approval", "U05"),
        (3, "final_approval", "S01"),
    ]


def test_duplicate_needs_no_approval():
    duplicate = RoutingDecision("DQ-2", RoutingStatus.DUPLICATE, duplicate_of="DQ-1")

    assert approval_steps(duplicate, POLICY.specialist_role) == ()
