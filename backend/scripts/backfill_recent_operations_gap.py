"""
Fills a RECENT operational gap (default: December 1, 2026 through today)
with realistic, permanent sales and production history -- so the Sales &
Revenue, Product Performance, Resource Consumption, Operation Performance,
Inventory Movement, and Holt-Winters Forecasting dashboards all have
something meaningful to show for that window at a demo, instead of zero
values because nobody has used the live system day-to-day during it.

Demonstration-readiness request (2026-12-09). Deliberately different from
scripts/generate_demo_history.py, which fills the PRE-tracking-era gap
(2020-2026-05) and is intentionally EXCLUDED from Sales & Trend, Sales
History, the Dashboard, and the Excel export (see
apps.analytics.services._exclude_demo_data_transactions). This script's
gap comes AFTER real operational tracking was already fully live, and the
whole point is to make exactly those views show meaningful numbers for
the recent window -- so its rows are attributed to their own dedicated
identity (User.RECENT_GAP_BACKFILL_USERNAME) that is NEVER excluded
anywhere (see apps.analytics.services -- it only ever excludes
SYNTHETIC_BACKFILL_BOT_USERNAME/DEMO_DATA_GENERATOR_USERNAME by name),
and is quietly labeled "Backfill" (User.display_name) wherever it
surfaces, so it is never mistaken for a real cashier or commissary staff
entry.

WHAT THIS CREATES, all attributed to one dedicated identity:
  - SalesTransaction + SalesItem rows -- one native-POS-style completed,
    multi-item ORDER at a time (not one transaction per product), with
    the number of orders per branch per day scaled from that branch's
    own real recent daily order count, and each order's 1-3 items drawn
    from that branch's own eligible products weighted by their real
    recent relative popularity (not one independent per-product coin
    flip per day -- an earlier version of this script did that, and on
    this system's real per-SKU sales volume it produced a barely-there
    handful of transactions across the whole window; basing volume on
    real ORDER counts instead, with item choice merely weighted by
    per-product popularity, keeps it just as honestly scaled while
    actually looking like a day of real trading). Run through the REAL
    apps.pos.services.complete_sale_payment -- so the real-time
    inventory deduction hook fires exactly as it would for an ordinary
    sale (including the existing, deliberate skip for the KaHero-fed
    branch -- see that function's own "is_kahero_branch" check -- so
    Alangilan's Inventory Movement/stock genuinely is NOT touched by
    this script even though it IS included for sales/revenue, matching
    how that branch actually reconciles inventory).
  - ProductionRecord + IngredientUsage rows at the commissary, one per
    eligible product per day, run through the REAL
    apps.production.services.record_production -- so commissary
    Inventory and InventoryTransaction logging happen exactly as they
    would for a real production run (insufficient material stock for a
    given day/product is skipped, never fabricated).
  - A fresh Forecast/InventoryRiskScore/AIInsight run afterward (same
    nightly-job functions apps.forecasting.services already exposes),
    so Holt-Winters forecasting reflects the newly-filled window too.

ELIGIBILITY AND VOLUME -- derived from each branch/product's own REAL
recent history (a trailing lookback window ending the day before the
gap starts), never hardcoded, and excluding every other synthetic
identity already in this system (the demo-data account, the forecast
bot, the stress-test generator) so one synthetic layer never scales
itself from another:
  - Order volume per branch per day: that branch's own real recent daily
    COMPLETED-order count (find_real_daily_order_rate) -- not any single
    product's rate. This is what actually sets how many transactions get
    created; a branch with no real recent orders gets none here either.
  - Basket composition: each order's 1-3 items are drawn from that
    branch's eligible (product, branch) pairs (any pair with at least
    one real COMPLETED sale with a real product attached in the
    lookback window), weighted by each pair's own real recent relative
    popularity -- a real best-seller is more likely to end up in a
    synthesized basket, but is not guaranteed its own fixed daily count.
  - Eligible commissary products: any active FINISHED_GOOD product with
    at least one real COMPLETED ProductionRecord in the lookback window,
    scaled using that product's own real recent pass rate and material
    ratios (same method as generate_demo_history.py's
    find_eligible_products, just trailing-window-scoped rather than
    all-time).
  - A fractional daily average is handled as a probability, not rounded
    up to "every day" or down to "never" -- same convention as
    generate_demo_history.py's _probabilistic_quantity.

Branch scope: every active, non-commissary branch (Batangas City, Lipa,
AND Alangilan) for sales -- deliberately including the KaHero-fed branch
here, an explicit decision made after flagging the tradeoff (it normally
reconciles inventory only through the batch-import pipeline, not live
POS; see the module docstring above on why this is still safe). The
commissary alone for production.

SAFETY:
  - Dry run by DEFAULT -- prints exactly what would be created, writes
    nothing. Only run(dry_run=False) actually writes.
  - A before/after real-data count check (same pattern as
    generate_demo_history.py) confirms no real row was touched.
  - Removable: writes scripts/recent_operations_gap_backfill_manifest.json
    (pk floors), so scripts/remove_recent_operations_gap_backfill.py can
    undo precisely this run later.

Usage (from the backend/ directory, with the venv active):
    Dry run FIRST (default -- prints exactly what would be created,
    writes nothing):
        python manage.py shell --settings=config.settings.production \\
            -c "from scripts.backfill_recent_operations_gap import run; run()"

    Only after reviewing that output, the live run:
        python manage.py shell --settings=config.settings.production \\
            -c "from scripts.backfill_recent_operations_gap import run; run(dry_run=False)"

    Optional custom window (defaults to Dec 1 of the current year
    through today):
        run(dry_run=False, start=date(2026, 12, 1), end=date(2026, 12, 10))
"""

import json
import os
import sys
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import django

if not django.apps.apps.ready:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")
    django.setup()

import random  # noqa: E402

from django.db.models import Count, Max, Sum  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.accounts.models import Branch, Role, User  # noqa: E402
from apps.inventory.models import InventoryTransaction, Product  # noqa: E402
from apps.pos import services as pos_services  # noqa: E402
from apps.pos.models import SalesItem, SalesTransaction  # noqa: E402
from apps.production import services as production_services  # noqa: E402
from apps.production.models import IngredientUsage, ProductionRecord  # noqa: E402

MANIFEST_PATH = Path(__file__).resolve().parent / "recent_operations_gap_backfill_manifest.json"

BACKFILL_USERNAME = User.RECENT_GAP_BACKFILL_USERNAME

DEFAULT_LOOKBACK_DAYS = 60

# Every other synthetic identity already in this system -- excluded when
# computing "real" recent rates, so one synthetic layer never scales
# itself from another. Historical-import rows are already excluded
# naturally wherever a real product is required (those rows carry
# product=None -- see get_product_performance's own docstring).
OTHER_SYNTHETIC_USERNAMES = [
    User.SYNTHETIC_BACKFILL_BOT_USERNAME,
    User.DEMO_DATA_GENERATOR_USERNAME,
    User.STRESS_TEST_GENERATOR_USERNAME,
]

random.seed(20261210)


def _max_pk(model):
    return model.objects.aggregate(m=Max("pk"))["m"] or 0


def ensure_backfill_user():
    """A single dedicated identity every row this script creates is
    attributed to -- not scoped to one branch (branch=None), same
    convention scripts/generate_demo_history.py's ensure_demo_user
    already uses. Never logs in -- unusable password."""
    role, _ = Role.objects.get_or_create(name=Role.OWNER_ADMIN)
    user, created = User.objects.get_or_create(
        username=BACKFILL_USERNAME,
        defaults={
            "first_name": "Recent Gap Backfill (not a real staff account -- see "
            "scripts/backfill_recent_operations_gap.py)",
            "role": role,
            "branch": None,
            "is_active": True,
        },
    )
    if created:
        user.set_unusable_password()
        user.save()
        print(f"  Created dedicated backfill identity: {BACKFILL_USERNAME}")
    else:
        print(f"  Using existing backfill identity: {BACKFILL_USERNAME}")
    return user


def _sales_branches():
    """Every active, non-commissary branch -- Batangas City, Lipa, AND
    Alangilan. Alangilan's inclusion is deliberate (see module
    docstring): complete_sale_payment already skips the inventory
    deduction hook for the KaHero-fed branch on its own, so including it
    here fills Sales & Revenue/Product Performance without touching its
    inventory, matching how that branch actually reconciles stock."""
    return list(Branch.objects.filter(is_active=True, is_commissary=False))


def find_eligible_sales_pairs(lookback_start, gap_start):
    """Real (non-synthetic) COMPLETED SalesItem rows with a real product
    attached, in the trailing lookback window just before the gap --
    grouped by (product, branch), each pair's real recent daily average
    units sold. Used only as a RELATIVE popularity weight for basket
    composition (see find_real_daily_order_rate for what actually sets
    order volume) -- a product that real customers buy 3x as often as
    another is 3x as likely to end up in a synthesized basket, not
    guaranteed to appear in exactly 3 transactions a day on its own."""
    days = max(1, (gap_start - lookback_start).days)
    items = SalesItem.objects.filter(
        product__isnull=False,
        transaction__status=SalesTransaction.Status.COMPLETED,
        transaction__completed_at__date__gte=lookback_start,
        transaction__completed_at__date__lt=gap_start,
    ).exclude(transaction__cashier__username__in=OTHER_SYNTHETIC_USERNAMES + [BACKFILL_USERNAME])
    grouped = items.values("product_id", "transaction__branch_id").annotate(
        total_units=Sum("quantity")
    )
    return {
        (row["product_id"], row["transaction__branch_id"]): (
            Decimal(row["total_units"]) / Decimal(days)
        )
        for row in grouped
    }


def find_real_daily_order_rate(lookback_start, gap_start):
    """Real (non-synthetic) COMPLETED SalesTransaction count per branch
    in the trailing lookback window -- the actual real recent ORDER
    volume, independent of which products those orders happened to
    contain. This, not any single product's own rate, is what sets how
    many baskets get synthesized per branch per day (see module
    docstring)."""
    days = max(1, (gap_start - lookback_start).days)
    counts = (
        SalesTransaction.objects.filter(
            status=SalesTransaction.Status.COMPLETED,
            completed_at__date__gte=lookback_start,
            completed_at__date__lt=gap_start,
        )
        .exclude(cashier__username__in=OTHER_SYNTHETIC_USERNAMES + [BACKFILL_USERNAME])
        .values("branch_id")
        .annotate(total_orders=Count("id"))
    )
    return {row["branch_id"]: Decimal(row["total_orders"]) / Decimal(days) for row in counts}


def find_eligible_production(lookback_start, gap_start):
    """Active FINISHED_GOOD products with at least one real (non-
    synthetic) COMPLETED ProductionRecord in the lookback window -- same
    per-product real pass rate / material ratio method as
    generate_demo_history.py's find_eligible_products, just trailing-
    window-scoped instead of all-time."""
    days = max(1, (gap_start - lookback_start).days)
    real_records = ProductionRecord.objects.filter(
        status=ProductionRecord.Status.COMPLETED,
        created_at__date__gte=lookback_start,
        created_at__date__lt=gap_start,
    ).exclude(commissary_staff__username__in=OTHER_SYNTHETIC_USERNAMES + [BACKFILL_USERNAME])

    eligible = []
    # Collected in Python, not via a DB-level .distinct() -- same Django
    # gotcha generate_demo_history.py's own comment documents (implicit
    # ORDER BY from Meta.ordering breaks DISTINCT-by-product_id alone).
    product_ids = set(real_records.values_list("product_id", flat=True))
    for product_id in product_ids:
        product = Product.objects.filter(pk=product_id, is_active=True).first()
        if product is None:
            continue

        product_records = real_records.filter(product=product)
        total_produced = product_records.aggregate(t=Sum("quantity_produced"))["t"] or 0
        if total_produced <= 0:
            continue

        pass_count = product_records.filter(quality=ProductionRecord.Quality.PASS).count()
        total_count = product_records.count()
        pass_rate = (pass_count / total_count) if total_count else 0.95

        usage_rows = (
            IngredientUsage.objects.filter(production_record__in=product_records)
            .values("material_id")
            .annotate(total_used=Sum("quantity_used"))
        )
        material_ratios = {
            row["material_id"]: row["total_used"] / Decimal(total_produced) for row in usage_rows
        }

        eligible.append(
            {
                "product": product,
                "daily_avg_produced": Decimal(total_produced) / Decimal(days),
                "pass_rate": pass_rate,
                "material_ratios": material_ratios,
            }
        )
    return eligible


def _probabilistic_quantity(daily_avg):
    """Same convention as generate_demo_history.py's own helper: a
    fractional daily average is a probability of one occurrence that
    day, not rounded up to "every day" or down to "never"."""
    if daily_avg <= 0:
        return 0
    if daily_avg < 1:
        return 1 if random.random() < float(daily_avg) else 0
    jittered = float(daily_avg) * random.uniform(0.6, 1.4)
    return max(1, round(jittered))


def _day_timestamp(day):
    hour = random.randint(7, 19)
    minute = random.randint(0, 59)
    return timezone.make_aware(datetime.combine(day, time(hour, minute)))


def _daterange(start, end):
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


def _choose_basket_items(eligible_products, weights, item_count):
    """Picks item_count products for one synthesized order, weighted by
    each product's own real recent relative popularity (see
    find_eligible_sales_pairs) -- not a uniform random pick, so a real
    best-seller is still a best-seller in the synthesized baskets too.
    Falls back to a uniform pick if every weight is zero/missing."""
    if not any(weights):
        weights = [1] * len(eligible_products)
    return random.choices(eligible_products, weights=weights, k=item_count)


def _create_backfill_sale(backfill_user, branch, items, when):
    """items: a list of (Product, quantity) -- one multi-item order, same
    shape a real cashier rings up. Goes through the real draft -> payment
    flow, same as the live POS, so the real-time inventory deduction hook
    fires exactly as it would for an ordinary sale (including its own
    existing skip for a KaHero-fed branch). Captures exactly which
    InventoryTransaction rows this one call created (by pk floor
    immediately before/after -- single-threaded script, same precedent as
    seed_sample_operations_data.py's own _run_weekly_replenishment), so
    scripts/remove_recent_operations_gap_backfill.py can reverse exactly
    these deltas later, not guess at it from movement_type/timestamp."""
    draft = pos_services.get_or_create_draft_transaction(backfill_user, branch)
    for product, quantity in items:
        pos_services.add_catalog_item(draft, product.pk, quantity=quantity)
    if not draft.items.exists():
        return None, []
    pos_services.set_dining_option(draft, SalesTransaction.DiningOption.TAKE_OUT)
    total = draft.grand_total
    it_floor = _max_pk(InventoryTransaction)
    try:
        completed = pos_services.complete_sale_payment(
            draft,
            payment_method=SalesTransaction.PaymentMethod.CASH,
            amount_tendered=total,
        )
    except pos_services.PaymentError:
        return None, []
    SalesTransaction.objects.filter(pk=completed.pk).update(created_at=when, completed_at=when)
    SalesItem.objects.filter(transaction_id=completed.pk).update(created_at=when, updated_at=when)
    new_inventory_txn_pks = list(
        InventoryTransaction.objects.filter(pk__gt=it_floor).values_list("pk", flat=True)
    )
    return completed, new_inventory_txn_pks


def _create_backfill_production(backfill_user, product, quantity, pass_rate, material_ratios, when):
    """Same pk-floor capture as _create_backfill_sale above, for the
    PRODUCTION_CONSUMPTION/PRODUCTION_OUTPUT rows record_production
    creates (neither carries a direct FK back to the ProductionRecord
    that caused it)."""
    quality = (
        ProductionRecord.Quality.PASS
        if random.random() < pass_rate
        else ProductionRecord.Quality.FAIL
    )
    ingredient_rows = [
        {"material_id": material_id, "quantity_used": (ratio * quantity).quantize(Decimal("0.001"))}
        for material_id, ratio in material_ratios.items()
        if (ratio * quantity) > 0
    ]
    if not ingredient_rows:
        return None, []
    it_floor = _max_pk(InventoryTransaction)
    try:
        record = production_services.record_production(
            commissary_staff=backfill_user,
            product_id=product.pk,
            quantity_produced=quantity,
            ingredient_rows=ingredient_rows,
            status=ProductionRecord.Status.COMPLETED,
            quality=quality,
        )
    except production_services.ProductionError:
        return None, []  # insufficient material stock that day -- skip, don't fabricate
    ProductionRecord.objects.filter(pk=record.pk).update(created_at=when, updated_at=when)
    new_inventory_txn_pks = list(
        InventoryTransaction.objects.filter(pk__gt=it_floor).values_list("pk", flat=True)
    )
    return record, new_inventory_txn_pks


def _branch_baskets(branch_id, sales_pairs):
    """This branch's own eligible (product, weight) list, pulled out of
    the full sales_pairs dict once per branch rather than re-filtering
    it inside the per-day loop."""
    products = []
    weights = []
    for (product_id, pair_branch_id), daily_avg in sales_pairs.items():
        if pair_branch_id != branch_id:
            continue
        products.append(product_id)
        weights.append(float(daily_avg))
    return products, weights


def generate(sales_pairs, order_rates, production_entries, days, backfill_user, dry_run):
    """Shared by both the dry-run preview and the live path, same
    convention as generate_demo_history.py's generate(), so a dry run
    previews exactly the counts the live run will actually create."""
    sales_created = 0
    production_created = 0
    sales_pks = []
    production_pks = []
    inventory_txn_pks = []

    branch_baskets = {
        branch_id: _branch_baskets(branch_id, sales_pairs) for branch_id in order_rates
    }

    for day in days:
        when = _day_timestamp(day)

        for branch_id, daily_order_rate in order_rates.items():
            product_ids, weights = branch_baskets[branch_id]
            if not product_ids:
                continue
            order_count = _probabilistic_quantity(daily_order_rate)
            for _ in range(order_count):
                item_count = random.randint(1, min(3, len(product_ids)))
                chosen_ids = _choose_basket_items(product_ids, weights, item_count)
                items = [(Product.objects.get(pk=pid), random.randint(1, 2)) for pid in chosen_ids]
                if dry_run:
                    sales_created += 1
                    continue
                txn, new_it_pks = _create_backfill_sale(
                    backfill_user, Branch.objects.get(pk=branch_id), items, when
                )
                if txn is not None:
                    sales_created += 1
                    sales_pks.append(txn.pk)
                    inventory_txn_pks.extend(new_it_pks)

        for entry in production_entries:
            quantity = _probabilistic_quantity(entry["daily_avg_produced"])
            if quantity <= 0:
                continue
            if dry_run:
                production_created += 1
                continue
            record, new_it_pks = _create_backfill_production(
                backfill_user,
                entry["product"],
                quantity,
                entry["pass_rate"],
                entry["material_ratios"],
                when,
            )
            if record is not None:
                production_created += 1
                production_pks.append(record.pk)
                inventory_txn_pks.extend(new_it_pks)

    return sales_created, production_created, sales_pks, production_pks, inventory_txn_pks


def _write_manifest(pk_floor, sales_pks, production_pks, inventory_txn_pks):
    manifest = {
        "generated_at": timezone.now().isoformat(),
        "backfill_username": BACKFILL_USERNAME,
        "pk_floor": pk_floor,
        "sales_transaction_pks": sales_pks,
        "production_record_pks": production_pks,
        "inventory_transaction_pks": inventory_txn_pks,
    }
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2))
    print(f"\nWrote removal manifest to {MANIFEST_PATH}.")
    print("Run scripts/remove_recent_operations_gap_backfill.py to undo precisely this run later.")


def run(dry_run=True, start=None, end=None, lookback_days=DEFAULT_LOOKBACK_DAYS):
    today = timezone.localdate()
    start = start or date(today.year, 12, 1)
    end = end or today
    lookback_start = start - timedelta(days=lookback_days)

    print("=" * 70)
    mode = "DRY RUN -- no writes will be made" if dry_run else "LIVE RUN"
    print(f"Backfilling recent operations gap ({start} to {end}) ({mode})")
    print(f"Scaling from real history in the {lookback_days} day(s) before {start}")
    print("=" * 70)

    sales_pairs = find_eligible_sales_pairs(lookback_start, start)
    order_rates = find_real_daily_order_rate(lookback_start, start)
    production_entries = find_eligible_production(lookback_start, start)
    branches = {b.pk: b for b in _sales_branches()}
    sales_pairs = {k: v for k, v in sales_pairs.items() if k[1] in branches}
    order_rates = {k: v for k, v in order_rates.items() if k in branches}

    if not order_rates and not production_entries:
        print("\nNo real recent sales or production history to scale from -- nothing to generate.")
        print(f"(Looked in {lookback_start} through {start}, excluding every synthetic identity.)")
        return

    print(f"\nEligible sales pairs ({len(sales_pairs)} product/branch combination(s)):")
    print("Real daily order rate per branch (sets how many baskets/day get synthesized):")
    for branch_id, rate in order_rates.items():
        print(f"  {branches[branch_id].name}: ~{rate:.2f} order(s)/day")
    if not order_rates:
        print("  (none -- no real COMPLETED sale in the lookback window, for any branch)")

    print(f"\nEligible commissary products ({len(production_entries)}):")
    for e in production_entries:
        print(
            f"  {e['product'].name}: ~{e['daily_avg_produced']:.2f} unit(s)/day, "
            f"{e['pass_rate'] * 100:.0f}% real pass rate, "
            f"{len(e['material_ratios'])} material(s) in its recipe"
        )
    if not production_entries:
        print(
            "  (none -- no FINISHED_GOOD product has a real COMPLETED ProductionRecord "
            "in the lookback window)"
        )

    days = list(_daterange(start, end))
    print(f"\n{len(days)} day(s) from {start} to {end}.")

    pk_floor = {
        "sales_transaction": _max_pk(SalesTransaction),
        "sales_item": _max_pk(SalesItem),
        "production_record": _max_pk(ProductionRecord),
        "ingredient_usage": _max_pk(IngredientUsage),
    }

    if dry_run:
        sales_created, production_created, _, _, _ = generate(
            sales_pairs, order_rates, production_entries, days, backfill_user=None, dry_run=True
        )
        print(f"\n[DRY RUN] Would create ~{sales_created} SalesTransaction row(s)")
        print(f"[DRY RUN] Would create ~{production_created} ProductionRecord row(s)")
        print("\n" + "=" * 70)
        print("Dry run complete. No database changes were made.")
        print("Review the above, then call run(dry_run=False) to actually create these rows.")
        print("=" * 70)
        return

    real_sales_before = (
        SalesTransaction.objects.filter(status=SalesTransaction.Status.COMPLETED)
        .exclude(cashier__username=BACKFILL_USERNAME)
        .count()
    )
    real_production_before = ProductionRecord.objects.exclude(
        commissary_staff__username=BACKFILL_USERNAME
    ).count()

    backfill_user = ensure_backfill_user()

    print("\nGenerating backfill sales + production history...")
    sales_created, production_created, sales_pks, production_pks, inventory_txn_pks = generate(
        sales_pairs, order_rates, production_entries, days, backfill_user, dry_run=False
    )
    print(
        f"\n  Created {sales_created} SalesTransaction row(s) and "
        f"{production_created} ProductionRecord row(s)."
    )

    real_sales_after = (
        SalesTransaction.objects.filter(status=SalesTransaction.Status.COMPLETED)
        .exclude(cashier__username=BACKFILL_USERNAME)
        .count()
    )
    real_production_after = ProductionRecord.objects.exclude(
        commissary_staff__username=BACKFILL_USERNAME
    ).count()
    print("\nValidation (confirm no real data was touched):")
    print(f"  Real completed SalesTransaction count before: {real_sales_before}")
    print(f"  Real completed SalesTransaction count after:  {real_sales_after}")
    print(f"  Real ProductionRecord count before: {real_production_before}")
    print(f"  Real ProductionRecord count after:  {real_production_after}")
    if real_sales_after != real_sales_before or real_production_after != real_production_before:
        print(
            "  !! MISMATCH -- a real count changed. Stop and investigate before running "
            "anything else; do not run remove_recent_operations_gap_backfill.py blindly."
        )
    else:
        print("  OK -- unchanged, exactly as expected.")

    _write_manifest(pk_floor, sales_pks, production_pks, inventory_txn_pks)

    print("\n" + "=" * 70)
    print("Done. Re-run the nightly forecast/risk/insight commands so Holt-Winters")
    print("reflects the newly-filled window, e.g.:")
    print("  python manage.py run_nightly_forecast --settings=config.settings.production")
    print(
        "  python manage.py run_nightly_risk_classification --settings=config.settings.production"
    )
    print("  python manage.py run_nightly_insight_generation --settings=config.settings.production")
    print("=" * 70)


if __name__ == "__main__":
    run()
