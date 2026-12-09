"""
Revision #48 (adviser's final review, Product Name Standardization):
create_product() rejects new duplicate names going forward (case-
insensitively), but existing data may already contain products entered
twice under different capitalization or spacing before that check
existed. This command is the one-off cleanup pass over that existing
data.

Deliberately read-only/reporting, same reasoning as reconcile_inventory:
merging two Product rows means reassigning their Inventory, SalesItem,
InventoryTransaction and Forecast history to one canonical row and
deleting the other, which is a real data decision (which name is
correct? which row's stock numbers are trustworthy?) that shouldn't be
made automatically without an Owner/Admin looking at the specific
products first.

Run manually: `python manage.py find_duplicate_products`.
"""

from django.core.management.base import BaseCommand

from apps.inventory.services import find_duplicate_product_names


class Command(BaseCommand):
    help = (
        "Reports Product rows that share the same name once case and extra whitespace "
        "are ignored, so an Owner/Admin can review and merge them."
    )

    def handle(self, *args, **options):
        duplicate_groups = find_duplicate_product_names()

        if not duplicate_groups:
            self.stdout.write(self.style.SUCCESS("No duplicate product names found."))
            return

        self.stdout.write(
            self.style.ERROR(f"Found {len(duplicate_groups)} duplicate product name group(s):")
        )
        for group in duplicate_groups:
            self.stdout.write(self.style.ERROR(f"  '{group['normalized_name']}':"))
            for product in group["products"]:
                self.stdout.write(f"      - id={product.pk} name={product.name!r}")

        raise SystemExit(1)
