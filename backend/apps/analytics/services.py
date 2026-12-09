"""
Analytics Module business logic (Week 9): read-only aggregation queries
over data that already exists in pos, inventory, and production -- no new
models, this module only reports on what other modules already record.
"""

import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal

from django.db.models import F, Sum
from django.utils import timezone

from apps.inventory.services import get_branch_inventory
from apps.pos.models import SalesItem, SalesTransaction
from apps.production.models import IngredientUsage, ProductionRecord
from apps.system_config.models import BusinessSettings


def get_sales_summary(branch=None, days=30):
    """Overview numbers for the Sales/Analytics Dashboard (Fig. 3-19,
    3-28): total revenue, transaction count, units sold, average daily
    revenue over the given window.

    Revenue is each transaction's grand_total (SalesTransaction's own
    property: item subtotals minus that transaction's whole-order
    discount, if any) -- NOT a raw SUM(quantity * unit_price) over
    SalesItem, which is mathematically identical to the PRE-discount
    subtotal and overstates revenue by the full discount amount on any
    discounted sale (Activity 2 regression testing, Oct 2026: confirmed
    via a Php500 subtotal / 20% discount / Php400 actually-collected
    sale showing as Php500 on this dashboard). Also NOT
    SalesTransaction.amount_tendered -- that's what the customer
    physically handed over (e.g. Php500 tendered for a Php375 sale) and
    would overstate revenue by however much change was given back.

    Iterates transactions in Python (via grand_total/items.all(), both
    prefetched) rather than a single SQL aggregate, since grand_total's
    discount math isn't expressible as a plain SUM() -- a percent
    discount is computed against each transaction's own subtotal, not a
    column that can be summed first and discounted after.
    """
    since = timezone.now() - timedelta(days=days)
    transactions = SalesTransaction.objects.filter(
        status=SalesTransaction.Status.COMPLETED, completed_at__gte=since
    )
    if branch is not None:
        transactions = transactions.filter(branch=branch)
    transactions = list(transactions.prefetch_related("items"))

    total_revenue = sum((txn.grand_total for txn in transactions), Decimal("0.00"))
    total_transactions = len(transactions)
    total_units_sold = sum((item.quantity for txn in transactions for item in txn.items.all()), 0)
    average_daily_revenue = (total_revenue / days) if days else Decimal("0")

    return {
        "total_revenue": total_revenue,
        "total_transactions": total_transactions,
        "total_units_sold": total_units_sold,
        "average_daily_revenue": average_daily_revenue,
        "days": days,
    }


def get_weekly_sales_trend(branch=None, weeks=8):
    """Revenue per week for the last N weeks -- feeds the Chart.js line
    chart on the Sales Analytics Dashboard (Fig. 3-28). Returned oldest
    week first, so it plots left-to-right chronologically. Same
    discount-aware grand_total revenue calculation as get_sales_summary,
    for the same reason (a raw SalesItem SUM() is the pre-discount
    subtotal, not what was actually collected)."""
    now = timezone.now()
    trend = []
    for week_offset in range(weeks - 1, -1, -1):
        week_end = now - timedelta(weeks=week_offset)
        week_start = week_end - timedelta(weeks=1)

        transactions = SalesTransaction.objects.filter(
            status=SalesTransaction.Status.COMPLETED,
            completed_at__gte=week_start,
            completed_at__lt=week_end,
        )
        if branch is not None:
            transactions = transactions.filter(branch=branch)
        transactions = transactions.prefetch_related("items")

        revenue = sum((txn.grand_total for txn in transactions), Decimal("0.00"))
        trend.append({"week_label": week_start.strftime("%b %d"), "revenue": float(revenue)})

    return trend


# Revision #115 (adviser's final review, December 2025 Sales Trend): the
# flagged chart ("Fig. 3-28"'s own sales-trend graph, not the separate
# arbitrary-date-range report in get_sales_history below) only ever
# exposed a fixed 8-week view -- no monthly/daily granularity toggle. A
# default period count per granularity so each toggle shows a sensible
# window out of the box, not an arbitrary single-bucket chart.
SALES_TREND_GRANULARITIES = ("daily", "weekly", "monthly")
_SALES_TREND_DEFAULT_PERIODS = {"daily": 30, "weekly": 8, "monthly": 12}


def _trailing_calendar_months(end_of_month, periods):
    """`periods` real calendar months ending with the month `end_of_month`
    falls in, oldest first -- each bucket is a genuine (Dec 1 -> Jan 1)
    span rather than a fixed 30-day chunk, so a "monthly" bucket actually
    lines up with a real calendar month (e.g. December 2025, which is
    exactly what Revision #115 asks to verify against raw DB records)."""
    year, month = end_of_month.year, end_of_month.month
    months = []
    for _ in range(periods):
        months.append((year, month))
        month -= 1
        if month == 0:
            month, year = 12, year - 1
    months.reverse()

    buckets = []
    for year, month in months:
        bucket_start = timezone.make_aware(datetime(year, month, 1))
        next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
        bucket_end = timezone.make_aware(datetime(next_year, next_month, 1))
        buckets.append((bucket_start, bucket_end, bucket_start.strftime("%b %Y")))
    return buckets


def get_sales_trend(branch=None, granularity="weekly", periods=None):
    """Revenue per day/week/month for the Sales Analytics Dashboard's
    sales-trend chart (Revision #115) -- the general form of
    get_weekly_sales_trend, with a choice of bucket size. Returned oldest
    bucket first, so it plots left-to-right chronologically.

    `granularity`: "daily", "weekly" (default, matches the chart's
    original fixed behavior), or "monthly" -- anything else falls back
    to "weekly" rather than raising, since this is driven by a GET query
    param a person could hand-edit.
    `periods`: how many buckets to return; defaults to a sensible window
    per granularity (30 days / 8 weeks / 12 months) when omitted.

    Same discount-aware grand_total revenue calculation as
    get_weekly_sales_trend, for the same reason (a raw SalesItem SUM() is
    the pre-discount subtotal, not what was actually collected) -- see
    that function's docstring. Monthly buckets are real calendar months
    (via _trailing_calendar_months), not 30-day chunks, since "monthly"
    should mean an actual month.
    """
    if granularity not in SALES_TREND_GRANULARITIES:
        granularity = "weekly"
    if periods is None:
        periods = _SALES_TREND_DEFAULT_PERIODS[granularity]

    now = timezone.now()

    if granularity == "monthly":
        buckets = _trailing_calendar_months(now, periods)
    else:
        step = timedelta(days=1) if granularity == "daily" else timedelta(weeks=1)
        buckets = []
        for offset in range(periods - 1, -1, -1):
            bucket_end = now - step * offset
            bucket_start = bucket_end - step
            buckets.append((bucket_start, bucket_end, bucket_start.strftime("%b %d")))

    trend = []
    for bucket_start, bucket_end, label in buckets:
        transactions = SalesTransaction.objects.filter(
            status=SalesTransaction.Status.COMPLETED,
            completed_at__gte=bucket_start,
            completed_at__lt=bucket_end,
        )
        if branch is not None:
            transactions = transactions.filter(branch=branch)
        transactions = transactions.prefetch_related("items")

        revenue = sum((txn.grand_total for txn in transactions), Decimal("0.00"))
        trend.append({"label": label, "revenue": float(revenue)})

    return trend


def get_weekly_sales_trend_by_branch(weeks=8):
    """Same window/shape as get_weekly_sales_trend, but broken out per
    branch -- feeds the Dashboard Home Sales Analytics chart (Fig. 3-19),
    which plots Batangas/Lipa/Alangilan as three separate lines rather
    than one aggregate line. Only meaningful for "All Branches"; when a
    specific branch is selected, the Dashboard reuses the single-line
    get_weekly_sales_trend instead. Same discount-aware grand_total
    revenue calculation as get_weekly_sales_trend -- see that
    function's docstring and get_sales_summary's for why a raw
    SalesItem SUM() is wrong here."""
    from apps.accounts.models import Branch

    now = timezone.now()
    branches = list(Branch.objects.filter(is_active=True, is_commissary=False))
    week_starts = []
    per_branch_revenue = {b.pk: [] for b in branches}

    for week_offset in range(weeks - 1, -1, -1):
        week_end = now - timedelta(weeks=week_offset)
        week_start = week_end - timedelta(weeks=1)
        week_starts.append(week_start.strftime("%b %d"))

        for b in branches:
            branch_transactions = SalesTransaction.objects.filter(
                branch=b,
                status=SalesTransaction.Status.COMPLETED,
                completed_at__gte=week_start,
                completed_at__lt=week_end,
            ).prefetch_related("items")
            revenue = sum((txn.grand_total for txn in branch_transactions), Decimal("0.00"))
            per_branch_revenue[b.pk].append(float(revenue))

    return {
        "week_labels": week_starts,
        "series": [{"branch_name": b.name, "revenue": per_branch_revenue[b.pk]} for b in branches],
    }


def get_branch_performance(days=30):
    """Per-branch Revenue / Units Sold / Orders for the Dashboard Home
    Branch Performance cards (Fig. 3-19's three branch cards).

    NOTE: the reference design's third figure is labeled "Production",
    but ProductionRecord has no branch FK -- production genuinely is
    commissary-wide, not per-branch (the manuscript itself describes one
    centralized commissary distributing to all branches; a single
    production batch can't honestly be attributed to one branch). Rather
    than invent a number, Units Sold is used as the real,
    per-branch-derivable substitute for that third figure.

    Revenue uses each transaction's discount-aware grand_total, same as
    get_sales_summary -- see that function's docstring for why a raw
    SalesItem SUM() overstates revenue on discounted sales.
    """
    from apps.accounts.models import Branch

    since = timezone.now() - timedelta(days=days)
    results = []
    for branch in Branch.objects.filter(is_active=True, is_commissary=False):
        transactions = list(
            SalesTransaction.objects.filter(
                branch=branch, status=SalesTransaction.Status.COMPLETED, completed_at__gte=since
            ).prefetch_related("items")
        )
        revenue = sum((txn.grand_total for txn in transactions), Decimal("0.00"))
        units_sold = sum((item.quantity for txn in transactions for item in txn.items.all()), 0)
        results.append(
            {
                "branch": branch,
                "revenue": revenue,
                "units_sold": units_sold,
                "orders": len(transactions),
            }
        )
    return results


def get_sales_summary_with_toggles(
    branch=None,
    days=30,
    include_additional_sales=True,
    exclude_discounts=False,
    exclude_vat=False,
):
    """Dashboard Home's Total Revenue KPI card (Fig. 3-19), with the
    three real toggles the reference design shows underneath it:

    - include_additional_sales: SalesItem rows with product=None are
      off-menu/custom items (Fig. 3-13's "Add Custom Product"). Toggling
      this off excludes them, counting catalog products only.
    - exclude_discounts: when on, revenue is the pre-transaction-discount
      subtotal (item.subtotal sum) rather than the post-discount
      grand_total-equivalent figure. Per-item discounts (Batch 2's
      customization modal) are already baked into each item's unit_price
      and can't be honestly un-applied without the original list price,
      so this only reverses the transaction-wide discount
      (SalesTransaction.transaction_discount_*), matching the codebase's
      own distinction between the two discount types.
    - exclude_vat: strips the VAT portion out using the real configured
      tax_rate_percent (BusinessSettings, the same singleton the POS
      checkout screen uses), via the same VAT-inclusive-price formula as
      SalesTransaction.vat_breakdown.

    This is a separate function from get_sales_summary rather than added
    toggles on it, since get_sales_summary is already used (unmodified)
    by the existing analytics:sales_dashboard screen and its tests --
    changing its behavior would be a real regression risk for no benefit
    to that screen, which doesn't have these toggles.
    """
    since = timezone.now() - timedelta(days=days)
    transactions = SalesTransaction.objects.filter(
        status=SalesTransaction.Status.COMPLETED, completed_at__gte=since
    ).prefetch_related("items")
    if branch is not None:
        transactions = transactions.filter(branch=branch)

    tax_rate = BusinessSettings.load().tax_rate_percent
    vat_divisor = Decimal("1") + (tax_rate / Decimal("100"))

    total_revenue = Decimal("0.00")
    total_units = 0
    transaction_count = 0

    for txn in transactions:
        items = list(txn.items.all())
        if not include_additional_sales:
            items = [i for i in items if i.product_id is not None]
        if not items and not include_additional_sales:
            # Every item in this transaction was a custom/off-menu sale
            # and we're excluding those -- nothing left to count from it.
            continue

        transaction_count += 1
        subtotal = sum((i.subtotal for i in items), Decimal("0.00"))
        total_units += sum(i.quantity for i in items)

        if exclude_discounts:
            amount = subtotal
        else:
            if txn.transaction_discount_amount and txn.transaction_discount_category:
                if txn.transaction_discount_type == "PERCENT":
                    discount_value = subtotal * (txn.transaction_discount_amount / Decimal("100"))
                else:
                    discount_value = txn.transaction_discount_amount
                discount_value = min(discount_value, subtotal)
            else:
                discount_value = Decimal("0.00")
            amount = subtotal - discount_value

        if exclude_vat:
            amount = amount / vat_divisor

        total_revenue += amount

    average_daily_revenue = (total_revenue / days) if days else Decimal("0.00")

    return {
        "total_revenue": total_revenue.quantize(Decimal("0.01")),
        "total_transactions": transaction_count,
        "total_units_sold": total_units,
        "average_daily_revenue": average_daily_revenue.quantize(Decimal("0.01")),
        "days": days,
    }


def get_top_products(branch=None, days=30, limit=5):
    """Best-selling products by units sold over the window -- the "top
    products" panel on the Analytics Dashboard (Fig. 3-19).

    NOTE (same discount issue tracked on the dashboard's revenue totals,
    not fixed here): this panel's per-product `revenue` is still a raw
    quantity x unit_price SUM(), i.e. pre-transaction-discount. Unlike
    get_sales_summary's single total, a whole-order discount here can't
    be honestly allocated back down to individual line items (which
    share of a flat/percent order discount belongs to which product?),
    so this is left as-is rather than introducing an arbitrary
    allocation rule. Ranking by units_sold (what this panel is actually
    for) is unaffected either way; only the displayed revenue figure per
    product should be read as pre-discount."""
    since = timezone.now() - timedelta(days=days)
    items = SalesItem.objects.filter(
        transaction__status=SalesTransaction.Status.COMPLETED,
        transaction__completed_at__gte=since,
    )
    if branch is not None:
        items = items.filter(transaction__branch=branch)

    return (
        items.values("product__id", "product__name")
        .annotate(
            units_sold=Sum("quantity"),
            revenue=Sum(F("quantity") * F("unit_price")),
        )
        .filter(product__isnull=False)
        .order_by("-units_sold")[:limit]
    )


def get_total_units_sold(branch=None, days=30):
    """Total units sold across every product over the window -- the same
    filter criteria as get_top_products (completed transactions, same
    window/branch), used as the denominator for that panel's per-product
    percentage share (Dashboard Home's Top Products pie chart). Kept as
    its own small query rather than summing get_top_products' own
    (limited, ranked) results, since the percentages need to reflect
    every product sold, not just the top N shown."""
    since = timezone.now() - timedelta(days=days)
    items = SalesItem.objects.filter(
        transaction__status=SalesTransaction.Status.COMPLETED,
        transaction__completed_at__gte=since,
    )
    if branch is not None:
        items = items.filter(transaction__branch=branch)

    return items.aggregate(total=Sum("quantity"))["total"] or 0


def get_product_performance(days=30):
    """Per-product performance and growth rate (Fig. 3-29): units sold in
    the current window vs. the equally-sized window immediately before
    it. Products with no sales in either window are omitted -- a 0-to-0
    "growth rate" is meaningless noise, not a real signal."""
    now = timezone.now()
    current_start = now - timedelta(days=days)
    previous_start = current_start - timedelta(days=days)

    def _units_sold_in_range(start, end):
        return (
            SalesItem.objects.filter(
                transaction__status=SalesTransaction.Status.COMPLETED,
                transaction__completed_at__gte=start,
                transaction__completed_at__lt=end,
            )
            .values("product__id", "product__name")
            .annotate(units_sold=Sum("quantity"))
        )

    current = {row["product__id"]: row for row in _units_sold_in_range(current_start, now)}
    previous = {
        row["product__id"]: row for row in _units_sold_in_range(previous_start, current_start)
    }

    results = []
    for product_id in set(current) | set(previous):
        current_units = current.get(product_id, {}).get("units_sold", 0)
        previous_units = previous.get(product_id, {}).get("units_sold", 0)
        name = (current.get(product_id) or previous.get(product_id))["product__name"]

        if previous_units > 0:
            growth_rate = ((current_units - previous_units) / previous_units) * 100
        elif current_units > 0:
            growth_rate = None  # new product this period -- "infinite" growth isn't meaningful
        else:
            continue  # no sales in either window at all

        results.append(
            {
                "product_name": name,
                "current_units": current_units,
                "previous_units": previous_units,
                "growth_rate": growth_rate,
            }
        )

    return sorted(results, key=lambda r: r["current_units"], reverse=True)


def get_resource_consumption_summary(days=30):
    """Resource Consumption Analytics (Fig. 3-30): total materials used,
    total material cost, and cost broken down per finished good produced
    -- all derived from Production's own IngredientUsage records, not a
    separate tracking system."""
    since = timezone.now() - timedelta(days=days)
    usages = IngredientUsage.objects.filter(production_record__created_at__gte=since)

    total_units_used = usages.aggregate(total=Sum("quantity_used"))["total"] or 0
    total_cost = usages.aggregate(total=Sum(F("quantity_used") * F("material__price")))[
        "total"
    ] or Decimal("0")

    total_produced = (
        ProductionRecord.objects.filter(created_at__gte=since).aggregate(
            total=Sum("quantity_produced")
        )["total"]
        or 0
    )
    cost_per_unit_produced = (total_cost / total_produced) if total_produced else Decimal("0")

    by_material = (
        usages.values("material__name")
        .annotate(
            total_used=Sum("quantity_used"),
            total_material_cost=Sum(F("quantity_used") * F("material__price")),
        )
        .order_by("-total_used")
    )

    return {
        "total_units_used": total_units_used,
        "total_cost": total_cost,
        "total_produced": total_produced,
        "cost_per_unit_produced": cost_per_unit_produced,
        "by_material": list(by_material),
        "days": days,
    }


def get_operational_performance_summary(days=30):
    """Operational Performance (Fig. 3-31): batch completion rate and
    quality pass rate over the window. Average production TIME is
    deliberately not reported here -- ProductionRecord doesn't track a
    start/end duration distinct from created_at, so fabricating a number
    for it would be reporting something we don't actually measure."""
    since = timezone.now() - timedelta(days=days)
    records = ProductionRecord.objects.filter(created_at__gte=since)

    total_batches = records.count()
    completed_batches = records.filter(status=ProductionRecord.Status.COMPLETED).count()
    passed_batches = records.filter(quality=ProductionRecord.Quality.PASS).count()

    completion_rate = (completed_batches / total_batches * 100) if total_batches else None
    quality_pass_rate = (passed_batches / total_batches * 100) if total_batches else None

    return {
        "total_batches": total_batches,
        "completed_batches": completed_batches,
        "completion_rate": completion_rate,
        "passed_batches": passed_batches,
        "quality_pass_rate": quality_pass_rate,
        "days": days,
    }


def get_low_stock_alert_count(branch):
    """Reuses Inventory's own low-stock detection (Week 6) rather than
    re-implementing the same rule here -- the Analytics Dashboard's
    low-stock panel (Fig. 3-19) is a summary VIEW of Inventory's data,
    not a second source of truth for what counts as low stock."""
    items = get_branch_inventory(branch, low_stock_only=True)
    return len(items)


def get_sales_history(branch=None, cashier_id=None, date_from=None, date_to=None):
    """Transaction-level Sales History (backend gap assessment: "add a
    filterable sales-history view (branch/cashier/date)"). Unlike the
    other functions in this module, which aggregate across many
    transactions, this returns the individual completed transactions
    themselves -- for looking up or auditing a specific sale, not for
    dashboard totals.

    Only COMPLETED transactions -- a DRAFT (abandoned mid-order) or
    VOIDED sale was never a real, collected sale and has no place in a
    sales history (same exclusion get_sales_summary already applies).

    `date_from`/`date_to` are inclusive calendar dates (not datetimes) in
    the business's own local time (settings.TIME_ZONE), matching how an
    Owner/Admin actually thinks about "show me Tuesday's sales" rather
    than requiring them to reason about UTC boundaries.
    """
    qs = (
        SalesTransaction.objects.filter(status=SalesTransaction.Status.COMPLETED)
        .select_related("branch", "cashier")
        .prefetch_related("items")
    )

    if branch is not None:
        qs = qs.filter(branch=branch)
    if cashier_id:
        qs = qs.filter(cashier_id=cashier_id)
    if date_from:
        qs = qs.filter(completed_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(completed_at__date__lte=date_to)

    return qs.order_by("-completed_at")


def get_cashiers_with_sales_history():
    """Cashiers to offer in the Sales History filter dropdown -- everyone
    who has at least one COMPLETED transaction, including an account
    since deactivated (a past sale by a now-former cashier is still part
    of the history and still needs to be findable), rather than every
    currently-active Branch Staff account regardless of whether they've
    ever actually made a sale."""
    from django.contrib.auth import get_user_model

    cashier_ids = (
        SalesTransaction.objects.filter(status=SalesTransaction.Status.COMPLETED)
        .values_list("cashier_id", flat=True)
        .distinct()
    )
    return get_user_model().objects.filter(pk__in=cashier_ids).order_by("username")


# -- Sales-aggregation benchmark (Revision #116, Performance Improvement
# Claims (~30x)) ------------------------------------------------------------
#
# The adviser's finding: no benchmark script, before/after timing data, or
# dataset-size documentation existed anywhere for the manuscript's "~30x"
# performance-improvement claim. get_sales_summary's own docstring above
# names the actual optimization this capstone made: computing revenue by
# iterating transactions in Python via grand_total/items.all(), "both
# prefetched" -- i.e. querying every COMPLETED transaction's items with a
# SINGLE extra query (Django's prefetch_related) rather than one query per
# transaction (the classic N+1 pattern a naive version of this same
# function would have, since SalesTransaction.total_amount's
# `self.items.all()` triggers a fresh query every time it's evaluated on an
# un-prefetched instance).
#
# The functions below are the pure, unit-tested half of the fix -- turning
# a "before" (no prefetch_related) and "after" (prefetch_related, i.e. the
# code this module actually ships) timing run into a labeled comparison
# report. They have no database access in them on purpose, so they're
# covered by ordinary unit tests with synthetic timing data. The actual
# benchmark -- creating a throwaway synthetic dataset, running both code
# paths against it, and recording real wall-clock timings and query counts
# -- is done by the `benchmark_sales_aggregation` management command
# (apps/analytics/management/commands/benchmark_sales_aggregation.py),
# which is a by-hand tool, the same pure/integration split used for the
# Revision #110 and #111 timing tools.


@dataclass
class BenchmarkRunTiming:
    """One measured repetition of either the 'original' (no
    prefetch_related) or 'optimized' (prefetch_related, as shipped) code
    path, over the same synthetic dataset."""

    label: str  # "original" or "optimized"
    repetition: int
    elapsed_seconds: float
    query_count: int


@dataclass
class BenchmarkReport:
    started_at: datetime
    is_synthetic_benchmark: bool
    dataset_size: dict
    repetitions: int
    original_mean_ms: float
    optimized_mean_ms: float
    original_query_count: int
    optimized_query_count: int
    speedup_factor: float
    environment: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "started_at": self.started_at.isoformat(),
            "is_synthetic_benchmark": self.is_synthetic_benchmark,
            "label": "SYNTHETIC BENCHMARK -- not live client data",
            "dataset_size": self.dataset_size,
            "repetitions": self.repetitions,
            "original_mean_ms": round(self.original_mean_ms, 3),
            "optimized_mean_ms": round(self.optimized_mean_ms, 3),
            "original_query_count": self.original_query_count,
            "optimized_query_count": self.optimized_query_count,
            "speedup_factor": round(self.speedup_factor, 2),
            "environment": self.environment,
        }


def summarize_benchmark_run(
    original_timings,
    optimized_timings,
    *,
    started_at,
    dataset_size,
    repetitions,
    environment,
):
    """
    Build a BenchmarkReport from one run's 'original' and 'optimized'
    BenchmarkRunTiming lists. Every repetition of a given label is
    expected to query the exact same synthetic dataset, so the query
    count is taken from the first repetition of each label rather than
    averaged -- it's deterministic given the code path and dataset size,
    not something that varies run to run the way wall-clock timing does.
    """
    if not original_timings or not optimized_timings:
        raise ValueError("Both original and optimized timings are required to compare.")

    original_ms = [t.elapsed_seconds * 1000 for t in original_timings]
    optimized_ms = [t.elapsed_seconds * 1000 for t in optimized_timings]
    original_mean = statistics.fmean(original_ms)
    optimized_mean = statistics.fmean(optimized_ms)
    speedup = (original_mean / optimized_mean) if optimized_mean > 0 else float("inf")

    return BenchmarkReport(
        started_at=started_at,
        is_synthetic_benchmark=True,
        dataset_size=dataset_size,
        repetitions=repetitions,
        original_mean_ms=original_mean,
        optimized_mean_ms=optimized_mean,
        original_query_count=original_timings[0].query_count,
        optimized_query_count=optimized_timings[0].query_count,
        speedup_factor=speedup,
        environment=environment,
    )


def benchmark_utcnow():
    return datetime.now(dt_timezone.utc)
