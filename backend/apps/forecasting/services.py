"""
Orchestration only (Row 10 overview): pulls data via pos, calls the ml/
layer, stores results. Never called synchronously from pos/services.py --
this only ever runs from a scheduled job (Row 10.3), matching the Phase 2
decoupling rule that AI processing must not sit in the live POS request
path.
"""

import datetime

from django.db import models
from django.utils import timezone

from apps.forecasting.ml.forecast_model import _compute_holdout_errors, generate_forecast
from apps.forecasting.ml.data_prep import build_daily_sales_series
from apps.forecasting.models import Forecast
from apps.inventory.models import Product
from apps.pos.models import SalesItem, SalesTransaction


def run_forecast_for_product(branch, product, steps=7):
    """Generates and saves a forecast for one (branch, product) pair.
    Returns the list of created Forecast rows."""
    series = build_daily_sales_series(branch, product)
    result = generate_forecast(series, steps=steps)

    today = timezone.localdate()
    forecasts = []
    for day_offset, predicted_quantity in enumerate(result["predicted_values"], start=1):
        forecasts.append(
            Forecast(
                branch=branch,
                product=product,
                forecast_date=today + datetime.timedelta(days=day_offset),
                predicted_quantity=predicted_quantity,
                model_used=result["model_used"],
                mae=result["mae"],
                nmae=result["nmae"],
                naive_mae=result["naive_mae"],
                naive_nmae=result["naive_nmae"],
            )
        )
    Forecast.objects.bulk_create(forecasts)
    return forecasts


def get_branch_product_pairs_with_sales_history():
    """Only forecast (branch, product) pairs that have ever had at least
    one completed sale -- generating a forecast for a product nobody has
    ever bought at a given branch produces nothing but a flat-zero
    naive-average row, which isn't useful output worth storing."""
    pairs = (
        SalesItem.objects.filter(
            transaction__status=SalesTransaction.Status.COMPLETED, product__isnull=False
        )
        .values_list("transaction__branch_id", "product_id")
        .distinct()
    )
    return list(pairs)


def run_forecast_for_all_products(steps=7):
    """Entry point for the scheduled job (Row 10.3). Runs every (branch,
    product) pair with real sales history; one pair's failure doesn't
    stop the rest from being processed."""
    from apps.accounts.models import Branch

    results = {"succeeded": 0, "failed": []}

    for branch_id, product_id in get_branch_product_pairs_with_sales_history():
        try:
            branch = Branch.objects.get(pk=branch_id)
            product = Product.objects.get(pk=product_id)
            run_forecast_for_product(branch, product, steps=steps)
            results["succeeded"] += 1
        except Exception as exc:
            results["failed"].append(
                {"branch_id": branch_id, "product_id": product_id, "error": str(exc)}
            )

    return results


def run_risk_classification_for_all_inventory():
    """Entry point for the risk-classification scheduled job (Row 11.1).
    Classifies every Inventory row across every branch and saves the
    results -- the dashboard (Week 11.3) reads these saved rows rather
    than re-running the classifier on every page load.

    Excludes discontinued products (Product.is_active=False), same
    exclusion get_resource_status_summary already applies -- found
    missing here on 2026-11-03 when deactivating 5 leftover placeholder
    MATERIAL products (zero real usage, 0/0 stock/threshold) still left
    them showing as "Critical" restocking recommendations on the
    Resource Management page, since that page reads saved
    InventoryRiskScore rows from this job rather than Inventory
    directly. A discontinued item shouldn't be recommended for
    restocking any more than it should count toward Resource Status."""
    from apps.forecasting.ml.risk_classifier import classify_inventory_rows
    from apps.forecasting.models import InventoryRiskScore
    from apps.inventory.models import Inventory

    results = classify_inventory_rows(
        Inventory.objects.select_related("branch", "product").filter(product__is_active=True)
    )

    scores = [
        InventoryRiskScore(
            branch=r["inventory"].branch,
            product=r["inventory"].product,
            risk_level=r["risk_level"],
            # InventoryRiskScore.quantity_on_hand is an Integer snapshot
            # field (unchanged by the client raw-data import -- it's a
            # rounded point-in-time read for the classifier/dashboards,
            # not the authoritative stock figure); Inventory.quantity_on_hand
            # itself is now a Decimal, so this is cast explicitly rather
            # than relying on the ORM's implicit int(Decimal) truncation.
            quantity_on_hand=int(r["quantity_on_hand"]),
            avg_daily_demand=r["avg_daily_demand"],
            days_of_stock_left=r["days_of_stock_left"],
        )
        for r in results
    ]
    InventoryRiskScore.objects.bulk_create(scores)
    return scores


def generate_insights_for_all_branches():
    """Entry point for the insight-generation scheduled job (Row 11.2).
    For each branch with at least one high/medium-risk item, generates a
    stockout-warning insight; runs after risk classification so it has
    fresh data to summarize, not a stale prior run's results."""
    from apps.accounts.models import Branch
    from apps.forecasting.ml.insight_generator import generate_insight
    from apps.forecasting.models import AIInsight, InventoryRiskScore
    from apps.system_config.models import SystemConfiguration

    config = SystemConfiguration.load()

    insights = []
    latest_scores_by_branch = {}
    for score in get_latest_risk_scores().filter(
        risk_level__in=[InventoryRiskScore.RiskLevel.HIGH, InventoryRiskScore.RiskLevel.MEDIUM]
    ):
        latest_scores_by_branch.setdefault(score.branch_id, []).append(score)

    for branch_id, scores in latest_scores_by_branch.items():
        branch = Branch.objects.get(pk=branch_id)
        at_risk_items = ", ".join(f"{s.product.name} ({s.risk_level})" for s in scores[:5])

        message, generated_by_ai = generate_insight(
            "STOCKOUT_WARNING",
            {"branch_name": branch.name, "at_risk_items": at_risk_items},
            force_template=not config.ai_insights_enabled,
        )
        insight = AIInsight.objects.create(
            branch=branch,
            insight_type=AIInsight.InsightType.STOCKOUT_WARNING,
            message=message,
            generated_by_ai=generated_by_ai,
        )
        insights.append(insight)

    return insights


# ---------------------------------------------------------------------
# Row 11.3: AI-Powered Dashboards -- read-side queries only. Everything
# below reads data the scheduled jobs above already computed and saved;
# none of it re-runs Holt-Winters/the classifier/an AI API call on page load
# (Phase 2 decoupling rule).
# ---------------------------------------------------------------------


def get_latest_risk_scores(branch=None):
    """InventoryRiskScore is an append-only log -- every scheduled run
    adds new rows rather than updating old ones (same pattern as
    Forecast). This returns only the MOST RECENT score per (branch,
    product) pair, not every score ever computed -- without this, a
    dashboard would mix fresh and stale risk levels together forever.

    Excludes discontinued products (Product.is_active=False). This is a
    *read-side* companion to run_risk_classification_for_all_inventory's
    own is_active exclusion on the *write* side (2026-11-03 fix,
    "Exclude discontinued products from nightly risk classification"):
    that earlier fix only stops the nightly job from scoring an inactive
    product going forward -- it does nothing about a score the job
    already wrote before the product was deactivated. Without this
    filter, that leftover score stays the "latest" one for that
    (branch, product) pair forever, since no future run will ever
    supersede it once the product is excluded from classification.
    Confirmed live on 2026-11-03: deactivating 5 placeholder MATERIAL
    products removed them from Resource Monitoring immediately (that
    view queries Inventory/Product directly) but left them showing as
    "Critical" on the Resource Management page and in AI Insights,
    because both read through this function."""
    from apps.forecasting.models import InventoryRiskScore

    queryset = InventoryRiskScore.objects.filter(product__is_active=True).select_related(
        "branch", "product"
    )
    if branch is not None:
        queryset = queryset.filter(branch=branch)

    latest_ids = (
        queryset.values("branch_id", "product_id")
        .annotate(latest_id=models.Max("id"))
        .values_list("latest_id", flat=True)
    )
    return InventoryRiskScore.objects.filter(pk__in=latest_ids).select_related("branch", "product")


def calculate_recommended_reorder_quantity(avg_daily_demand, quantity_on_hand, target_days=14):
    """A simple, explainable restocking suggestion: order enough to cover
    `target_days` of average demand, accounting for what's already on
    hand. Deliberately not a sophisticated reorder-point optimization --
    that's a much bigger topic than this capstone's scope, and an honest
    simple formula beats a falsely sophisticated-looking one.

    Backend gap assessment item 22: this intentionally runs on
    InventoryRiskScore.avg_daily_demand (a 30-day trailing actual-sales
    average -- see ml/risk_classifier.py), NOT on Forecast.predicted_quantity
    (the Holt-Winters model's own output, shown separately on the
    Forecasting Dashboard). The two pipelines are deliberately decoupled
    rather than wired together, since a reorder suggestion should reflect
    what has actually been selling, not a short-horizon statistical
    prediction that can be noisy for a slow-moving product. The UI makes
    this explicit (see templates/forecasting/decision_support.html and
    resource_management_dashboard.html) so a reviewer doesn't assume the
    AI forecast drives this number."""
    if avg_daily_demand <= 0:
        return 0
    needed = (avg_daily_demand * target_days) - quantity_on_hand
    return max(0, round(needed))


def get_critical_alerts(branch=None):
    """HIGH-risk items with a recommended reorder quantity attached --
    the core "automated restocking recommendations" (Fig. 3-21).

    Skips a HIGH-risk score whose recommended_reorder_quantity is 0.
    Found live on 2026-11-03: a finished good with zero stock AND zero
    historical demand at a branch (i.e. a real menu item that simply
    hasn't launched there yet, not a stockout) is classified HIGH risk
    by the same "zero stock" rule that flags a genuine stockout --
    calculate_recommended_reorder_quantity correctly returns 0 for it
    (avg_daily_demand <= 0 short-circuits to "nothing to order"), but
    the alert was still being listed as "Critical: Restock Needed"
    anyway. A critical alert that recommends ordering nothing isn't
    actionable, so it isn't a real alert -- this affected ~150 of ~155
    rows on the Decision Support page (every branch x every menu item
    never yet sold there), compared to the handful of genuine
    low-stock alerts (e.g. White sugar, 1st class Pacific)."""
    alerts = []
    for score in get_latest_risk_scores(branch).filter(risk_level="HIGH"):
        recommended_reorder_quantity = calculate_recommended_reorder_quantity(
            score.avg_daily_demand, score.quantity_on_hand
        )
        if recommended_reorder_quantity <= 0:
            continue
        alerts.append(
            {
                "score": score,
                "recommended_reorder_quantity": recommended_reorder_quantity,
            }
        )
    return alerts


def get_restocking_alert_cards(branch=None):
    """Capstone panel/defense feedback (2026-11-24): Decision Support
    previously rendered one card per AIInsight row, and since
    generate_insights_for_all_branches (Row 11.2) APPENDS a new
    STOCKOUT_WARNING insight per at-risk branch every night rather than
    updating an existing one, the same branch's alert kept reappearing
    once per night it ran, as a single long sentence
    ("Branch: the following items are at risk ... Item A (HIGH), Item B
    (HIGH) ... Consider restocking soon.").

    This reshapes that into one structured card per branch: only the
    single latest insight per branch (deduped here, not by changing how
    insights are generated or stored), with its at-risk items reread
    live from get_latest_risk_scores -- the exact same
    InventoryRiskScore data generate_insights_for_all_branches itself
    summarized into that insight's message, not a re-parse of the
    free-text sentence (which can't be done reliably for a real
    AI-generated sentence anyway).

    Deliberately still HIGH/MEDIUM only, matching
    generate_insights_for_all_branches's own filter exactly -- this is a
    display reorganization, not a change to which items count as "at
    risk". Items are already sorted HIGH before MEDIUM, then
    alphabetically by product name within each level (capstone client
    review, 2026-11-24: the per-branch chip list became a table, which
    needed that sort order spelled out explicitly -- it was already the
    order this function produced)."""
    from apps.forecasting.models import AIInsight, InventoryRiskScore

    insights = (
        AIInsight.objects.filter(insight_type=AIInsight.InsightType.STOCKOUT_WARNING)
        .select_related("branch")
        .order_by("-generated_at")
    )
    if branch is not None:
        insights = insights.filter(branch=branch)

    # Already ordered newest-first above, so the first insight seen for
    # a given branch_id here is that branch's latest one.
    latest_insight_by_branch = {}
    for insight in insights:
        latest_insight_by_branch.setdefault(insight.branch_id, insight)

    risk_priority = {
        InventoryRiskScore.RiskLevel.HIGH: 0,
        InventoryRiskScore.RiskLevel.MEDIUM: 1,
        InventoryRiskScore.RiskLevel.LOW: 2,
    }

    cards = []
    for insight in latest_insight_by_branch.values():
        scores = get_latest_risk_scores(insight.branch).filter(
            risk_level__in=[InventoryRiskScore.RiskLevel.HIGH, InventoryRiskScore.RiskLevel.MEDIUM]
        )
        items = sorted(scores, key=lambda s: (risk_priority.get(s.risk_level, 99), s.product.name))
        # Capstone client review (2026-11-24): the chip-list -> table
        # reformat adds a Recommended Reorder column, computed the exact
        # same way get_critical_alerts already computes it for its own
        # table -- not a new calculation, just also attached here
        # (transient attribute, never saved) so the per-branch table can
        # show it without a second query per row.
        for score in items:
            score.recommended_reorder_quantity = calculate_recommended_reorder_quantity(
                score.avg_daily_demand, score.quantity_on_hand
            )
        cards.append(
            {
                "branch": insight.branch,
                "generated_at": insight.generated_at,
                "generated_by_ai": insight.generated_by_ai,
                "items": items,
                "item_count": len(items),
            }
        )

    cards.sort(key=lambda c: c["branch"].name)
    return cards


def get_slow_moving_products(branch=None, limit=5):
    """Products with real stock on hand but very low sales velocity
    (Fig. 3-21). Items with zero avg_daily_demand AND zero stock are
    excluded -- there's nothing actionable about a product nobody
    stocks and nobody buys."""
    scores = (
        get_latest_risk_scores(branch)
        .filter(quantity_on_hand__gt=0)
        .order_by("avg_daily_demand")[: limit * 2]
    )
    return list(scores)[:limit]


def get_peak_hour(branch=None, days=30):
    """The hour of day (0-23) with the most completed transactions over
    the recent window -- a genuine, simple "peak hour" signal computed
    directly from real transaction timestamps, not a fabricated metric."""
    from datetime import timedelta

    since = timezone.now() - timedelta(days=days)
    transactions = SalesTransaction.objects.filter(
        status=SalesTransaction.Status.COMPLETED, completed_at__gte=since
    )
    if branch is not None:
        transactions = transactions.filter(branch=branch)

    hour_counts = {}
    for completed_at in transactions.values_list("completed_at", flat=True):
        local_hour = timezone.localtime(completed_at).hour
        hour_counts[local_hour] = hour_counts.get(local_hour, 0) + 1

    if not hour_counts:
        return None

    peak_hour = max(hour_counts, key=hour_counts.get)
    return {
        "hour": peak_hour,
        "transaction_count": hour_counts[peak_hour],
        # Capstone client review (2026-11-24): Decision Support's Peak
        # Hour card gets a small by-hour volume chart -- additive only,
        # the same hour_counts this function already computed, just also
        # surfaced as a full 24-length list (0 for any hour with no
        # transactions) rather than collapsed down to just the single
        # peak. Which hour is picked as "peak" above is unchanged.
        "hourly_counts": [hour_counts.get(h, 0) for h in range(24)],
    }


def _local_day_range(day):
    """The half-open [start, end) datetime range, in the active
    timezone, covering one calendar day -- expressed with completed_at__
    gte/__lt rather than completed_at__date=day so the query can use a
    plain index on completed_at. completed_at__date=... compiles (on
    SQLite) to a wrapped django_datetime_cast_date(completed_at)=...
    expression that cannot use a plain index at all, forcing a full
    table scan -- confirmed as the dominant cause of a 50x-3,000x
    slowdown under a ~270,000-row stress test (capstone panel revision,
    Dr. Rowell M. Hernandez, 2026-11-27); see
    apps.pos.models.SalesTransaction.Meta.indexes for the matching
    index this is designed to use."""
    start = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))
    end = start + datetime.timedelta(days=1)
    return start, end


def had_any_sales_yesterday(branch=None):
    """Capstone panel/defense feedback (2026-11-24): whether ANY
    completed sale happened yesterday, branch-scoped the same way
    detect_unusual_patterns() is. Used purely to decide, at display
    time, whether Decision Support shows one consolidated "no sales
    recorded yesterday" line instead of every product's "dropped to
    zero" anomaly individually -- it does not change
    detect_unusual_patterns()'s own calculation in any way.

    Uses a half-open completed_at range (_local_day_range) rather than
    completed_at__date=yesterday -- see that helper's docstring. This
    matters most precisely when the real answer is False: .exists()
    can short-circuit on the first match, but proving there is NO match
    requires scanning every row that could match, and an unindexed
    completed_at__date lookup means scanning the WHOLE table to do
    that -- exactly the "no sales recorded yesterday" case this
    function exists to detect."""
    from datetime import timedelta

    yesterday = timezone.localdate() - timedelta(days=1)
    start, end = _local_day_range(yesterday)
    transactions = SalesTransaction.objects.filter(
        status=SalesTransaction.Status.COMPLETED, completed_at__gte=start, completed_at__lt=end
    )
    if branch is not None:
        transactions = transactions.filter(branch=branch)
    return transactions.exists()


def detect_unusual_patterns(branch=None, weeks_of_history=4):
    """Flags a product whose sales YESTERDAY deviated sharply (more than
    50% above or below) from that same weekday's average over the last
    few weeks. A simple, genuinely computable anomaly signal -- not a
    statistical model, just a real comparison against real history.

    Rewritten (capstone panel revision, Dr. Rowell M. Hernandez,
    2026-11-27 -- stress-test benchmark at ~270,000 rows) from a
    per-product Python loop issuing ~5 separate queries each (one per
    comparison week plus one for yesterday -- roughly weeks_of_history+1
    queries x however many distinct products exist) down to ONE
    aggregate query covering the whole comparison window, plus one
    batched Product fetch for whatever gets flagged. The per-product
    loop wasn't just "more queries": each one filtered on
    completed_at__date=..., which (see _local_day_range) cannot use a
    plain index on SQLite, so every one of those queries was ALSO a
    full table scan -- the combination was the dominant cause of a
    documented ~3,000x slowdown at that data volume (confirmed via
    scripts/benchmark_report_performance.py). The anomaly-selection math
    itself (same-weekday baseline, >50% deviation threshold, "no
    baseline/zero baseline -> skip") is byte-for-byte unchanged -- only
    how the underlying daily totals are fetched changed, verified
    against the pre-existing TestDetectUnusualPatterns tests."""
    from datetime import timedelta

    from django.db.models.functions import TruncDate

    yesterday = timezone.localdate() - timedelta(days=1)
    weekday = yesterday.weekday()
    comparison_start = yesterday - timedelta(weeks=weeks_of_history)

    window_start, _ = _local_day_range(comparison_start)
    _, window_end = _local_day_range(yesterday)

    items = SalesItem.objects.filter(
        transaction__status=SalesTransaction.Status.COMPLETED,
        transaction__completed_at__gte=window_start,
        transaction__completed_at__lt=window_end,
    )
    if branch is not None:
        items = items.filter(transaction__branch=branch)

    daily_totals = (
        items.annotate(day=TruncDate("transaction__completed_at"))
        .values("day", "product_id")
        .annotate(total=models.Sum("quantity"))
    )

    # {(date, product_id): units sold that day}. Only products that sold
    # at least once somewhere in [comparison_start, yesterday] appear
    # here -- equivalent to the original's full all-time product list,
    # since a product absent from this window would have an all-zero
    # same_weekday_totals below and be skipped anyway (see the original
    # docstring's "if not same_weekday_totals or sum(...) == 0: continue").
    totals_by_day_product = {}
    product_ids_seen = set()
    for row in daily_totals:
        if row["product_id"] is None:
            continue
        totals_by_day_product[(row["day"], row["product_id"])] = row["total"] or 0
        product_ids_seen.add(row["product_id"])

    raw_anomalies = []
    for product_id in product_ids_seen:
        yesterday_units = totals_by_day_product.get((yesterday, product_id), 0)

        same_weekday_totals = []
        check_date = yesterday - timedelta(weeks=1)
        while check_date >= comparison_start:
            if check_date.weekday() == weekday:
                same_weekday_totals.append(totals_by_day_product.get((check_date, product_id), 0))
            check_date -= timedelta(days=1)

        if not same_weekday_totals or sum(same_weekday_totals) == 0:
            continue

        baseline = sum(same_weekday_totals) / len(same_weekday_totals)
        if baseline == 0:
            continue

        deviation_pct = ((yesterday_units - baseline) / baseline) * 100
        if abs(deviation_pct) > 50:
            raw_anomalies.append(
                {
                    "product_id": product_id,
                    "yesterday_units": yesterday_units,
                    "baseline_average": round(baseline, 1),
                    "deviation_pct": round(deviation_pct, 1),
                }
            )

    if not raw_anomalies:
        return []

    products_by_id = Product.objects.in_bulk(a["product_id"] for a in raw_anomalies)
    anomalies = []
    for a in raw_anomalies:
        anomalies.append(
            {
                "product": products_by_id[a["product_id"]],
                "yesterday_units": a["yesterday_units"],
                "baseline_average": a["baseline_average"],
                "deviation_pct": a["deviation_pct"],
            }
        )
    return anomalies


def get_latest_forecast_batch(branch=None):
    """Forecast is also an append-only log -- returns just the most
    recent generation run's rows, identified by generated_at falling
    within a short window of the single most recent timestamp (one
    scheduled job run creates all its rows within seconds of each
    other, at this data scale)."""
    from datetime import timedelta

    from apps.forecasting.models import Forecast

    queryset = Forecast.objects.select_related("branch", "product")
    if branch is not None:
        queryset = queryset.filter(branch=branch)

    latest = queryset.order_by("-generated_at").first()
    if latest is None:
        return Forecast.objects.none()

    window_start = latest.generated_at - timedelta(minutes=5)
    return queryset.filter(generated_at__gte=window_start)


def group_forecasts_by_product(forecasts):
    """Latest Forecast Detail reorganization (client review, 2026-11-09):
    the flat table (one row per product/branch/day -- 378 rows at this
    data scale) was unusable. Groups the already-fetched forecast rows
    (get_latest_forecast_batch's queryset) by Product, sorted by
    forecast_date ascending within each group, with a per-product model
    summary string for the group's collapsed header line.

    Pure display reorganization -- doesn't touch model_used,
    predicted_quantity, mae, or any Forecast row; grouping and sorting
    only. Groups are returned sorted by product name for a stable,
    predictable order regardless of the input queryset's own ordering.
    """
    groups_by_product = {}
    for row in forecasts:
        group = groups_by_product.setdefault(row.product_id, {"product": row.product, "rows": []})
        group["rows"].append(row)

    result = []
    for group in groups_by_product.values():
        rows = sorted(group["rows"], key=lambda r: r.forecast_date)
        has_model = any(r.model_used != "NAIVE_AVERAGE" for r in rows)
        has_naive = any(r.model_used == "NAIVE_AVERAGE" for r in rows)
        if has_model and has_naive:
            model_summary = "Statistical Model & Simple Average mixed"
        elif has_model:
            model_summary = "Statistical Model"
        else:
            model_summary = "Simple Average"

        result.append(
            {
                "product": group["product"],
                "rows": rows,
                "prediction_count": len(rows),
                "model_summary": model_summary,
                "all_model": has_model and not has_naive,
                "all_naive": has_naive and not has_model,
                "mixed": has_model and has_naive,
            }
        )

    result.sort(key=lambda g: g["product"].name)
    return result


def get_forecast_model_breakdown(forecast_groups):
    """Product-level counts for the Latest Forecast Detail summary chip
    (client review, 2026-11-09), e.g. "22 products forecasted -- 10
    using Statistical Model, 12 using Simple Average". Deliberately
    counts PRODUCTS in each bucket (from group_forecasts_by_product's
    output), not individual predictions -- that's what
    summary['model_count']/['naive_count'] already cover, and those stay
    untouched for the existing KPI cards and fallback banner."""
    return {
        "all_model_count": sum(1 for g in forecast_groups if g["all_model"]),
        "all_naive_count": sum(1 for g in forecast_groups if g["all_naive"]),
        "mixed_count": sum(1 for g in forecast_groups if g["mixed"]),
    }


def get_forecasting_dashboard_summary(branch=None):
    """Model accuracy, data points, predictions made, and an approximate
    confidence level (Fig. 3-25) -- all derived honestly from the latest
    forecast run, not invented. `avg_confidence_pct` is explicitly a
    rough heuristic (1 - MAE/demand), not a real statistical confidence
    interval -- documented as such rather than presented as more
    rigorous than it is."""
    from apps.system_config.models import SystemConfiguration

    accuracy_threshold = SystemConfiguration.load().forecast_accuracy_nmae_threshold

    batch = get_latest_forecast_batch(branch)
    rows = list(batch)

    if not rows:
        return {
            "predictions_made": 0,
            "products_forecasted": 0,
            "avg_mae": None,
            "avg_nmae": None,
            "avg_naive_mae": None,
            "avg_naive_nmae": None,
            "nmae_improvement_pct": None,
            "holtwinters_beats_naive": None,
            "avg_confidence_pct": None,
            "model_count": 0,
            "naive_count": 0,
            "accuracy_threshold": accuracy_threshold,
            "forecasts_evaluated_for_accuracy": 0,
            "forecasts_meeting_accuracy_threshold": None,
            "pct_meeting_accuracy_threshold": None,
        }

    maes = [r.mae for r in rows if r.mae is not None]
    avg_mae = round(sum(maes) / len(maes), 2) if maes else None

    # Averaging NMAE directly (not re-deriving it from avg_mae) --
    # products are excluded individually when their own holdout window
    # had zero mean demand, same rule as the per-row value.
    nmaes = [r.nmae for r in rows if r.nmae is not None]
    avg_nmae = round(sum(nmaes) / len(nmaes), 4) if nmaes else None

    # Baseline comparison (Revision #69): the naive method's own MAE/NMAE,
    # computed over the identical train/holdout split as Holt-Winters for
    # each product, so this is an apples-to-apples comparison rather than
    # naive run over different data.
    naive_maes = [r.naive_mae for r in rows if r.naive_mae is not None]
    avg_naive_mae = round(sum(naive_maes) / len(naive_maes), 2) if naive_maes else None

    naive_nmaes = [r.naive_nmae for r in rows if r.naive_nmae is not None]
    avg_naive_nmae = round(sum(naive_nmaes) / len(naive_nmaes), 4) if naive_nmaes else None

    # Whether Holt-Winters shows a measurable improvement over the naive
    # baseline, per the adviser's explicit request to "report whether
    # Holt-Winters provides a measurable improvement." Compared on NMAE
    # (normalized, so it's comparable across products) rather than raw
    # MAE. A small positive-noise threshold (0.5%) keeps a statistical
    # tie from being reported as an "improvement".
    nmae_improvement_pct = None
    holtwinters_beats_naive = None
    if avg_nmae is not None and avg_naive_nmae is not None and avg_naive_nmae > 0:
        nmae_improvement_pct = round(100 * (avg_naive_nmae - avg_nmae) / avg_naive_nmae, 1)
        holtwinters_beats_naive = nmae_improvement_pct > 0.5

    confidences = []
    for r in rows:
        if r.mae is not None and r.predicted_quantity > 0:
            confidence = max(0.0, min(100.0, 100 * (1 - r.mae / max(r.predicted_quantity, 1))))
            confidences.append(confidence)
    avg_confidence_pct = round(sum(confidences) / len(confidences), 1) if confidences else None

    # Revision #63 (adviser's MAJOR CONCERN): how many of this batch's
    # forecasts actually meet the configurable accuracy threshold, so the
    # dashboard can show a real pass/fail count instead of just an
    # average error number nobody is checking against anything. Only
    # forecasts with an NMAE to judge are counted either way -- a NAIVE
    # fallback row with no holdout history is "unrated", not "failing".
    evaluated = [r for r in rows if r.nmae is not None]
    forecasts_meeting_accuracy_threshold = (
        sum(1 for r in evaluated if r.nmae <= accuracy_threshold) if evaluated else None
    )
    pct_meeting_accuracy_threshold = (
        round(100 * forecasts_meeting_accuracy_threshold / len(evaluated), 1) if evaluated else None
    )

    return {
        "predictions_made": len(rows),
        "products_forecasted": len({r.product_id for r in rows}),
        "avg_mae": avg_mae,
        "avg_nmae": avg_nmae,
        "avg_naive_mae": avg_naive_mae,
        "avg_naive_nmae": avg_naive_nmae,
        "nmae_improvement_pct": nmae_improvement_pct,
        "holtwinters_beats_naive": holtwinters_beats_naive,
        "avg_confidence_pct": avg_confidence_pct,
        "accuracy_threshold": accuracy_threshold,
        "forecasts_evaluated_for_accuracy": len(evaluated),
        "forecasts_meeting_accuracy_threshold": forecasts_meeting_accuracy_threshold,
        "pct_meeting_accuracy_threshold": pct_meeting_accuracy_threshold,
        "model_count": sum(1 for r in rows if r.model_used.startswith("HoltWinters")),
        "naive_count": sum(1 for r in rows if r.model_used == "NAIVE_AVERAGE"),
    }


def get_weekly_demand_pattern(branch=None):
    """Total predicted units per forecast date, across all products --
    feeds the 7-day forecast chart on the Forecasting Dashboard
    (Fig. 3-25)."""
    batch = get_latest_forecast_batch(branch)
    by_date = {}
    for row in batch:
        by_date.setdefault(row.forecast_date, 0.0)
        by_date[row.forecast_date] += row.predicted_quantity

    return [
        {"date": date.strftime("%b %d"), "predicted_total": round(total, 1)}
        for date, total in sorted(by_date.items())
    ]


def get_demand_forecast_label(branch=None):
    """High/Medium/Low label for the Dashboard Home Demand Forecast KPI
    card (Fig. 3-19's "Demand Forecast: High, Next 7 days").

    Derived from real data: the Holt-Winters forecast's average predicted
    daily units over the upcoming window (get_weekly_demand_pattern), compared
    against the trailing 30-day actual average daily units sold
    (apps.analytics.get_sales_summary -- imported lazily here to avoid a
    module-level circular import between forecasting and analytics).

    Thresholds (>=15% above trailing average -> High, <=15% below ->
    Low, otherwise Medium) are a straightforward heuristic, not a
    statistically derived cutoff -- documented as such rather than
    presented as more rigorous than it is, same spirit as
    get_forecasting_dashboard_summary's own avg_confidence_pct note.
    """
    from apps.analytics.services import get_sales_summary

    pattern = get_weekly_demand_pattern(branch)
    if not pattern:
        return {"label": "Insufficient Data", "window_days": 0}

    avg_predicted_daily = sum(p["predicted_total"] for p in pattern) / len(pattern)

    trailing = get_sales_summary(branch=branch, days=30)
    avg_actual_daily = trailing["total_units_sold"] / 30 if trailing["total_units_sold"] else 0

    if avg_actual_daily == 0:
        label = "Insufficient Data"
    else:
        delta_pct = (avg_predicted_daily - avg_actual_daily) / avg_actual_daily
        if delta_pct >= 0.15:
            label = "High"
        elif delta_pct <= -0.15:
            label = "Low"
        else:
            label = "Medium"

    return {
        "label": label,
        "window_days": len(pattern),
        "avg_predicted_daily": round(avg_predicted_daily, 1),
        "avg_actual_daily": round(avg_actual_daily, 1),
    }


def get_resource_management_dashboard_data(days=30):
    """Combines Week 9's resource consumption summary with a category
    breakdown (for a pie chart) and restocking recommendations scoped to
    raw materials specifically (Fig. 3-26).

    NOTE (corrected pre-defense review): an earlier version of this
    docstring claimed raw materials only ever have Inventory rows at the
    commissary, and that this is why the results below aren't filtered
    by the page's branch selector. That claim is false for the real
    client dataset -- several branches (e.g. Lipa City) do stock their
    own material Inventory rows (confirmed via direct query). The
    results here are still deliberately NOT filtered by the page's
    branch selector (branch=None below, same as before), but that is now
    a known, intentional scope choice -- materials-wide restocking
    alerts across every branch that stocks materials, same table either
    way -- rather than something forced by a commissary-only assumption
    that doesn't hold. The `material_alerts` the template renders each
    carry their own `score.branch`, which the template now shows per row
    so a materials-wide list reads correctly even when one material has
    more than one alert (one per branch).
    """
    from apps.analytics.services import get_resource_consumption_summary

    consumption = get_resource_consumption_summary(days=days)

    # Client review (2026-11-09): widened from Product.ProductType.MATERIAL
    # alone to Product.MATERIAL_TYPES -- Packaging Material is now its own
    # product_type (not a MATERIAL row tagged category=PACKAGING), and a
    # packaging restocking risk belongs in this materials-wide list just
    # as much as a food-material one does.
    material_alerts = []
    for score in get_latest_risk_scores(branch=None).filter(
        risk_level__in=["HIGH", "MEDIUM"], product__product_type__in=Product.MATERIAL_TYPES
    ):
        material_alerts.append(
            {
                "score": score,
                "recommended_reorder_quantity": calculate_recommended_reorder_quantity(
                    score.avg_daily_demand, score.quantity_on_hand
                ),
            }
        )

    return {"consumption": consumption, "material_alerts": material_alerts}


# The nightly insight-generation job (Week 11) refreshes AIInsight rows once
# a day -- an insight older than one refresh cycle is flagged as "stale" so
# it can't be mistaken for current advice after inventory/forecast values
# have since changed (Revision #86, adviser's final review).
INSIGHT_STALE_AFTER = datetime.timedelta(hours=24)


def annotate_insight_staleness(insights):
    """Sets a transient `is_stale` attribute on each AIInsight instance
    (not stored -- staleness is relative to "now", not a fact about the
    row itself). Returns the same list/queryset materialized as a list,
    so templates can read `insight.is_stale` directly."""
    insights = list(insights)
    now = timezone.now()
    for insight in insights:
        insight.is_stale = (now - insight.generated_at) > INSIGHT_STALE_AFTER
    return insights


def generate_accuracy_report(branches=None, products=None, holdout_days=7, as_of=None):
    """Revision #58 (adviser's finding): `_compute_holdout_mae`/
    `_compute_holdout_errors` already train strictly on the data before
    the holdout window and evaluate only on the held-out tail -- no
    leakage in the general code path. But nothing in the repo pinned down
    the EXACT dates behind the manuscript's Table 4-10 figures (the
    adviser specifically flagged Sept 24-30, 2026 as unreproducible from
    the repo as it stood). This is that reproducible entry point: given
    an explicit `as_of` cutoff, it runs the identical evaluation code the
    live forecasting pipeline already uses, for an explicit, named set of
    (branch, product) pairs, and reports exactly what was evaluated and
    over what date range -- not a new accuracy methodology, just making
    the existing one citable.

    `branches`/`products`: iterables to restrict the evaluation to (e.g.
    the adviser's chosen "representative high/moderate/low-volume
    products" from item #67). None means "all active, non-commissary
    branches" / "all active products" respectively.

    `as_of`: a timezone-aware datetime to evaluate as of (the holdout
    window becomes the `holdout_days` days immediately before this date).
    None means "now" -- i.e. a fresh run always evaluates against the
    most recently completed days, same as build_daily_sales_series's own
    default. Recorded in the report either way, so a run is self-
    documenting about exactly which dates it covers.

    Returns a dict: {"as_of", "holdout_start_date", "holdout_end_date",
    "holdout_days", "rows": [...], "products_evaluated",
    "products_skipped_insufficient_history", "avg_mae", "avg_nmae"}. Each
    row is {"branch", "product", "mae", "nmae", "naive_mae",
    "naive_nmae"} -- None for all four when that (branch, product) pair
    didn't have enough history to hold anything out, same honest "we
    don't know yet" as generate_forecast itself, not a fabricated score.
    """
    from apps.accounts.models import Branch

    reference_time = as_of if as_of is not None else timezone.now()
    today_midnight = reference_time.replace(hour=0, minute=0, second=0, microsecond=0)
    holdout_end_date = (today_midnight - datetime.timedelta(days=1)).date()
    holdout_start_date = (today_midnight - datetime.timedelta(days=holdout_days)).date()

    branch_list = (
        list(branches)
        if branches is not None
        else list(Branch.objects.filter(is_active=True, is_commissary=False))
    )
    product_list = (
        list(products) if products is not None else list(Product.objects.filter(is_active=True))
    )

    rows = []
    for branch in branch_list:
        for product in product_list:
            series = build_daily_sales_series(branch, product, as_of=as_of)
            errors = _compute_holdout_errors(series, holdout_days=holdout_days)
            rows.append(
                {
                    "branch": branch.name,
                    "product": product.name,
                    "mae": errors["mae"],
                    "nmae": errors["nmae"],
                    "naive_mae": errors["naive_mae"],
                    "naive_nmae": errors["naive_nmae"],
                }
            )

    evaluated = [r for r in rows if r["mae"] is not None]
    skipped = [r for r in rows if r["mae"] is None]
    avg_mae = round(sum(r["mae"] for r in evaluated) / len(evaluated), 2) if evaluated else None
    nmaes = [r["nmae"] for r in evaluated if r["nmae"] is not None]
    avg_nmae = round(sum(nmaes) / len(nmaes), 4) if nmaes else None

    return {
        "as_of": reference_time.isoformat(),
        "holdout_start_date": holdout_start_date.isoformat(),
        "holdout_end_date": holdout_end_date.isoformat(),
        "holdout_days": holdout_days,
        "rows": rows,
        "products_evaluated": len(evaluated),
        "products_skipped_insufficient_history": len(skipped),
        "avg_mae": avg_mae,
        "avg_nmae": avg_nmae,
    }
