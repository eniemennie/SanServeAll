"""
Tests for Week 11 (batch 2): AI-Powered Decision Support (Row 11.3a),
Forecasting Dashboard (Row 11.3b), Resource Management Dashboard
(Row 11.3c). Focused heavily on the "latest per branch/product" logic,
since Forecast and InventoryRiskScore are append-only logs that a naive
query would otherwise mix stale and fresh rows together on.
"""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Branch, Role, User
from conftest import verify_otp_for_client
from apps.forecasting import services
from apps.forecasting.models import AIInsight, Forecast, InventoryRiskScore
from apps.inventory.models import Product
from apps.pos.models import SalesItem, SalesTransaction

pytestmark = pytest.mark.django_db


@pytest.fixture
def branch():
    return Branch.objects.create(name="Lipa City", code="LIPA")


@pytest.fixture
def cashier(branch):
    role = Role.objects.create(name=Role.BRANCH_STAFF)
    return User.objects.create_user(
        username="cashier1", password="testpass123", role=role, branch=branch
    )


@pytest.fixture
def owner():
    role = Role.objects.create(name=Role.OWNER_ADMIN)
    return User.objects.create_user(username="owner1", password="testpass123", role=role)


@pytest.fixture
def owner_client(client, owner):
    client.force_login(owner)
    verify_otp_for_client(client, owner)
    return client


@pytest.fixture
def latte():
    return Product.objects.create(name="Spanish Latte", price="125.00")


def _completed_sale(branch, cashier, product, quantity, days_ago=0, hour=None):
    when = timezone.now() - timedelta(days=days_ago)
    if hour is not None:
        # get_peak_hour() reports LOCAL wall-clock hour (a business owner
        # thinks in local time, not UTC) -- so the requested hour must be
        # set on the LOCAL representation, not on the UTC-based `when`
        # directly, or it's off by the local UTC offset (Asia/Manila is
        # UTC+8, so setting UTC hour=9 directly produces local hour=17).
        when = timezone.localtime(when).replace(hour=hour, minute=0, second=0, microsecond=0)
    transaction = SalesTransaction.objects.create(
        branch=branch,
        cashier=cashier,
        status=SalesTransaction.Status.COMPLETED,
        payment_method="CASH",
        amount_tendered="1000.00",
        completed_at=when,
    )
    SalesItem.objects.create(
        transaction=transaction, product=product, unit_price=product.price, quantity=quantity
    )
    return transaction


class TestGetLatestRiskScores:
    def test_only_returns_the_most_recent_score_per_pair(self, branch, latte):
        """The critical correctness property: an old stale score must
        not appear alongside a newer one for the same product/branch."""
        InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="LOW",
            quantity_on_hand=500,
            avg_daily_demand=1.0,
            days_of_stock_left=500.0,
        )
        newest = InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="HIGH",
            quantity_on_hand=1,
            avg_daily_demand=5.0,
            days_of_stock_left=0.2,
        )

        latest = list(services.get_latest_risk_scores(branch))
        assert len(latest) == 1
        assert latest[0].pk == newest.pk
        assert latest[0].risk_level == "HIGH"

    def test_branch_filter_scopes_correctly(self, branch, latte):
        other_branch = Branch.objects.create(name="Batangas City", code="BATANGAS")
        InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="LOW",
            quantity_on_hand=100,
            avg_daily_demand=1.0,
            days_of_stock_left=100.0,
        )
        InventoryRiskScore.objects.create(
            branch=other_branch,
            product=latte,
            risk_level="HIGH",
            quantity_on_hand=1,
            avg_daily_demand=5.0,
            days_of_stock_left=0.2,
        )

        latest = list(services.get_latest_risk_scores(branch))
        assert len(latest) == 1
        assert latest[0].branch == branch

    def test_excludes_a_discontinued_products_leftover_score(self, branch, latte):
        """Regression test for the 2026-11-03 finding: a product
        deactivated AFTER its most recent score was written must not
        keep showing as that score forever -- run_risk_classification_
        for_all_inventory already won't write a new one for it, so
        without this exclusion here too, the stale score would be
        the "latest" permanently."""
        InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="HIGH",
            quantity_on_hand=0,
            avg_daily_demand=5.0,
            days_of_stock_left=0.0,
        )
        latte.is_active = False
        latte.save()

        latest = list(services.get_latest_risk_scores(branch))
        assert latest == []


class TestCalculateRecommendedReorderQuantity:
    def test_zero_demand_recommends_nothing(self):
        assert services.calculate_recommended_reorder_quantity(0, 5) == 0

    def test_recommends_enough_to_cover_target_days_minus_current_stock(self):
        # avg_daily_demand=10, target_days=14 -> need 140, have 20 -> recommend 120
        assert services.calculate_recommended_reorder_quantity(10, 20, target_days=14) == 120

    def test_never_recommends_a_negative_quantity(self):
        # Already has more than enough stock
        assert services.calculate_recommended_reorder_quantity(1, 1000) == 0

    def test_is_driven_by_trailing_average_not_the_holt_winters_forecast(self, branch, latte):
        """Backend gap assessment item 22: documents, as an intentional
        and now-tested fact, that the reorder recommendation is driven by
        InventoryRiskScore.avg_daily_demand (a 30-day trailing actual-sales
        average) and NOT by Forecast.predicted_quantity (the separate
        Holt-Winters model output). A Forecast row predicting a huge spike
        must have zero effect on the recommended quantity, which should
        track only the trailing average passed in."""
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=99999,
            model_used="holt_winters",
        )

        # avg_daily_demand=5, target_days=14 -> need 70, have 10 -> recommend 60,
        # completely unaffected by the Forecast row's huge predicted_quantity above.
        assert services.calculate_recommended_reorder_quantity(5, 10, target_days=14) == 60


class TestGetCriticalAlerts:
    def test_only_includes_high_risk_items(self, branch, latte):
        InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="MEDIUM",
            quantity_on_hand=10,
            avg_daily_demand=2.0,
            days_of_stock_left=5.0,
        )
        alerts = services.get_critical_alerts(branch)
        assert alerts == []

    def test_includes_a_reorder_recommendation(self, branch, latte):
        InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="HIGH",
            quantity_on_hand=1,
            avg_daily_demand=10.0,
            days_of_stock_left=0.1,
        )
        alerts = services.get_critical_alerts(branch)
        assert len(alerts) == 1
        assert alerts[0]["recommended_reorder_quantity"] > 0

    def test_excludes_high_risk_with_zero_reorder_quantity(self, branch, latte):
        """Regression test for the 2026-11-03 finding: a product never
        sold at this branch (zero stock, zero demand) is classified
        HIGH risk by the same rule that flags a genuine stockout, but
        avg_daily_demand<=0 means calculate_recommended_reorder_quantity
        always returns 0 for it -- a "critical" alert that recommends
        ordering nothing isn't actionable and shouldn't be listed. This
        was ~150 of ~155 rows on the live Decision Support page."""
        InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="HIGH",
            quantity_on_hand=0,
            avg_daily_demand=0,
            days_of_stock_left=None,
        )
        alerts = services.get_critical_alerts(branch)
        assert alerts == []


class TestGetSlowMovingProducts:
    def test_excludes_out_of_stock_items(self, branch, latte):
        InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="HIGH",
            quantity_on_hand=0,
            avg_daily_demand=0.0,
            days_of_stock_left=None,
        )
        slow_movers = services.get_slow_moving_products(branch)
        assert slow_movers == []

    def test_orders_by_lowest_demand_first(self, branch):
        fast = Product.objects.create(name="Fast Seller", price="100.00")
        slow = Product.objects.create(name="Slow Seller", price="100.00")
        InventoryRiskScore.objects.create(
            branch=branch,
            product=fast,
            risk_level="LOW",
            quantity_on_hand=50,
            avg_daily_demand=20.0,
            days_of_stock_left=2.5,
        )
        InventoryRiskScore.objects.create(
            branch=branch,
            product=slow,
            risk_level="LOW",
            quantity_on_hand=50,
            avg_daily_demand=1.0,
            days_of_stock_left=50.0,
        )

        results = services.get_slow_moving_products(branch)
        assert results[0].product.name == "Slow Seller"


class TestGetPeakHour:
    def test_no_transactions_returns_none(self, branch):
        assert services.get_peak_hour(branch) is None

    def test_identifies_the_hour_with_most_transactions(self, branch, cashier, latte):
        _completed_sale(branch, cashier, latte, 1, hour=9)
        _completed_sale(branch, cashier, latte, 1, hour=9)
        _completed_sale(branch, cashier, latte, 1, hour=14)

        result = services.get_peak_hour(branch)
        assert result["hour"] == 9
        assert result["transaction_count"] == 2

    def test_hourly_counts_is_a_full_24_length_breakdown(self, branch, cashier, latte):
        """Capstone panel/defense feedback (2026-11-24): additive field
        for the Peak Hour mini bar chart -- doesn't change which hour is
        picked as "peak" or its count (both still asserted above)."""
        _completed_sale(branch, cashier, latte, 1, hour=9)
        _completed_sale(branch, cashier, latte, 1, hour=9)
        _completed_sale(branch, cashier, latte, 1, hour=14)

        result = services.get_peak_hour(branch)
        assert len(result["hourly_counts"]) == 24
        assert result["hourly_counts"][9] == 2
        assert result["hourly_counts"][14] == 1
        assert result["hourly_counts"][0] == 0


class TestHadAnySalesYesterday:
    def test_true_when_a_completed_sale_happened_yesterday(self, branch, cashier, latte):
        _completed_sale(branch, cashier, latte, quantity=1, days_ago=1)
        assert services.had_any_sales_yesterday(branch) is True

    def test_false_when_no_sale_happened_yesterday(self, branch, cashier, latte):
        _completed_sale(branch, cashier, latte, quantity=1, days_ago=5)
        assert services.had_any_sales_yesterday(branch) is False

    def test_false_with_no_data_at_all(self, branch):
        assert services.had_any_sales_yesterday(branch) is False

    def test_respects_branch_scoping(self, branch, cashier, latte):
        other_branch = Branch.objects.create(name="Batangas City", code="BATANGAS")
        _completed_sale(branch, cashier, latte, quantity=1, days_ago=1)
        assert services.had_any_sales_yesterday(other_branch) is False
        assert services.had_any_sales_yesterday(branch) is True


class TestDetectUnusualPatterns:
    def test_no_history_produces_no_anomalies(self, branch):
        assert services.detect_unusual_patterns(branch) == []

    def test_a_real_deviation_is_flagged(self, branch, cashier, latte):
        # Same weekday, 1-4 weeks ago: consistently ~5 units
        for weeks_ago in range(1, 5):
            _completed_sale(branch, cashier, latte, quantity=5, days_ago=1 + (weeks_ago * 7))
        # Yesterday: a big spike to 50 units (way more than 50% above baseline)
        _completed_sale(branch, cashier, latte, quantity=50, days_ago=1)

        anomalies = services.detect_unusual_patterns(branch)
        assert len(anomalies) == 1
        assert anomalies[0]["product"] == latte
        assert anomalies[0]["yesterday_units"] == 50

    def test_normal_variation_is_not_flagged(self, branch, cashier, latte):
        for weeks_ago in range(1, 5):
            _completed_sale(branch, cashier, latte, quantity=5, days_ago=1 + (weeks_ago * 7))
        _completed_sale(branch, cashier, latte, quantity=6, days_ago=1)  # within 50%

        anomalies = services.detect_unusual_patterns(branch)
        assert anomalies == []


class TestDetectUnusualPatternsQueryCount:
    """Regression tests for the 2026-11-27 rewrite (capstone panel
    revision, Dr. Rowell M. Hernandez -- ~270,000-row stress-test
    benchmark): the old implementation issued roughly
    (weeks_of_history + 1) queries PER DISTINCT PRODUCT, so query count
    scaled linearly with the number of products on the menu. These
    tests lock in that the new aggregate-query implementation issues a
    constant, small number of queries regardless of how many products
    exist -- the whole point of the rewrite."""

    def _sell_everything(self, branch, cashier, products):
        for weeks_ago in range(1, 5):
            for product in products:
                _completed_sale(branch, cashier, product, quantity=5, days_ago=1 + (weeks_ago * 7))
        for product in products:
            _completed_sale(branch, cashier, product, quantity=6, days_ago=1)

    def test_query_count_does_not_scale_with_product_count(self, branch, cashier, latte):
        self._sell_everything(branch, cashier, [latte])
        with CaptureQueriesContext(connection) as ctx_one_product:
            services.detect_unusual_patterns(branch)
        baseline_queries = len(ctx_one_product.captured_queries)

        many_products = [latte] + [
            Product.objects.create(name=f"Product {n}", price="100.00") for n in range(19)
        ]
        self._sell_everything(branch, cashier, many_products)
        with CaptureQueriesContext(connection) as ctx_many_products:
            services.detect_unusual_patterns(branch)

        assert len(ctx_many_products.captured_queries) == baseline_queries

    def test_had_any_sales_yesterday_uses_an_index_friendly_range_filter(self, branch):
        """Confirms had_any_sales_yesterday() no longer compiles to the
        wrapped completed_at__date=... expression that can't use a plain
        index on SQLite -- it should issue a plain gte/lt range query
        instead, with no django_datetime_cast_date(...) wrapper in the
        generated SQL."""
        with CaptureQueriesContext(connection) as ctx:
            services.had_any_sales_yesterday(branch)
        assert len(ctx.captured_queries) == 1
        assert "django_datetime_cast_date" not in ctx.captured_queries[0]["sql"]


class TestGetLatestForecastBatch:
    def test_only_returns_the_most_recent_run(self, branch, latte):
        old_forecast = Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=5.0,
            model_used="NAIVE_AVERAGE",
        )
        old_forecast.generated_at = timezone.now() - timedelta(days=1)
        old_forecast.save()

        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=8.0,
            model_used="HoltWinters(seasonal=7)",
        )

        batch = list(services.get_latest_forecast_batch(branch))
        assert len(batch) == 1
        assert batch[0].predicted_quantity == 8.0


class TestGetForecastingDashboardSummary:
    def test_no_forecasts_returns_zeroed_summary(self, branch):
        summary = services.get_forecasting_dashboard_summary(branch)
        assert summary["predictions_made"] == 0
        assert summary["avg_mae"] is None
        assert summary["avg_naive_mae"] is None
        assert summary["avg_naive_nmae"] is None
        assert summary["nmae_improvement_pct"] is None
        assert summary["holtwinters_beats_naive"] is None

    def test_counts_predictions_and_model_types(self, branch, latte):
        cake = Product.objects.create(name="Cake", price="140.00")
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=8.0,
            model_used="HoltWinters(seasonal=7)",
            mae=1.5,
        )
        Forecast.objects.create(
            branch=branch,
            product=cake,
            forecast_date=timezone.now().date(),
            predicted_quantity=3.0,
            model_used="NAIVE_AVERAGE",
        )

        summary = services.get_forecasting_dashboard_summary(branch)
        assert summary["predictions_made"] == 2
        assert summary["products_forecasted"] == 2
        assert summary["model_count"] == 1
        assert summary["naive_count"] == 1
        assert summary["avg_mae"] == 1.5

    def test_baseline_comparison_reports_measurable_improvement(self, branch, latte):
        # Holt-Winters' NMAE is well below the naive baseline's NMAE over
        # the same holdout split -- should be reported as a measurable
        # improvement (Revision #69).
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=8.0,
            model_used="HoltWinters(seasonal=7)",
            mae=1.0,
            nmae=0.10,
            naive_mae=3.0,
            naive_nmae=0.30,
        )

        summary = services.get_forecasting_dashboard_summary(branch)
        assert summary["avg_naive_mae"] == 3.0
        assert summary["avg_naive_nmae"] == 0.30
        assert summary["nmae_improvement_pct"] == pytest.approx(66.7, abs=0.1)
        assert summary["holtwinters_beats_naive"] is True

    def test_baseline_comparison_reports_no_improvement_when_naive_is_as_good(self, branch, latte):
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=8.0,
            model_used="HoltWinters(seasonal=7)",
            mae=1.0,
            nmae=0.20,
            naive_mae=1.0,
            naive_nmae=0.20,
        )

        summary = services.get_forecasting_dashboard_summary(branch)
        assert summary["nmae_improvement_pct"] == 0.0
        assert summary["holtwinters_beats_naive"] is False

    def test_baseline_comparison_excludes_rows_missing_naive_values(self, branch, latte):
        cake = Product.objects.create(name="Cake", price="140.00")
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=8.0,
            model_used="HoltWinters(seasonal=7)",
            mae=1.0,
            nmae=0.10,
            naive_mae=3.0,
            naive_nmae=0.30,
        )
        # A NAIVE_AVERAGE fallback row with no holdout metrics at all
        # (insufficient history) -- must not pollute the baseline
        # averages with None values.
        Forecast.objects.create(
            branch=branch,
            product=cake,
            forecast_date=timezone.now().date(),
            predicted_quantity=3.0,
            model_used="NAIVE_AVERAGE",
        )

        summary = services.get_forecasting_dashboard_summary(branch)
        assert summary["avg_naive_mae"] == 3.0
        assert summary["avg_naive_nmae"] == 0.30


class TestAccuracyThresholdInDashboardSummary:
    """Revision #63 (adviser's MAJOR CONCERN): the dashboard summary now
    reports how many forecasts actually meet the configurable accuracy
    threshold, not just an average error number nobody checks against
    anything."""

    def test_no_forecasts_leaves_accuracy_fields_none(self, branch):
        summary = services.get_forecasting_dashboard_summary(branch)
        assert summary["forecasts_evaluated_for_accuracy"] == 0
        assert summary["forecasts_meeting_accuracy_threshold"] is None
        assert summary["pct_meeting_accuracy_threshold"] is None
        assert summary["accuracy_threshold"] == 0.20

    def test_counts_forecasts_against_the_configured_threshold(self, branch, latte):
        from apps.system_config.models import SystemConfiguration

        cake = Product.objects.create(name="Cake", price="140.00")
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=8.0,
            model_used="HoltWinters(seasonal=7)",
            mae=1.0,
            nmae=0.10,  # within default 0.20 threshold
        )
        Forecast.objects.create(
            branch=branch,
            product=cake,
            forecast_date=timezone.now().date(),
            predicted_quantity=3.0,
            model_used="HoltWinters(seasonal=7)",
            mae=2.0,
            nmae=0.50,  # above default 0.20 threshold
        )

        summary = services.get_forecasting_dashboard_summary(branch)
        assert summary["forecasts_evaluated_for_accuracy"] == 2
        assert summary["forecasts_meeting_accuracy_threshold"] == 1
        assert summary["pct_meeting_accuracy_threshold"] == 50.0
        assert (
            summary["accuracy_threshold"]
            == SystemConfiguration.load().forecast_accuracy_nmae_threshold
        )

    def test_forecasts_with_no_nmae_are_excluded_not_counted_as_failing(self, branch, latte):
        cake = Product.objects.create(name="Cake", price="140.00")
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=8.0,
            model_used="HoltWinters(seasonal=7)",
            mae=1.0,
            nmae=0.10,
        )
        # NAIVE_AVERAGE fallback, no holdout history -- must not count
        # against the evaluated total or the pass rate.
        Forecast.objects.create(
            branch=branch,
            product=cake,
            forecast_date=timezone.now().date(),
            predicted_quantity=3.0,
            model_used="NAIVE_AVERAGE",
        )

        summary = services.get_forecasting_dashboard_summary(branch)
        assert summary["forecasts_evaluated_for_accuracy"] == 1
        assert summary["forecasts_meeting_accuracy_threshold"] == 1
        assert summary["pct_meeting_accuracy_threshold"] == 100.0


class TestGetWeeklyDemandPattern:
    def test_sums_predicted_quantity_per_date(self, branch, latte):
        cake = Product.objects.create(name="Cake", price="140.00")
        target_date = timezone.now().date() + timedelta(days=1)
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=target_date,
            predicted_quantity=5.0,
            model_used="HoltWinters(seasonal=7)",
        )
        Forecast.objects.create(
            branch=branch,
            product=cake,
            forecast_date=target_date,
            predicted_quantity=3.0,
            model_used="HoltWinters(seasonal=7)",
        )

        pattern = services.get_weekly_demand_pattern(branch)
        assert len(pattern) == 1
        assert pattern[0]["predicted_total"] == 8.0


class TestDecisionSupportView:
    def test_owner_can_view(self, owner_client):
        response = owner_client.get(reverse("forecasting:decision_support"))
        assert response.status_code == 200

    def test_non_owner_cannot_view(self, client, cashier):
        client.force_login(cashier)
        response = client.get(reverse("forecasting:decision_support"))
        assert response.status_code == 403

    def test_critical_alert_appears_on_page(self, owner_client, branch, latte):
        InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="HIGH",
            quantity_on_hand=0,
            avg_daily_demand=5.0,
            days_of_stock_left=0.0,
        )
        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        assert b"Spanish Latte" in response.content

    def test_ai_generated_insight_still_shows_its_badge(self, owner_client, branch):
        """Client review (2026-11-09): display-only change -- a real
        AI-generated insight must keep its badge exactly as before."""
        AIInsight.objects.create(
            branch=branch,
            insight_type=AIInsight.InsightType.DEMAND_SUMMARY,
            message="Demand for Spanish Latte is trending up this week.",
            generated_by_ai=True,
        )
        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert "AI-Generated" in content
        assert "Demand for Spanish Latte is trending up this week." in content

    def test_template_insight_shows_no_badge_and_is_not_relabeled(self, owner_client, branch):
        """Client review (2026-11-09): the "Template" badge is hidden
        entirely for a template-based insight -- it must NOT be relabeled
        "AI-Generated" either, since it genuinely isn't one."""
        AIInsight.objects.create(
            branch=branch,
            insight_type=AIInsight.InsightType.DEMAND_SUMMARY,
            message="Spanish Latte sold steadily this week.",
            generated_by_ai=False,
        )
        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert "Spanish Latte sold steadily this week." in content
        assert "Template" not in content
        assert "AI-Generated" not in content

    def test_generated_by_ai_field_itself_is_untouched_by_the_display_change(
        self, owner_client, branch
    ):
        """The badge is purely a template-level conditional on the real
        AIInsight.generated_by_ai field -- confirms that field, not just
        its display, is what the page still reads."""
        insight = AIInsight.objects.create(
            branch=branch,
            insight_type=AIInsight.InsightType.DEMAND_SUMMARY,
            message="Template message.",
            generated_by_ai=False,
        )
        owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        insight.refresh_from_db()
        assert insight.generated_by_ai is False

    def test_avg_daily_demand_shows_a_whole_number_not_two_decimals(
        self, owner_client, branch, latte
    ):
        """Client review (2026-11-09): "1/day", not "0.50/day" --
        display-only, the stored avg_daily_demand value itself keeps its
        real precision (confirmed in the next test)."""
        InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="LOW",
            quantity_on_hand=100,
            avg_daily_demand=0.50,
            days_of_stock_left=200.0,
        )
        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert "1/day" in content
        assert "0.50/day" not in content
        assert "0.5/day" not in content

    def test_avg_daily_demand_calculation_itself_is_unchanged(self, owner_client, branch, latte):
        score = InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="LOW",
            quantity_on_hand=100,
            avg_daily_demand=0.50,
            days_of_stock_left=200.0,
        )
        owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        score.refresh_from_db()
        assert score.avg_daily_demand == 0.50


class TestGetRestockingAlertCards:
    """Capstone panel/defense feedback (2026-11-24): deduping repeated
    STOCKOUT_WARNING insights into one structured card per branch."""

    def test_only_the_latest_insight_per_branch_is_used(self, branch, latte):
        """3 nightly runs for the same branch (the exact scenario the
        client reported) must still produce exactly one card."""
        now = timezone.now()
        for days_ago in [2, 1, 0]:
            AIInsight.objects.create(
                branch=branch,
                insight_type=AIInsight.InsightType.STOCKOUT_WARNING,
                message=f"Old message from {days_ago} days ago",
                generated_by_ai=False,
            )
        # Force distinct generated_at values (auto_now_add fires "now"
        # for all three in a fast test run otherwise).
        insights = list(AIInsight.objects.filter(branch=branch).order_by("pk"))
        for i, insight in enumerate(insights):
            AIInsight.objects.filter(pk=insight.pk).update(generated_at=now - timedelta(days=2 - i))
        newest = AIInsight.objects.get(pk=insights[-1].pk)

        InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="HIGH",
            quantity_on_hand=0,
            avg_daily_demand=5.0,
            days_of_stock_left=0.0,
        )

        cards = services.get_restocking_alert_cards()
        assert len(cards) == 1
        assert cards[0]["branch"] == branch
        assert cards[0]["generated_at"] == newest.generated_at  # the newest one

    def test_items_come_from_live_risk_scores_not_the_insight_text(self, branch, latte):
        AIInsight.objects.create(
            branch=branch,
            insight_type=AIInsight.InsightType.STOCKOUT_WARNING,
            message="Lipa City: the following items are at risk -- some stale wording.",
            generated_by_ai=False,
        )
        InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="HIGH",
            quantity_on_hand=0,
            avg_daily_demand=5.0,
            days_of_stock_left=0.0,
        )

        cards = services.get_restocking_alert_cards()
        assert cards[0]["item_count"] == 1
        assert cards[0]["items"][0].product == latte
        assert cards[0]["items"][0].risk_level == "HIGH"

    def test_items_are_ordered_high_before_medium(self, branch):
        cereal = Product.objects.create(name="Cereal Box", price="50.00")
        milk = Product.objects.create(name="Milk Carton", price="60.00")
        AIInsight.objects.create(
            branch=branch,
            insight_type=AIInsight.InsightType.STOCKOUT_WARNING,
            message="placeholder",
            generated_by_ai=False,
        )
        InventoryRiskScore.objects.create(
            branch=branch,
            product=milk,
            risk_level="MEDIUM",
            quantity_on_hand=5,
            avg_daily_demand=1.0,
            days_of_stock_left=5.0,
        )
        InventoryRiskScore.objects.create(
            branch=branch,
            product=cereal,
            risk_level="HIGH",
            quantity_on_hand=0,
            avg_daily_demand=1.0,
            days_of_stock_left=0.0,
        )

        cards = services.get_restocking_alert_cards()
        names_in_order = [item.product.name for item in cards[0]["items"]]
        assert names_in_order == ["Cereal Box", "Milk Carton"]

    def test_low_risk_items_are_not_included(self, branch, latte):
        """The underlying "what counts as at-risk" filter is deliberately
        untouched -- same HIGH/MEDIUM-only rule
        generate_insights_for_all_branches already used."""
        healthy_product = Product.objects.create(name="Bottled Water", price="20.00")
        AIInsight.objects.create(
            branch=branch,
            insight_type=AIInsight.InsightType.STOCKOUT_WARNING,
            message="placeholder",
            generated_by_ai=False,
        )
        InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="HIGH",
            quantity_on_hand=0,
            avg_daily_demand=5.0,
            days_of_stock_left=0.0,
        )
        InventoryRiskScore.objects.create(
            branch=branch,
            product=healthy_product,
            risk_level="LOW",
            quantity_on_hand=500,
            avg_daily_demand=1.0,
            days_of_stock_left=500.0,
        )

        cards = services.get_restocking_alert_cards()
        assert cards[0]["item_count"] == 1
        assert cards[0]["items"][0].product == latte

    def test_items_carry_a_recommended_reorder_quantity_for_the_table(self, branch, latte):
        """Capstone client review (2026-11-24): the chip list became a
        table with a Recommended Reorder column -- computed via the
        exact same calculate_recommended_reorder_quantity() function
        get_critical_alerts already uses, not a new calculation."""
        AIInsight.objects.create(
            branch=branch,
            insight_type=AIInsight.InsightType.STOCKOUT_WARNING,
            message="placeholder",
            generated_by_ai=False,
        )
        InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="HIGH",
            quantity_on_hand=0,
            avg_daily_demand=5.0,
            days_of_stock_left=0.0,
        )

        cards = services.get_restocking_alert_cards()
        expected = services.calculate_recommended_reorder_quantity(5.0, 0)
        assert cards[0]["items"][0].recommended_reorder_quantity == expected
        assert expected > 0

    def test_branch_filter_narrows_to_one_branchs_card(self, branch, latte):
        other_branch = Branch.objects.create(name="Batangas City", code="BATANGAS")
        for b in [branch, other_branch]:
            AIInsight.objects.create(
                branch=b,
                insight_type=AIInsight.InsightType.STOCKOUT_WARNING,
                message="placeholder",
                generated_by_ai=False,
            )
            InventoryRiskScore.objects.create(
                branch=b,
                product=latte,
                risk_level="HIGH",
                quantity_on_hand=0,
                avg_daily_demand=5.0,
                days_of_stock_left=0.0,
            )

        cards = services.get_restocking_alert_cards(branch=branch)
        assert len(cards) == 1
        assert cards[0]["branch"] == branch

    def test_no_insights_returns_no_cards(self):
        assert services.get_restocking_alert_cards() == []


class TestDecisionSupportRestockingAlertCards:
    """View/template layer for the same feature."""

    def _make_alert(self, branch, product, risk_level="HIGH"):
        AIInsight.objects.create(
            branch=branch,
            insight_type=AIInsight.InsightType.STOCKOUT_WARNING,
            message=f"{branch.name}: the following items are at risk -- {product.name} (HIGH).",
            generated_by_ai=False,
        )
        InventoryRiskScore.objects.create(
            branch=branch,
            product=product,
            risk_level=risk_level,
            quantity_on_hand=0,
            avg_daily_demand=5.0,
            days_of_stock_left=0.0,
        )

    def test_old_repeated_long_sentence_no_longer_appears_more_than_once(
        self, owner_client, branch, latte
    ):
        for _ in range(3):
            AIInsight.objects.create(
                branch=branch,
                insight_type=AIInsight.InsightType.STOCKOUT_WARNING,
                message=(
                    f"{branch.name}: the following items are at risk of running out "
                    f"soon -- {latte.name} (HIGH). Consider restocking soon."
                ),
                generated_by_ai=False,
            )
        InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="HIGH",
            quantity_on_hand=0,
            avg_daily_demand=5.0,
            days_of_stock_left=0.0,
        )

        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        # The old long-sentence wording is gone entirely, replaced by the
        # structured card -- not just deduplicated down to one instance.
        assert content.count("the following items are at risk") == 0

    def test_card_shows_branch_header_and_item_count(self, owner_client, branch, latte):
        self._make_alert(branch, latte)
        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert branch.name in content
        assert "1 item at risk" in content

    def test_card_shows_item_as_a_badge_with_its_risk_level(self, owner_client, branch, latte):
        self._make_alert(branch, latte, risk_level="HIGH")
        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert "jc-badge-critical" in content
        assert latte.name in content
        assert "High Risk" in content

    def test_card_shows_generated_at_timestamp(self, owner_client, branch, latte):
        self._make_alert(branch, latte)
        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert "Generated" in content

    def test_action_link_points_to_the_recommendations_anchor(self, owner_client, branch, latte):
        self._make_alert(branch, latte)
        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert 'href="#restocking-recommendations"' in content
        assert 'id="restocking-recommendations"' in content

    def test_branch_dropdown_filter_shows_only_that_branchs_card(self, owner_client, branch, latte):
        other_branch = Branch.objects.create(name="Batangas City", code="BATANGAS")
        other_product = Product.objects.create(name="Croissant", price="80.00")
        self._make_alert(branch, latte)
        self._make_alert(other_branch, other_product)

        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        # Both branch names legitimately appear in the branch dropdown's
        # own <option> list regardless of filter -- the real check is
        # that the OTHER branch's at-risk product doesn't leak into this
        # branch's restocking alert card.
        assert latte.name in content
        assert other_product.name not in content

    def test_items_render_as_a_table_not_chips(self, owner_client, branch, latte):
        """Capstone client review (2026-11-24): the wrapped chip list
        became a table with explicit column headers."""
        self._make_alert(branch, latte)
        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert "restock-table" in content
        assert "<th>Product</th>" in content
        assert "<th>Risk Level</th>" in content
        assert "Current Stock" in content
        assert "Days Left" in content
        assert "Recommended Reorder" in content
        # The old chip-list wrapper is gone.
        assert "d-flex flex-wrap gap-1" not in content

    def test_row_shows_recommended_reorder_quantity(self, owner_client, branch, latte):
        self._make_alert(branch, latte)
        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        expected = services.calculate_recommended_reorder_quantity(5.0, 0)
        assert f"+{expected} units" in content

    def test_rows_in_high_before_medium_then_alphabetical_order(self, owner_client, branch, latte):
        """View renders whatever order get_restocking_alert_cards
        already produced (HIGH before MEDIUM, then alphabetical) --
        this test checks that order survives into the table markup."""
        croissant = Product.objects.create(name="Croissant", price="80.00")
        bagel = Product.objects.create(name="Bagel", price="60.00")
        self._make_alert(branch, latte, risk_level="MEDIUM")
        self._make_alert(branch, croissant, risk_level="HIGH")
        self._make_alert(branch, bagel, risk_level="HIGH")

        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert content.index(bagel.name) < content.index(croissant.name) < content.index(latte.name)

    def test_search_and_show_all_controls_hidden_at_ten_items_or_fewer(self, owner_client, branch):
        for i in range(10):
            product = Product.objects.create(name=f"Item {i:02d}", price="10.00")
            self._make_alert(branch, product)

        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        # The search input and toggle button themselves are absent (the
        # class name still appears inside the generic <script> block,
        # which runs for every card regardless of item count).
        assert 'class="form-control form-control-sm restock-search"' not in content
        assert 'class="btn btn-sm btn-jc-outline restock-show-all-toggle"' not in content
        assert content.count('class="restock-row') == 10
        assert "restock-row-extra" not in content

    def test_search_and_show_all_controls_appear_past_ten_items(self, owner_client, branch):
        for i in range(12):
            product = Product.objects.create(name=f"Item {i:02d}", price="10.00")
            self._make_alert(branch, product)

        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert "restock-search" in content
        assert "Show all (12)" in content
        # First 10 rows render plain; rows after the 10th are hidden
        # behind the "Show all" toggle until expanded client-side.
        assert content.count('class="restock-row restock-row-extra d-none"') == 2

    def test_demand_summary_insights_still_render_in_the_generic_block(self, owner_client, branch):
        """Regression guard: narrowing the "insights" queryset to
        exclude STOCKOUT_WARNING must not affect any other insight
        type's existing rendering."""
        AIInsight.objects.create(
            branch=branch,
            insight_type=AIInsight.InsightType.DEMAND_SUMMARY,
            message="Demand for Spanish Latte is trending up this week.",
            generated_by_ai=True,
        )
        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert "Demand for Spanish Latte is trending up this week." in content
        assert "AI-Generated" in content


class TestPeakHourAndUnusualPatternsDisplay:
    """Capstone panel/defense feedback (2026-11-24): Peak Hour gets its
    own card with a mini chart, Unusual Patterns gets its own grouped/
    paginated section below it."""

    def test_peak_hour_card_renders_with_chart(self, owner_client, branch, cashier, latte):
        _completed_sale(branch, cashier, latte, 1, hour=9)
        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert "Peak Hour" in content
        assert 'id="peakHourChart"' in content
        assert "9:00" in content

    def test_no_peak_hour_data_shows_no_chart(self, owner_client, branch):
        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert "Not enough transaction data yet." in content
        assert 'id="peakHourChart"' not in content

    def test_dropped_to_zero_group_shows_red_badge(self, owner_client, branch, cashier, latte):
        """Someone else sold something yesterday (so had_any_sales_
        yesterday() is True and the single "no sales" line does NOT take
        over), while this specific product genuinely sold zero -- the
        per-product zero-drop row is what should show for it."""
        cake = Product.objects.create(name="Cake", price="140.00")
        for weeks_ago in range(1, 5):
            _completed_sale(branch, cashier, latte, quantity=5, days_ago=1 + (weeks_ago * 7))
        _completed_sale(branch, cashier, cake, quantity=1, days_ago=1)  # keeps the day "active"

        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert "No sales recorded yesterday" not in content
        assert "Dropped to Zero" in content
        assert "jc-badge-critical" in content
        assert latte.name in content

    def test_single_no_sales_line_replaces_the_per_product_list(
        self, owner_client, branch, cashier, latte
    ):
        """The exact real-world scenario found in this session: nothing
        sold at all yesterday (or recently) -- one line, not one card
        per product."""
        for weeks_ago in range(1, 5):
            _completed_sale(branch, cashier, latte, quantity=5, days_ago=1 + (weeks_ago * 7))
        # No sale at all "yesterday" -- had_any_sales_yesterday() is False.
        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert "No sales recorded yesterday" in content
        assert branch.name in content
        assert "Dropped to Zero" not in content
        assert "Yesterday: 0" not in content

    def test_mixed_case_shows_both_groups_sorted_by_severity(
        self, owner_client, branch, cashier, latte
    ):
        cake = Product.objects.create(name="Cake", price="140.00")
        for weeks_ago in range(1, 5):
            _completed_sale(branch, cashier, latte, quantity=5, days_ago=1 + (weeks_ago * 7))
            _completed_sale(branch, cashier, cake, quantity=10, days_ago=1 + (weeks_ago * 7))
        # latte: dropped to zero yesterday. cake: smaller moderate drop.
        _completed_sale(branch, cashier, cake, quantity=4, days_ago=1)

        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert "No sales recorded yesterday" not in content
        assert "Dropped to Zero" in content
        assert "Other Deviations" in content
        assert latte.name in content
        assert cake.name in content
        assert "jc-badge-critical" in content  # latte's "Dropped to zero"
        assert "jc-badge-low" in content  # cake's moderate drop

    def test_pagination_toggle_appears_past_ten_items(self, owner_client, branch, cashier):
        for i in range(12):
            product = Product.objects.create(name=f"Product {i}", price="10.00")
            for weeks_ago in range(1, 5):
                _completed_sale(branch, cashier, product, quantity=5, days_ago=1 + (weeks_ago * 7))
            _completed_sale(branch, cashier, product, quantity=50, days_ago=1)

        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert 'id="anomalyShowAllToggle"' in content
        assert "Show all (12)" in content
        assert content.count("anomaly-extra d-none") == 2  # items 11 and 12

    def test_no_pagination_toggle_with_ten_or_fewer_items(self, owner_client, branch, cashier):
        for i in range(3):
            product = Product.objects.create(name=f"Product {i}", price="10.00")
            for weeks_ago in range(1, 5):
                _completed_sale(branch, cashier, product, quantity=5, days_ago=1 + (weeks_ago * 7))
            _completed_sale(branch, cashier, product, quantity=50, days_ago=1)

        response = owner_client.get(reverse("forecasting:decision_support"), {"branch": branch.pk})
        content = response.content.decode()
        assert 'id="anomalyShowAllToggle"' not in content


class TestForecastingDashboardView:
    def test_owner_can_view(self, owner_client):
        response = owner_client.get(reverse("forecasting:forecasting_dashboard"))
        assert response.status_code == 200

    def test_non_owner_cannot_view(self, client, cashier):
        client.force_login(cashier)
        response = client.get(reverse("forecasting:forecasting_dashboard"))
        assert response.status_code == 403

    def test_chart_js_is_loaded(self, owner_client):
        response = owner_client.get(reverse("forecasting:forecasting_dashboard"))
        assert b"chart.umd.min.js" in response.content

    def test_shell_context_present(self, owner_client):
        """Demand Forecasting batch: now extends admin_base.html, which
        needs active_nav for the sidebar highlight. This screen and AI
        Insights (decision_support) share the same 'forecast' nav slot
        since Demand Forecasting is the top-level item and AI Insights
        is reached as an in-page cross-link from it."""
        response = owner_client.get(reverse("forecasting:forecasting_dashboard"))
        assert response.context["active_nav"] == "forecast"

    def test_naive_forecast_shows_plain_language_simple_average_badge(
        self, owner_client, branch, latte
    ):
        """Task #141 (client review, 2026-11-04): confirmed the forecast
        pipeline never fabricates data -- NAIVE_AVERAGE is an honest
        fallback for a product without enough recorded sales history.
        The gap was that the page only showed that as a bare
        'NAIVE_AVERAGE' badge with no plain-language explanation. It
        should now read "Simple Average", never the raw model string."""
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=0.5,
            model_used="NAIVE_AVERAGE",
        )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert "Simple Average" in content
        assert "NAIVE_AVERAGE" not in content

    def test_accuracy_threshold_badge_shown_for_a_passing_forecast(
        self, owner_client, branch, latte
    ):
        """Revision #63: a per-row pass/fail indicator against the
        configurable accuracy threshold, not just a bare NMAE number."""
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=8.0,
            model_used="HoltWinters(seasonal=7)",
            mae=1.0,
            nmae=0.10,
        )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert "Meets threshold" in content
        assert "Below threshold" not in content

    def test_accuracy_threshold_badge_shown_for_a_failing_forecast(
        self, owner_client, branch, latte
    ):
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=8.0,
            model_used="HoltWinters(seasonal=7)",
            mae=4.0,
            nmae=0.50,
        )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert "Below threshold" in content

    def test_no_accuracy_badge_shown_for_a_naive_fallback_with_no_nmae(
        self, owner_client, branch, latte
    ):
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=0.5,
            model_used="NAIVE_AVERAGE",
        )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert "Meets threshold" not in content
        assert "Below threshold" not in content

    def test_holtwinters_forecast_shows_plain_language_statistical_model_badge(
        self, owner_client, branch, latte
    ):
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=8.0,
            model_used="HoltWinters(seasonal=7)",
        )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert "Statistical Model" in content

    def test_naive_fallback_note_shown_when_any_prediction_is_naive(
        self, owner_client, branch, latte
    ):
        cake = Product.objects.create(name="Cake", price="140.00")
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=8.0,
            model_used="HoltWinters(seasonal=7)",
        )
        Forecast.objects.create(
            branch=branch,
            product=cake,
            forecast_date=timezone.now().date(),
            predicted_quantity=0.2,
            model_used="NAIVE_AVERAGE",
        )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert "1 of 2" in content
        assert "enough recorded sales history" in content

    def test_no_fallback_note_when_all_predictions_use_the_real_model(
        self, owner_client, branch, latte
    ):
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=8.0,
            model_used="HoltWinters(seasonal=7)",
        )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert "enough recorded sales history" not in content

    def test_no_forecasts_shows_explicit_plain_language_empty_state(self, owner_client, branch):
        """Confirms the page says explicitly why nothing is forecasted
        yet, rather than leaving a bare empty table that could be
        mistaken for a loading state or a bug."""
        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert "No forecasts yet for this selection" in content
        assert "per-product sales history" in content

    def test_latest_forecast_detail_intro_does_not_claim_holtwinters_when_all_naive(
        self, owner_client, branch, latte
    ):
        """Task #165 (adviser dry-run, 2026-11-05): the 'Latest Forecast
        Detail' intro paragraph used to unconditionally say "This is the
        Holt-Winters model's own demand prediction," even when every row
        below was actually a Simple Average fallback -- directly
        contradicting the correct, already-conditional banner above it."""
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=0.5,
            model_used="NAIVE_AVERAGE",
        )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert "This is the Holt-Winters model's own demand prediction" not in content
        assert "None of the predictions below come from the Holt-Winters model yet" in content

    def test_latest_forecast_detail_intro_confirms_holtwinters_when_all_real(
        self, owner_client, branch, latte
    ):
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=8.0,
            model_used="HoltWinters(seasonal=7)",
        )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert "These are the Holt-Winters model's own demand predictions" in content

    def test_zero_prediction_shows_a_plain_language_label_not_bare_0_0(
        self, owner_client, branch, latte
    ):
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=0.0,
            model_used="HoltWinters(seasonal=7)",
        )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert "No demand expected" in content

    def test_empty_mae_and_confidence_cards_show_helper_text(self, owner_client, branch):
        """No forecasts at all -- the Avg. MAE / Avg. Confidence / Meeting
        Accuracy Threshold cards all fall back to an em-dash, which used
        to give no explanation for why they're empty. A third card
        (Revision #63's accuracy-threshold count) joined the original
        two, so this now expects 3, not 2."""
        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert content.count("Available once actual sales are recorded.") == 3

    def test_demand_pattern_chart_has_a_units_per_day_axis_label(self, owner_client):
        response = owner_client.get(reverse("forecasting:forecasting_dashboard"))
        content = response.content.decode()
        assert "Units/day" in content

    def test_latest_forecast_detail_groups_by_product_collapsed_by_default(
        self, owner_client, branch, latte
    ):
        """Client review (2026-11-09): 378 flat rows (one per
        product/branch/day) was unusable -- the table now groups by
        product, one collapsible section per product, collapsed by
        default (no "show" class on the collapse target)."""
        for offset in range(3):
            Forecast.objects.create(
                branch=branch,
                product=latte,
                forecast_date=timezone.now().date() + timedelta(days=offset),
                predicted_quantity=8.0,
                model_used="HoltWinters(seasonal=7)",
            )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        # The product name appears twice: once as a <option> in the new
        # Product filter dropdown, once as the group header -- not once
        # per row (x3) the way the old flat table repeated it.
        assert content.count("Spanish Latte") == 2
        assert "3 predictions, Statistical Model" in content
        assert '<div class="collapse" id="forecastGroup' in content
        assert '<div class="collapse show" id="forecastGroup' not in content

    def test_mixed_model_group_is_labeled_mixed(self, owner_client, branch, latte):
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=8.0,
            model_used="HoltWinters(seasonal=7)",
        )
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date() + timedelta(days=1),
            predicted_quantity=0.5,
            model_used="NAIVE_AVERAGE",
        )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert "Statistical Model &amp; Simple Average mixed" in content

    def test_summary_chip_counts_products_per_model_not_predictions(
        self, owner_client, branch, latte
    ):
        """The chip counts PRODUCTS in each model bucket, distinct from
        summary['model_count']/['naive_count'] which count individual
        predictions and still drive the existing KPI cards/banner
        untouched."""
        cake = Product.objects.create(name="Cake", price="140.00")
        # Latte: 2 statistical predictions (1 product, all-model).
        for offset in range(2):
            Forecast.objects.create(
                branch=branch,
                product=latte,
                forecast_date=timezone.now().date() + timedelta(days=offset),
                predicted_quantity=8.0,
                model_used="HoltWinters(seasonal=7)",
            )
        # Cake: 1 naive prediction (1 product, all-naive).
        Forecast.objects.create(
            branch=branch,
            product=cake,
            forecast_date=timezone.now().date(),
            predicted_quantity=0.5,
            model_used="NAIVE_AVERAGE",
        )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert "2</strong> products forecasted" in content
        assert "1 using Statistical Model" in content
        assert "1 using Simple Average" in content

    def test_rows_within_a_group_are_sorted_by_date_ascending(self, owner_client, branch, latte):
        today = timezone.now().date()
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=today + timedelta(days=2),
            predicted_quantity=5.0,
            model_used="HoltWinters(seasonal=7)",
        )
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=today,
            predicted_quantity=3.0,
            model_used="HoltWinters(seasonal=7)",
        )
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=today + timedelta(days=1),
            predicted_quantity=4.0,
            model_used="HoltWinters(seasonal=7)",
        )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        group = response.context["forecast_groups"][0]
        assert [r.forecast_date for r in group["rows"]] == [
            today,
            today + timedelta(days=1),
            today + timedelta(days=2),
        ]

    def test_product_branch_model_filter_controls_are_present(self, owner_client, branch, latte):
        """Confirms the three filter controls render, and that each
        row/group carries the data attributes the client-side JS
        filters against -- the actual show/hide behavior is JS, which
        isn't exercised by a Django test client, but the markup it
        depends on must be correct."""
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=8.0,
            model_used="HoltWinters(seasonal=7)",
        )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert 'id="forecastProductFilter"' in content
        assert 'id="forecastModelFilter"' in content
        assert 'name="branch"' in content
        assert f'data-product-id="{latte.pk}"' in content
        assert 'data-model="model"' in content

    def test_more_than_ten_predictions_in_a_group_are_progressively_disclosed(
        self, owner_client, branch, latte
    ):
        """Pagination-within-a-group (client decision, 2026-11-09):
        first 10 rows show directly, the rest sit behind a 'Show N
        more' toggle -- same jc-expand-toggle pattern the Commissary
        Dashboard's attention table already uses."""
        today = timezone.now().date()
        for offset in range(12):
            Forecast.objects.create(
                branch=branch,
                product=latte,
                forecast_date=today + timedelta(days=offset),
                predicted_quantity=5.0,
                model_used="HoltWinters(seasonal=7)",
            )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert "jc-expand-toggle" in content
        assert "Show 2 more" in content

    def test_ten_or_fewer_predictions_in_a_group_show_no_pagination_control(
        self, owner_client, branch, latte
    ):
        for offset in range(3):
            Forecast.objects.create(
                branch=branch,
                product=latte,
                forecast_date=timezone.now().date() + timedelta(days=offset),
                predicted_quantity=5.0,
                model_used="HoltWinters(seasonal=7)",
            )

        response = owner_client.get(
            reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk}
        )
        content = response.content.decode()
        assert "jc-expand-toggle" not in content

    def test_grouping_does_not_change_forecast_values_or_model_or_mae(
        self, owner_client, branch, latte
    ):
        """Display-only: confirms the underlying Forecast rows (values,
        model_used, mae) are byte-for-byte what was stored, not
        recomputed or altered by the grouping/filtering reorganization."""
        forecast = Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=7.25,
            model_used="HoltWinters(seasonal=7)",
            mae=1.5,
        )

        owner_client.get(reverse("forecasting:forecasting_dashboard"), {"branch": branch.pk})

        forecast.refresh_from_db()
        assert forecast.predicted_quantity == 7.25
        assert forecast.model_used == "HoltWinters(seasonal=7)"
        assert forecast.mae == 1.5


class TestGroupForecastsByProduct:
    """services.group_forecasts_by_product -- the pure grouping function
    behind Latest Forecast Detail's collapsible table (client review,
    2026-11-09)."""

    def test_empty_input_returns_empty_list(self):
        assert services.group_forecasts_by_product([]) == []

    def test_groups_by_product_sorted_by_date_within_group(self, branch, latte):
        today = timezone.now().date()
        f2 = Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=today + timedelta(days=1),
            predicted_quantity=4.0,
            model_used="HoltWinters(seasonal=7)",
        )
        f1 = Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=today,
            predicted_quantity=3.0,
            model_used="HoltWinters(seasonal=7)",
        )

        groups = services.group_forecasts_by_product(Forecast.objects.filter(product=latte))

        assert len(groups) == 1
        assert groups[0]["rows"] == [f1, f2]
        assert groups[0]["prediction_count"] == 2

    def test_groups_are_sorted_by_product_name(self, branch):
        zebra = Product.objects.create(name="Zebra Cake", price="100.00")
        apple = Product.objects.create(name="Apple Tart", price="90.00")
        Forecast.objects.create(
            branch=branch,
            product=zebra,
            forecast_date=timezone.now().date(),
            predicted_quantity=1.0,
            model_used="HoltWinters(seasonal=7)",
        )
        Forecast.objects.create(
            branch=branch,
            product=apple,
            forecast_date=timezone.now().date(),
            predicted_quantity=1.0,
            model_used="HoltWinters(seasonal=7)",
        )

        groups = services.group_forecasts_by_product(Forecast.objects.all())

        assert [g["product"].name for g in groups] == ["Apple Tart", "Zebra Cake"]

    def test_all_statistical_model_bucket(self, branch, latte):
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=5.0,
            model_used="HoltWinters(seasonal=7)",
        )
        groups = services.group_forecasts_by_product(Forecast.objects.all())
        assert groups[0]["all_model"] is True
        assert groups[0]["all_naive"] is False
        assert groups[0]["mixed"] is False
        assert groups[0]["model_summary"] == "Statistical Model"

    def test_all_simple_average_bucket(self, branch, latte):
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=0.5,
            model_used="NAIVE_AVERAGE",
        )
        groups = services.group_forecasts_by_product(Forecast.objects.all())
        assert groups[0]["all_naive"] is True
        assert groups[0]["all_model"] is False
        assert groups[0]["mixed"] is False
        assert groups[0]["model_summary"] == "Simple Average"

    def test_mixed_bucket(self, branch, latte):
        today = timezone.now().date()
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=today,
            predicted_quantity=5.0,
            model_used="HoltWinters(seasonal=7)",
        )
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=today + timedelta(days=1),
            predicted_quantity=0.5,
            model_used="NAIVE_AVERAGE",
        )
        groups = services.group_forecasts_by_product(Forecast.objects.all())
        assert groups[0]["mixed"] is True
        assert groups[0]["all_model"] is False
        assert groups[0]["all_naive"] is False


class TestGetForecastModelBreakdown:
    """services.get_forecast_model_breakdown -- the product-level
    counts behind the Latest Forecast Detail summary chip."""

    def test_counts_each_bucket(self, branch, latte):
        cake = Product.objects.create(name="Cake", price="140.00")
        croissant = Product.objects.create(name="Croissant", price="60.00")
        today = timezone.now().date()
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=today,
            predicted_quantity=5.0,
            model_used="HoltWinters(seasonal=7)",
        )
        Forecast.objects.create(
            branch=branch,
            product=cake,
            forecast_date=today,
            predicted_quantity=0.5,
            model_used="NAIVE_AVERAGE",
        )
        Forecast.objects.create(
            branch=branch,
            product=croissant,
            forecast_date=today,
            predicted_quantity=5.0,
            model_used="HoltWinters(seasonal=7)",
        )
        Forecast.objects.create(
            branch=branch,
            product=croissant,
            forecast_date=today + timedelta(days=1),
            predicted_quantity=0.5,
            model_used="NAIVE_AVERAGE",
        )

        groups = services.group_forecasts_by_product(Forecast.objects.all())
        breakdown = services.get_forecast_model_breakdown(groups)

        assert breakdown == {"all_model_count": 1, "all_naive_count": 1, "mixed_count": 1}


class TestResourceManagementDashboardView:
    def test_owner_can_view(self, owner_client):
        response = owner_client.get(reverse("forecasting:resource_management_dashboard"))
        assert response.status_code == 200

    def test_non_owner_cannot_view(self, client, cashier):
        client.force_login(cashier)
        response = client.get(reverse("forecasting:resource_management_dashboard"))
        assert response.status_code == 403

    def test_material_alerts_show_commissary_data_not_filtered_by_customer_branch(
        self, owner_client, branch
    ):
        """Regression test: raw materials only ever have Inventory rows
        at the commissary, never at a customer-facing branch like
        `branch`. This dashboard must show commissary material alerts
        regardless -- a branch-scoped query here previously (incorrectly)
        showed zero alerts, silently masking real restocking needs."""
        commissary = Branch.objects.create(name="Commissary", code="COMMISSARY", is_commissary=True)
        flour = Product.objects.create(
            name="Flour (kg)", price="55.00", product_type=Product.ProductType.MATERIAL
        )
        InventoryRiskScore.objects.create(
            branch=commissary,
            product=flour,
            risk_level="HIGH",
            quantity_on_hand=2,
            avg_daily_demand=5.0,
            days_of_stock_left=0.4,
        )

        response = owner_client.get(reverse("forecasting:resource_management_dashboard"))
        assert b"Flour (kg)" in response.content

    def test_shell_context_present_for_admin_base_extension(self, owner_client):
        """Batch 2 (Resource Management + AI Insights): this view now
        extends admin_base.html, which needs active_nav/branches in
        context to render the sidebar highlight and topbar dropdown."""
        response = owner_client.get(reverse("forecasting:resource_management_dashboard"))
        assert response.context["active_nav"] == "resource"
        assert "branches" in response.context

    def test_finished_goods_section_reflects_the_selected_branch(self, owner_client, branch):
        """The new Finished-Goods Stock Health section (added in Batch 2)
        is branch-scoped by the shell's own branch dropdown, separately
        from the commissary-wide materials data above it."""
        from apps.inventory.models import Inventory, Product as InventoryProduct

        other_branch = Branch.objects.create(name="Alangilan", code="ALANGILAN")
        cashew = InventoryProduct.objects.create(name="Cashew Nuts", price="650.00")
        Inventory.objects.create(branch=branch, product=cashew, quantity_on_hand=0)
        Inventory.objects.create(branch=other_branch, product=cashew, quantity_on_hand=50)

        scoped = owner_client.get(
            reverse("forecasting:resource_management_dashboard"), {"branch": branch.pk}
        )
        assert scoped.context["resource_status"]["critical_count"] == 1

        unscoped_other = owner_client.get(
            reverse("forecasting:resource_management_dashboard"), {"branch": other_branch.pk}
        )
        assert unscoped_other.context["resource_status"]["critical_count"] == 0

    def test_renders_without_error_when_real_material_consumption_exists(self, owner_client, owner):
        """Regression test (found via a live demo dry-run against the real
        imported client dataset, task #48): IngredientUsage.quantity_used
        is a DecimalField (3 places, to hold exact client-imported amounts
        like 0.019kg -- see that field's own docstring). The dashboard's
        per-material consumption chart fed Sum("quantity_used") straight
        into json.dumps() for its Chart.js payload, which raised
        `TypeError: Object of type Decimal is not JSON serializable` the
        moment any real consumption existed. Every other test in this
        class left consumption empty (no IngredientUsage rows), so an
        empty category_values list masked the bug -- it only surfaced
        once real data (e.g. the Production_Records/Ingredient_Usage
        import) was behind the chart, which is exactly what a unit test
        with synthetic/empty fixtures won't catch."""
        from apps.inventory.models import Product as InventoryProduct
        from apps.production.models import IngredientUsage, ProductionRecord

        flour = InventoryProduct.objects.create(
            name="Flour (kg)", price="55.00", product_type=InventoryProduct.ProductType.MATERIAL
        )
        cake = InventoryProduct.objects.create(name="Chocolate Cake", price="450.00")
        record = ProductionRecord.objects.create(
            commissary_staff=owner, product=cake, quantity_produced=10
        )
        # The exact decimal precision that broke json.dumps() -- a value
        # that isn't representable as a clean float literal either,
        # matching the real client data this was found against.
        IngredientUsage.objects.create(
            production_record=record, material=flour, quantity_used="2.375"
        )

        response = owner_client.get(reverse("forecasting:resource_management_dashboard"))
        assert response.status_code == 200
        assert b"2.375" in response.content

    def test_restocking_recommendations_are_not_mislabeled_as_ai(self, owner_client):
        """Labeling accuracy fix (2026-11-05, pre-defense review):
        calculate_recommended_reorder_quantity() is a plain threshold
        formula on trailing 30-day actual usage (see its own docstring),
        not AI/ML -- the card used to say "AI-Driven Restocking
        Recommendations" directly above a line explaining it's NOT the
        AI/Holt-Winters forecast. Matches decision_support.html's own
        wording for the same underlying data."""
        response = owner_client.get(reverse("forecasting:resource_management_dashboard"))
        content = response.content.decode()
        assert "Restocking Recommendations (Materials)" in content
        assert "AI-Driven Restocking" not in content

    def test_stock_health_section_defaults_to_collapsed(self, owner_client):
        """Client review (2026-11-10): the Finished-Goods Stock Health
        section must default to collapsed, showing just the summary
        line -- Bootstrap's collapse component treats the body as
        collapsed whenever it carries "collapse" without "show". The
        toggle button's aria-expanded must start false too, since CSS
        rotates the chevron off that attribute (see the template's
        extra_css block)."""
        response = owner_client.get(reverse("forecasting:resource_management_dashboard"))
        content = response.content.decode()
        assert 'id="stockHealthBody"' in content
        assert 'class="collapse" id="stockHealthBody"' in content
        assert 'id="stockHealthToggle"' in content
        assert 'aria-expanded="false"' in content

    def test_critical_items_beyond_group_limit_are_not_folded_into_adequate(
        self, owner_client, branch
    ):
        """Regression test for the bug this reorganization fixed: the old
        logic sliced a single combined (Critical-then-Low-then-Adequate)
        list at STOCK_HEALTH_DISPLAY_LIMIT=20, so any Critical items past
        that cutoff were silently re-counted as Adequate -- exactly the
        Alangilan scenario (56 Critical items). Create more than
        STATUS_GROUP_DISPLAY_LIMIT (25) Critical items for one branch and
        confirm: none of them are lost from the Critical count, the
        overflow is reported as a Critical-specific "+N more" note (not
        folded into an Adequate note), and the rendered page still shows
        the true Critical count rather than a truncated one."""
        from apps.inventory.models import Inventory, Product as InventoryProduct

        for i in range(30):
            product = InventoryProduct.objects.create(name=f"Critical Item {i}", price="10.00")
            Inventory.objects.create(branch=branch, product=product, quantity_on_hand=0)

        response = owner_client.get(
            reverse("forecasting:resource_management_dashboard"), {"branch": branch.pk}
        )
        resource_status = response.context["resource_status"]
        assert resource_status["critical_count"] == 30
        assert len(resource_status["critical_items"]) == 25
        assert resource_status["critical_hidden_count"] == 5

        content = response.content.decode()
        assert "+ 5 more Critical items" in content
        # The old bug's message claimed overflow was Adequate stock --
        # confirm that mislabeling can't reappear for this scenario.
        assert "at Adequate stock" not in content

    def test_low_items_are_not_mixed_into_the_critical_group(self, owner_client, branch):
        """Critical (quantity_on_hand <= 0) and Low (0 < quantity_on_hand
        <= reorder_threshold) must stay in their own groups -- confirms
        the view's two list comprehensions (is_out_of_stock vs.
        is_low_stock) don't double-count an item into both, since
        Inventory.is_low_stock already excludes quantity_on_hand <= 0."""
        from apps.inventory.models import Inventory, Product as InventoryProduct

        critical_product = InventoryProduct.objects.create(name="Americano", price="90.00")
        low_product = InventoryProduct.objects.create(name="Cafe Latte", price="120.00")
        Inventory.objects.create(branch=branch, product=critical_product, quantity_on_hand=0)
        Inventory.objects.create(
            branch=branch,
            product=low_product,
            quantity_on_hand=2,
            reorder_threshold=5,
        )

        response = owner_client.get(
            reverse("forecasting:resource_management_dashboard"), {"branch": branch.pk}
        )
        resource_status = response.context["resource_status"]
        assert [i.product.name for i in resource_status["critical_items"]] == ["Americano"]
        assert [i.product.name for i in resource_status["low_items"]] == ["Cafe Latte"]

    def test_kahero_branch_shows_data_coverage_banner(self, owner_client):
        """The KaHero (Alangilan) branch has never had real finished-goods
        stock written to it by any code path (confirmed by reading
        pos.services, kahero_integration, and
        import_branch_sales_history -- none touch Inventory for this
        branch), so selecting it must show the advisory banner, always
        visible even though the section below defaults to collapsed. A
        non-KaHero branch must not show it."""
        kahero_branch = Branch.objects.create(
            name="Alangilan", code="ALANGILAN", is_kahero_branch=True
        )
        ordinary_branch = Branch.objects.create(name="Lipa City 2", code="LIPA2")

        kahero_response = owner_client.get(
            reverse("forecasting:resource_management_dashboard"), {"branch": kahero_branch.pk}
        )
        assert b"Not real stock data." in kahero_response.content

        ordinary_response = owner_client.get(
            reverse("forecasting:resource_management_dashboard"), {"branch": ordinary_branch.pk}
        )
        assert b"Not real stock data." not in ordinary_response.content

    def test_piece_based_on_hand_quantity_renders_as_whole_number(self, owner_client, branch):
        """Section 3 of the client's layout request: "0.000 on hand"
        should render as "0 on hand" for piece-based items, matching the
        `qty` filter already used for Current Stock elsewhere (Product
        Availability). Previously this line had no filter at all."""
        from apps.inventory.models import Inventory, Product as InventoryProduct

        cashew = InventoryProduct.objects.create(name="Cashew Nuts", price="650.00")
        Inventory.objects.create(branch=branch, product=cashew, quantity_on_hand=0)

        response = owner_client.get(
            reverse("forecasting:resource_management_dashboard"), {"branch": branch.pk}
        )
        content = " ".join(response.content.decode().split())
        assert "0.000 pc on hand" not in content
        assert "0 pc on hand" in content

    def test_units_produced_card_has_thousands_separator(self, owner_client, owner):
        """Section 1 of the client's request: Total Cost/Cost per Unit
        already used intcomma via the `peso` filter -- Units Produced did
        not. Create enough production to actually cross the
        four-digit threshold so a missing separator would be visible."""
        from apps.inventory.models import Product as InventoryProduct
        from apps.production.models import ProductionRecord

        cake = InventoryProduct.objects.create(name="Chocolate Cake", price="450.00")
        ProductionRecord.objects.create(
            commissary_staff=owner, product=cake, quantity_produced=1234
        )

        response = owner_client.get(reverse("forecasting:resource_management_dashboard"))
        assert b"1,234" in response.content


class TestExportResourceReportView:
    """Export Report button (Resource Management topbar): a CSV mirroring
    exactly what's on screen for the currently selected branch."""

    def test_owner_can_export(self, owner_client):
        response = owner_client.get(reverse("forecasting:export_resource_report"))
        assert response.status_code == 200
        assert response["Content-Type"] == "text/csv"
        assert "attachment;" in response["Content-Disposition"]

    def test_non_owner_cannot_export(self, client, cashier):
        client.force_login(cashier)
        response = client.get(reverse("forecasting:export_resource_report"))
        assert response.status_code == 403

    def test_material_alert_appears_in_csv(self, owner_client):
        commissary = Branch.objects.create(
            name="Commissary", code="COMMISSARY2", is_commissary=True
        )
        flour = Product.objects.create(
            name="Flour (kg)", price="55.00", product_type=Product.ProductType.MATERIAL
        )
        InventoryRiskScore.objects.create(
            branch=commissary,
            product=flour,
            risk_level="HIGH",
            quantity_on_hand=2,
            avg_daily_demand=5.0,
            days_of_stock_left=0.4,
        )

        response = owner_client.get(reverse("forecasting:export_resource_report"))
        assert b"Flour (kg)" in response.content

    def test_finished_goods_section_reflects_the_selected_branch(self, owner_client, branch):
        from apps.inventory.models import Inventory, Product as InventoryProduct

        cashew = InventoryProduct.objects.create(name="Cashew Nuts", price="650.00")
        Inventory.objects.create(branch=branch, product=cashew, quantity_on_hand=0)

        response = owner_client.get(
            reverse("forecasting:export_resource_report"), {"branch": branch.pk}
        )
        assert branch.name.encode() in response.content
        assert b"Cashew Nuts" in response.content

    def test_restocking_recommendations_header_is_not_mislabeled_as_ai(self, owner_client):
        """Same labeling accuracy fix as the dashboard template -- the
        CSV export mirrors what's on screen, so its section header needed
        the same correction."""
        response = owner_client.get(reverse("forecasting:export_resource_report"))
        content = response.content.decode()
        assert "Restocking Recommendations (Materials)" in content
        assert "AI-Driven Restocking" not in content


class TestDecisionSupportShellContext:
    """Batch 2: decision_support now extends admin_base.html too.

    UI/UX review (2026-11-05): Decision Support previously had NO sidebar
    link anywhere -- it was reachable only by typing the URL directly,
    confirmed by grepping admin_base.html for "decision_support" and
    finding nothing. It now has its own item under "Business
    Intelligence," so it highlights its own active_nav key instead of
    borrowing Demand Forecasting's."""

    def test_active_nav_highlights_decision_support_itself(self, owner_client):
        response = owner_client.get(reverse("forecasting:decision_support"))
        assert response.context["active_nav"] == "decision_support"

    def test_sidebar_links_to_decision_support(self, owner_client):
        """Regression test for the "unreachable except by URL" gap --
        fails before the fix (no such link existed), passes after."""
        response = owner_client.get(reverse("accounts:admin_dashboard"))
        assert reverse("forecasting:decision_support") in response.content.decode()


class TestKaheroStalenessBanner:
    """Revision #100 (KaHero Reconciliation): "a visible staleness
    warning on forecasting/analytics screens" -- all three AI-powered
    dashboards surface this for the KaHero-import branch, since
    forecasting/analytics for that branch is only as fresh as its last
    successful import."""

    @pytest.fixture
    def kahero_branch(self):
        return Branch.objects.create(name="Alangilan", code="ALANGILAN", is_kahero_branch=True)

    def _complete_a_sync(self, branch, when):
        from apps.kahero_integration.models import KaheroImportBatch

        return KaheroImportBatch.objects.create(
            branch=branch,
            uploaded_by=self._owner_user(),
            uploaded_file="kahero_imports/fixture.csv",
            original_filename="fixture.csv",
            status=KaheroImportBatch.Status.COMPLETED,
            total_rows=1,
            success_count=1,
            completed_at=when,
        )

    def _owner_user(self):
        role, _ = Role.objects.get_or_create(name=Role.OWNER_ADMIN)
        return User.objects.create_user(
            username=f"kahero_uploader_{User.objects.count()}", password="testpass123", role=role
        )

    @pytest.mark.parametrize(
        "view_name",
        [
            "forecasting:decision_support",
            "forecasting:forecasting_dashboard",
            "forecasting:resource_management_dashboard",
        ],
    )
    def test_no_banner_when_kahero_branch_synced_recently(
        self, owner_client, kahero_branch, view_name
    ):
        self._complete_a_sync(kahero_branch, timezone.now())

        response = owner_client.get(reverse(view_name))
        assert b"is stale" not in response.content

    @pytest.mark.parametrize(
        "view_name",
        [
            "forecasting:decision_support",
            "forecasting:forecasting_dashboard",
            "forecasting:resource_management_dashboard",
        ],
    )
    def test_banner_shown_when_kahero_branch_has_never_synced(
        self, owner_client, kahero_branch, view_name
    ):
        response = owner_client.get(reverse(view_name))
        assert b"is stale" in response.content
        assert kahero_branch.name.encode() in response.content

    @pytest.mark.parametrize(
        "view_name",
        [
            "forecasting:decision_support",
            "forecasting:forecasting_dashboard",
            "forecasting:resource_management_dashboard",
        ],
    )
    def test_banner_shown_when_kahero_branch_synced_over_a_week_ago(
        self, owner_client, kahero_branch, view_name
    ):
        self._complete_a_sync(kahero_branch, timezone.now() - timedelta(days=8))

        response = owner_client.get(reverse(view_name))
        assert b"is stale" in response.content

    def test_no_banner_at_all_when_no_branch_is_configured_for_kahero(self, owner_client):
        response = owner_client.get(reverse("forecasting:forecasting_dashboard"))
        assert b"is stale" not in response.content
