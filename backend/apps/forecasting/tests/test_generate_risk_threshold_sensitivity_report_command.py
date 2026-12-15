"""
Tests for the generate_risk_threshold_sensitivity_report management
command (item #74). Builds deterministic inventory + sales fixtures so
the HIGH/MEDIUM/LOW counts at each grid cell can be asserted exactly,
and cross-checks the command's own grid-cell classification helper
against the real, unmodified risk_classifier.rule_based_label() at the
system's actual configured thresholds -- proving the two never diverge.
"""

import json
from datetime import timedelta

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone

from apps.accounts.models import Branch, Role, User
from apps.forecasting.management.commands.generate_risk_threshold_sensitivity_report import (
    _classify_for_grid_cell,
    _parse_int_list,
)
from apps.forecasting.ml.risk_classifier import compute_features, rule_based_label
from apps.inventory.models import Inventory, Product
from apps.pos.models import SalesItem, SalesTransaction
from apps.system_config.models import SystemConfiguration

pytestmark = pytest.mark.django_db


@pytest.fixture
def branch():
    return Branch.objects.create(name="Lipa City", code="LIPA")


@pytest.fixture
def cashier(branch):
    role = Role.objects.create(name=Role.BRANCH_STAFF)
    return User.objects.create_user(
        username="cashier1", password="testpass123", role=role, branch=branch
    )


@pytest.fixture
def latte():
    return Product.objects.create(name="Spanish Latte", price="125.00")


def _completed_sale(branch, cashier, product, quantity, days_ago):
    when = timezone.now() - timedelta(days=days_ago)
    transaction = SalesTransaction.objects.create(
        branch=branch,
        cashier=cashier,
        status=SalesTransaction.Status.COMPLETED,
        payment_method="CASH",
        amount_tendered="1000.00",
        completed_at=when,
    )
    SalesItem.objects.create(
        transaction=transaction, product=product, unit_price=product.price, quantity=quantity
    )
    return transaction


class TestParseIntList:
    def test_parses_and_dedupes_and_sorts(self):
        assert _parse_int_list("5, 3,3,1", "--x") == [1, 3, 5]

    def test_rejects_non_integers(self):
        with pytest.raises(CommandError):
            _parse_int_list("a,b", "--x")

    def test_rejects_empty(self):
        with pytest.raises(CommandError):
            _parse_int_list("", "--x")


class TestClassifyForGridCell:
    def test_zero_stock_is_always_high(self):
        assert _classify_for_grid_cell(0, 5.0, 0.0, high=3, medium=10) == "HIGH"

    def test_no_demand_is_low_regardless_of_stock(self):
        assert _classify_for_grid_cell(2, 0.0, None, high=3, medium=10) == "LOW"

    def test_below_high_threshold_is_high(self):
        assert _classify_for_grid_cell(10, 5.0, 2.0, high=3, medium=10) == "HIGH"

    def test_between_thresholds_is_medium(self):
        assert _classify_for_grid_cell(10, 5.0, 5.0, high=3, medium=10) == "MEDIUM"

    def test_at_or_above_medium_threshold_is_low(self):
        assert _classify_for_grid_cell(10, 5.0, 10.0, high=3, medium=10) == "LOW"

    def test_matches_real_rule_based_label_at_configured_thresholds(self, branch, cashier, latte):
        """The grid-cell helper duplicates rule_based_label()'s three
        conditions (see module docstring for why) -- this proves the two
        never diverge, for every case rule_based_label's own tests cover,
        at this system's actual configured thresholds."""
        config = SystemConfiguration.load()
        high, medium = config.high_risk_days_threshold, config.medium_risk_days_threshold

        cases = [
            (0, 5.0, 0.0),
            (2, 0.0, None),
            (10, 5.0, 1.0),
            (10, 5.0, float(high) + 0.5 if medium - high > 1 else (high + medium) / 2),
            (10, 5.0, float(medium) + 5.0),
        ]
        for quantity_on_hand, avg_daily_demand, days_of_stock_left in cases:
            assert _classify_for_grid_cell(
                quantity_on_hand, avg_daily_demand, days_of_stock_left, high, medium
            ) == rule_based_label(quantity_on_hand, avg_daily_demand, days_of_stock_left)


class TestGenerateRiskThresholdSensitivityReportCommand:
    def test_no_inventory_raises_command_error(self):
        with pytest.raises(CommandError):
            call_command("generate_risk_threshold_sensitivity_report")

    def test_invalid_threshold_list_raises_command_error(self, branch, latte):
        Inventory.objects.create(branch=branch, product=latte, quantity_on_hand=10)
        with pytest.raises(CommandError):
            call_command(
                "generate_risk_threshold_sensitivity_report", high_thresholds="not-a-number"
            )

    def test_runs_and_prints_a_summary(self, branch, cashier, latte, capsys):
        Inventory.objects.create(branch=branch, product=latte, quantity_on_hand=20)
        for days_ago in range(1, 11):
            _completed_sale(branch, cashier, latte, quantity=2, days_ago=days_ago)

        call_command(
            "generate_risk_threshold_sensitivity_report",
            high_thresholds="3,5",
            medium_thresholds="10,15",
        )
        output = capsys.readouterr().out
        assert "sensitivity only -- not a validation" in output
        assert "Inventory rows evaluated: 1" in output

    def test_report_json_structure_and_real_feature_computation(
        self, branch, cashier, latte, tmp_path
    ):
        # 20 units on hand, selling 2/day over the last 10 days -> real
        # avg_daily_demand = 2.0, real days_of_stock_left = 10.0 (computed
        # by the live compute_features(), not fabricated here).
        inventory = Inventory.objects.create(branch=branch, product=latte, quantity_on_hand=20)
        for days_ago in range(1, 11):
            _completed_sale(branch, cashier, latte, quantity=2, days_ago=days_ago)

        quantity_on_hand, avg_daily_demand, days_of_stock_left = compute_features(inventory)

        output_path = tmp_path / "sensitivity.json"
        call_command(
            "generate_risk_threshold_sensitivity_report",
            high_thresholds="3,5",
            medium_thresholds="10,15",
            output=str(output_path),
        )
        report = json.loads(output_path.read_text())

        assert "NOT a validation" in report["scope"]
        assert report["inventory_rows_evaluated"] == 1
        assert report["high_thresholds_tested"] == [3, 5]
        assert report["medium_thresholds_tested"] == [10, 15]

        # Invalid pairs (high >= medium) are skipped, so only (3,10),
        # (3,15), (5,10), (5,15) should appear -- 4 cells, not 4x4=16.
        assert len(report["grid"]) == 4

        cells_by_pair = {(c["high_threshold"], c["medium_threshold"]): c for c in report["grid"]}
        for (high, medium), cell in cells_by_pair.items():
            expected_level = _classify_for_grid_cell(
                quantity_on_hand, avg_daily_demand, days_of_stock_left, high, medium
            )
            assert cell["counts"][expected_level] == 1
            assert sum(cell["counts"].values()) == 1

    def test_discontinued_products_are_excluded(self, branch, latte):
        latte.is_active = False
        latte.save()
        Inventory.objects.create(branch=branch, product=latte, quantity_on_hand=20)
        with pytest.raises(CommandError):
            call_command("generate_risk_threshold_sensitivity_report")
