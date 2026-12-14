"""Read-only access to the nightly reporting export (CSV files)."""

from __future__ import annotations

import csv
import json
import logging
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import MappingProxyType
from typing import Any

from ridgeline.domain.models import Approver, ContractPrice, Customer, ExportMetadata, Product

logger = logging.getLogger(__name__)

PRODUCTS = "products.csv"
CUSTOMERS = "customers.csv"
CONTRACT_PRICES = "contract_prices.csv"
APPROVERS = "approvers.csv"
METADATA = "export_metadata.json"


class ReportingDataError(ValueError):
    """The reporting export is missing a file or a column, or has a value we cannot read."""


class ReportingRepository:
    """In-memory, read-only view of the reporting export.

    Everything is loaded once at construction. There are no write methods: this
    service must never write to the reporting database.
    """

    def __init__(
        self,
        products: Mapping[str, Product],
        customers: Mapping[str, Customer],
        contract_prices: Mapping[tuple[str, str], tuple[ContractPrice, ...]],
        approvers: Mapping[str, Approver],
        metadata: ExportMetadata,
    ) -> None:
        self._products = MappingProxyType(dict(products))
        self._customers = MappingProxyType(dict(customers))
        self._contract_prices = MappingProxyType(dict(contract_prices))
        self._approvers = MappingProxyType(dict(approvers))
        self._metadata = metadata

    @classmethod
    def from_directory(cls, data_dir: Path) -> ReportingRepository:
        products = {p.part_number: p for p in _read_csv(data_dir / PRODUCTS, _product)}
        customers = {c.customer_id: c for c in _read_csv(data_dir / CUSTOMERS, _customer)}
        approvers = {a.approver_id: a for a in _read_csv(data_dir / APPROVERS, _approver)}

        contracts: defaultdict[tuple[str, str], list[ContractPrice]] = defaultdict(list)
        for price in _read_csv(data_dir / CONTRACT_PRICES, _contract_price):
            contracts[(price.customer_id, price.part_number)].append(price)

        repo = cls(
            products=products,
            customers=customers,
            contract_prices={key: tuple(rows) for key, rows in contracts.items()},
            approvers=approvers,
            metadata=_read_metadata(data_dir / METADATA),
        )
        logger.info(
            "Loaded reporting export from %s: %d products, %d customers, "
            "%d contract prices, %d approvers (exported_at %s)",
            data_dir,
            len(products),
            len(customers),
            sum(len(rows) for rows in contracts.values()),
            len(approvers),
            repo.metadata.exported_at.isoformat(),
        )
        return repo

    @property
    def metadata(self) -> ExportMetadata:
        return self._metadata

    def get_product(self, part_number: str) -> Product | None:
        return self._products.get(part_number)

    def get_customer(self, customer_id: str) -> Customer | None:
        return self._customers.get(customer_id)

    def get_approver(self, approver_id: str) -> Approver | None:
        return self._approvers.get(approver_id)

    def contract_prices_for(self, customer_id: str, part_number: str) -> tuple[ContractPrice, ...]:
        """Every contract price row for this customer and part, valid or not."""
        return self._contract_prices.get((customer_id, part_number), ())

    def approvers_with_role(self, role: str, region: str | None = None) -> tuple[Approver, ...]:
        """Approvers with this role; with region, only those covering it (or ALL regions)."""
        return tuple(
            approver
            for approver in self._approvers.values()
            if approver.role == role and (region is None or approver.region in (region, "ALL"))
        )


# --- Parsing -------------------------------------------------------------------


def _read_csv[T](path: Path, parse: Callable[[dict[str, str]], T]) -> Iterator[T]:
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            for row_number, row in enumerate(reader, start=2):  # row 1 is the header
                try:
                    if None in row:  # more values than header columns
                        raise ValueError("row has more values than the header")
                    yield parse({k.strip(): (v or "").strip() for k, v in row.items()})
                except (KeyError, ValueError, InvalidOperation) as exc:
                    raise ReportingDataError(f"{path.name} row {row_number}: {exc!r}") from exc
    except FileNotFoundError as exc:
        raise ReportingDataError(f"reporting export file not found: {path}") from exc


def _read_metadata(path: Path) -> ExportMetadata:
    try:
        raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        exported_at = datetime.fromisoformat(raw["exported_at"])
    except FileNotFoundError as exc:
        raise ReportingDataError(f"reporting export file not found: {path}") from exc
    except (KeyError, ValueError) as exc:
        raise ReportingDataError(f"{path.name}: {exc!r}") from exc
    if exported_at.tzinfo is None:
        raise ReportingDataError(f"{path.name}: exported_at must include a UTC offset")
    return ExportMetadata(
        source=str(raw.get("source", "")),
        exported_at=exported_at,
        tables=tuple(raw.get("tables", ())),
    )


def _optional(value: str) -> str | None:
    return value or None


def _optional_date(value: str) -> date | None:
    return date.fromisoformat(value) if value else None


def _product(row: dict[str, str]) -> Product:
    return Product(
        part_number=row["part_number"],
        description=row["description"],
        unit=row["unit"],
        list_price=Decimal(row["list_price"]),
        status=row["status"],
        replaced_by=_optional(row.get("replaced_by", "")),
    )


def _customer(row: dict[str, str]) -> Customer:
    return Customer(
        customer_id=row["customer_id"],
        name=row["name"],
        region=row["region"],
        pricing_tier=row["pricing_tier"],
    )


def _contract_price(row: dict[str, str]) -> ContractPrice:
    return ContractPrice(
        customer_id=row["customer_id"],
        part_number=row["part_number"],
        contract_price=Decimal(row["contract_price"]),
        valid_from=date.fromisoformat(row["valid_from"]),
        valid_to=date.fromisoformat(row["valid_to"]),
    )


def _approver(row: dict[str, str]) -> Approver:
    return Approver(
        approver_id=row["approver_id"],
        name=row["name"],
        role=row["role"],
        region=row["region"],
        backup_approver_id=_optional(row.get("backup_approver_id", "")),
        out_of_office_from=_optional_date(row.get("out_of_office_from", "")),
        out_of_office_to=_optional_date(row.get("out_of_office_to", "")),
    )
