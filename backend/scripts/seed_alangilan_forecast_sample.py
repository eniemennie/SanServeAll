"""
Seeds a small, EXPLICITLY SYNTHETIC per-product sales history for
Alangilan -- the one real branch that, before this script, had ZERO
per-product sales data of any kind (items #67/#68, approved 2026-12-14).

THE GAP THIS CLOSES: item #67 ("Forecasting Evaluation Coverage")
requires "representative high-, moderate- and low-volume products
across the three branches." Batangas City and Lipa City already have
~90 days of per-product sales (scripts/seed_sample_operations_data.py),
giving all 113 catalog products enough history to clear
apps.forecasting.ml.data_prep.has_sufficient_history. Alangilan's ONLY
data before this script was the real historical revenue backfill
(apps.core.import_branch_sales_history) -- aggregate daily revenue rows
with no product attached (e.g. "Cafe AM Sales (Imported)", product=None)
-- so apps.forecasting.ml.data_prep.build_daily_sales_series returns an
all-zero series for every product at Alangilan, and no Holt-Winters
series can be built there at all. Confirmed by direct query before
writing this script (0 SalesItem rows with a product FK at Alangilan).

WHY NOT scripts/seed_sample_operations_data.py or
scripts/generate_demo_history.py: both deliberately EXCLUDE Alangilan
(is_kahero_branch=True) -- Alangilan is modeled as KaHero-batch-import,
so simulating live native-POS sales there (complete_sale_payment, local
cashiers ringing up orders) would misrepresent how that branch actually
operates. This script does not touch that exclusion or that reasoning.
Instead, like scripts/generate_demo_history.py's own pre-tracking-era
backfill, it inserts SalesTransaction/SalesItem rows DIRECTLY (bypassing
apps.pos.services entirely) -- there is no "complete_sale_payment at
Alangilan" step to misrepresent, because no row here claims to be a
real point-of-sale event. It is explicitly, auditably synthetic
forecast-evaluation data, nothing more.

WHY NOT scripts/backfill_thin_forecast_pairs.py: that script only tops
up (branch, product) pairs that already have SOME real sales history
(see its own get_branch_product_pairs_with_sales_history-based
`find_under_served_pairs`) -- it has no path for creating a brand new
pair from zero, which is exactly Alangilan's situation for every
product.

WHY A SEPARATE IDENTITY (User.ALANGILAN_FORECAST_SAMPLE_USERNAME) rather
than reusing User.SYNTHETIC_BACKFILL_BOT_USERNAME: both are "forecast-
coverage-only synthetic sales, never meant to be seen anywhere," but
scripts/remove_synthetic_backfill.py identifies its own rows two
independent ways (by bot username, and by pk-floor) and treats any
disagreement between them as a sign something unexpected touched that
account -- reusing the same bot here would make that cross-check fire
every time either script's removal tool ran after the other. A separate
identity keeps the two scripts', and their removal scripts', pk-floor
manifests fully independent, matching this repo's existing convention of
one dedicated identity per generator. See that constant's own comment on
apps.accounts.models.User for the full rationale, and
apps.analytics.services._exclude_forecast_bot_transactions /
_resolve_synthetic_cashier_ids for where it is excluded from every
report/dashboard total exactly like the other forecast bot.

REPRESENTATIVE PRODUCTS -- the "justify the selection" half of item #67.
Fixed to exactly three products, chosen from REAL combined Batangas +
Lipa sales volume (the 90-day window below) ranked into volume terciles:
  - Classic Cashew (Solo)      -- HIGH volume   (top of 113 ranked products)
  - Americano                  -- MODERATE volume (near the tercile midpoint)
  - Caramel Machiatto (Iced)   -- LOW volume    (near the bottom, but not a
                                   near-zero outlier/noise row)
Using the SAME three products at all three branches (Batangas/Lipa
already have real sales history for these three; this script adds
Alangilan's) makes the expanded Table 4-10 rows an apples-to-apples
3-branches x 3-tiers comparison, not nine arbitrarily different SKUs.

VOLUME SCALING -- not an arbitrary guess. Alangilan DOES have real daily
revenue data (the same apps.core.import_branch_sales_history backfill
Batangas/Lipa also received), so this script computes, at run time:

    alangilan_revenue_scale = alangilan_real_avg_daily_revenue /
        average(batangas_real_avg_daily_revenue, lipa_real_avg_daily_revenue)

over the identical window, and multiplies each representative product's
own average(Batangas synthetic avg/day, Lipa synthetic avg/day) by that
scale to get Alangilan's target average daily quantity. Alangilan's real
revenue happens to sit between Lipa's and Batangas's (confirmed at
design time: ~PHP 7,651/day vs Lipa's ~PHP 4,191/day and Batangas's
~PHP 9,816/day in this window) -- so Alangilan's synthetic volume for
these three products is grounded in Alangilan's own real recorded scale,
not copied wholesale from either native branch.

WINDOW: 2026-09-13 through 2026-12-12 inclusive -- the exact same 90-day
window seed_sample_operations_data.py already populated for Batangas/
Lipa, so all three branches' evaluation periods line up exactly (also
serves item #68: this window alone contains far more than one 7-day
span, so several different historical 7-day holdout periods can be
evaluated for all three branches, not just the original Sept 24-30,
2026 window).

WHAT THIS NEVER TOUCHES:
  - Alangilan's real historical-import rows (historical_import_alangilan
    cashier) -- this script only ever INSERTS new rows under its own
    dedicated identity; it never reads, updates, or deletes anything
    attributed to the real import.
  - Inventory / InventoryTransaction -- Alangilan has ZERO Inventory rows
    for any product in this database (confirmed at design time), and
    going through apps.pos.services would both misrepresent this as a
    real POS event (see above) and require inventing stock levels for a
    branch that doesn't track them locally. Same reasoning
    generate_demo_history.py already documents for its own backfill.
  - Any other branch. This script's product/branch/account scope is
    fixed to Alangilan alone, enforced in code (not just by convention),
    with a regression test asserting it.

Idempotency: SKIPS entirely (reporting so) if any of the three
representative products already has a SalesItem row at Alangilan within
the target window -- safe to re-run without duplicating history.

Usage (from the backend/ directory, with the venv active):
    Dry run FIRST (default -- prints exactly what would be created,
    writes nothing):
        python manage.py shell -c \
            "from scripts.seed_alangilan_forecast_sample import run; run()"

    Only after reviewing that output, the real run:
        python manage.py shell -c \
            "from scripts.seed_alangilan_forecast_sample import run; run(dry_run=False)"
"""

import os
import random
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

import django

if not django.apps.apps.ready:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")
    django.setup()

import json  # noqa: E402

from django.db.models import F, Max, Sum  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.accounts.models import Branch, Role, User  # noqa: E402
from apps.forecasting.ml.data_prep import (  # noqa: E402
    build_daily_sales_series,
    has_sufficient_history,
)
from apps.inventory.models import Product  # noqa: E402
from apps.pos.models import SalesItem, SalesTransaction  # noqa: E402

MANIFEST_PATH = Path(__file__).resolve().parent / "alangilan_forecast_sample_manifest.json"

BOT_USERNAME = User.ALANGILAN_FORECAST_SAMPLE_USERNAME
ALANGILAN_BRANCH_CODE = "ALANGILAN"
REFERENCE_BRANCH_CODES = ("BATANGAS", "LIPA")

# The window seed_sample_operations_data.py already populated for
# Batangas/Lipa -- see module docstring. Kept as explicit constants
# (not re-derived from "today") so a re-run always targets the exact
# same historical dates, matching the convention every other
# historical-backfill script in this repo already follows.
WINDOW_START = date(2026, 9, 13)
WINDOW_END = date(2026, 12, 12)  # inclusive

REPRESENTATIVE_PRODUCT_NAMES = {
    "high": "Classic Cashew (Solo)",
    "moderate": "Americano",
    "low": "Caramel Machiatto (Iced)",
}

# Fixed seed -- reproducible which days/quantities get chosen, same
# convention every other generator script in this repo already uses.
random.seed(20261214)


def _max_pk(model):
    return model.objects.aggregate(m=Max("pk"))["m"] or 0


def ensure_bot_user():
    """A single dedicated identity for every row this script creates --
    see the module docstring and the ALANGILAN_FORECAST_SAMPLE_USERNAME
    comment on apps.accounts.models.User for why it is its own identity
    rather than reusing SYNTHETIC_BACKFILL_BOT_USERNAME. Not scoped to
    one branch's User.branch (branch=None, same convention OWNER_ADMIN
    and the other bot/demo identities already use) -- it is attributed
    per-row via SalesTransaction.branch, not via this account's own
    branch field. Never logs in -- unusable password."""
    role, _ = Role.objects.get_or_create(name=Role.OWNER_ADMIN)
    user, created = User.objects.get_or_create(
        username=BOT_USERNAME,
        defaults={
            "first_name": "Alangilan Forecast Sample Bot (forecast-only, not a real staff "
            "account -- see scripts/seed_alangilan_forecast_sample.py)",
            "role": role,
            "branch": None,
            "is_active": True,
        },
    )
    if created:
        user.set_unusable_password()
        user.save()
        print(f"  Created dedicated identity: {BOT_USERNAME}")
    else:
        print(f"  Using existing identity: {BOT_USERNAME}")
    return user


def _window_bounds():
    start = timezone.make_aware(datetime.combine(WINDOW_START, time.min))
    end_exclusive = timezone.make_aware(datetime.combine(WINDOW_END + timedelta(days=1), time.min))
    return start, end_exclusive


def _representative_products():
    products = {}
    for tier, name in REPRESENTATIVE_PRODUCT_NAMES.items():
        try:
            products[tier] = Product.objects.get(name=name, is_active=True)
        except Product.DoesNotExist as exc:
            raise RuntimeError(
                f"Representative product {name!r} (tier={tier!r}) not found or inactive -- "
                "the catalog may have changed since this script's product list was chosen. "
                "Re-pick representative products (see module docstring's methodology) before "
                "re-running."
            ) from exc
    return products


def _real_daily_revenue_avg(branch, start, end_exclusive, days):
    """Real (historical-import) average daily revenue for `branch` over
    the window -- used only to scale Alangilan's synthetic volume
    relative to its own real recorded scale (see module docstring)."""
    items = SalesItem.objects.filter(
        transaction__branch=branch,
        transaction__status=SalesTransaction.Status.COMPLETED,
        transaction__cashier__username__startswith="historical_import_",
        transaction__completed_at__gte=start,
        transaction__completed_at__lt=end_exclusive,
    )
    total_revenue = items.aggregate(t=Sum(F("quantity") * F("unit_price")))["t"] or 0
    return float(total_revenue) / days if days else 0.0


def _alangilan_revenue_scale(start, end_exclusive, days):
    alangilan = Branch.objects.get(code=ALANGILAN_BRANCH_CODE)
    alangilan_avg = _real_daily_revenue_avg(alangilan, start, end_exclusive, days)

    reference_avgs = []
    for code in REFERENCE_BRANCH_CODES:
        branch = Branch.objects.get(code=code)
        reference_avgs.append(_real_daily_revenue_avg(branch, start, end_exclusive, days))
    reference_avg = sum(reference_avgs) / len(reference_avgs) if reference_avgs else 0.0

    if reference_avg <= 0:
        # No real reference revenue to scale against -- fall back to 1.0
        # (use the native branches' own average volume unscaled) rather
        # than divide by zero or fabricate a ratio.
        return 1.0
    return alangilan_avg / reference_avg


def _reference_daily_avg_qty(product, start, end_exclusive, days):
    """average(Batangas synthetic avg/day, Lipa synthetic avg/day) for
    `product` over the window -- the baseline this script scales by
    Alangilan's own real revenue ratio (see module docstring)."""
    per_branch_avgs = []
    for code in REFERENCE_BRANCH_CODES:
        branch = Branch.objects.get(code=code)
        total_qty = (
            SalesItem.objects.filter(
                product=product,
                transaction__branch=branch,
                transaction__status=SalesTransaction.Status.COMPLETED,
                transaction__completed_at__gte=start,
                transaction__completed_at__lt=end_exclusive,
            ).aggregate(t=Sum("quantity"))["t"]
            or 0
        )
        per_branch_avgs.append(total_qty / days if days else 0.0)
    return sum(per_branch_avgs) / len(per_branch_avgs) if per_branch_avgs else 0.0


def _existing_alangilan_rows(products, start, end_exclusive):
    alangilan = Branch.objects.get(code=ALANGILAN_BRANCH_CODE)
    return SalesItem.objects.filter(
        product__in=products.values(),
        transaction__branch=alangilan,
        transaction__completed_at__gte=start,
        transaction__completed_at__lt=end_exclusive,
    ).count()


def _probabilistic_quantity(daily_avg):
    """A fractional daily average (e.g. 0.35 units/day) is handled as a
    probability of exactly one sale that day, not rounded up to "every
    day" or down to "never" -- same convention
    scripts/generate_demo_history.py's own _probabilistic_quantity uses
    for its weekly average. An average of 1 or more is jittered +/-40%
    around itself instead, rounded, minimum 1."""
    if daily_avg <= 0:
        return 0
    if daily_avg < 1:
        return 1 if random.random() < daily_avg else 0
    jittered = daily_avg * random.uniform(0.6, 1.4)
    return max(1, round(jittered))


def _create_synthetic_sale(bot_user, branch, product, quantity, when):
    txn = SalesTransaction.objects.create(
        branch=branch,
        cashier=bot_user,
        status=SalesTransaction.Status.COMPLETED,
        dining_option=SalesTransaction.DiningOption.TAKE_OUT,
        payment_method=SalesTransaction.PaymentMethod.CASH,
    )
    SalesItem.objects.create(
        transaction=txn, product=product, unit_price=product.price, quantity=quantity
    )
    txn.refresh_from_db()
    txn.amount_tendered = txn.grand_total
    txn.save(update_fields=["amount_tendered"])
    # created_at/completed_at are auto_now_add / set at completion time
    # respectively -- both backdated after the fact, same pattern every
    # other historical-backfill script in this repo already follows.
    SalesTransaction.objects.filter(pk=txn.pk).update(created_at=when, completed_at=when)
    return txn


def generate(bot_user, products, daily_targets, dry_run):
    """Shared by both the dry-run preview and the live path (same
    convention as generate_demo_history.py's own generate()), so a dry
    run previews exactly the counts the live run will actually create."""
    alangilan = Branch.objects.get(code=ALANGILAN_BRANCH_CODE)
    created_count = 0
    created_pks = []
    per_product_counts = {tier: 0 for tier in products}

    current = WINDOW_START
    while current <= WINDOW_END:
        is_weekend = current.weekday() >= 4  # Fri=4, Sat=5, Sun=6
        weekend_factor = 1.4 if is_weekend else 1.0

        for tier, product in products.items():
            quantity = _probabilistic_quantity(daily_targets[tier] * weekend_factor)
            if quantity <= 0:
                continue

            if dry_run:
                created_count += 1
                per_product_counts[tier] += 1
                continue

            hour = random.randint(7, 19)
            minute = random.randint(0, 59)
            when = timezone.make_aware(datetime.combine(current, time(hour, minute)))
            txn = _create_synthetic_sale(bot_user, alangilan, product, quantity, when)
            created_count += 1
            per_product_counts[tier] += 1
            created_pks.append(txn.pk)

        current += timedelta(days=1)

    return created_count, per_product_counts, created_pks


def _write_manifest(pk_floor, per_product_counts, created_count):
    manifest = {
        "seeded_at": timezone.now().isoformat(),
        "bot_username": BOT_USERNAME,
        "branch_code": ALANGILAN_BRANCH_CODE,
        "window_start": WINDOW_START.isoformat(),
        "window_end": WINDOW_END.isoformat(),
        "representative_products": {
            tier: name for tier, name in REPRESENTATIVE_PRODUCT_NAMES.items()
        },
        "pk_floor": pk_floor,
        "per_product_counts": per_product_counts,
        "created_count": created_count,
    }
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2))
    print(f"\nWrote removal manifest to {MANIFEST_PATH}.")
    print("Run scripts/remove_alangilan_forecast_sample.py to undo precisely this run later.")


def run(dry_run=True):
    print("=" * 70)
    mode = "DRY RUN -- no writes will be made" if dry_run else "LIVE RUN"
    print(f"Seeding Alangilan forecast-evaluation sample ({mode})")
    print("=" * 70)

    products = _representative_products()
    start, end_exclusive = _window_bounds()
    days = (WINDOW_END - WINDOW_START).days + 1

    existing = _existing_alangilan_rows(products, start, end_exclusive)
    if existing:
        print(
            f"\n{existing} SalesItem row(s) already exist for these representative products "
            "at Alangilan within the target window -- assuming this script already ran. "
            "Nothing to do (safe to ignore, or run scripts/remove_alangilan_forecast_sample.py "
            "first if you want to regenerate)."
        )
        return

    scale = _alangilan_revenue_scale(start, end_exclusive, days)
    print(f"\nAlangilan real-revenue scale vs. Batangas/Lipa average: {scale:.3f}x")

    daily_targets = {}
    for tier, product in products.items():
        reference_avg = _reference_daily_avg_qty(product, start, end_exclusive, days)
        target = reference_avg * scale
        daily_targets[tier] = target
        print(
            f"  {tier:>8}: {product.name!r} -- Batangas/Lipa avg {reference_avg:.3f}/day -> "
            f"Alangilan target {target:.3f}/day"
        )

    real_transactions_before = (
        SalesTransaction.objects.exclude(cashier__username=BOT_USERNAME)
        .filter(status=SalesTransaction.Status.COMPLETED)
        .count()
    )

    pk_floor = {
        "sales_transaction": _max_pk(SalesTransaction),
        "sales_item": _max_pk(SalesItem),
    }

    if dry_run:
        print("\nDRY RUN -- previewing what would be created (no bot account created, no writes):")
        created_count, per_product_counts, _ = generate(None, products, daily_targets, dry_run=True)
        print(f"\n  Would create {created_count} synthetic SalesTransaction/SalesItem row(s):")
        for tier, count in per_product_counts.items():
            print(f"    {tier}: {count} day(s) with a sale, over {days} days in the window")
        print("\n" + "=" * 70)
        print("Dry run complete. No database changes were made.")
        print("Review the above, then call run(dry_run=False) to actually create these rows.")
        print("=" * 70)
        return

    bot_user = ensure_bot_user()
    created_count, per_product_counts, created_pks = generate(
        bot_user, products, daily_targets, dry_run=False
    )
    print(f"\n  Created {created_count} synthetic SalesTransaction/SalesItem row(s):")
    for tier, count in per_product_counts.items():
        print(f"    {tier}: {count} day(s) with a sale, over {days} days in the window")

    real_transactions_after = (
        SalesTransaction.objects.exclude(cashier__username=BOT_USERNAME)
        .filter(status=SalesTransaction.Status.COMPLETED)
        .count()
    )
    print("\nValidation (confirm no real data was touched):")
    print(f"  Real (non-synthetic) completed transactions before: {real_transactions_before}")
    print(f"  Real (non-synthetic) completed transactions after:  {real_transactions_after}")
    if real_transactions_after != real_transactions_before:
        print(
            "  !! MISMATCH -- the real transaction count changed. Stop and investigate before "
            "running anything else; do not run remove_alangilan_forecast_sample.py blindly."
        )
    else:
        print("  OK -- unchanged, exactly as expected.")

    print(
        "\nConfirming each representative product now clears has_sufficient_history "
        "at Alangilan:"
    )
    alangilan = Branch.objects.get(code=ALANGILAN_BRANCH_CODE)
    for tier, product in products.items():
        series = build_daily_sales_series(alangilan, product, days_history=365)
        ok = has_sufficient_history(series)
        print(f"    {tier:>8}: {product.name!r} -- sufficient history: {ok}")

    _write_manifest(pk_floor, per_product_counts, created_count)

    print("\n" + "=" * 70)
    print("Done. All three branches now have per-product sales history for these three")
    print("representative products, over the identical evaluation window.")
    print("=" * 70)


if __name__ == "__main__":
    run()
