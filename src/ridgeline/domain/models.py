"""Domain models for quotes, quote lines and routing outcomes."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

# --- Reference data (from the read-only reporting export) ---------------------


@dataclass(frozen=True, slots=True)
class Product:
    part_number: str
    description: str
    unit: str
    list_price: Decimal
    status: str
    replaced_by: str | None = None


@dataclass(frozen=True, slots=True)
class Customer:
    customer_id: str
    name: str
    region: str
    pricing_tier: str


@dataclass(frozen=True, slots=True)
class ContractPrice:
    customer_id: str
    part_number: str
    contract_price: Decimal
    valid_from: date
    valid_to: date


@dataclass(frozen=True, slots=True)
class Approver:
    approver_id: str
    name: str
    role: str
    region: str
    backup_approver_id: str | None = None
    out_of_office_from: date | None = None
    out_of_office_to: date | None = None


@dataclass(frozen=True, slots=True)
class ExportMetadata:
    source: str
    exported_at: datetime  # used for the stale-export check (rule 10)
    tables: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class StockReading:
    """One part's stock snapshot from the stock API."""

    part_number: str
    warehouses: Mapping[str, int]
    as_of: datetime  # when the reading was taken; can be stale (rule 10)

    @property
    def total_on_hand(self) -> int:
        return sum(self.warehouses.values())


# --- Draft quotes (from the extraction team) ----------------------------------


@dataclass(frozen=True, slots=True)
class DraftLine:
    line: int
    part_number: str
    description: str
    quantity: int
    unit: str
    extraction_confidence: float

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> DraftLine:
        return cls(
            line=int(raw["line"]),
            part_number=str(raw["part_number"]).strip(),
            description=str(raw.get("description", "")),
            quantity=int(raw["quantity"]),
            unit=str(raw["unit"]),
            extraction_confidence=float(raw["extraction_confidence"]),
        )


@dataclass(frozen=True, slots=True)
class DraftQuote:
    draft_id: str
    rfq_id: str
    customer_id: str
    created_at: datetime
    prepared_by: str
    proposed_discount_pct: Decimal
    lines: tuple[DraftLine, ...]
    note: str | None = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> DraftQuote:
        try:
            created_at = datetime.fromisoformat(raw["created_at"])
            if created_at.tzinfo is None:
                raise ValueError(f"created_at must include a UTC offset: {raw['created_at']}")
            return cls(
                draft_id=str(raw["draft_id"]),
                rfq_id=str(raw["rfq_id"]),
                customer_id=str(raw["customer_id"]),
                created_at=created_at,
                prepared_by=str(raw["prepared_by"]),
                proposed_discount_pct=Decimal(str(raw["proposed_discount_pct"])),
                lines=tuple(DraftLine.from_dict(line) for line in raw["lines"]),
                note=raw.get("note"),
            )
        except KeyError as exc:
            draft_id = raw.get("draft_id", "<unknown>")
            raise ValueError(f"draft {draft_id} is missing field {exc.args[0]!r}") from exc


# --- Flags ---------------------------------------------------------------------


class FlagCode(StrEnum):
    LOW_EXTRACTION_CONFIDENCE = "low_extraction_confidence"  # rule 8
    EXPIRED_CONTRACT_PRICE = "expired_contract_price"  # rule 4
    OUT_OF_STOCK = "out_of_stock"  # rule 9
    NOT_FOUND_IN_STOCK_API = "not_found_in_stock_api"  # rule 9
    STALE_STOCK_READING = "stale_stock_reading"  # rule 10
    STALE_REPORTING_EXPORT = "stale_reporting_export"  # rule 10
    STOCK_UNAVAILABLE = "stock_unavailable"  # stock API failed after retries
    UNKNOWN_PART = "unknown_part"  # part not in the reporting export
    DISCONTINUED_PART = "discontinued_part"
    UNKNOWN_CUSTOMER = "unknown_customer"
    INVALID_QUANTITY = "invalid_quantity"
    INVALID_DISCOUNT = "invalid_discount"


@dataclass(frozen=True, slots=True)
class Flag:
    """Something a specialist must look at before the quote is routed."""

    code: FlagCode
    message: str
    line: int | None = None  # None means the flag is on the whole quote


# --- Pricing -------------------------------------------------------------------


class PriceSource(StrEnum):
    CONTRACT = "contract"
    LIST = "list"


@dataclass(frozen=True, slots=True)
class PricedLine:
    draft_line: DraftLine
    list_price: Decimal
    unit_price: Decimal  # contract or list price, before the proposed discount
    price_source: PriceSource
    net_unit_price: Decimal  # after the proposed discount
    list_total: Decimal
    net_total: Decimal
    flags: tuple[Flag, ...] = ()


@dataclass(frozen=True, slots=True)
class PricedQuote:
    draft: DraftQuote
    lines: tuple[PricedLine, ...]
    list_total: Decimal
    net_total: Decimal
    effective_discount: Decimal  # 1 - net_total / list_total (rule 6)
    flags: tuple[Flag, ...] = ()


# --- Routing -------------------------------------------------------------------


class RoutingStatus(StrEnum):
    PENDING_APPROVAL = "pending_approval"
    NEEDS_SPECIALIST_REVIEW = "needs_specialist_review"
    DUPLICATE = "duplicate"


@dataclass(frozen=True, slots=True)
class RoutingDecision:
    draft_id: str
    status: RoutingStatus
    tier: str | None = None  # approval tier name from config/rules.yaml
    approver_id: str | None = None  # who must approve after specialist review
    approver_role: str | None = None
    delegated_from: str | None = None  # set when the approver is a backup (rule 7)
    specialist_id: str | None = None  # gives final approval on every quote (rule 1)
    duplicate_of: str | None = None  # draft_id of the original (rule 11)
    flags: tuple[Flag, ...] = ()
    reasons: tuple[str, ...] = ()


# --- Approvals -----------------------------------------------------------------


class ApprovalKind(StrEnum):
    SPECIALIST_REVIEW = "specialist_review"  # resolve flags before routing (rules 8-10)
    APPROVAL = "approval"  # regional manager or VP, per the tiers
    FINAL_APPROVAL = "final_approval"  # the specialist signs off every quote (rule 1)


class DecisionStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class ApprovalStep:
    sequence: int
    kind: ApprovalKind
    approver_id: str | None
    approver_role: str | None
    delegated_from: str | None = None
