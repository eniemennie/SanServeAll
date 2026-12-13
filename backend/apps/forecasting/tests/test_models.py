"""
Tests for Forecast model-level behavior, including the accuracy-threshold
gate added for Revision #63 (adviser's MAJOR CONCERN): the manuscript's
"MAE <= 10" was purely a reported number, never enforced anywhere in
code. meets_accuracy_threshold is the per-forecast pass/fail judgment,
NMAE-based (relative error) rather than raw MAE, backed by the
configurable SystemConfiguration.forecast_accuracy_nmae_threshold.
"""

import pytest
from django.utils import timezone

from apps.accounts.models import Branch
from apps.forecasting.models import Forecast
from apps.inventory.models import Product
from apps.system_config.models import SystemConfiguration

pytestmark = pytest.mark.django_db


@pytest.fixture
def branch():
    return Branch.objects.create(name="Lipa City", code="LIPA")


@pytest.fixture
def latte():
    return Product.objects.create(name="Iced Latte", price="120.00")


def _forecast(branch, product, nmae):
    return Forecast.objects.create(
        branch=branch,
        product=product,
        forecast_date=timezone.now().date(),
        predicted_quantity=8.0,
        model_used="HoltWinters(seasonal=7)",
        mae=1.0,
        nmae=nmae,
    )


class TestMeetsAccuracyThreshold:
    def test_none_when_nmae_is_none(self, branch, latte):
        """A NAIVE_AVERAGE fallback row (not enough history) has no NMAE
        at all -- it's unrated, not failing, so this must be None, not
        False."""
        forecast = Forecast.objects.create(
            branch=branch,
            product=latte,
            forecast_date=timezone.now().date(),
            predicted_quantity=3.0,
            model_used="NAIVE_AVERAGE",
        )
        assert forecast.meets_accuracy_threshold is None

    def test_true_when_nmae_is_below_the_default_threshold(self, branch, latte):
        forecast = _forecast(branch, latte, nmae=0.10)
        assert forecast.meets_accuracy_threshold is True

    def test_false_when_nmae_is_above_the_default_threshold(self, branch, latte):
        forecast = _forecast(branch, latte, nmae=0.45)
        assert forecast.meets_accuracy_threshold is False

    def test_exactly_at_the_threshold_counts_as_meeting_it(self, branch, latte):
        """<= , not <, matches the manuscript's own "MAE <= 10" phrasing
        (a value at the limit is still acceptable, not a failure)."""
        config = SystemConfiguration.load()
        config.forecast_accuracy_nmae_threshold = 0.20
        config.save()

        forecast = _forecast(branch, latte, nmae=0.20)
        assert forecast.meets_accuracy_threshold is True

    def test_a_tightened_threshold_takes_effect_on_the_very_next_call(self, branch, latte):
        """No caching -- changing the configured threshold immediately
        changes the verdict for forecasts already in the database,
        matching the same live-reload behavior as the risk-threshold
        configuration (Revision #12)."""
        forecast = _forecast(branch, latte, nmae=0.15)
        assert forecast.meets_accuracy_threshold is True  # within the default 0.20 threshold

        config = SystemConfiguration.load()
        config.forecast_accuracy_nmae_threshold = 0.10
        config.save()

        assert forecast.meets_accuracy_threshold is False  # same forecast, tighter threshold
