"""
Analytics Module business logic (Week 9): read-only aggregation queries
over data that already exists in pos, inventory, and production -- no new
models, this module only reports on what other modules already record.
"""

import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal

from django.db.models import Case, DecimalField, F, IntegerField, Max, Q, Sum, When
from django.utils import timezone

from apps.accounts.models import User
from apps.inventory.models import Product
from apps.inventory.services import get_branch_inventory
from apps.pos.models import DiscountType, SalesItem, SalesTransaction
from apps.production.models import IngredientUsage, ProductionRecord
from apps.system_config.models import BusinessSettings

# Matches apps.pos.models.SalesTransaction.total_amount's own annotation
# shape: a transaction's pre-discount subtotal is the sum of its items'
# already-per-item-discounted unit_price * quantity. Used to annotate
# this directly in SQL (one Sum() over a single join to SalesItem)
# instead of fetching every SalesItem as a full ORM object just to add
# unit_price * quantity in Python -- see _grand_total_from_subtotal's
# docstring for why this matters.
_SUBTOTAL_OUTPUT_FIELD = DecimalField(max_digits=12, decimal_places=2)


def _discount_value(subtotal, discount_category, discount_type, discount_amount):
    """The transaction-wide discount's real peso value against an
    already-known subtotal -- byte-for-byte the same formula as
    apps.pos.models.SalesTransaction.transaction_discount_value, just
    operating on plain values instead of a full model instance. Shared
    by _grand_total_from_subtotal (below) and _toggled_revenue_from_row
    (get_branch_performance/get_sales_summary_with_toggles's own
    revenue calculation, which additionally has to toggle this off
    entirely for exclude_discounts) so the discount math itself is
    defined in exactly one place."""
    if not discount_amount or not discount_category:
        return Decimal("0.00")
    if discount_type == DiscountType.PERCENT:
        value = (subtotal * (discount_amount / Decimal("100"))).quantize(Decimal("0.01"))
    else:
        value = discount_amount
    return min(value, subtotal)


def _grand_total_from_subtotal(subtotal, discount_category, discount_type, discount_amount):
    """Computes a transaction's real, discount-aware grand_total from its
    already-aggregated pre-discount subtotal plus its own transaction-
    wide discount fields -- byte-for-byte the same formula as
    apps.pos.models.SalesTransaction.transaction_discount_value/
    grand_total, just operating on plain values (as returned by a
    .values() queryset) instead of a full model instance.

    Why this exists (2026-11-27 stress-test benchmark investigation):
    get_sales_summary/get_sales_trend/get_weekly_sales_trend/
    get_weekly_sales_trend_by_branch used to fetch every matching
    SalesTransaction as a full ORM object via prefetch_related("items")
    and call txn.grand_total in a Python loop -- at Reports Hub's
    "This Year" period against a realistic ~270,000-row dataset, that's
    tens of thousands of SalesTransaction AND SalesItem objects
    instantiated, repeatedly, purely to add up unit_price * quantity per
    transaction. None of these functions' queries were ever the
    bottleneck (all already used index-friendly completed_at range
    filters) -- the cost was always this per-row Python/ORM
    object-instantiation overhead. Moving the SUM() into SQL and keeping
    only this discount arithmetic in Python (over cheap plain values,
    not model instances) removes that overhead while leaving every
    revenue number exactly unchanged -- this function's logic is not
    new, it is SalesTransaction.grand_total's existing logic, relocated.
    """
    subtotal = subtotal or Decimal("0.00")
    return subtotal - _discount_value(subtotal, discount_category, discount_type, discount_amount)


def _toggled_revenue_from_row(
    subtotal,
    units,
    discount_category,
    discount_type,
    discount_amount,
    exclude_discounts,
    exclude_vat,
    vat_divisor,
):
    """The discount/VAT-toggle-aware revenue calculation for a single
    transaction, operating on an already-SQL-aggregated (subtotal,
    units) pair -- scoped by the caller's own annotate() to either every
    item or catalog-only items, matching whichever include_additional_sales
    means for that call -- instead of a transaction's full list of
    SalesItem objects.

    subtotal is None exactly when include_additional_sales=False
    stripped every item this transaction had, leaving nothing to count.
    This is deliberately distinct from a real Decimal("0.00") subtotal
    (items are present but happen to sum to zero), which must still
    count as a real, zero-revenue order -- using `subtotal is None`
    rather than `not subtotal` is what keeps that distinction intact
    here.

    Returns (amount, units): the toggle-aware revenue value and the
    unit count for this transaction, or (None, 0) when there was
    nothing left to count."""
    if subtotal is None:
        return None, 0

    if exclude_discounts:
        amount = subtotal
    else:
        amount = subtotal - _discount_value(
            subtotal, discount_category, discount_type, discount_amount
        )

    if exclude_vat:
        amount = amount / vat_divisor

    return amount, units or 0


def _exclude_forecast_bot_transactions(qs, cashier_lookup="cashier__username"):
    """Client review (2026-11-10): scripts/backfill_thin_forecast_pairs.py
    creates real, COMPLETED SalesTransaction rows (through the normal POS
    service layer) attributed to a single dedicated bot account purely so
    the forecasting pipeline has enough non-zero days to fit against --
    see that script's own module docstring. Nothing about `status=
    COMPLETED` distinguishes those from a genuine sale, so every report
    aggregate below must explicitly exclude them, or synthetic test data
    silently inflates real revenue/units/order totals. Unlike the
    demo-data account below, this bot's rows are never meant to be seen
    anywhere -- applied unconditionally, everywhere, no exceptions.

    Deliberately does NOT also exclude apps.core's
    "historical_import_<branch>" accounts -- those ARE real, migrated
    historical sales and belong in every total exactly as a normal sale
    would (see User.is_historical_import_account's own docstring).

    Also excludes User.ALANGILAN_FORECAST_SAMPLE_USERNAME (items #67/#68,
    2026-12-14) -- a second, independent forecast-coverage-only bot (see
    that constant's own comment on apps.accounts.models.User for why it
    is a separate identity rather than reusing this one), but it needs
    the exact same "never meant to be seen anywhere" treatment as the
    forecast bot above, so it rides along in this same unconditional
    exclusion rather than a parallel helper.

    `cashier_lookup` lets a caller starting from SalesItem reach through
    to its transaction's cashier (pass "transaction__cashier__username").
    """
    return qs.exclude(
        **{
            f"{cashier_lookup}__in": [
                User.SYNTHETIC_BACKFILL_BOT_USERNAME,
                User.ALANGILAN_FORECAST_SAMPLE_USERNAME,
            ]
        }
    )


def _exclude_demo_data_transactions(qs, cashier_lookup="cashier__username"):
    """Client review (2026-11-18): scripts/generate_demo_history.py
    creates real, COMPLETED SalesTransaction rows attributed to a single
    dedicated demo-data account, covering 2020-2026 (before real batch/
    production tracking existed, 2026-05-04) so Product Performance has
    something to show for that period instead of being empty -- see
    User.DEMO_DATA_GENERATOR_USERNAME's own comment for the full
    rationale and User.display_name for how it's labeled inline wherever
    it does surface ("Demo", quiet rather than a banner, per that
    discussion).

    Unlike _exclude_forecast_bot_transactions, this is NOT applied
    unconditionally: get_product_performance deliberately does NOT call
    this helper, so its generated units show up there. Every other
    report aggregate (Sales & Trend, Sales History, the Dashboard, the
    Excel export) DOES call this -- those must never include invented
    history, regardless of what Product Performance shows. See
    _exclude_synthetic_transactions below, which is what every one of
    those other call sites actually uses.
    """
    return qs.exclude(**{cashier_lookup: User.DEMO_DATA_GENERATOR_USERNAME})


def _exclude_synthetic_transactions(qs, cashier_lookup="cashier__username"):
    """The default exclusion for every report aggregate in this module
    EXCEPT get_product_performance: excludes both the forecast bot
    (always invisible, see _exclude_forecast_bot_transactions) and the
    demo-data account (invisible everywhere except Product Performance,
    see _exclude_demo_data_transactions). Kept as one combined helper,
    under its original name, so every pre-existing call site below needs
    no change -- only get_product_performance calls
    _exclude_forecast_bot_transactions directly instead, to let the
    demo-data account's rows through.
    """
    return _exclude_demo_data_transactions(
        _exclude_forecast_bot_transactions(qs, cashier_lookup), cashier_lookup
    )


def _resolve_synthetic_cashier_ids():
    """The forecast-bot(s) and demo-data-generator user ids, resolved once
    per call rather than joining to accounts_user by username -- see
    _exclude_synthetic_transactions_by_cashier_id's own docstring for why
    and for the measured performance win."""
    return list(
        User.objects.filter(
            username__in=[
                User.SYNTHETIC_BACKFILL_BOT_USERNAME,
                User.ALANGILAN_FORECAST_SAMPLE_USERNAME,
                User.DEMO_DATA_GENERATOR_USERNAME,
            ]
        ).values_list("id", flat=True)
    )


def _exclude_synthetic_transactions_by_cashier_id(qs, cashier_id_field="cashier_id"):
    """Same exclusion as _exclude_synthetic_transactions (the forecast
    bot's and demo-data generator's own rows are never real sales), but
    filtering the indexed cashier_id column directly instead of joining to
    accounts_user and comparing usernames row by row. Only usable where
    the cashier lives directly on the queryset's own model
    (SalesTransaction), not through a relation -- get_sales_history and
    get_cashiers_with_sales_history both qualify. Every other caller in
    this module still goes through _exclude_synthetic_transactions, which
    also handles the nested lookups (e.g. "transaction__cashier__username")
    those other call sites need.

    Measured win (2026-11-30): Sales History's default, no-date-filter
    page load forces Django's paginator to COUNT() over the entire
    completed-transaction history on every request -- at 270,000
    completed transactions, the join-based exclusion cost 234ms; this
    costs 19.4ms (~12x faster), with identical results, since the
    exclusion no longer needs to touch accounts_user at all."""
    return qs.exclude(**{f"{cashier_id_field}__in": _resolve_synthetic_cashier_ids()})


def _trailing_window_anchor(branch=None):
    """The end-of-window anchor for every trailing-N-days/weeks query
    below. Defaults to "now" -- unchanged behavior for a branch with an
    ongoing live POS stream (Batangas/Lipa), since its latest
    transaction is always close to now anyway.

    For a branch that only gets new data via periodic batch upload, not
    live POS (Alangilan, via KaHero), anchoring to "now" means that once
    more than `days`/`weeks` have passed since the last upload, every
    trailing window lands entirely after that branch's last real
    transaction -- the dashboard then honestly has nothing to show, even
    though real, correctly-attributed data exists for that branch.

    Anchoring instead to whichever is EARLIER -- now, or that branch's
    own latest completed transaction -- keeps the window covering that
    branch's actual most recent period of real data. That's what
    "display actual results" means for a branch that isn't continuously
    updated, without fabricating anything: it's still a real `days`-day
    (or `weeks`-week) slice of real transactions, just not one ending
    today.

    Scoped to a single branch only (branch=None keeps the previous,
    now-anchored behavior) -- there's no single sensible anchor across
    branches with different update cadences, and the "All Branches"
    views aggregate branches with live data anyway.

    Nudged 1 second past the latest transaction itself (when that's the
    chosen anchor) rather than sitting exactly on it: every caller below
    filters with a strict upper bound (completed_at__lt=week_end, or an
    exclusive-window pattern via gte on the start side), matching the
    old behavior where "now" was always safely after any existing
    completed_at. Anchoring exactly on the latest transaction's own
    timestamp would make that transaction fail its own window's
    strict-less-than check and get excluded -- the opposite of this
    fix's purpose.
    """
    if branch is None:
        return timezone.now()
    real_transactions = _exclude_synthetic_transactions(
        SalesTransaction.objects.filter(branch=branch, status=SalesTransaction.Status.COMPLETED)
    )
    latest = real_transactions.aggregate(latest=Max("completed_at"))["latest"]
    if latest is None:
        return timezone.now()
    return min(timezone.now(), latest + timedelta(seconds=1))


def _resolve_report_window(days=30, date_from=None, date_to=None, branch=None):
    """Resolves the (since, until) datetime bounds for a report-style
    query, as an EXCLUSIVE upper bound on `until` (matching every
    caller's own completed_at__lt / created_at__lt convention).

    Task #146 (client review, 2026-11-04): "Users should be able to
    select a specific date range... rather than being limited to preset
    reporting periods." When BOTH date_from and date_to (plain python
    date objects) are given, the window is exactly that explicit
    calendar range -- the whole of date_from's day through the whole of
    date_to's day, inclusive -- regardless of "now" or any branch's own
    latest activity. This is a genuinely different shape of query than
    "trailing N days": an admin can ask for a short, arbitrary, past
    range (the client's own example: "November 6-7") that has nothing
    to do with today.

    Otherwise falls back to the existing trailing-N-days-from-anchor
    behavior (see _trailing_window_anchor), unchanged from before this
    function existed -- every caller that doesn't pass date_from/
    date_to behaves exactly as it did previously.
    """
    if date_from and date_to:
        since = timezone.make_aware(datetime.combine(date_from, datetime.min.time()))
        until = timezone.make_aware(datetime.combine(date_to, datetime.min.time())) + timedelta(
            days=1
        )
        return since, until
    anchor = _trailing_window_anchor(branch)
    return anchor - timedelta(days=days), anchor


def get_sales_summary(branch=None, days=30, date_from=None, date_to=None):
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

    Accepts an explicit date_from/date_to range (task #146) as an
    alternative to `days` -- see _resolve_report_window. When given,
    `average_daily_revenue` divides by the actual number of days in
    that range rather than the unrelated `days` parameter.

    Aggregates each transaction's pre-discount subtotal and unit count
    via one SQL SUM() (annotate), then applies the discount-aware
    grand_total formula in Python over plain values -- see
    _grand_total_from_subtotal's docstring for why, instead of fetching
    every SalesTransaction/SalesItem as a full ORM object.
    """
    since, until = _resolve_report_window(days, date_from, date_to, branch)
    transactions = SalesTransaction.objects.filter(
        status=SalesTransaction.Status.COMPLETED, completed_at__gte=since, completed_at__lt=until
    )
    transactions = _exclude_synthetic_transactions(transactions)
    if branch is not None:
        transactions = transactions.filter(branch=branch)

    rows = transactions.annotate(
        subtotal=Sum(
            F("items__quantity") * F("items__unit_price"), output_field=_SUBTOTAL_OUTPUT_FIELD
        ),
        units=Sum("items__quantity"),
    ).values(
        "subtotal",
        "units",
        "transaction_discount_category",
        "transaction_discount_type",
        "transaction_discount_amount",
    )

    total_revenue = Decimal("0.00")
    total_transactions = 0
    total_units_sold = 0
    for row in rows:
        total_transactions += 1
        total_units_sold += row["units"] or 0
        total_revenue += _grand_total_from_subtotal(
            row["subtotal"],
            row["transaction_discount_category"],
            row["transaction_discount_type"],
            row["transaction_discount_amount"],
        )

    window_days = (date_to - date_from).days + 1 if (date_from and date_to) else days
    average_daily_revenue = (total_revenue / window_days) if window_days else Decimal("0")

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
    subtotal, not what was actually collected).

    Anchored via _trailing_window_anchor rather than straight
    timezone.now() -- see that helper's docstring. Without this, a
    batch-only branch (Alangilan) whose last upload is more than `weeks`
    old would show a chart of entirely-empty weeks even though it has
    real recent (for that branch) weekly data to plot.

    Aggregates each transaction's subtotal via one SQL SUM() (annotate)
    per week rather than fetching every SalesTransaction/SalesItem as a
    full ORM object -- see _grand_total_from_subtotal's docstring for
    why."""
    now = _trailing_window_anchor(branch)
    trend = []
    for week_offset in range(weeks - 1, -1, -1):
        week_end = now - timedelta(weeks=week_offset)
        week_start = week_end - timedelta(weeks=1)

        transactions = SalesTransaction.objects.filter(
            status=SalesTransaction.Status.COMPLETED,
            completed_at__gte=week_start,
            completed_at__lt=week_end,
        )
        transactions = _exclude_synthetic_transactions(transactions)
        if branch is not None:
            transactions = transactions.filter(branch=branch)

        rows = transactions.annotate(
            subtotal=Sum(
                F("items__quantity") * F("items__unit_price"), output_field=_SUBTOTAL_OUTPUT_FIELD
            )
        ).values(
            "subtotal",
            "transaction_discount_category",
            "transaction_discount_type",
            "transaction_discount_amount",
        )

        revenue = sum(
            (
                _grand_total_from_subtotal(
                    r["subtotal"],
                    r["transaction_discount_category"],
                    r["transaction_discount_type"],
                    r["transaction_discount_amount"],
                )
                for r in rows
            ),
            Decimal("0.00"),
        )
        trend.append({"week_label": week_start.strftime("%b %d"), "revenue": float(revenue)})

    return trend


# Panel request (2026-11-17): "Sales & Trend Analysis" chart previously
# ignored the Reports Hub date filter entirely, always showing a fixed
# last-8-weeks window via get_weekly_sales_trend (unchanged above --
# still used by the separate Sales Analytics Dashboard, sales_dashboard,
# which has its own, differently-named trend function below --
# get_sales_trend -- for Revision #115's granularity toggle).
# get_reports_hub_sales_trend below is the Reports Hub's own version: it
# takes the exact same days/date_from/date_to arguments as
# get_sales_summary/get_product_performance, and
# additionally decides its own bucket size from how wide that window
# actually is -- a fixed weekly grouping reads fine over a few months
# but is either noisy (a 2-day range plotted as 1 weekly point hides
# the days) or unreadable (a 2-year range would need ~100 weekly
# points) at the extremes.
GRANULARITY_DAY_MAX_DAYS = 45
GRANULARITY_WEEK_MAX_DAYS = 365


def _trend_granularity(span_days):
    """Bucket size for a trend chart covering `span_days` calendar days
    (inclusive of both endpoints). Day: fine-grained enough to be
    useful, and short enough that daily points stay readable (at most
    ~45 of them). Week: the previous fixed behavior, kept for the
    "a few months" middle ground. Month: anything spanning more than a
    year collapses to monthly points rather than scattering ~50+ weekly
    ones across the chart."""
    if span_days <= GRANULARITY_DAY_MAX_DAYS:
        return "day"
    if span_days <= GRANULARITY_WEEK_MAX_DAYS:
        return "week"
    return "month"


def _bucket_start(local_date, granularity):
    if granularity == "day":
        return local_date
    if granularity == "week":
        return local_date - timedelta(days=local_date.weekday())
    return local_date.replace(day=1)


def _next_bucket_start(bucket_start, granularity):
    if granularity == "day":
        return bucket_start + timedelta(days=1)
    if granularity == "week":
        return bucket_start + timedelta(weeks=1)
    # Month: step to the 1st of the following month without drifting
    # (timedelta(days=30) would slowly misalign against real month
    # boundaries over a multi-year range).
    if bucket_start.month == 12:
        return bucket_start.replace(year=bucket_start.year + 1, month=1)
    return bucket_start.replace(month=bucket_start.month + 1)


def _bucket_label(bucket_start, granularity, spans_multiple_years):
    if granularity == "month":
        return (
            bucket_start.strftime("%b %Y") if spans_multiple_years else bucket_start.strftime("%b")
        )
    if spans_multiple_years:
        return bucket_start.strftime("%b %d, %Y")
    return bucket_start.strftime("%b %d")


def get_reports_hub_sales_trend(branch=None, days=30, date_from=None, date_to=None):
    """Revenue over the selected Reports Hub window (same days/date_from/
    date_to shape as get_sales_summary/get_product_performance), bucketed
    by day, week, or month depending on how wide that window is -- see
    _trend_granularity. Replaces the fixed last-8-weeks chart
    (get_weekly_sales_trend) specifically for the Reports Hub, so
    selecting a Period/From/To there moves the chart in step with the
    summary cards above it instead of leaving it on its own unrelated
    window.

    Named distinctly from get_sales_trend (below), which is a separate,
    unrelated function added by Revision #115 for the Sales Analytics
    Dashboard's own granularity toggle -- the two were built
    independently on different branches and happened to share a name
    before this reconciliation.

    Every calendar bucket in the window is included even when it has
    zero revenue (same "zero days/weeks are real data points, not gaps"
    reasoning as get_weekly_sales_trend and build_daily_sales_series),
    so a quiet stretch shows as a flat line, not a shortened chart.

    Returned oldest-bucket-first, matching get_weekly_sales_trend's own
    left-to-right chronological ordering.

    Aggregates each transaction's subtotal via one SQL SUM() (annotate)
    rather than fetching every SalesTransaction/SalesItem as a full ORM
    object -- see _grand_total_from_subtotal's docstring for why.
    """
    since, until = _resolve_report_window(days, date_from, date_to, branch)

    if date_from and date_to:
        span_from, span_to = date_from, date_to
    else:
        span_from = timezone.localtime(since).date()
        # `until` is an exclusive upper bound, but -- unlike the explicit
        # date_from/date_to case above, where it's exactly midnight the
        # day after date_to -- here it's _trailing_window_anchor's own
        # sub-day timestamp (normally "now"). Subtracting a whole day
        # would wrongly drop today's own bucket; subtracting a sliver of
        # a second and taking that moment's calendar date gives the
        # right last day in both cases (anchor at "now" -> today; an
        # anchor nudged 1 second past a branch's own latest transaction,
        # see _trailing_window_anchor -> that transaction's own day).
        span_to = (timezone.localtime(until) - timedelta(microseconds=1)).date()

    span_days = (span_to - span_from).days + 1
    granularity = _trend_granularity(span_days)
    spans_multiple_years = span_from.year != span_to.year

    transactions = SalesTransaction.objects.filter(
        status=SalesTransaction.Status.COMPLETED, completed_at__gte=since, completed_at__lt=until
    )
    transactions = _exclude_synthetic_transactions(transactions)
    if branch is not None:
        transactions = transactions.filter(branch=branch)

    rows = transactions.annotate(
        subtotal=Sum(
            F("items__quantity") * F("items__unit_price"), output_field=_SUBTOTAL_OUTPUT_FIELD
        )
    ).values(
        "completed_at",
        "subtotal",
        "transaction_discount_category",
        "transaction_discount_type",
        "transaction_discount_amount",
    )

    revenue_by_bucket = {}
    for row in rows:
        grand_total = _grand_total_from_subtotal(
            row["subtotal"],
            row["transaction_discount_category"],
            row["transaction_discount_type"],
            row["transaction_discount_amount"],
        )
        bucket_start = _bucket_start(timezone.localtime(row["completed_at"]).date(), granularity)
        revenue_by_bucket[bucket_start] = (
            revenue_by_bucket.get(bucket_start, Decimal("0.00")) + grand_total
        )

    trend = []
    bucket_start = _bucket_start(span_from, granularity)
    final_bucket_start = _bucket_start(span_to, granularity)
    while bucket_start <= final_bucket_start:
        trend.append(
            {
                "label": _bucket_label(bucket_start, granularity, spans_multiple_years),
                "revenue": float(revenue_by_bucket.get(bucket_start, Decimal("0.00"))),
            }
        )
        bucket_start = _next_bucket_start(bucket_start, granularity)

    return {"granularity": granularity, "points": trend}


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
    SalesItem SUM() is wrong here.

    Aggregates each transaction's subtotal via one SQL SUM() (annotate)
    per branch per week rather than fetching every SalesTransaction/
    SalesItem as a full ORM object -- see _grand_total_from_subtotal's
    docstring for why; this is the single largest contributor to
    Dashboard Home's stress-test slowdown (2026-11-29 benchmark
    follow-up: ~49% of the page's own cost at realistic volume, before
    this fix)."""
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
            )
            branch_transactions = _exclude_synthetic_transactions(branch_transactions)

            rows = branch_transactions.annotate(
                subtotal=Sum(
                    F("items__quantity") * F("items__unit_price"),
                    output_field=_SUBTOTAL_OUTPUT_FIELD,
                )
            ).values(
                "subtotal",
                "transaction_discount_category",
                "transaction_discount_type",
                "transaction_discount_amount",
            )

            revenue = sum(
                (
                    _grand_total_from_subtotal(
                        r["subtotal"],
                        r["transaction_discount_category"],
                        r["transaction_discount_type"],
                        r["transaction_discount_amount"],
                    )
                    for r in rows
                ),
                Decimal("0.00"),
            )
            per_branch_revenue[b.pk].append(float(revenue))

    return {
        "week_labels": week_starts,
        "series": [{"branch_name": b.name, "revenue": per_branch_revenue[b.pk]} for b in branches],
    }


def _current_month_window():
    """The Dashboard Home "This month" window (Branch Performance
    Overview + Total Revenue card): the real calendar month so far, in
    the business's own local time (settings.TIME_ZONE) -- from day 1,
    00:00 through now.

    Client review (2026-11-10): before this helper existed, both of
    those sections actually used _trailing_window_anchor's own trailing-
    30-days-anchored-to-last-activity window, despite the page's own
    "This month" label -- a real sale from, say, 45 days ago could
    still show up as part of "this month"'s revenue. Deliberately
    separate from _trailing_window_anchor, and used ONLY by
    get_branch_performance/get_sales_summary_with_toggles below --
    every other screen that still wants a soft, activity-anchored
    trailing window (the Sales Analytics trend chart, Reports Hub, the
    demand-forecast baseline) is unaffected and keeps using
    _trailing_window_anchor exactly as before. Unlike that helper, this
    one never falls back to a branch's own older activity when nothing
    happened yet this month -- "This month" promises a specific
    calendar month, so a branch with zero sales so far this month
    genuinely has Php0 revenue this month, not some older month's total
    silently relabeled as this one.
    """
    now = timezone.localtime(timezone.now())
    start_of_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start_of_month, now


def get_branch_performance(
    include_additional_sales=True, exclude_discounts=False, exclude_vat=False
):
    """Per-branch Revenue / Units Sold / Orders for the Dashboard Home
    Branch Performance cards (Fig. 3-19's three branch cards), for the
    current calendar month (see _current_month_window) and honoring the
    same three Total Revenue toggles get_sales_summary_with_toggles
    does -- see _toggled_revenue_from_row's own docstring for why
    both must share this exact calculation.

    NOTE: the reference design's third figure is labeled "Production",
    but ProductionRecord has no branch FK -- production genuinely is
    commissary-wide, not per-branch (the manuscript itself describes one
    centralized commissary distributing to all branches; a single
    production batch can't honestly be attributed to one branch). Rather
    than invent a number, Units Sold is used as the real,
    per-branch-derivable substitute for that third figure.

    Aggregates each transaction's subtotal/units via SQL SUM() (annotate)
    rather than fetching every SalesTransaction/SalesItem as a full ORM
    object -- see _toggled_revenue_from_row's docstring for why two
    separate (all-items vs. catalog-only) aggregates are computed, to
    honor include_additional_sales without needing the items themselves.
    """
    from apps.accounts.models import Branch

    since, until = _current_month_window()
    tax_rate = BusinessSettings.load().tax_rate_percent
    vat_divisor = Decimal("1") + (tax_rate / Decimal("100"))

    results = []
    for branch in Branch.objects.filter(is_active=True, is_commissary=False):
        transactions = SalesTransaction.objects.filter(
            branch=branch, status=SalesTransaction.Status.COMPLETED, completed_at__gte=since
        )
        transactions = _exclude_synthetic_transactions(transactions)

        rows = transactions.annotate(
            subtotal_all=Sum(
                F("items__quantity") * F("items__unit_price"), output_field=_SUBTOTAL_OUTPUT_FIELD
            ),
            units_all=Sum("items__quantity"),
            subtotal_catalog=Sum(
                F("items__quantity") * F("items__unit_price"),
                filter=Q(items__product_id__isnull=False),
                output_field=_SUBTOTAL_OUTPUT_FIELD,
            ),
            units_catalog=Sum("items__quantity", filter=Q(items__product_id__isnull=False)),
        ).values(
            "subtotal_all",
            "units_all",
            "subtotal_catalog",
            "units_catalog",
            "transaction_discount_category",
            "transaction_discount_type",
            "transaction_discount_amount",
        )

        revenue = Decimal("0.00")
        units_sold = 0
        orders = 0
        for row in rows:
            if include_additional_sales:
                subtotal, units = row["subtotal_all"], row["units_all"]
            else:
                subtotal, units = row["subtotal_catalog"], row["units_catalog"]
            amount, counted_units = _toggled_revenue_from_row(
                subtotal,
                units,
                row["transaction_discount_category"],
                row["transaction_discount_type"],
                row["transaction_discount_amount"],
                exclude_discounts,
                exclude_vat,
                vat_divisor,
            )
            if amount is None:
                continue
            revenue += amount
            units_sold += counted_units
            orders += 1

        results.append(
            {
                "branch": branch,
                "revenue": revenue.quantize(Decimal("0.01")),
                "units_sold": units_sold,
                "orders": orders,
            }
        )
    return results


def get_sales_summary_with_toggles(
    branch=None,
    include_additional_sales=True,
    exclude_discounts=False,
    exclude_vat=False,
):
    """Dashboard Home's Total Revenue KPI card (Fig. 3-19), for the
    current calendar month (see _current_month_window), with the three
    real toggles the reference design shows underneath it:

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

    Client review (2026-11-10): when branch is None ("All Branches"),
    this now does nothing more than sum get_branch_performance's own
    per-branch rows for the exact same toggles, rather than running a
    second, independent query per branch the way it used to (Task #161,
    2026-11-05) -- the two were already meant to use the same window and
    the same math, and the most reliable way to guarantee Total Revenue
    always equals the sum of the Branch Performance cards, under every
    toggle combination, is to make Total Revenue BE that sum by
    construction instead of trusting two separate calculations to agree.
    A specific branch still resolves to its own single-branch
    calculation via _toggled_revenue_from_row, unchanged in spirit
    from before.
    """
    since, until = _current_month_window()
    days_elapsed = (until.date() - since.date()).days + 1

    if branch is None:
        rows = get_branch_performance(
            include_additional_sales=include_additional_sales,
            exclude_discounts=exclude_discounts,
            exclude_vat=exclude_vat,
        )
        total_revenue = sum((r["revenue"] for r in rows), Decimal("0.00"))
        total_units_sold = sum(r["units_sold"] for r in rows)
        total_transactions = sum(r["orders"] for r in rows)
    else:
        tax_rate = BusinessSettings.load().tax_rate_percent
        vat_divisor = Decimal("1") + (tax_rate / Decimal("100"))

        transactions = SalesTransaction.objects.filter(
            status=SalesTransaction.Status.COMPLETED,
            completed_at__gte=since,
            branch=branch,
        )
        transactions = _exclude_synthetic_transactions(transactions)

        rows = transactions.annotate(
            subtotal_all=Sum(
                F("items__quantity") * F("items__unit_price"), output_field=_SUBTOTAL_OUTPUT_FIELD
            ),
            units_all=Sum("items__quantity"),
            subtotal_catalog=Sum(
                F("items__quantity") * F("items__unit_price"),
                filter=Q(items__product_id__isnull=False),
                output_field=_SUBTOTAL_OUTPUT_FIELD,
            ),
            units_catalog=Sum("items__quantity", filter=Q(items__product_id__isnull=False)),
        ).values(
            "subtotal_all",
            "units_all",
            "subtotal_catalog",
            "units_catalog",
            "transaction_discount_category",
            "transaction_discount_type",
            "transaction_discount_amount",
        )

        total_revenue = Decimal("0.00")
        total_units_sold = 0
        total_transactions = 0
        for row in rows:
            if include_additional_sales:
                subtotal, units = row["subtotal_all"], row["units_all"]
            else:
                subtotal, units = row["subtotal_catalog"], row["units_catalog"]
            amount, counted_units = _toggled_revenue_from_row(
                subtotal,
                units,
                row["transaction_discount_category"],
                row["transaction_discount_type"],
                row["transaction_discount_amount"],
                exclude_discounts,
                exclude_vat,
                vat_divisor,
            )
            if amount is None:
                continue
            total_revenue += amount
            total_units_sold += counted_units
            total_transactions += 1

    average_daily_revenue = (total_revenue / days_elapsed) if days_elapsed else Decimal("0.00")

    return {
        "total_revenue": Decimal(total_revenue).quantize(Decimal("0.01")),
        "total_transactions": total_transactions,
        "total_units_sold": total_units_sold,
        "average_daily_revenue": average_daily_revenue.quantize(Decimal("0.01")),
        "days": days_elapsed,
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
    since = _trailing_window_anchor(branch) - timedelta(days=days)
    items = SalesItem.objects.filter(
        transaction__status=SalesTransaction.Status.COMPLETED,
        transaction__completed_at__gte=since,
    )
    items = _exclude_synthetic_transactions(items, cashier_lookup="transaction__cashier__username")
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
    since = _trailing_window_anchor(branch) - timedelta(days=days)
    items = SalesItem.objects.filter(
        transaction__status=SalesTransaction.Status.COMPLETED,
        transaction__completed_at__gte=since,
    )
    items = _exclude_synthetic_transactions(items, cashier_lookup="transaction__cashier__username")
    if branch is not None:
        items = items.filter(transaction__branch=branch)

    return items.aggregate(total=Sum("quantity"))["total"] or 0


def get_product_performance(branch=None, days=30, date_from=None, date_to=None):
    """Per-product performance and growth rate (Fig. 3-29): units sold in
    the current window vs. the equally-sized window immediately before
    it. Products with no sales in either window are omitted -- a 0-to-0
    "growth rate" is meaningless noise, not a real signal.

    Accepts an explicit date_from/date_to range (task #146) as an
    alternative to `days` -- the "current" window becomes exactly that
    range, and "previous" is the immediately-preceding window of the
    same length, same as the days-based behavior.

    Task #142 (client review): two bugs found while auditing the
    Reports module for branch misaggregation.

    1. product__isnull=True rows are now excluded. The real client
       historical-sales backfill (import_branch_sales_history) creates
       SalesItem rows with product=None and a custom_name like
       "Store Sales (Imported)" -- one per revenue stream per day, not
       one per actual product. Before this filter, Django's
       .values("product__id", ...) grouped every single one of those
       rows together under one product_id=None bucket, producing a
       single phantom row with product_name=None whose "units_sold"
       silently summed the *count of imported transactions* across
       ALL THREE BRANCHES and ALL FOUR revenue streams (Store/Cafe AM/
       Cafe PM/Cafe Total) combined -- a textbook misaggregation.
       Reproduced directly: three transactions across two branches and
       two streams collapsed into one {"product_name": None,
       "current_units": 3, ...} row. A None product was never a real
       product to report "performance" on in the first place.

    2. Added branch filtering, matching get_sales_summary's/
       get_weekly_sales_trend's own branch=None pattern. The Reports
       Hub view passes `branch=selected_branch` to those two but never
       to this one, so selecting a branch on that page silently left
       Product Performance showing every branch's data regardless --
       not reachable through the current in-app navigation (nothing
       yet links to reports_hub with ?branch=, confirmed via grep), but
       live, URL-reachable, and inconsistent with its sibling
       functions on the exact same page."""
    current_start, now = _resolve_report_window(days, date_from, date_to, branch)
    previous_start = current_start - (now - current_start)

    def _units_sold_in_range(start, end):
        items = SalesItem.objects.filter(
            product__isnull=False,
            transaction__status=SalesTransaction.Status.COMPLETED,
            transaction__completed_at__gte=start,
            transaction__completed_at__lt=end,
        )
        # Only the forecast bot is excluded here -- unlike every other
        # report aggregate in this module, Product Performance
        # deliberately lets the demo-data account's generated 2020-2026
        # units through (see _exclude_demo_data_transactions' own
        # docstring for why), so a pre-2026-05 date range isn't empty.
        # demo_units_sold tracks how many of a product's units (per
        # window) came from that account specifically, so the caller
        # below can flag a row as including generated data without
        # having to run a second, separate query.
        items = _exclude_forecast_bot_transactions(
            items, cashier_lookup="transaction__cashier__username"
        )
        if branch is not None:
            items = items.filter(transaction__branch=branch)
        return items.values("product__id", "product__name").annotate(
            units_sold=Sum("quantity"),
            demo_units_sold=Sum(
                Case(
                    When(
                        transaction__cashier__username=User.DEMO_DATA_GENERATOR_USERNAME,
                        then="quantity",
                    ),
                    default=0,
                    output_field=IntegerField(),
                )
            ),
        )

    current = {row["product__id"]: row for row in _units_sold_in_range(current_start, now)}
    previous = {
        row["product__id"]: row for row in _units_sold_in_range(previous_start, current_start)
    }

    results = []
    for product_id in set(current) | set(previous):
        current_row = current.get(product_id, {})
        previous_row = previous.get(product_id, {})
        current_units = current_row.get("units_sold", 0)
        previous_units = previous_row.get("units_sold", 0)
        name = (current_row or previous_row)["product__name"]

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
                "includes_demo_data": bool(
                    current_row.get("demo_units_sold") or previous_row.get("demo_units_sold")
                ),
            }
        )

    return sorted(results, key=lambda r: r["current_units"], reverse=True)


def get_resource_consumption_summary(days=30, date_from=None, date_to=None):
    """Resource Consumption Analytics (Fig. 3-30): total materials used,
    total material cost, and cost broken down per finished good produced
    -- all derived from Production's own IngredientUsage records, not a
    separate tracking system.

    Accepts an explicit date_from/date_to range (task #146) as an
    alternative to `days` -- see _resolve_report_window.

    Task #163 (adviser dry-run, 2026-11-05): `total_units_used` used to
    be a single Sum("quantity_used") across every material, regardless
    of unit -- adding 5kg of flour, 2L of milk, and 300 pieces of cup
    lids into one "307" figure, which is meaningless (not a real
    quantity of anything). Replaced with `units_used_by_unit`, a list
    of {unit, unit_display, total} broken out per unit_of_measure, so
    nothing with a different unit is ever summed together. For the
    same reason, `by_material` now also carries each material's own
    unit (`unit`/`unit_display`), both for display (the ticket's "Add a
    Unit column") and so a future consumer of this data can't
    accidentally sum across units either.

    Client review (2026-11-18): unlike Sales-side reports, this function
    does NOT exclude scripts/generate_demo_history.py's generated
    ProductionRecord/IngredientUsage rows (commissary_staff ==
    User.DEMO_DATA_GENERATOR_USERNAME) -- they're included deliberately,
    same reasoning as get_product_performance, so a pre-2026-05 date
    range isn't empty. Each `by_material` row carries its own
    `includes_demo_data` flag (true if any of that material's usage in
    the window came from a generated batch) for a quiet inline label,
    rather than one blanket note for the whole tab -- a window mixing
    real and generated batches for the same material shouldn't claim
    the whole row is fake, or hide that part of it is.
    """
    since, until = _resolve_report_window(days, date_from, date_to)
    usages = IngredientUsage.objects.filter(
        production_record__created_at__gte=since, production_record__created_at__lt=until
    )

    unit_display_map = dict(Product.UnitOfMeasure.choices)

    units_used_by_unit = [
        {
            "unit": row["material__unit_of_measure"],
            "unit_display": unit_display_map.get(
                row["material__unit_of_measure"], row["material__unit_of_measure"]
            ),
            "total": row["total"],
        }
        for row in (
            usages.values("material__unit_of_measure")
            .annotate(total=Sum("quantity_used"))
            .order_by("material__unit_of_measure")
        )
    ]

    total_cost = usages.aggregate(total=Sum(F("quantity_used") * F("material__price")))[
        "total"
    ] or Decimal("0")

    total_produced = (
        ProductionRecord.objects.filter(created_at__gte=since, created_at__lt=until).aggregate(
            total=Sum("quantity_produced")
        )["total"]
        or 0
    )
    cost_per_unit_produced = (total_cost / total_produced) if total_produced else Decimal("0")

    by_material = [
        {
            "material__name": row["material__name"],
            "unit": row["material__unit_of_measure"],
            "unit_display": unit_display_map.get(
                row["material__unit_of_measure"], row["material__unit_of_measure"]
            ),
            "total_used": row["total_used"],
            "total_material_cost": row["total_material_cost"],
            "includes_demo_data": bool(row["demo_usage_count"]),
        }
        for row in (
            usages.values("material__name", "material__unit_of_measure")
            .annotate(
                total_used=Sum("quantity_used"),
                total_material_cost=Sum(F("quantity_used") * F("material__price")),
                demo_usage_count=Sum(
                    Case(
                        When(
                            production_record__commissary_staff__username=(
                                User.DEMO_DATA_GENERATOR_USERNAME
                            ),
                            then=1,
                        ),
                        default=0,
                        output_field=IntegerField(),
                    )
                ),
            )
            .order_by("-total_used")
        )
    ]

    return {
        "units_used_by_unit": units_used_by_unit,
        "total_cost": total_cost,
        "total_produced": total_produced,
        "cost_per_unit_produced": cost_per_unit_produced,
        "by_material": by_material,
        "includes_demo_data": any(m["includes_demo_data"] for m in by_material),
        "days": days,
    }


def get_operational_performance_summary(days=30, date_from=None, date_to=None):
    """Operational Performance (Fig. 3-31): batch completion rate and
    quality pass rate over the window. Average production TIME is
    deliberately not reported here -- ProductionRecord doesn't track a
    start/end duration distinct from created_at, so fabricating a number
    for it would be reporting something we don't actually measure.

    Accepts an explicit date_from/date_to range (task #146) as an
    alternative to `days` -- see _resolve_report_window.

    Client review (2026-11-18): same as get_resource_consumption_summary,
    does NOT exclude scripts/generate_demo_history.py's generated
    ProductionRecord rows -- included deliberately so a pre-2026-05 date
    range isn't empty. Unlike that function, there's no natural per-row
    place for a label here (just aggregate batch/completion/quality
    counts, not a materials breakdown), so `includes_demo_data` is one
    flag for the whole result, for a single quiet inline note."""
    since, until = _resolve_report_window(days, date_from, date_to)
    records = ProductionRecord.objects.filter(created_at__gte=since, created_at__lt=until)

    total_batches = records.count()
    completed_batches = records.filter(status=ProductionRecord.Status.COMPLETED).count()
    passed_batches = records.filter(quality=ProductionRecord.Quality.PASS).count()
    demo_batches = records.filter(
        commissary_staff__username=User.DEMO_DATA_GENERATOR_USERNAME
    ).count()

    completion_rate = (completed_batches / total_batches * 100) if total_batches else None
    quality_pass_rate = (passed_batches / total_batches * 100) if total_batches else None

    return {
        "total_batches": total_batches,
        "completed_batches": completed_batches,
        "completion_rate": completion_rate,
        "passed_batches": passed_batches,
        "quality_pass_rate": quality_pass_rate,
        "includes_demo_data": demo_batches > 0,
        "days": days,
    }


def get_low_stock_alert_count(branch):
    """Reuses Inventory's own low-stock detection (Week 6) rather than
    re-implementing the same rule here -- the Analytics Dashboard's
    low-stock panel (Fig. 3-19) is a summary VIEW of Inventory's data,
    not a second source of truth for what counts as low stock."""
    items = get_branch_inventory(branch, low_stock_only=True)
    return len(items)


def get_sales_history(branch=None, cashier_id=None, date_from=None, date_to=None, product_id=None):
    """Transaction-level Sales History (backend gap assessment: "add a
    filterable sales-history view (branch/cashier/date)"). Unlike the
    other functions in this module, which aggregate across many
    transactions, this returns the individual completed transactions
    themselves -- for looking up or auditing a specific sale, not for
    dashboard totals.

    Only COMPLETED transactions -- a DRAFT (abandoned mid-order) or
    VOIDED sale was never a real, collected sale and has no place in a
    sales history (same exclusion get_sales_summary already applies).

    Client review (2026-11-10): also excludes the synthetic forecast-
    backfill bot's own rows unconditionally -- see
    _exclude_synthetic_transactions. Those were never a real sale either,
    and Sales History is exactly the kind of per-transaction audit view
    where presenting one as an ordinary completed sale would be actively
    misleading, not just an inflated total. The real, migrated
    "historical_import_<branch>" rows are NOT excluded -- see
    get_cashiers_with_sales_history for why those stay.

    `date_from`/`date_to` are inclusive calendar dates (not datetimes) in
    the business's own local time (settings.TIME_ZONE), matching how an
    Owner/Admin actually thinks about "show me Tuesday's sales" rather
    than requiring them to reason about UTC boundaries.

    `product_id` (panel revision, 2026-11-15 -- "verify whether users can
    filter historical sales data based on the selected date range,
    branch, and product"): a transaction is included if ANY of its
    SalesItem rows is for that product -- this is a transaction-level
    view, not a line-item view, so filtering by product surfaces every
    sale that *included* it, same granularity as the branch/cashier
    filters above. `.distinct()` guards against a transaction matching
    more than once if it somehow has multiple line items for the same
    product (e.g. added separately with different modifiers).
    """
    qs = (
        SalesTransaction.objects.filter(status=SalesTransaction.Status.COMPLETED)
        .select_related("branch", "cashier")
        .prefetch_related("items")
    )
    # _exclude_synthetic_transactions_by_cashier_id, not
    # _exclude_synthetic_transactions -- see that helper's own docstring:
    # this view's default (no date filter) page load forces Django's
    # paginator to COUNT() over the entire completed-transaction history
    # on every request, and the join-based exclusion made that far more
    # expensive than it needed to be.
    qs = _exclude_synthetic_transactions_by_cashier_id(qs)

    if branch is not None:
        qs = qs.filter(branch=branch)
    if cashier_id:
        qs = qs.filter(cashier_id=cashier_id)
    if date_from:
        qs = qs.filter(completed_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(completed_at__date__lte=date_to)
    if product_id:
        qs = qs.filter(items__product_id=product_id).distinct()

    return qs.order_by("-completed_at")


def get_cashiers_with_sales_history():
    """Cashiers to offer in the Sales History filter dropdown -- everyone
    who has at least one COMPLETED, non-synthetic transaction, including
    an account since deactivated (a past sale by a now-former cashier is
    still part of the history and still needs to be findable), rather
    than every currently-active Branch Staff account regardless of
    whether they've ever actually made a sale.

    Client review (2026-11-10): the synthetic forecast-backfill bot
    (User.SYNTHETIC_BACKFILL_BOT_USERNAME) is excluded outright -- it was
    showing up here as an ordinary, filterable "cashier" right alongside
    real staff, which misrepresents forecast-only test data as a
    legitimate sales channel. Its own rows are also excluded from
    get_sales_history's results, so there would be nothing to show even
    if it were offered here.

    apps.core's "historical_import_<branch>" accounts are deliberately
    NOT excluded -- their attributed sales are real, migrated history
    (see User.is_historical_import_account), and an Owner/Admin may
    genuinely want to filter Sales History down to just that branch's
    imported record. They're still clearly distinguished from a real
    staff member's name via User.display_name, rather than showing the
    raw "historical_import_<branch>" username (used in
    analytics/sales_history.html instead of get_full_name/username)."""
    from django.contrib.auth import get_user_model

    cashier_ids = (
        _exclude_synthetic_transactions_by_cashier_id(
            SalesTransaction.objects.filter(status=SalesTransaction.Status.COMPLETED)
        )
        .values_list("cashier_id", flat=True)
        .distinct()
    )
    return get_user_model().objects.filter(pk__in=cashier_ids).order_by("username")


def get_products_with_sales_history():
    """Products to offer in the Sales History filter dropdown (panel
    revision, 2026-11-15 -- see get_sales_history's product_id docstring).
    Mirrors get_cashiers_with_sales_history: only products that appear on
    at least one COMPLETED, non-synthetic transaction, same reasoning --
    a product that only ever "sold" through the forecast-coverage
    backfill bot has no real sale to show in this audit view, so it has
    no business being offered as a filter here either."""
    product_ids = (
        _exclude_synthetic_transactions(
            SalesTransaction.objects.filter(status=SalesTransaction.Status.COMPLETED)
        )
        .values_list("items__product_id", flat=True)
        .distinct()
    )
    return Product.objects.filter(pk__in=product_ids).order_by("name")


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
