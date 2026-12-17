"""
Tests for Week 11 (batch 1): Inventory Risk Classifier (Row 11.1) and
Natural-Language Insight Generator (Row 11.2). The AI dashboards
themselves (Row 11.3) are a separate, later batch.
"""

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone

from apps.accounts.models import Branch, Role, User
from apps.forecasting import services
from apps.forecasting.ml.insight_generator import generate_insight
from apps.forecasting.ml.risk_classifier import (
    classify_inventory_rows,
    compute_average_daily_demand,
    rule_based_label,
)
from apps.forecasting.models import AIInsight, InventoryRiskScore
from apps.inventory.models import Inventory, Product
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
def latte():
    return Product.objects.create(name="Spanish Latte", price="125.00")


def _completed_sale(branch, cashier, product, quantity, days_ago):
    when = timezone.now() - timedelta(days=days_ago)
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


class TestInventoryRiskScoreDisplayQuantity:
    """QA fix: a negative quantity_on_hand snapshot (oversold stock --
    exactly the HIGH-risk case this model exists to flag) must not be
    shown to a person as a raw negative number on the Decision Support /
    Resource Management dashboards, while the real value -- already used
    to compute risk_level and days_of_stock_left -- stays untouched."""

    def test_negative_snapshot_displays_as_zero(self, branch, latte):
        score = InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="HIGH",
            quantity_on_hand=-4,
            avg_daily_demand=5.0,
            days_of_stock_left=0.0,
        )
        assert score.quantity_on_hand == -4
        assert score.display_quantity == 0

    def test_positive_snapshot_display_matches_real_value(self, branch, latte):
        score = InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="LOW",
            quantity_on_hand=50,
            avg_daily_demand=5.0,
            days_of_stock_left=10.0,
        )
        assert score.display_quantity == 50


class TestRuleBasedLabel:
    def test_zero_stock_is_always_high_risk(self):
        assert rule_based_label(0, 5.0, 0.0) == "HIGH"

    def test_no_demand_is_low_risk_regardless_of_stock(self):
        assert rule_based_label(2, 0.0, None) == "LOW"

    def test_few_days_left_is_high_risk(self):
        assert rule_based_label(5, 2.0, 2.5) == "HIGH"

    def test_medium_days_left_is_medium_risk(self):
        assert rule_based_label(50, 5.0, 8.0) == "MEDIUM"

    def test_many_days_left_is_low_risk(self):
        assert rule_based_label(500, 5.0, 100.0) == "LOW"


class TestComputeAverageDailyDemand:
    def test_no_sales_is_zero_demand(self, branch, latte):
        assert compute_average_daily_demand(branch, latte, days_history=30) == 0.0

    def test_sales_are_averaged_over_the_window(self, branch, cashier, latte):
        _completed_sale(branch, cashier, latte, quantity=30, days_ago=1)
        avg = compute_average_daily_demand(branch, latte, days_history=30)
        assert avg == pytest.approx(1.0)  # 30 units / 30 days

    def test_material_demand_comes_from_production_consumption_not_sales(self, branch):
        """The critical fix: materials are never sold via POS -- reading
        SalesItem for a material would always return zero regardless of
        real consumption, making it impossible to ever flag a material as
        at-risk. Demand must come from IngredientUsage instead."""
        from apps.accounts.models import Branch, Role, User
        from apps.production.models import IngredientUsage, ProductionRecord

        commissary = Branch.objects.create(name="Commissary", code="COMMISSARY", is_commissary=True)
        role = Role.objects.create(name=Role.COMMISSARY_STAFF)
        staff = User.objects.create_user(username="commissary1", password="testpass123", role=role)
        flour = Product.objects.create(
            name="Flour (kg)", price="55.00", product_type=Product.ProductType.MATERIAL
        )
        cake = Product.objects.create(name="Cake", price="140.00")

        record = ProductionRecord.objects.create(
            commissary_staff=staff, product=cake, quantity_produced=10
        )
        IngredientUsage.objects.create(production_record=record, material=flour, quantity_used=30)

        avg = compute_average_daily_demand(commissary, flour, days_history=30)
        assert avg == pytest.approx(1.0)  # 30 units used / 30 days

    def test_material_with_zero_production_usage_is_zero_demand(self, branch):
        material = Product.objects.create(
            name="Unused Material", price="10.00", product_type=Product.ProductType.MATERIAL
        )
        avg = compute_average_daily_demand(branch, material, days_history=30)
        assert avg == 0.0

    def test_packaging_demand_comes_from_packaging_consumption_transactions(self, branch):
        """Client review (2026-11-09): Packaging Material is never sold
        as its own SalesItem (it's deducted alongside a finished good's
        sale via ProductPackaging, or consumed during a production
        batch via IngredientUsage), so its demand must be read from the
        InventoryTransaction ledger rather than SalesItem -- the same
        class of fix as the MATERIAL branch above, but for the
        PACKAGING_CONSUMPTION movement type."""
        from apps.inventory.models import InventoryTransaction

        cup = Product.objects.create(
            name="16oz Cup", price="3.00", product_type=Product.ProductType.PACKAGING
        )
        InventoryTransaction.objects.create(
            branch=branch,
            product=cup,
            movement_type=InventoryTransaction.MovementType.PACKAGING_CONSUMPTION,
            quantity_change=-30,
        )

        avg = compute_average_daily_demand(branch, cup, days_history=30)
        assert avg == pytest.approx(1.0)  # 30 units deducted / 30 days

    def test_packaging_demand_also_counts_production_consumption(self, branch):
        """Packaging consumed directly in a production batch (via
        IngredientUsage, logged as PRODUCTION_CONSUMPTION) counts toward
        the same demand figure as packaging deducted per POS sale."""
        from apps.inventory.models import InventoryTransaction

        box = Product.objects.create(
            name="Cake Box", price="12.00", product_type=Product.ProductType.PACKAGING
        )
        InventoryTransaction.objects.create(
            branch=branch,
            product=box,
            movement_type=InventoryTransaction.MovementType.PACKAGING_CONSUMPTION,
            quantity_change=-10,
        )
        InventoryTransaction.objects.create(
            branch=branch,
            product=box,
            movement_type=InventoryTransaction.MovementType.PRODUCTION_CONSUMPTION,
            quantity_change=-20,
        )

        avg = compute_average_daily_demand(branch, box, days_history=30)
        assert avg == pytest.approx(1.0)  # (10 + 20) units / 30 days

    def test_packaging_demand_is_scoped_to_its_own_branch(self, branch):
        """Unlike MATERIAL (commissary-wide, no branch filter), Packaging
        demand IS branch-scoped -- packaging is consumed at the branch
        that sells or produces with it, so a deduction logged against a
        different branch must not count here."""
        from apps.accounts.models import Branch
        from apps.inventory.models import InventoryTransaction

        other_branch = Branch.objects.create(name="Alangilan", code="ALANG")
        cup = Product.objects.create(
            name="16oz Cup", price="3.00", product_type=Product.ProductType.PACKAGING
        )
        InventoryTransaction.objects.create(
            branch=other_branch,
            product=cup,
            movement_type=InventoryTransaction.MovementType.PACKAGING_CONSUMPTION,
            quantity_change=-30,
        )

        avg = compute_average_daily_demand(branch, cup, days_history=30)
        assert avg == 0.0

    def test_packaging_with_no_consumption_is_zero_demand(self, branch):
        cup = Product.objects.create(
            name="Unused Cup", price="3.00", product_type=Product.ProductType.PACKAGING
        )
        avg = compute_average_daily_demand(branch, cup, days_history=30)
        assert avg == 0.0


class TestClassifyInventoryRows:
    def test_empty_queryset_returns_empty_list(self):
        assert classify_inventory_rows(Inventory.objects.none()) == []

    def test_single_row_uses_rule_directly_no_crash(self, branch, latte):
        """A DecisionTreeClassifier can't fit on a single class -- this
        must fall back to the rule directly rather than raising."""
        inv = Inventory.objects.create(branch=branch, product=latte, quantity_on_hand=0)
        results = classify_inventory_rows(Inventory.objects.filter(pk=inv.pk))
        assert len(results) == 1
        assert results[0]["risk_level"] == "HIGH"  # zero stock -- rule says HIGH

    def test_out_of_stock_item_is_classified_high_risk(self, branch, cashier, latte):
        _completed_sale(branch, cashier, latte, quantity=5, days_ago=1)
        cake = Product.objects.create(name="Cake", price="140.00")
        _completed_sale(branch, cashier, cake, quantity=5, days_ago=1)

        Inventory.objects.create(branch=branch, product=latte, quantity_on_hand=0)
        healthy_inv = Inventory.objects.create(branch=branch, product=cake, quantity_on_hand=500)

        results = classify_inventory_rows(Inventory.objects.filter(branch=branch))
        by_product = {r["inventory"].product.name: r for r in results}
        assert by_product["Spanish Latte"]["risk_level"] == "HIGH"
        assert by_product["Cake"]["risk_level"] == "LOW"
        assert healthy_inv.quantity_on_hand == 500  # sanity: not mutated

    def test_material_with_real_decimal_consumption_does_not_crash(self, branch):
        # Regression test for the 2026-11-03 live crash: IngredientUsage.
        # quantity_used is a Decimal field, so compute_average_daily_demand
        # returned a Decimal (not a float) for any MATERIAL with real
        # consumption -- compute_features' `float(quantity_on_hand) /
        # avg_daily_demand` then raised TypeError: float / Decimal. Never
        # caught before because the only prior material-with-demand test
        # (TestComputeAverageDailyDemand) called that function directly,
        # not through classify_inventory_rows/compute_features, and no
        # Inventory/IngredientUsage with a fractional quantity_used existed
        # until the real client import.
        from decimal import Decimal

        from apps.accounts.models import Branch, Role, User
        from apps.production.models import IngredientUsage, ProductionRecord

        commissary = Branch.objects.create(name="Commissary", code="COMMISSARY", is_commissary=True)
        role = Role.objects.create(name=Role.COMMISSARY_STAFF)
        staff = User.objects.create_user(username="commissary1", password="testpass123", role=role)
        flour = Product.objects.create(
            name="Flour (kg)", price="55.00", product_type=Product.ProductType.MATERIAL
        )
        cake = Product.objects.create(name="Cake", price="140.00")
        record = ProductionRecord.objects.create(
            commissary_staff=staff, product=cake, quantity_produced=10
        )
        IngredientUsage.objects.create(
            production_record=record, material=flour, quantity_used=Decimal("30.5")
        )
        inv = Inventory.objects.create(
            branch=commissary, product=flour, quantity_on_hand=Decimal("10.0")
        )

        results = classify_inventory_rows(Inventory.objects.filter(pk=inv.pk))

        assert len(results) == 1
        assert isinstance(results[0]["avg_daily_demand"], float)
        assert isinstance(results[0]["days_of_stock_left"], float)

    def test_days_of_stock_left_is_none_when_no_demand(self, branch, latte):
        Inventory.objects.create(branch=branch, product=latte, quantity_on_hand=50)
        results = classify_inventory_rows(Inventory.objects.filter(branch=branch))
        assert results[0]["days_of_stock_left"] is None


class TestRunRiskClassificationForAllInventory:
    def test_saves_a_score_per_inventory_row(self, branch, latte):
        Inventory.objects.create(branch=branch, product=latte, quantity_on_hand=10)
        scores = services.run_risk_classification_for_all_inventory()
        assert len(scores) == 1
        assert InventoryRiskScore.objects.count() == 1

    def test_no_inventory_produces_no_scores(self):
        scores = services.run_risk_classification_for_all_inventory()
        assert scores == []

    def test_excludes_inventory_for_a_discontinued_product(self, branch, latte):
        # A discontinued product's leftover Inventory row must not be
        # scored/recommended for restocking -- same exclusion
        # get_resource_status_summary already applies. Regression test
        # for the 2026-11-03 finding: deactivating 5 placeholder
        # materials left them still showing as "Critical" on the
        # Resource Management page because this job scored them anyway.
        latte.is_active = False
        latte.save()
        Inventory.objects.create(branch=branch, product=latte, quantity_on_hand=0)

        scores = services.run_risk_classification_for_all_inventory()

        assert scores == []
        assert InventoryRiskScore.objects.count() == 0


class TestInsightGenerator:
    def test_no_api_key_falls_back_to_template(self, settings):
        settings.GEMINI_API_KEY = ""
        message, generated_by_ai = generate_insight(
            "STOCKOUT_WARNING",
            {"branch_name": "Lipa City", "at_risk_items": "Spanish Latte (HIGH)"},
        )
        assert generated_by_ai is False
        assert "Lipa City" in message
        assert "Spanish Latte" in message

    def test_successful_api_call_returns_ai_generated_true(self, settings):
        settings.GEMINI_API_KEY = "fake-test-key"
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [{"text": "Lipa City is low on Spanish Latte -- restock soon."}]
                    }
                }
            ]
        }
        mock_response.raise_for_status.return_value = None

        with patch(
            "apps.forecasting.ml.insight_generator.requests.post", return_value=mock_response
        ):
            message, generated_by_ai = generate_insight(
                "STOCKOUT_WARNING",
                {"branch_name": "Lipa City", "at_risk_items": "Spanish Latte (HIGH)"},
            )

        assert generated_by_ai is True
        assert message == "Lipa City is low on Spanish Latte -- restock soon."

    def test_api_failure_falls_back_to_template_not_an_exception(self, settings):
        settings.GEMINI_API_KEY = "fake-test-key"
        with patch(
            "apps.forecasting.ml.insight_generator.requests.post",
            side_effect=ConnectionError("network unreachable"),
        ):
            message, generated_by_ai = generate_insight(
                "DEMAND_SUMMARY",
                {"branch_name": "Lipa City", "forecast_summary": "steady demand expected"},
            )

        assert generated_by_ai is False
        assert "Lipa City" in message

    def test_unknown_insight_type_raises_value_error(self):
        with pytest.raises(ValueError):
            generate_insight("NOT_A_REAL_TYPE", {})

    def test_max_tokens_finish_with_no_visible_text_falls_back_to_template(self, settings):
        """Item #128 (Dean's Dec 12 letter): a live validation run found
        Gemini 3's default thinking behavior silently consuming the whole
        maxOutputTokens budget, leaving MAX_TOKENS with no visible answer.
        That must fall back to the template, not surface nothing/a crash."""
        settings.GEMINI_API_KEY = "fake-test-key"
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": []}}],
            "usageMetadata": {"thoughtsTokenCount": 500, "candidatesTokenCount": 0},
        }
        mock_response.raise_for_status.return_value = None

        with patch(
            "apps.forecasting.ml.insight_generator.requests.post", return_value=mock_response
        ):
            message, generated_by_ai = generate_insight(
                "STOCKOUT_WARNING",
                {"branch_name": "Lipa City", "at_risk_items": "Spanish Latte (HIGH)"},
            )

        assert generated_by_ai is False
        assert "Lipa City" in message
        assert "Spanish Latte" in message

    def test_max_tokens_finish_with_partial_text_falls_back_not_the_fragment(self, settings):
        """A MAX_TOKENS finish with SOME text still means the sentence may
        be cut off mid-thought (reproduces the real truncated outputs seen
        in #128's validation run, e.g. "Items are: Spanish Latte,") -- the
        fragment must never be shown as if it were a complete answer."""
        settings.GEMINI_API_KEY = "fake-test-key"
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "candidates": [
                {
                    "finishReason": "MAX_TOKENS",
                    "content": {"parts": [{"text": "Items are: Spanish Latte,"}]},
                }
            ],
            "usageMetadata": {"thoughtsTokenCount": 495, "candidatesTokenCount": 5},
        }
        mock_response.raise_for_status.return_value = None

        with patch(
            "apps.forecasting.ml.insight_generator.requests.post", return_value=mock_response
        ):
            message, generated_by_ai = generate_insight(
                "STOCKOUT_WARNING",
                {"branch_name": "Lipa City", "at_risk_items": "Spanish Latte (HIGH)"},
            )

        assert generated_by_ai is False
        assert message != "Items are: Spanish Latte,"
        assert "Lipa City" in message

    def test_request_sets_thinking_level_and_raised_token_budget(self, settings):
        """The fix for #128's truncation finding, updated for the item #134
        finding (2026-12-17): Google stopped accepting thinkingLevel="minimal"
        for this model (400 INVALID_ARGUMENT in production from 2026-12-15
        onward), confirmed live and replaced with "LOW" -- the lowest value
        Google's API still accepts for this model. A real maxOutputTokens
        headroom must still actually be sent on every call, not just
        documented in a comment."""
        settings.GEMINI_API_KEY = "fake-test-key"
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "All good."}]}}]
        }
        mock_response.raise_for_status.return_value = None

        with patch(
            "apps.forecasting.ml.insight_generator.requests.post", return_value=mock_response
        ) as mock_post:
            generate_insight(
                "STOCKOUT_WARNING",
                {"branch_name": "Lipa City", "at_risk_items": "Spanish Latte (HIGH)"},
            )

        sent_config = mock_post.call_args.kwargs["json"]["generationConfig"]
        assert sent_config["thinkingConfig"] == {"thinkingLevel": "LOW"}
        assert sent_config["maxOutputTokens"] >= 500

    def test_stop_finish_with_incomplete_text_falls_back_to_template(self, settings):
        """Item #133: a real production run on 2026-12-14 found Gemini
        reporting finishReason="STOP" (i.e. Google itself says the response
        is complete) while the text was still an unusable fragment --
        "Please", "We need to run". finishReason alone isn't a reliable
        signal; a response missing terminal punctuation must fall back to
        the template just like a MAX_TOKENS cut-off, not be shown to a
        branch owner as a finished recommendation."""
        settings.GEMINI_API_KEY = "fake-test-key"
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "Please"}]}}]
        }
        mock_response.raise_for_status.return_value = None

        with patch(
            "apps.forecasting.ml.insight_generator.requests.post", return_value=mock_response
        ):
            message, generated_by_ai = generate_insight(
                "STOCKOUT_WARNING",
                {"branch_name": "Lipa City", "at_risk_items": "Spanish Latte (HIGH)"},
            )

        assert generated_by_ai is False
        assert message != "Please"
        assert "Lipa City" in message

    def test_stop_finish_with_a_complete_sentence_is_still_used(self, settings):
        """The new terminal-punctuation check must not reject real, complete
        AI responses -- only fragments missing a sentence-ending mark."""
        settings.GEMINI_API_KEY = "fake-test-key"
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {
                                "text": (
                                    "Lipa City is running low on Spanish Latte -- "
                                    "consider restocking soon."
                                )
                            }
                        ]
                    },
                }
            ]
        }
        mock_response.raise_for_status.return_value = None

        with patch(
            "apps.forecasting.ml.insight_generator.requests.post", return_value=mock_response
        ):
            message, generated_by_ai = generate_insight(
                "STOCKOUT_WARNING",
                {"branch_name": "Lipa City", "at_risk_items": "Spanish Latte (HIGH)"},
            )

        assert generated_by_ai is True
        assert message == "Lipa City is running low on Spanish Latte -- consider restocking soon."


class TestGenerateInsightsForAllBranches:
    def test_only_generates_for_branches_with_at_risk_items(self, branch, latte, settings):
        settings.GEMINI_API_KEY = ""
        healthy_branch = Branch.objects.create(name="Batangas City", code="BATANGAS")

        InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="HIGH",
            quantity_on_hand=0,
            avg_daily_demand=5.0,
            days_of_stock_left=0.0,
        )
        InventoryRiskScore.objects.create(
            branch=healthy_branch,
            product=latte,
            risk_level="LOW",
            quantity_on_hand=500,
            avg_daily_demand=5.0,
            days_of_stock_left=100.0,
        )

        insights = services.generate_insights_for_all_branches()
        branch_ids = [i.branch_id for i in insights]
        assert branch.pk in branch_ids
        assert healthy_branch.pk not in branch_ids

    def test_creates_a_stockout_warning_insight(self, branch, latte, settings):
        settings.GEMINI_API_KEY = ""
        InventoryRiskScore.objects.create(
            branch=branch,
            product=latte,
            risk_level="HIGH",
            quantity_on_hand=0,
            avg_daily_demand=5.0,
            days_of_stock_left=0.0,
        )
        services.generate_insights_for_all_branches()
        insight = AIInsight.objects.get(branch=branch)
        assert insight.insight_type == AIInsight.InsightType.STOCKOUT_WARNING
        assert insight.generated_by_ai is False


class TestDemandForecastLabel:
    """Dashboard Home batch: the High/Medium/Low KPI card label (Fig.
    3-19). Documented as a heuristic in the service's own docstring --
    these tests pin down exactly what that heuristic does."""

    def test_no_forecast_data_returns_insufficient_data(self, branch):
        result = services.get_demand_forecast_label(branch=branch)
        assert result["label"] == "Insufficient Data"

    def test_predicted_well_above_trailing_average_is_high(self, branch, cashier, latte):
        from datetime import date, timedelta as td

        from apps.forecasting.models import Forecast

        # Trailing 30-day actual: 1 unit/day average.
        _sale(branch, cashier, latte, quantity=1, when=timezone.now())

        # Forecast predicts ~2 units/day for the next 7 days -- well
        # above the +15% "High" threshold.
        for i in range(7):
            Forecast.objects.create(
                branch=branch,
                product=latte,
                forecast_date=date.today() + td(days=i + 1),
                predicted_quantity=2.0,
                model_used="HoltWinters(seasonal=7)",
            )

        result = services.get_demand_forecast_label(branch=branch)
        assert result["label"] == "High"
        assert result["window_days"] == 7

    def test_predicted_close_to_trailing_average_is_medium(self, branch, cashier, latte):
        from datetime import date, timedelta as td

        from apps.forecasting.models import Forecast

        # 30 sales of 1 unit each over the trailing 30-day window ->
        # avg_actual_daily = 30 units / 30 days = 1.0/day.
        for _ in range(30):
            _sale(branch, cashier, latte, quantity=1, when=timezone.now())

        # Predicting ~1.0/day for the next day is within the +/-15%
        # "Medium" band around that same 1.0/day trailing average.
        Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=date.today() + td(days=1),
            predicted_quantity=1.0,
            model_used="HoltWinters(seasonal=7)",
        )

        result = services.get_demand_forecast_label(branch=branch)
        assert result["label"] == "Medium"


class TestAnnotateInsightStaleness:
    """Revision #86 (adviser's final review): a cached AIInsight must be
    clearly timestamped and flagged once it's older than one nightly
    refresh cycle, so it can't be mistaken for current advice."""

    def test_fresh_insight_is_not_flagged_stale(self, branch):
        insight = AIInsight.objects.create(
            branch=branch,
            insight_type=AIInsight.InsightType.DEMAND_SUMMARY,
            message="steady demand",
        )

        [annotated] = services.annotate_insight_staleness(AIInsight.objects.filter(pk=insight.pk))

        assert annotated.is_stale is False

    def test_insight_older_than_24h_is_flagged_stale(self, branch):
        insight = AIInsight.objects.create(
            branch=branch,
            insight_type=AIInsight.InsightType.DEMAND_SUMMARY,
            message="steady demand",
        )
        AIInsight.objects.filter(pk=insight.pk).update(
            generated_at=timezone.now() - timedelta(hours=25)
        )

        [annotated] = services.annotate_insight_staleness(AIInsight.objects.filter(pk=insight.pk))

        assert annotated.is_stale is True

    def test_insight_just_under_24h_is_not_yet_stale(self, branch):
        insight = AIInsight.objects.create(
            branch=branch,
            insight_type=AIInsight.InsightType.DEMAND_SUMMARY,
            message="steady demand",
        )
        AIInsight.objects.filter(pk=insight.pk).update(
            generated_at=timezone.now() - timedelta(hours=23)
        )

        [annotated] = services.annotate_insight_staleness(AIInsight.objects.filter(pk=insight.pk))

        assert annotated.is_stale is False


def _sale(branch, cashier, product, quantity, when):
    txn = SalesTransaction.objects.create(
        branch=branch, cashier=cashier, status=SalesTransaction.Status.COMPLETED, completed_at=when
    )
    SalesItem.objects.create(
        transaction=txn, product=product, unit_price="10.00", quantity=quantity
    )
    return txn
