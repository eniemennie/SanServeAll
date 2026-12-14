"""
Tests for the generate_model_initialization_worked_example management
command (item #55). Builds a deterministic, known sales series so the
initialization numbers can be asserted exactly, rather than depending on
whatever the shared dev database happens to contain at test time.
"""

import json
from datetime import timedelta

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone

from apps.accounts.models import Branch, Role, User
from apps.inventory.models import Product
from apps.pos.models import SalesItem, SalesTransaction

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
    when = (timezone.now() - timedelta(days=days_ago)).replace(
        hour=12, minute=0, second=0, microsecond=0
    )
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


class TestGenerateModelInitializationWorkedExampleCommand:
    def test_unknown_branch_raises_command_error(self, latte):
        with pytest.raises(CommandError):
            call_command(
                "generate_model_initialization_worked_example",
                branch="Not A Real Branch",
                product=latte.name,
            )

    def test_unknown_product_raises_command_error(self, branch):
        with pytest.raises(CommandError):
            call_command(
                "generate_model_initialization_worked_example",
                branch=branch.name,
                product="Not A Real Product",
            )

    def test_runs_and_prints_a_summary(self, branch, cashier, latte, capsys):
        # 4 full weeks of known, real-code-fitted sales so the last-28-day
        # worked example has real, non-zero activity to initialize from.
        for days_ago in range(1, 29):
            _completed_sale(branch, cashier, latte, quantity=(days_ago % 5) + 1, days_ago=days_ago)

        call_command(
            "generate_model_initialization_worked_example",
            branch=branch.name,
            product=latte.name,
        )
        output = capsys.readouterr().out
        assert "Model initialization worked example complete" in output
        assert branch.name in output
        assert latte.name in output

    def test_worked_example_seasonal_indices_sum_to_zero(self, branch, cashier, latte, tmp_path):
        """The additive-seasonal centering property _initial_components()
        itself guarantees -- verified here end-to-end through the real
        management command, not just the unit-level holt_winters tests."""
        for days_ago in range(1, 29):
            _completed_sale(branch, cashier, latte, quantity=(days_ago % 5) + 1, days_ago=days_ago)

        output_path = tmp_path / "worked_example.json"
        call_command(
            "generate_model_initialization_worked_example",
            branch=branch.name,
            product=latte.name,
            output=str(output_path),
        )
        report = json.loads(output_path.read_text())
        worked = report["worked_example"]
        assert worked["seasonal0_sum_check"] == pytest.approx(0.0, abs=1e-9)
        assert len(worked["values"]) == 28
        assert len(worked["season_1_values"]) == 7
        assert len(worked["season_2_values"]) == 7

    def test_live_pipeline_window_reports_all_zero_when_no_early_sales(
        self, branch, cashier, latte, tmp_path
    ):
        """With sales only in the last 28 days, the live pipeline's
        365-day window's FIRST 14 days (what fit() actually initializes
        from) is genuinely all zero -- the report should say so plainly,
        not hide or paper over it."""
        for days_ago in range(1, 29):
            _completed_sale(branch, cashier, latte, quantity=3, days_ago=days_ago)

        output_path = tmp_path / "worked_example.json"
        call_command(
            "generate_model_initialization_worked_example",
            branch=branch.name,
            product=latte.name,
            output=str(output_path),
        )
        report = json.loads(output_path.read_text())
        live = report["live_pipeline_initialization"]
        assert live["all_zero"] is True
        assert live["level0"] == 0.0
        assert live["trend0"] == 0.0
