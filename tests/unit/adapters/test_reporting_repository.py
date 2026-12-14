import shutil
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from ridgeline.adapters.reporting_repository import ReportingDataError, ReportingRepository
from ridgeline.config import PROJECT_ROOT

EXPORT_DIR = PROJECT_ROOT / "data" / "reporting_db"


@pytest.fixture(scope="module")
def repo():
    return ReportingRepository.from_directory(EXPORT_DIR)


@pytest.fixture
def export_copy(tmp_path):
    return shutil.copytree(EXPORT_DIR, tmp_path / "reporting_db")


def test_loads_export_metadata(repo):
    exported_at = repo.metadata.exported_at

    assert exported_at == datetime(2026, 10, 11, 2, 0, tzinfo=timezone(timedelta(hours=-5)))
    assert "products.csv" in repo.metadata.tables


def test_product_prices_are_decimals(repo):
    product = repo.get_product("RL104165")

    assert isinstance(product.list_price, Decimal)
    assert product.status == "active"
    assert product.replaced_by is None


def test_discontinued_product_keeps_its_replacement(repo):
    product = repo.get_product("RL150432")

    assert product.status == "discontinued"
    assert product.replaced_by == "RL120374"


def test_unknown_ids_return_none(repo):
    assert repo.get_product("RL000000") is None
    assert repo.get_customer("C9999") is None
    assert repo.get_approver("X99") is None


def test_customer_region(repo):
    assert repo.get_customer("C1002").region == "West"


def test_contract_prices_include_expired_rows(repo):
    (price,) = repo.contract_prices_for("C1003", "RL171482")

    assert price.contract_price == Decimal("6.89")
    assert price.valid_to == date(2025, 12, 31)


def test_no_contract_price_returns_empty(repo):
    assert repo.contract_prices_for("C1002", "RL104165") == ()


def test_approver_out_of_office_and_backup(repo):
    tom = repo.get_approver("U02")
    dana = repo.get_approver("U05")

    assert tom.out_of_office_from == date(2026, 10, 12)
    assert tom.out_of_office_to == date(2026, 10, 16)
    assert tom.backup_approver_id == "U04"
    assert dana.backup_approver_id is None
    assert dana.out_of_office_from is None


def test_approvers_with_role_filters_by_region(repo):
    west = repo.approvers_with_role("regional_manager", region="West")
    specialists = repo.approvers_with_role("quote_specialist", region="West")

    assert [a.approver_id for a in west] == ["U01"]
    assert {a.approver_id for a in specialists} == {"S01", "S02", "S03"}  # region ALL


def test_missing_file_is_reported(export_copy):
    (export_copy / "customers.csv").unlink()

    with pytest.raises(ReportingDataError, match="customers.csv"):
        ReportingRepository.from_directory(export_copy)


def test_bad_value_names_file_and_row(export_copy):
    path = export_copy / "products.csv"
    lines = path.read_text().splitlines()
    lines[1] = lines[1].replace(",6.10,", ",not-a-price,")
    path.write_text("\n".join(lines) + "\n")

    with pytest.raises(ReportingDataError, match="products.csv row 2"):
        ReportingRepository.from_directory(export_copy)


def test_metadata_without_offset_is_rejected(export_copy):
    (export_copy / "export_metadata.json").write_text('{"exported_at": "2026-10-11T02:00:00"}')

    with pytest.raises(ReportingDataError, match="UTC offset"):
        ReportingRepository.from_directory(export_copy)


def test_loading_does_not_modify_the_export(export_copy):
    before = {p.name: p.read_bytes() for p in export_copy.iterdir()}

    ReportingRepository.from_directory(export_copy)

    assert {p.name: p.read_bytes() for p in export_copy.iterdir()} == before
