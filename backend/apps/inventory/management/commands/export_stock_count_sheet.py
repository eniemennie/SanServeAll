"""
Tracker item #102 (Objective 2 -- Inventory Accuracy): the client needs to
conduct an actual physical stock count per branch and compare it to the
system's recorded balances. That count itself is a real-world field task
this codebase can't perform -- but nothing in the system could even
produce a sheet to count against, or a way to record the result once
counted.

This command exports the "before" half: a CSV count sheet listing every
Inventory row (optionally filtered to one branch), with the system's
current quantity_on_hand and two blank columns -- Physical Count and
Notes -- for someone to fill in by hand while actually counting stock at
a branch. Pair with `record_stock_count` (reads the filled-in sheet back
and reports the variance) once the count is done.
"""

import csv

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import Branch
from apps.inventory.models import Inventory

FIELDNAMES = [
    "Branch",
    "Product",
    "Product Type",
    "Unit",
    "System Quantity On Hand",
    "Physical Count",
    "Notes",
]


class Command(BaseCommand):
    help = (
        "Exports a CSV physical stock count sheet (system balances, with blank "
        "Physical Count / Notes columns to fill in while counting at a branch)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--branch",
            help="Branch code (e.g. BATANGAS) to limit the sheet to one branch. "
            "Omit to include every branch.",
        )
        parser.add_argument(
            "--output",
            default="stock_count_sheet.csv",
            help="Path to write the CSV to (default: stock_count_sheet.csv).",
        )

    def handle(self, *args, **options):
        qs = Inventory.objects.select_related("branch", "product").order_by(
            "branch__name", "product__product_type", "product__name"
        )

        branch_code = options["branch"]
        if branch_code:
            try:
                branch = Branch.objects.get(code=branch_code)
            except Branch.DoesNotExist as exc:
                raise CommandError(
                    f"No branch with code '{branch_code}'. Known codes: "
                    f"{', '.join(Branch.objects.order_by('code').values_list('code', flat=True))}"
                ) from exc
            qs = qs.filter(branch=branch)

        output_path = options["output"]
        row_count = 0
        with open(output_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
            writer.writeheader()
            for inv in qs:
                writer.writerow(
                    {
                        "Branch": inv.branch.name,
                        "Product": inv.product.name,
                        "Product Type": inv.product.get_product_type_display(),
                        "Unit": inv.product.get_unit_of_measure_display(),
                        "System Quantity On Hand": inv.quantity_on_hand,
                        "Physical Count": "",
                        "Notes": "",
                    }
                )
                row_count += 1

        self.stdout.write(self.style.SUCCESS(f"Wrote {row_count} row(s) to {output_path}."))
