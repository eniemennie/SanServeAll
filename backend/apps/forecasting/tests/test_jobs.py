"""
Tests for apps.forecasting.jobs's scheduled-job entrypoints.

run_forecast_job in particular closes out backend gap assessment item
23 ("Default Forecast Days" setting saved but never read): this test
locks in that SystemConfiguration.default_forecast_days actually
reaches run_forecast_for_all_products as its `steps` argument, so a
future refactor can't silently re-introduce the hardcoded default
without a test failing.
"""

import logging
from unittest.mock import patch

import pytest

from apps.forecasting.jobs import (
    run_forecast_job,
    run_insight_generation_job,
    run_risk_classification_job,
)
from apps.system_config.models import SystemConfiguration

pytestmark = pytest.mark.django_db


class TestRunForecastJob:
    def test_uses_the_configured_default_forecast_days_as_the_step_count(self):
        config = SystemConfiguration.load()
        config.default_forecast_days = 14
        config.save()

        with patch("apps.forecasting.services.run_forecast_for_all_products") as mock_run:
            mock_run.return_value = {"succeeded": 0, "failed": []}
            run_forecast_job()

        mock_run.assert_called_once_with(steps=14)

    def test_falls_back_to_the_field_default_when_unconfigured(self):
        config = SystemConfiguration.load()
        assert config.default_forecast_days == 7  # the model field's own default

        with patch("apps.forecasting.services.run_forecast_for_all_products") as mock_run:
            mock_run.return_value = {"succeeded": 0, "failed": []}
            run_forecast_job()

        mock_run.assert_called_once_with(steps=7)


class TestJobDurationLogging:
    """Revision #40: each scheduled job previously logged nothing about
    how long it actually took to run. These lock in that every job now
    reports its own elapsed time, on both the success and failure paths,
    so a job getting slower over time (or outright failing) shows up in
    the logs rather than only in whether it missed its cron window."""

    def test_forecast_job_logs_its_elapsed_time_on_success(self, caplog):
        with patch("apps.forecasting.services.run_forecast_for_all_products") as mock_run:
            mock_run.return_value = {"succeeded": 3, "failed": []}
            with caplog.at_level(logging.INFO, logger="apps.forecasting.jobs"):
                run_forecast_job()

        assert any("Forecast job completed in" in record.message for record in caplog.records)

    def test_forecast_job_logs_its_elapsed_time_on_failure(self, caplog):
        with patch("apps.forecasting.services.run_forecast_for_all_products") as mock_run:
            mock_run.side_effect = RuntimeError("boom")
            with caplog.at_level(logging.ERROR, logger="apps.forecasting.jobs"):
                with pytest.raises(RuntimeError):
                    run_forecast_job()

        assert any(
            "Forecast job failed entirely after" in record.message for record in caplog.records
        )

    def test_risk_classification_job_logs_its_elapsed_time_on_success(self, caplog):
        with patch(
            "apps.forecasting.services.run_risk_classification_for_all_inventory"
        ) as mock_run:
            mock_run.return_value = []
            with caplog.at_level(logging.INFO, logger="apps.forecasting.jobs"):
                run_risk_classification_job()

        assert any(
            "Risk classification job completed in" in record.message for record in caplog.records
        )

    def test_insight_generation_job_logs_its_elapsed_time_on_success(self, caplog):
        with patch("apps.forecasting.services.generate_insights_for_all_branches") as mock_run:
            mock_run.return_value = []
            with caplog.at_level(logging.INFO, logger="apps.forecasting.jobs"):
                run_insight_generation_job()

        assert any(
            "Insight generation job completed in" in record.message for record in caplog.records
        )
