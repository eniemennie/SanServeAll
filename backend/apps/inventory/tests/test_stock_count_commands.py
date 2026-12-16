"""
Tests for item #102's two stock-count management commands:
export_stock_count_sheet (writes a CSV count sheet from current system
balances) and record_stock_count (reads a filled-in sheet back and
reports the variance against the system's current balances).
"""

import csv
import io

import pytest
from django.core.management import call_command

from apps.accounts.models import Branch
from apps.inventory import services
from apps.inventory.models import Product

pytestmark = pytest.mark.django_db


@pytest.fixture
def branch():
    return Branch.objects.create(name="Lipa City", code="LIPA")


@pytest.fixture
def other_branch():
    return Branch.objects.create(name="Batangas City", code="BATANGAS")


class TestExportStockCountSheet:
    def test_writes_one_row_per_inventory_record_with_blank_count_columns(self, branch, tmp_path):
        product = Product.objects.create(name="Spanish Latte", price="120.00")
        inv = services.get_or_create_inventory_row(branch, product)
        services.adjust_stock(inv, 15)

        output_path = tmp_path / "sheet.csv"
        call_command("export_stock_count_sheet", output=str(output_path))

        with open(output_path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))

        assert len(rows) == 1
        row = rows[0]
        assert row["Branch"] == "Lipa City"
        assert row["Product"] == "Spanish Latte"
        assert row["System Quantity On Hand"] == "15.000"
        assert row["Physical Count"] == ""
        assert row["Notes"] == ""

    def test_branch_filter_limits_the_sheet_to_one_branch(self, branch, other_branch, tmp_path):
        product = Product.objects.create(name="Spanish Latte", price="120.00")
        services.adjust_stock(services.get_or_create_inventory_row(branch, product), 5)
        services.adjust_stock(services.get_or_create_inventory_row(other_branch, product), 7)

        output_path = tmp_path / "sheet.csv"
        call_command("export_stock_count_sheet", branch="LIPA", output=str(output_path))

        with open(output_path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))

        assert len(rows) == 1
        assert rows[0]["Branch"] == "Lipa City"

    def test_unknown_branch_code_raises_a_clear_error(self, branch, tmp_path):
        from django.core.management.base import CommandError

        with pytest.raises(CommandError, match="No branch with code"):
            call_command(
                "export_stock_count_sheet", branch="NOPE", output=str(tmp_path / "sheet.csv")
            )


class TestRecordStockCount:
    def _write_sheet(self, tmp_path, rows):
        path = tmp_path / "filled_sheet.csv"
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "Branch",
                    "Product",
                    "Product Type",
                    "Unit",
                    "System Quantity On Hand",
                    "Physical Count",
                    "Notes",
                ],
            )
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        return path

    def test_reports_no_discrepancies_when_physical_count_matches(self, branch, tmp_path):
        product = Product.objects.create(name="Spanish Latte", price="120.00")
        inv = services.get_or_create_inventory_row(branch, product)
        services.adjust_stock(inv, 10)

        sheet = self._write_sheet(
            tmp_path,
            [
                {
                    "Branch": "Lipa City",
                    "Product": "Spanish Latte",
                    "Product Type": "Finished Good",
                    "Unit": "pc",
                    "System Quantity On Hand": "10.000",
                    "Physical Count": "10",
                    "Notes": "",
                }
            ],
        )

        out = io.StringIO()
        call_command("record_stock_count", input=str(sheet), stdout=out)
        assert "no discrepancies" in out.getvalue().lower()

    def test_reports_a_discrepancy_against_the_current_system_balance(self, branch, tmp_path):
        """The command re-checks the CURRENT balance, not the sheet's own
        'System Quantity On Hand' snapshot -- sales/restocks can happen
        between exporting the sheet and finishing the count."""
        product = Product.objects.create(name="Spanish Latte", price="120.00")
        inv = services.get_or_create_inventory_row(branch, product)
        services.adjust_stock(inv, 10)

        sheet = self._write_sheet(
            tmp_path,
            [
                {
                    "Branch": "Lipa City",
                    "Product": "Spanish Latte",
                    "Product Type": "Finished Good",
                    "Unit": "pc",
                    "System Quantity On Hand": "10.000",  # stale by the time of counting
                    "Physical Count": "7",
                    "Notes": "two short",
                }
            ],
        )
        # A sale happens after the sheet was exported but before the count is recorded.
        services.adjust_stock(inv, -1)  # system now at 9, physical count says 7

        out = io.StringIO()
        with pytest.raises(SystemExit) as exc_info:
            call_command("record_stock_count", input=str(sheet), stdout=out)

        assert exc_info.value.code == 1
        output = out.getvalue()
        assert "1 discrepancy" in output
        assert "Spanish Latte" in output
        assert "Lipa City" in output
        assert "-2.0" in output  # 7 physical - 9 current system = -2

    def test_blank_physical_count_rows_are_skipped_not_treated_as_zero(self, branch, tmp_path):
        product = Product.objects.create(name="Spanish Latte", price="120.00")
        inv = services.get_or_create_inventory_row(branch, product)
        services.adjust_stock(inv, 10)

        sheet = self._write_sheet(
            tmp_path,
            [
                {
                    "Branch": "Lipa City",
                    "Product": "Spanish Latte",
                    "Product Type": "Finished Good",
                    "Unit": "pc",
                    "System Quantity On Hand": "10.000",
                    "Physical Count": "",
                    "Notes": "not counted this round",
                }
            ],
        )

        out = io.StringIO()
        call_command("record_stock_count", input=str(sheet), stdout=out)
        output = out.getvalue()
        assert "no discrepancies" in output.lower()
        assert "1 row(s) had no Physical Count" in output

    def test_row_with_no_matching_inventory_record_is_reported_not_crashed(self, branch, tmp_path):
        sheet = self._write_sheet(
            tmp_path,
            [
                {
                    "Branch": "Lipa City",
                    "Product": "Discontinued Item",
                    "Product Type": "Finished Good",
                    "Unit": "pc",
                    "System Quantity On Hand": "3.000",
                    "Physical Count": "0",
                    "Notes": "",
                }
            ],
        )

        out = io.StringIO()
        call_command("record_stock_count", input=str(sheet), stdout=out)
        output = out.getvalue()
        assert "didn't match any current Inventory record" in output
        assert "Discontinued Item" in output

    def test_missing_input_file_raises_a_clear_error(self):
        from django.core.management.base import CommandError

        with pytest.raises(CommandError, match="No such file"):
            call_command("record_stock_count", input="/nonexistent/path.csv")

    def test_non_numeric_physical_count_raises_a_clear_error(self, branch, tmp_path):
        from django.core.management.base import CommandError

        product = Product.objects.create(name="Spanish Latte", price="120.00")
        services.adjust_stock(services.get_or_create_inventory_row(branch, product), 10)

        sheet = self._write_sheet(
            tmp_path,
            [
                {
                    "Branch": "Lipa City",
                    "Product": "Spanish Latte",
                    "Product Type": "Finished Good",
                    "Unit": "pc",
                    "System Quantity On Hand": "10.000",
                    "Physical Count": "a lot",
                    "Notes": "",
                }
            ],
        )

        with pytest.raises(CommandError, match="non-numeric"):
            call_command("record_stock_count", input=str(sheet))
