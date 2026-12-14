"""
Removes everything scripts/seed_alangilan_forecast_sample.py added --
restoring Alangilan's data to its exact pre-seed state. Entirely
independent of scripts/remove_synthetic_backfill.py and its manifest --
see seed_alangilan_forecast_sample.py's own module docstring for why
this generator uses a separate dedicated identity
(User.ALANGILAN_FORECAST_SAMPLE_USERNAME) rather than reusing
User.SYNTHETIC_BACKFILL_BOT_USERNAME.

How it stays precise: reads
scripts/alangilan_forecast_sample_manifest.json, written by the seed
script the moment it finishes, which records a primary-key floor for
every model the seed script only ever ADDS rows to (SalesTransaction,
SalesItem) and the dedicated bot username every synthetic sale was
placed under.

Two independent ways to find the rows to remove, cross-checked, same
convention as remove_synthetic_backfill.py:
  1. Every SalesTransaction with cashier__username == the manifest's
     bot_username.
  2. Every SalesTransaction with pk > the manifest's recorded floor.
Both should identify exactly the same rows -- if they ever disagree,
this script reports the mismatch rather than silently picking one.

Does NOT touch Inventory or InventoryTransaction: the seed script never
wrote to either (see its own module docstring) -- there is nothing to
restore here.

Usage (from the backend/ directory, with the venv active):
    python manage.py shell -c \
        "from scripts.remove_alangilan_forecast_sample import run; run()"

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
from apps.pos.models import SalesTransaction  # noqa: E402

MANIFEST_PATH = Path(__file__).resolve().parent / "alangilan_forecast_sample_manifest.json"


def run():
    print("=" * 70)
    print("Removing the Alangilan forecast-evaluation sample")
    print("=" * 70)

    if not MANIFEST_PATH.exists():
        print(
            f"No manifest found at {MANIFEST_PATH} -- either the seed script was "
            "never run, or it has already been removed. Nothing to do."
        )
        return

    manifest = json.loads(MANIFEST_PATH.read_text())
    pk_floor = manifest["pk_floor"]
    bot_username = manifest["bot_username"]

    by_bot = set(
        SalesTransaction.objects.filter(cashier__username=bot_username).values_list("pk", flat=True)
    )
    by_floor = set(
        SalesTransaction.objects.filter(pk__gt=pk_floor["sales_transaction"]).values_list(
            "pk", flat=True
        )
    )
    if by_bot != by_floor:
        only_bot = by_bot - by_floor
        only_floor = by_floor - by_bot
        print(
            "!! The bot-account and pk-floor methods of identifying synthetic "
            "transactions disagree -- stopping without deleting anything."
        )
        print(f"   By bot account only: {sorted(only_bot)}")
        print(f"   By pk floor only: {sorted(only_floor)}")
        print("   Investigate before re-running this script.")
        return

    print(f"\nFound {len(by_bot)} synthetic sales transaction(s) to remove (both checks agree).")

    with transaction.atomic():
        deleted_sales, _ = SalesTransaction.objects.filter(pk__in=by_bot).delete()
        print(f"  Deleted synthetic sales transactions (and their line items): {deleted_sales}")

        # Safe only now -- SalesTransaction.cashier is a PROTECT foreign
        # key, so this would fail loudly instead of silently cascading
        # if the bot account still had any transaction referencing it.
        deleted_users, _ = User.objects.filter(username=bot_username).delete()
        print(f"  Deleted the Alangilan-forecast-sample bot account: {deleted_users}")

    MANIFEST_PATH.unlink()
    print(f"\nRemoved manifest ({MANIFEST_PATH}).")
    print("\n" + "=" * 70)
    print("Alangilan forecast-evaluation sample removed. Alangilan's real historical")
    print("revenue data was never touched by either the seed or this removal.")
    print("=" * 70)


if __name__ == "__main__":
    run()
