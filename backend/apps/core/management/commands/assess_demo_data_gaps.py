"""
Demonstration-readiness assessment (READ-ONLY): reports, for a date range
(default December 1 of the current year through today), how much real
activity already exists per branch across every module a live demo walks
through -- Sales & Revenue, Product Performance, Resource Consumption,
Operation Performance / Inventory Movement, and Holt-Winters Forecasting
& related analytics.

Makes NO changes whatsoever -- every query below is a read. Safe to run
against any environment, including the live production database, as many
times as needed.

Why this exists: before generating or inserting any supplementary data
for a demo, we need facts about what's actually missing, not assumptions.
This walks the exact module list a demonstration-readiness review cares
about, one at a time, and reports per-branch/per-day coverage so gaps are
visible at a glance -- which branches/products/days would show zero
values if the dashboards' date filter were set to this range right now.

This also surfaces two things a plain row count would miss:
  - Whether `scripts/seed_sample_operations_data.py` has ever been run
    against THIS database (its removal manifest, if present, is a
    reliable signal -- see that script's and
    `audit_sample_vs_client_data.py`'s docstrings).
  - Whether the KaHero-fed branch's data is stale per the existing
    Revision #100 staleness convention (`is_kahero_sync_stale`) -- a
    batch-import branch showing zero recent sales may be a sync problem,
    not a "no data" problem, and the fix for that is re-syncing real
    data, not fabricating synthetic POS sales for a branch that doesn't
    actually run POS in real time.

Usage (from the backend/ directory, with the venv active, against
whichever settings module points at the database you want to inspect):
    python manage.py assess_demo_data_gaps --settings=config.settings.production
    python manage.py assess_demo_data_gaps --start 2026-12-01 --end 2026-12-09 \
        --settings=config.settings.production

Prints a structured, plain-text report to stdout. Nothing is written to
the database or filesystem.
"""

import datetime
import os
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.accounts.models import Branch
from apps.forecasting.models import AIInsight, Forecast, InventoryRiskScore
from apps.inventory.models import Inventory, InventoryTransaction, Product
from apps.pos.models import SalesItem, SalesTransaction
from apps.production.models import IngredientUsage, ProductionRecord

# Same path the existing sample-data tooling uses -- its presence means
# seed_sample_operations_data.py has run against this database before.
SAMPLE_MANIFEST_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "..", "scripts", "sample_data_manifest.json"
)


def _line(char="-", n=78):
    return char * n


def _section(title):
    print()
    print(_line("="))
    print(title)
    print(_line("="))


class Command(BaseCommand):
    help = (
        "READ-ONLY. Reports per-branch/per-module data coverage for a date range "
        "(default Dec 1 of this year through today), to assess demo readiness "
        "before generating any supplementary data. Makes no changes."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--start",
            type=str,
            default=None,
            help="YYYY-MM-DD. Defaults to December 1 of the current year.",
        )
        parser.add_argument(
            "--end",
            type=str,
            default=None,
            help="YYYY-MM-DD. Defaults to today.",
        )

    def handle(self, *args, **options):
        today = timezone.localdate()

        if options["start"]:
            try:
                start = datetime.date.fromisoformat(options["start"])
            except ValueError as exc:
                raise CommandError(f"--start must be YYYY-MM-DD: {exc}") from exc
        else:
            start = datetime.date(today.year, 12, 1)

        if options["end"]:
            try:
                end = datetime.date.fromisoformat(options["end"])
            except ValueError as exc:
                raise CommandError(f"--end must be YYYY-MM-DD: {exc}") from exc
        else:
            end = today

        if start > end:
            raise CommandError(f"--start ({start}) is after --end ({end}).")

        range_start_dt = timezone.make_aware(
            datetime.datetime(start.year, start.month, start.day, 0, 0)
        )
        range_end_dt = timezone.make_aware(
            datetime.datetime(end.year, end.month, end.day, 23, 59, 59)
        )
        total_days = (end - start).days + 1

        db = settings.DATABASES["default"]
        print(f"Database engine: {db['ENGINE']}")
        print(f"Database name:   {db['NAME']}")
        print(
            f"Assessment window: {start.isoformat()} through {end.isoformat()} "
            f"({total_days} day(s) inclusive, today is {today.isoformat()})"
        )

        # --------------------------------------------------------------
        _section("0. Prior synthetic/sample seeding on this database")
        # --------------------------------------------------------------
        manifest_path = os.path.abspath(SAMPLE_MANIFEST_PATH)
        if os.path.exists(manifest_path):
            print(f"FOUND removal manifest at {manifest_path}.")
            print(
                "scripts/seed_sample_operations_data.py has run against THIS database "
                "before. scripts/audit_sample_vs_client_data.py gives the full picture "
                "of what it created; this command does not duplicate that here."
            )
        else:
            print(f"NOT found at {manifest_path}.")
            print(
                "No evidence that scripts/seed_sample_operations_data.py has ever run "
                "against this database. Everything reported below should be real "
                "client/business data unless another process created it."
            )

        branches = list(Branch.objects.all().order_by("name"))

        # --------------------------------------------------------------
        _section("1. Sales & Revenue (per branch, completed transactions)")
        # --------------------------------------------------------------
        for branch in branches:
            qs = SalesTransaction.objects.filter(
                branch=branch,
                status=SalesTransaction.Status.COMPLETED,
                completed_at__gte=range_start_dt,
                completed_at__lte=range_end_dt,
            )
            count = qs.count()
            items = SalesItem.objects.filter(transaction__in=qs)
            # A plain Python sum over unit_price*quantity rather than a DB
            # aggregate over a derived expression -- this is an approximate,
            # pre-discount figure for gap-spotting only, not the real
            # grand_total (which also factors in transaction-wide discounts
            # and VAT handling; see pos.models.SalesTransaction.grand_total).
            approx_revenue = sum(
                (item.unit_price * item.quantity for item in items), Decimal("0.00")
            )
            days_with_sales = len({ts.completed_at.date() for ts in qs.only("completed_at")})
            flag = ""
            if count == 0:
                flag = "  <-- ZERO completed transactions in this window"
            elif days_with_sales < total_days:
                flag = f"  <-- only {days_with_sales}/{total_days} day(s) have any sale"
            kahero_note = ""
            if branch.is_kahero_branch:
                from apps.kahero_integration.services import get_latest_sync, is_kahero_sync_stale

                last_sync = get_latest_sync(branch)
                stale = is_kahero_sync_stale(branch)
                kahero_note = (
                    f"  [KaHero batch-import branch; last completed sync="
                    f"{last_sync.isoformat() if last_sync else 'never'}; "
                    f"stale={stale}]"
                )
            print(
                f"  {branch.name:20s} code={branch.code:10s} "
                f"completed_txns={count:5d} days_with_sales={days_with_sales:3d}/{total_days:<3d} "
                f"approx_revenue=PHP {approx_revenue:,.2f}{flag}{kahero_note}"
            )

        # --------------------------------------------------------------
        _section("2. Product Performance (distinct products sold, per branch)")
        # --------------------------------------------------------------
        all_finished_goods = Product.objects.filter(
            product_type=Product.ProductType.FINISHED_GOOD, is_active=True
        )
        for branch in branches:
            sold_product_ids = set(
                SalesItem.objects.filter(
                    transaction__branch=branch,
                    transaction__status=SalesTransaction.Status.COMPLETED,
                    transaction__completed_at__gte=range_start_dt,
                    transaction__completed_at__lte=range_end_dt,
                    product__isnull=False,
                ).values_list("product_id", flat=True)
            )
            total_catalog = all_finished_goods.count()
            print(
                f"  {branch.name:20s} products_sold={len(sold_product_ids):4d} / "
                f"{total_catalog:4d} active finished goods in catalog"
            )
            if total_catalog and len(sold_product_ids) < total_catalog * 0.5:
                print(
                    "      <-- fewer than half the active catalog appears in this "
                    "window's sales; product-performance views may look sparse"
                )

        # --------------------------------------------------------------
        _section("3. Resource Consumption (production runs & material usage)")
        # --------------------------------------------------------------
        prod_qs = ProductionRecord.objects.filter(
            created_at__gte=range_start_dt, created_at__lte=range_end_dt
        )
        prod_count = prod_qs.count()
        usage_count = IngredientUsage.objects.filter(production_record__in=prod_qs).count()
        days_with_production = len({pr.created_at.date() for pr in prod_qs.only("created_at")})
        print(
            f"  ProductionRecord rows: {prod_count}  (days with any production: "
            f"{days_with_production}/{total_days})"
        )
        print(f"  IngredientUsage rows tied to them: {usage_count}")
        if prod_count == 0:
            print("  <-- ZERO production records in this window")

        # --------------------------------------------------------------
        _section("4. Operation Performance & Inventory Movement")
        # --------------------------------------------------------------
        for branch in branches:
            move_qs = InventoryTransaction.objects.filter(
                branch=branch, created_at__gte=range_start_dt, created_at__lte=range_end_dt
            )
            by_type = {}
            for row in move_qs.values("movement_type"):
                by_type[row["movement_type"]] = by_type.get(row["movement_type"], 0) + 1
            total_moves = move_qs.count()
            print(f"  {branch.name:20s} inventory_movements={total_moves:5d}  by_type={by_type}")
            if total_moves == 0:
                print("      <-- ZERO inventory movements in this window")

        print(
            f"\n  Current Inventory rows (snapshot, not date-scoped): {Inventory.objects.count()}"
        )

        # --------------------------------------------------------------
        _section("5. Holt-Winters Forecasting & related analytics")
        # --------------------------------------------------------------
        forecasts_generated = Forecast.objects.filter(
            generated_at__gte=range_start_dt, generated_at__lte=range_end_dt
        ).count()
        forecasts_for_window = Forecast.objects.filter(
            forecast_date__gte=start, forecast_date__lte=end
        ).count()
        risk_scores = InventoryRiskScore.objects.filter(
            computed_at__gte=range_start_dt, computed_at__lte=range_end_dt
        ).count()
        insights = AIInsight.objects.filter(
            generated_at__gte=range_start_dt, generated_at__lte=range_end_dt
        ).count()
        print(f"  Forecast rows generated in window: {forecasts_generated}")
        print(f"  Forecast rows whose forecast_date falls in window: {forecasts_for_window}")
        print(f"  InventoryRiskScore rows computed in window: {risk_scores}")
        print(f"  AIInsight rows generated in window: {insights}")
        for label, value in (
            ("Forecast", forecasts_generated),
            ("InventoryRiskScore", risk_scores),
            ("AIInsight", insights),
        ):
            if value == 0:
                print(f"  <-- ZERO {label} rows in this window")

        print()
        print(_line("="))
        print("End of assessment. No data was modified.")
        print(_line("="))
