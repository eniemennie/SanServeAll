"""
Tracker item #102 (Objective 2 -- Inventory Accuracy): the second half of
the physical-stock-count workflow. Reads a CSV filled in from
`export_stock_count_sheet` (Branch, Product columns identify each row;
Physical Count now holds the real number someone counted at the branch)
and compares each physical count to the system's *current*
quantity_on_hand, reporting every discrepancy -- same report style as
the existing `reconcile_inventory` command, which does an equivalent
comparison but against the internal transaction ledger rather than a
real physical count.

Looked up fresh rather than trusting the sheet's own "System Quantity On
Hand" column: time passes between exporting the sheet and finishing a
count, during which real sales/restocks can change the system balance,
so comparing against what the system says *now* is the only honest
comparison -- the sheet's original balance is historical by the time the
count is done.
"""

import csv

from django.core.management.base import BaseCommand, CommandError

from apps.inventory.models import Inventory


class Command(BaseCommand):
    help = (
        "Reads a filled-in stock count sheet (see export_stock_count_sheet) and "
        "reports the variance between each physical count and the system's "
        "current recorded balance."
    )

    def add_arguments(self, parser):
        parser.add_argument("--input", required=True, help="Path to the filled-in CSV.")

    def handle(self, *args, **options):
        input_path = options["input"]
        try:
            f = open(input_path, newline="", encoding="utf-8")
        except FileNotFoundError as exc:
            raise CommandError(f"No such file: {input_path}") from exc

        discrepancies = []
        skipped_blank = 0
        not_found = []

        with f:
            reader = csv.DictReader(f)
            for row in reader:
                physical_raw = (row.get("Physical Count") or "").strip()
                if not physical_raw:
                    # Not every row on a sheet gets counted in one pass --
                    # "representative" items per the tracker note, not
                    # necessarily every single one. A blank Physical Count
                    # means this row wasn't counted this round, not a count
                    # of zero.
                    skipped_blank += 1
                    continue

                branch_name = (row.get("Branch") or "").strip()
                product_name = (row.get("Product") or "").strip()
                try:
                    physical_count = float(physical_raw)
                except ValueError:
                    raise CommandError(
                        f"Row for {product_name!r} @ {branch_name!r} has a non-numeric "
                        f"Physical Count: {physical_raw!r}"
                    )

                inventory = Inventory.objects.filter(
                    branch__name=branch_name, product__name=product_name
                ).first()
                if inventory is None:
                    not_found.append((branch_name, product_name))
                    continue

                current_system_qty = inventory.quantity_on_hand
                difference = physical_count - float(current_system_qty)
                if difference != 0:
                    discrepancies.append(
                        {
                            "branch": branch_name,
                            "product": product_name,
                            "system_qty": current_system_qty,
                            "physical_qty": physical_count,
                            "difference": difference,
                        }
                    )

        if not_found:
            self.stdout.write(
                self.style.WARNING(
                    f"{len(not_found)} row(s) didn't match any current Inventory record "
                    "(branch/product renamed or removed since the sheet was exported):"
                )
            )
            for branch_name, product_name in not_found:
                self.stdout.write(f"  - {product_name!r} @ {branch_name!r}")

        if skipped_blank:
            self.stdout.write(f"{skipped_blank} row(s) had no Physical Count -- skipped.")

        if not discrepancies:
            self.stdout.write(
                self.style.SUCCESS(
                    "Stock count reconciliation: no discrepancies found in the counted rows."
                )
            )
            return

        self.stdout.write(
            self.style.ERROR(
                f"Stock count reconciliation: {len(discrepancies)} discrepancy(ies) found:"
            )
        )
        for entry in discrepancies:
            difference = entry["difference"]
            signed_difference = f"+{difference}" if difference >= 0 else str(difference)
            self.stdout.write(
                self.style.ERROR(
                    f"  - {entry['product']} @ {entry['branch']}: system balance is "
                    f"{entry['system_qty']}, physical count is {entry['physical_qty']} "
                    f"(difference: {signed_difference})"
                )
            )

        raise SystemExit(1)
