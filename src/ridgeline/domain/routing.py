"""Routing: choose the approver for a quote from the approval policy (rules 1, 7 and the tiers)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Protocol

from ridgeline.domain.models import (
    ApprovalKind,
    ApprovalStep,
    Approver,
    Customer,
    Flag,
    PricedQuote,
    RoutingDecision,
    RoutingStatus,
)
from ridgeline.domain.policy import ApprovalPolicy, ApprovalTier


class ApproverDirectory(Protocol):
    """Who can approve. ReportingRepository satisfies this."""

    def get_approver(self, approver_id: str) -> Approver | None: ...

    def approvers_with_role(self, role: str, region: str | None = None) -> Sequence[Approver]: ...


def is_out_of_office(approver: Approver, day: date) -> bool:
    start, end = approver.out_of_office_from, approver.out_of_office_to
    if start is None and end is None:
        return False
    return (start or date.min) <= day <= (end or date.max)


def select_tier(
    tiers: Sequence[ApprovalTier], net_total: Decimal, effective_discount: Decimal
) -> ApprovalTier:
    """First tier, top to bottom, with any matching condition; the last tier is the default."""
    for tier in tiers:
        if tier.is_default:
            return tier
        if (
            tier.effective_discount_above is not None
            and effective_discount > tier.effective_discount_above
        ):
            return tier
        if tier.net_total_at_least is not None and net_total >= tier.net_total_at_least:
            return tier
    raise ValueError("approval tiers have no default tier")  # ApprovalPolicy prevents this


def resolve_available(
    approver: Approver, directory: ApproverDirectory, day: date
) -> tuple[Approver | None, str | None]:
    """Rule 7: follow backups until someone is in the office.

    Returns (who should act, id of the original approver if a backup was used). Returns
    (None, original id) when the chain ends or loops without anyone available.
    """
    current, seen = approver, {approver.approver_id}
    while is_out_of_office(current, day):
        backup_id = current.backup_approver_id
        backup = directory.get_approver(backup_id) if backup_id else None
        if backup is None or backup.approver_id in seen:
            return None, approver.approver_id
        seen.add(backup.approver_id)
        current = backup
    delegated_from = None if current is approver else approver.approver_id
    return current, delegated_from


def route_quote(
    quote: PricedQuote,
    flags: Sequence[Flag],
    customer: Customer | None,
    directory: ApproverDirectory,
    policy: ApprovalPolicy,
    today: date,
) -> RoutingDecision:
    """Decide who approves this quote.

    The tier and approver are always worked out, so the specialist can see where the
    quote will go. Any flag holds the quote for specialist review first (rules 8-10).
    """
    draft = quote.draft
    reasons: list[str] = []

    specialist, specialist_delegated = _resolve_specialist(
        draft.prepared_by, directory, policy, today, reasons
    )

    tier = select_tier(policy.approval_tiers, quote.net_total, quote.effective_discount)
    reasons.append(_tier_reason(tier, quote))

    approver: Approver | None
    delegated_from: str | None
    if tier.approver_role == policy.specialist_role:
        approver, delegated_from = specialist, specialist_delegated
    else:
        approver, delegated_from = _resolve_tier_approver(tier, customer, directory, today, reasons)

    if delegated_from and approver:
        backup = approver.approver_id
        reasons.append(f"{delegated_from} is out of office; routed to backup {backup}")

    unresolved = approver is None or specialist is None
    status = (
        RoutingStatus.NEEDS_SPECIALIST_REVIEW
        if flags or unresolved
        else RoutingStatus.PENDING_APPROVAL
    )
    if flags:
        reasons.append(f"{len(flags)} flag(s) need specialist review before routing")

    return RoutingDecision(
        draft_id=draft.draft_id,
        status=status,
        tier=tier.name,
        approver_id=approver.approver_id if approver else None,
        approver_role=tier.approver_role,
        delegated_from=delegated_from,
        specialist_id=specialist.approver_id if specialist else None,
        flags=tuple(flags),
        reasons=tuple(reasons),
    )


def _resolve_specialist(
    prepared_by: str,
    directory: ApproverDirectory,
    policy: ApprovalPolicy,
    today: date,
    reasons: list[str],
) -> tuple[Approver | None, str | None]:
    """Rule 1: the specialist who prepared the quote gives final approval (or their backup)."""
    preparer = directory.get_approver(prepared_by)
    if preparer is None or preparer.role != policy.specialist_role:
        reasons.append(f"prepared_by {prepared_by} is not a known {policy.specialist_role}")
        return None, None
    specialist, delegated_from = resolve_available(preparer, directory, today)
    if specialist is None:
        role = policy.specialist_role
        reasons.append(f"no available {role} in the backup chain of {prepared_by}")
    return specialist, delegated_from


def _resolve_tier_approver(
    tier: ApprovalTier,
    customer: Customer | None,
    directory: ApproverDirectory,
    today: date,
    reasons: list[str],
) -> tuple[Approver | None, str | None]:
    region = None
    if tier.by_customer_region:
        if customer is None:
            reasons.append(f"customer unknown; cannot pick a {tier.approver_role} by region")
            return None, None
        region = customer.region

    candidates = sorted(
        directory.approvers_with_role(tier.approver_role, region),
        key=lambda a: (a.region != region, a.approver_id),  # exact region before ALL
    )
    if not candidates:
        where = f" for region {region}" if region else ""
        reasons.append(f"no {tier.approver_role}{where} in the approver list")
        return None, None

    approver, delegated_from = resolve_available(candidates[0], directory, today)
    if approver is None:
        reasons.append(f"{candidates[0].approver_id} and their backups are all out of office")
    return approver, delegated_from


def _tier_reason(tier: ApprovalTier, quote: PricedQuote) -> str:
    discount = f"{quote.effective_discount * 100:.2f}%"
    total = f"${quote.net_total:,.2f}"
    if tier.is_default:
        return f"tier {tier.name}: effective discount {discount}, net total {total}"
    matched = []
    if (
        tier.effective_discount_above is not None
        and quote.effective_discount > tier.effective_discount_above
    ):
        threshold = (tier.effective_discount_above * 100).normalize()
        matched.append(f"effective discount {discount} > {threshold:f}%")
    if tier.net_total_at_least is not None and quote.net_total >= tier.net_total_at_least:
        matched.append(f"net total {total} >= ${tier.net_total_at_least:,.0f}")
    return f"tier {tier.name}: " + " and ".join(matched)


def approval_steps(decision: RoutingDecision, specialist_role: str) -> tuple[ApprovalStep, ...]:
    """The sign-offs a routed quote needs, in order. Duplicates need none (rule 11).

    1. Specialist review, only when the quote was held with flags (rules 8-10).
    2. The tier approver, unless the tier is specialist only.
    3. Final approval by the specialist, always (rule 1).
    """
    if decision.status is RoutingStatus.DUPLICATE:
        return ()

    specialist_only = decision.approver_role == specialist_role
    planned: list[tuple[ApprovalKind, str | None, str | None, str | None]] = []
    if decision.status is RoutingStatus.NEEDS_SPECIALIST_REVIEW:
        planned.append(
            (ApprovalKind.SPECIALIST_REVIEW, decision.specialist_id, specialist_role, None)
        )
    if not specialist_only:
        planned.append(
            (
                ApprovalKind.APPROVAL,
                decision.approver_id,
                decision.approver_role,
                decision.delegated_from,
            )
        )
    planned.append(
        (
            ApprovalKind.FINAL_APPROVAL,
            decision.specialist_id,
            specialist_role,
            decision.delegated_from if specialist_only else None,
        )
    )
    return tuple(
        ApprovalStep(sequence, kind, approver_id, role, delegated_from)
        for sequence, (kind, approver_id, role, delegated_from) in enumerate(planned, start=1)
    )
