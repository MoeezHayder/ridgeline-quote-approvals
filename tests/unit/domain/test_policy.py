from datetime import timedelta
from decimal import Decimal

import pytest
import yaml

from ridgeline.config import PROJECT_ROOT, load_policy
from ridgeline.domain.policy import ApprovalPolicy, PolicyError

RULES_PATH = PROJECT_ROOT / "config" / "rules.yaml"


@pytest.fixture
def raw_rules():
    return yaml.safe_load(RULES_PATH.read_text())


def test_rules_file_matches_the_written_policy():
    policy = load_policy(RULES_PATH)

    assert policy.business_timezone.key == "America/Chicago"
    assert policy.specialist_role == "quote_specialist"
    assert policy.min_extraction_confidence == 0.85
    assert policy.max_stock_age == timedelta(hours=24)
    assert policy.max_export_age == timedelta(hours=36)
    assert policy.duplicate_window == timedelta(hours=24)


def test_approval_tiers_are_ordered_highest_first_with_a_default_last():
    vp, manager, specialist = load_policy(RULES_PATH).approval_tiers

    assert (vp.approver_role, vp.effective_discount_above) == ("vp_sales", Decimal("0.25"))
    assert manager.approver_role == "regional_manager"
    assert manager.by_customer_region is True
    assert manager.effective_discount_above == Decimal("0.15")
    assert manager.net_total_at_least == Decimal("25000")
    assert specialist.is_default
    assert specialist.approver_role == "quote_specialist"


def test_last_tier_must_be_the_default(raw_rules):
    raw_rules["approval_tiers"] = raw_rules["approval_tiers"][:-1]

    with pytest.raises(PolicyError, match="last approval tier"):
        ApprovalPolicy.from_dict(raw_rules)


def test_only_the_last_tier_may_be_unconditional(raw_rules):
    raw_rules["approval_tiers"][0] = {"name": "catch_all", "approver_role": "vp_sales"}

    with pytest.raises(PolicyError, match="only the last"):
        ApprovalPolicy.from_dict(raw_rules)


def test_discount_threshold_must_be_a_fraction(raw_rules):
    raw_rules["approval_tiers"][0]["effective_discount_above"] = 25

    with pytest.raises(PolicyError, match="between 0 and 1"):
        ApprovalPolicy.from_dict(raw_rules)


def test_missing_rule_is_reported_by_name(raw_rules):
    del raw_rules["checks"]["max_stock_age_hours"]

    with pytest.raises(PolicyError, match="max_stock_age_hours"):
        ApprovalPolicy.from_dict(raw_rules)


def test_missing_rules_file_raises_policy_error(tmp_path):
    with pytest.raises(PolicyError, match="not found"):
        load_policy(tmp_path / "missing.yaml")
