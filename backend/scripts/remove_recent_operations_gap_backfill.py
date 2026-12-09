"""
Removes everything scripts/backfill_recent_operations_gap.py added --
restoring the database to its exact pre-backfill state, INCLUDING the
Inventory/InventoryTransaction side effects that script's real
pos_services/production_services calls produced (unlike
scripts/remove_demo_history.py, which never has to -- see that script's
own docstring for why its source generator never touches inventory at
all). Entirely independent of every other removal script's own manifest
in this directory.

How it stays precise: reads
scripts/recent_operations_gap_backfill_manifest.json, written by
backfill_recent_operations_gap.py the moment it finishes, which records:
  - a primary-key floor for every model it only ever ADDS rows to
    (SalesTransaction, SalesItem, ProductionRecord, IngredientUsage),
  - the dedicated backfill username every row was attributed to,
  - the EXACT InventoryTransaction pks each individual sale/production
    call created (captured by pk-floor immediately around that one
    call -- see that script's own _create_backfill_sale/
    _create_backfill_production docstrings), since neither
    PRODUCTION_CONSUMPTION/PRODUCTION_OUTPUT nor, after cascade-delete,
    SALE_DEDUCTION/PACKAGING_CONSUMPTION rows carry a FK back to the
    record that caused them once that record is gone.

Two independent ways to find the SalesTransaction/ProductionRecord rows
to remove, cross-checked (same pattern as remove_demo_history.py):
  1. Every row attributed to the dedicated backfill account.
  2. Every row of each tracked model with pk > that model's recorded
     floor.
Both should identify exactly the same rows -- if they ever disagree,
something unexpected happened between the backfill run and this
cleanup, so this script reports the mismatch rather than silently
picking one.

Order of operations matters here (unlike remove_demo_history.py):
  1. Reverse every recorded InventoryTransaction's quantity_change on its
     own Inventory row, then delete that InventoryTransaction row --
     done FIRST, while related_sales_item FKs are still intact (that FK
     is SET_NULL on delete, so capturing it only at removal time, after
     the SalesTransaction/SalesItem it points to is already gone, would
     be too late -- this is exactly why the generation script captured
     these pks itself, up front).
  2. Delete the backfill SalesTransaction/ProductionRecord rows (their
     SalesItem/IngredientUsage children cascade).
  3. Delete the dedicated backfill account (safe only now -- both FKs
     are PROTECT, so this fails loudly instead of silently cascading if
     anything above was missed).

Usage (from the backend/ directory, with the venv active):
    python manage.py shell --settings=config.settings.production \\
        -c "from scripts.remove_recent_operations_gap_backfill import run; run()"

Safe to run more than once: with no manifest present, it reports
there's nothing to do and makes no changes.
"""

import json
import os
import sys
from pathlib import Path

import django

if not django.apps.apps.ready:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")
    django.setup()

from django.db import transaction  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.inventory.models import InventoryTransaction  # noqa: E402
from apps.pos.models import SalesTransaction  # noqa: E402
from apps.production.models import ProductionRecord  # noqa: E402

MANIFEST_PATH = Path(__file__).resolve().parent / "recent_operations_gap_backfill_manifest.json"


def _reverse_inventory_transactions(pks):
    """Adds back exactly what each recorded InventoryTransaction
    deducted (or removes exactly what it credited, for a
    PRODUCTION_OUTPUT row) on its own Inventory row, then deletes the
    InventoryTransaction row itself. Does nothing to any InventoryTransaction
    not in this exact, generation-time-captured list."""
    from apps.inventory.models import Inventory

    rows = list(InventoryTransaction.objects.filter(pk__in=pks))
    if len(rows) != len(pks):
        found = {r.pk for r in rows}
        missing = set(pks) - found
        print(
            f"  !! {len(missing)} recorded InventoryTransaction pk(s) no longer exist: "
            f"{sorted(missing)} -- they may have already been removed. Continuing with "
            "what's actually present."
        )

    by_inventory = {}
    for row in rows:
        key = (row.branch_id, row.product_id)
        by_inventory.setdefault(key, []).append(row)

    for (branch_id, product_id), txns in by_inventory.items():
        inventory = Inventory.objects.filter(branch_id=branch_id, product_id=product_id).first()
        if inventory is None:
            print(
                f"  !! No Inventory row for branch={branch_id} product={product_id} -- "
                "cannot reverse its recorded movement(s); skipping."
            )
            continue
        total_delta = sum(t.quantity_change for t in txns)
        inventory.quantity_on_hand -= total_delta
        inventory.save(update_fields=["quantity_on_hand"])

    deleted, _ = InventoryTransaction.objects.filter(pk__in=pks).delete()
    print(f"  Reversed and deleted {deleted} InventoryTransaction row(s).")


def run():
    print("=" * 70)
    print("Removing recent-operations-gap backfill")
    print("=" * 70)

    if not MANIFEST_PATH.exists():
        print(
            f"No manifest found at {MANIFEST_PATH} -- either "
            "backfill_recent_operations_gap was never run, or it has already been "
            "removed. Nothing to do."
        )
        return

    manifest = json.loads(MANIFEST_PATH.read_text())
    pk_floor = manifest["pk_floor"]
    backfill_username = manifest["backfill_username"]
    inventory_txn_pks = manifest.get("inventory_transaction_pks", [])

    sales_by_account = set(
        SalesTransaction.objects.filter(cashier__username=backfill_username).values_list(
            "pk", flat=True
        )
    )
    sales_by_floor = set(
        SalesTransaction.objects.filter(pk__gt=pk_floor["sales_transaction"]).values_list(
            "pk", flat=True
        )
    )
    production_by_account = set(
        ProductionRecord.objects.filter(commissary_staff__username=backfill_username).values_list(
            "pk", flat=True
        )
    )
    production_by_floor = set(
        ProductionRecord.objects.filter(pk__gt=pk_floor["production_record"]).values_list(
            "pk", flat=True
        )
    )

    mismatch = False
    if sales_by_account != sales_by_floor:
        mismatch = True
        print(
            "!! The account and pk-floor methods of identifying backfill SalesTransaction "
            "rows disagree."
        )
        print(f"   By account only: {sorted(sales_by_account - sales_by_floor)}")
        print(f"   By pk floor only: {sorted(sales_by_floor - sales_by_account)}")
    if production_by_account != production_by_floor:
        mismatch = True
        print(
            "!! The account and pk-floor methods of identifying backfill ProductionRecord "
            "rows disagree."
        )
        print(f"   By account only: {sorted(production_by_account - production_by_floor)}")
        print(f"   By pk floor only: {sorted(production_by_floor - production_by_account)}")
    if mismatch:
        print("   Stopping without deleting anything. Investigate before re-running this script.")
        return

    print(
        f"\nFound {len(sales_by_account)} backfill SalesTransaction row(s), "
        f"{len(production_by_account)} backfill ProductionRecord row(s), and "
        f"{len(inventory_txn_pks)} recorded InventoryTransaction row(s) to remove."
    )

    with transaction.atomic():
        print("\nReversing inventory effects...")
        _reverse_inventory_transactions(inventory_txn_pks)

        deleted_sales, _ = SalesTransaction.objects.filter(pk__in=sales_by_account).delete()
        print(f"  Deleted backfill sales transactions (and their line items): {deleted_sales}")

        deleted_production, _ = ProductionRecord.objects.filter(
            pk__in=production_by_account
        ).delete()
        print(
            "  Deleted backfill production records (and their ingredient usage rows): "
            f"{deleted_production}"
        )

        # Safe only now -- ProductionRecord.commissary_staff and
        # SalesTransaction.cashier are both PROTECT foreign keys, so this
        # would fail loudly instead of silently cascading if the backfill
        # account still had any row referencing it.
        deleted_users, _ = User.objects.filter(username=backfill_username).delete()
        print(f"  Deleted the recent-gap-backfill account: {deleted_users}")

    MANIFEST_PATH.unlink()
    print(f"\nRemoved manifest ({MANIFEST_PATH}).")
    print("\n" + "=" * 70)
    print("Backfill removed. Real sales/production data and every Inventory level")
    print("this script didn't itself touch were never altered -- only the exact")
    print("rows and deltas this run's own manifest tracked were reversed.")
    print("=" * 70)


if __name__ == "__main__":
    run()
