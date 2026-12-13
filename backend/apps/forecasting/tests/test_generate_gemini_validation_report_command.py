"""Tests for Revision #83's Gemini validation-report management command.

Follows the same mocking pattern as TestInsightGenerator in
test_risk_and_insights.py -- these tests verify the harness itself
(it runs every scenario, tags each result correctly, and can write a
JSON report), not Gemini's actual output, which this sandbox cannot
reach (no GEMINI_API_KEY configured here -- see the command's own
module docstring)."""

import json
from io import StringIO
from unittest.mock import MagicMock, patch

import pytest
from django.core.management import call_command

from apps.forecasting.management.commands.generate_gemini_validation_report import SCENARIOS


@pytest.mark.django_db
class TestGenerateGeminiValidationReportCommand:
    def test_runs_every_scenario_in_the_battery(self, settings):
        settings.GEMINI_API_KEY = ""
        out = StringIO()
        call_command("generate_gemini_validation_report", stdout=out)
        output = out.getvalue()
        assert f"Scenarios run:       {len(SCENARIOS)}" in output
        for scenario in SCENARIOS:
            assert scenario["label"] in output

    def test_covers_both_insight_types(self):
        insight_types = {scenario["insight_type"] for scenario in SCENARIOS}
        assert insight_types == {"STOCKOUT_WARNING", "DEMAND_SUMMARY"}

    def test_no_api_key_tags_every_result_as_template_fallback(self, settings):
        settings.GEMINI_API_KEY = ""
        out = StringIO()
        call_command("generate_gemini_validation_report", stdout=out)
        output = out.getvalue()
        assert f"Template fallback:   {len(SCENARIOS)}" in output
        assert "AI-generated:        0" in output
        assert "[template]" in output
        assert "[AI]" not in output

    def test_successful_api_call_is_tagged_as_ai_generated(self, settings):
        settings.GEMINI_API_KEY = "fake-test-key"
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "A generated insight."}]}}]
        }
        mock_response.raise_for_status.return_value = None

        out = StringIO()
        with patch(
            "apps.forecasting.ml.insight_generator.requests.post", return_value=mock_response
        ):
            call_command("generate_gemini_validation_report", stdout=out)
        output = out.getvalue()

        assert f"AI-generated:        {len(SCENARIOS)}" in output
        assert "Template fallback:   0" in output
        assert "[AI]" in output
        assert "A generated insight." in output

    def test_writes_json_report_with_full_scenario_detail(self, settings, tmp_path):
        settings.GEMINI_API_KEY = ""
        output_path = tmp_path / "gemini_report.json"
        out = StringIO()
        call_command(
            "generate_gemini_validation_report",
            output=str(output_path),
            stdout=out,
        )

        report = json.loads(output_path.read_text())
        assert report["scenarios_run"] == len(SCENARIOS)
        assert report["ai_generated_count"] == 0
        assert report["template_fallback_count"] == len(SCENARIOS)
        assert len(report["results"]) == len(SCENARIOS)
        for result in report["results"]:
            assert "label" in result
            assert "insight_type" in result
            assert "context" in result
            assert "message" in result
            assert result["generated_by_ai"] is False

    def test_a_failed_api_call_falls_back_to_template_not_an_exception(self, settings):
        settings.GEMINI_API_KEY = "fake-test-key"
        out = StringIO()
        with patch(
            "apps.forecasting.ml.insight_generator.requests.post",
            side_effect=ConnectionError("network unreachable"),
        ):
            call_command("generate_gemini_validation_report", stdout=out)
        output = out.getvalue()

        assert f"Template fallback:   {len(SCENARIOS)}" in output
        assert "AI-generated:        0" in output
