"""
Tests for the generate_accuracy_report management command (Revision #58).
Unlike run_load_test/time_pin_verification, this command reads directly
from the ORM (no running server, no network) -- it's a thin CLI wrapper
around apps.forecasting.services.generate_accuracy_report (covered
separately in test_forecasting_core.py), so these tests focus on argument
parsing/validation and output formatting.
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


class TestGenerateAccuracyReportCommand:
    def test_runs_and_prints_a_summary(self, branch, cashier, latte, capsys):
        for days_ago in (30, 20, 10):
            _completed_sale(branch, cashier, latte, quantity=5, days_ago=days_ago)

        call_command(
            "generate_accuracy_report", branch_names=[branch.name], product_names=[latte.name]
        )
        output = capsys.readouterr().out
        assert "Accuracy report complete" in output
        assert branch.name in output
        assert latte.name in output

    def test_writes_json_report_when_output_given(self, branch, cashier, latte, tmp_path):
        for days_ago in (30, 20, 10):
            _completed_sale(branch, cashier, latte, quantity=5, days_ago=days_ago)

        out_file = tmp_path / "report.json"
        call_command(
            "generate_accuracy_report",
            branch_names=[branch.name],
            product_names=[latte.name],
            output=str(out_file),
        )

        data = json.loads(out_file.read_text())
        assert data["holdout_days"] == 7
        assert data["rows"][0]["branch"] == branch.name

    def test_unknown_branch_name_raises(self, latte):
        with pytest.raises(CommandError, match="Unknown branch"):
            call_command("generate_accuracy_report", branch_names=["Nonexistent Branch"])

    def test_unknown_product_name_raises(self, branch):
        with pytest.raises(CommandError, match="Unknown product"):
            call_command("generate_accuracy_report", product_names=["Nonexistent Product"])

    def test_invalid_as_of_format_raises(self, branch, latte):
        with pytest.raises(CommandError, match="YYYY-MM-DD"):
            call_command("generate_accuracy_report", as_of="not-a-date")

    def test_holdout_days_must_be_positive(self, branch, latte):
        with pytest.raises(CommandError, match="holdout-days"):
            call_command("generate_accuracy_report", holdout_days=0)

    def test_explicit_as_of_reproduces_a_specific_window(self, branch, latte, tmp_path):
        """The whole point of the command: an explicit --as-of makes the
        exact same evaluation window's dates reproducible on a later
        run, regardless of whether there's enough history to evaluate."""
        as_of = timezone.now() - timedelta(days=15)

        out_file = tmp_path / "report.json"
        call_command(
            "generate_accuracy_report",
            branch_names=[branch.name],
            product_names=[latte.name],
            as_of=as_of.date().isoformat(),
            output=str(out_file),
        )

        data = json.loads(out_file.read_text())
        expected_end = (
            as_of.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
        ).date()
        assert data["holdout_end_date"] == expected_end.isoformat()
