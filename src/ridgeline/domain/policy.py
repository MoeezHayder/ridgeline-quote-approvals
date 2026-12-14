"""The approval policy as typed, validated values (built from config/rules.yaml)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class PolicyError(ValueError):
    """The rules configuration is missing a value or has an invalid one."""


@dataclass(frozen=True, slots=True)
class ApprovalTier:
    name: str
    approver_role: str
    effective_discount_above: Decimal | None = None
    net_total_at_least: Decimal | None = None
    by_customer_region: bool = False

    @property
    def is_default(self) -> bool:
        return self.effective_discount_above is None and self.net_total_at_least is None


@dataclass(frozen=True, slots=True)
class ApprovalPolicy:
    business_timezone: ZoneInfo
    specialist_role: str
    approval_tiers: tuple[ApprovalTier, ...]
    min_extraction_confidence: float
    max_stock_age: timedelta
    max_export_age: timedelta
    duplicate_window: timedelta

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> ApprovalPolicy:
        checks = _section(raw, "checks")
        duplicates = _section(raw, "duplicates")
        tiers = tuple(_tier(item, i) for i, item in enumerate(_required(raw, "approval_tiers")))
        _validate_tiers(tiers)

        confidence = float(_required(checks, "min_extraction_confidence"))
        if not 0 <= confidence <= 1:
            raise PolicyError("checks.min_extraction_confidence must be between 0 and 1")

        return cls(
            business_timezone=_timezone(_required(raw, "business_timezone")),
            specialist_role=str(_required(raw, "specialist_role")),
            approval_tiers=tiers,
            min_extraction_confidence=confidence,
            max_stock_age=_hours(checks, "max_stock_age_hours"),
            max_export_age=_hours(checks, "max_export_age_hours"),
            duplicate_window=_hours(duplicates, "window_hours"),
        )


def _required(raw: Mapping[str, Any], key: str) -> Any:
    if not isinstance(raw, Mapping) or raw.get(key) is None:
        raise PolicyError(f"missing required rule: {key}")
    return raw[key]


def _section(raw: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    section = _required(raw, key)
    if not isinstance(section, Mapping):
        raise PolicyError(f"{key} must be a mapping")
    return section


def _decimal(value: Any, field: str) -> Decimal:
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:
        raise PolicyError(f"{field} must be a number, got {value!r}") from exc


def _hours(raw: Mapping[str, Any], key: str) -> timedelta:
    hours = _decimal(_required(raw, key), key)
    if hours <= 0:
        raise PolicyError(f"{key} must be greater than 0")
    return timedelta(hours=float(hours))


def _timezone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise PolicyError(f"unknown business_timezone: {name!r}") from exc


def _tier(raw: Mapping[str, Any], index: int) -> ApprovalTier:
    if not isinstance(raw, Mapping):
        raise PolicyError(f"approval_tiers[{index}] must be a mapping")
    discount = raw.get("effective_discount_above")
    total = raw.get("net_total_at_least")
    tier = ApprovalTier(
        name=str(_required(raw, "name")),
        approver_role=str(_required(raw, "approver_role")),
        effective_discount_above=None if discount is None else _decimal(discount, "discount"),
        net_total_at_least=None if total is None else _decimal(total, "net_total_at_least"),
        by_customer_region=bool(raw.get("by_customer_region", False)),
    )
    if tier.effective_discount_above is not None and not 0 <= tier.effective_discount_above <= 1:
        raise PolicyError(f"tier {tier.name}: effective_discount_above must be between 0 and 1")
    if tier.net_total_at_least is not None and tier.net_total_at_least < 0:
        raise PolicyError(f"tier {tier.name}: net_total_at_least must not be negative")
    return tier


def _validate_tiers(tiers: tuple[ApprovalTier, ...]) -> None:
    if not tiers:
        raise PolicyError("approval_tiers must list at least one tier")
    if not tiers[-1].is_default:
        raise PolicyError("the last approval tier must have no conditions (the default)")
    if any(tier.is_default for tier in tiers[:-1]):
        raise PolicyError("only the last approval tier may have no conditions")
    names = [tier.name for tier in tiers]
    if len(names) != len(set(names)):
        raise PolicyError("approval tier names must be unique")
