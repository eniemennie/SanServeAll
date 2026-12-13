"""
Revision #83 (adviser's finding): no test or tool evaluated Gemini's
actual recommendations across a representative set of realistic
inventory/forecast scenarios -- the existing unit tests
(TestInsightGenerator in apps.forecasting.tests.test_risk_and_insights)
only mock the mechanical success/failure/no-key paths of the API
wrapper itself, never exercise the two real insight types with varied,
realistic inputs, and never log what Gemini actually said.

This command is that reproducible evaluation tool: it runs a fixed,
representative battery of scenarios through the real
apps.forecasting.ml.insight_generator.generate_insight() entry point --
the exact function the nightly insight-generation job calls -- and logs
each scenario's prompt context, the resulting message, and whether it
came from a live Gemini call or the template fallback, as structured
evidence for the manuscript's Table B-10.

The system has exactly two insight types in code: STOCKOUT_WARNING
(used by the live nightly job) and DEMAND_SUMMARY (defined and tested,
not currently wired into a scheduled job). There is no separate
"production" insight type despite the adviser's "inventory/forecast/
production scenarios" phrasing -- this battery covers the two that
actually exist, honestly, rather than inventing a third.

Usage:

    python manage.py generate_gemini_validation_report --output report.json

Whether any scenario is actually AI-generated depends entirely on
whether a real GEMINI_API_KEY is configured in this environment's
settings (see apps.forecasting.ml.insight_generator's own module
docstring on the free-tier Gemini setup) -- with no key, or if the
live API call fails, every scenario correctly falls back to the
template message (generated_by_ai=False), which is itself a real,
observable exercise of the graceful-degradation behavior Phase 3
"Responsible Use of AI" calls for, just not evidence of what Gemini
itself says.
"""

import json
from pathlib import Path

from django.core.management.base import BaseCommand

from apps.forecasting.ml.insight_generator import generate_insight

# Representative battery (Revision #83): deliberately covers a spread of
# realistic severities/shapes for each of the two insight types that
# exist in code, not an exhaustive combinatorial sweep -- the point is
# a reviewable sample a human can read end to end, same spirit as the
# "representative high/moderate/low-volume products" framing used for
# Revision #58's accuracy-report tool (item #67).
SCENARIOS = [
    {
        "label": "Stockout: single HIGH-risk item",
        "insight_type": "STOCKOUT_WARNING",
        "context": {
            "branch_name": "Lipa City",
            "at_risk_items": "Spanish Latte (HIGH)",
        },
    },
    {
        "label": "Stockout: several HIGH-risk items",
        "insight_type": "STOCKOUT_WARNING",
        "context": {
            "branch_name": "Batangas City",
            "at_risk_items": (
                "Spanish Latte (HIGH), Iced Americano (HIGH), "
                "Croissant (HIGH), Whole Milk (HIGH)"
            ),
        },
    },
    {
        "label": "Stockout: mixed HIGH and MEDIUM risk items",
        "insight_type": "STOCKOUT_WARNING",
        "context": {
            "branch_name": "Lemery",
            "at_risk_items": "White Sugar (HIGH), Iced Latte (MEDIUM), Paper Cups (MEDIUM)",
        },
    },
    {
        "label": "Stockout: lone MEDIUM-risk item",
        "insight_type": "STOCKOUT_WARNING",
        "context": {
            "branch_name": "Lipa City",
            "at_risk_items": "Caramel Syrup (MEDIUM)",
        },
    },
    {
        "label": "Demand summary: rising trend",
        "insight_type": "DEMAND_SUMMARY",
        "context": {
            "branch_name": "Lipa City",
            "forecast_summary": (
                "Spanish Latte demand forecast to rise from 18 to 31 units/day "
                "over the next 7 days"
            ),
        },
    },
    {
        "label": "Demand summary: falling trend",
        "insight_type": "DEMAND_SUMMARY",
        "context": {
            "branch_name": "Batangas City",
            "forecast_summary": (
                "Iced Americano demand forecast to fall from 40 to 22 units/day "
                "over the next 7 days"
            ),
        },
    },
    {
        "label": "Demand summary: flat/stable trend",
        "insight_type": "DEMAND_SUMMARY",
        "context": {
            "branch_name": "Lemery",
            "forecast_summary": (
                "Croissant demand forecast to stay steady around 12 units/day "
                "over the next 7 days"
            ),
        },
    },
    {
        "label": "Demand summary: volatile/spiky trend",
        "insight_type": "DEMAND_SUMMARY",
        "context": {
            "branch_name": "Lipa City",
            "forecast_summary": (
                "Whole Milk demand forecast to swing between 10 and 45 units/day "
                "over the next 7 days, with no clear direction"
            ),
        },
    },
]


class Command(BaseCommand):
    help = (
        "Runs a representative battery of Gemini insight-generation scenarios "
        "through the real generate_insight() entry point and logs the results "
        "as Table B-10 evidence (Revision #83)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            default=None,
            help="Optional file path to also write the JSON report to.",
        )

    def handle(self, *args, **options):
        self.stdout.write(f"Running {len(SCENARIOS)} Gemini validation scenarios ...\n")

        results = []
        for scenario in SCENARIOS:
            message, generated_by_ai = generate_insight(
                scenario["insight_type"], scenario["context"]
            )
            results.append(
                {
                    "label": scenario["label"],
                    "insight_type": scenario["insight_type"],
                    "context": scenario["context"],
                    "message": message,
                    "generated_by_ai": generated_by_ai,
                }
            )

        report = {
            "scenarios_run": len(results),
            "ai_generated_count": sum(1 for r in results if r["generated_by_ai"]),
            "template_fallback_count": sum(1 for r in results if not r["generated_by_ai"]),
            "results": results,
        }

        self._print_summary(report)

        if options["output"]:
            out_path = Path(options["output"])
            out_path.write_text(json.dumps(report, indent=2))
            self.stdout.write(f"\nFull JSON report written to {out_path}")

    def _print_summary(self, report):
        self.stdout.write(self.style.SUCCESS("Gemini validation report complete."))
        self.stdout.write(f"  Scenarios run:       {report['scenarios_run']}")
        self.stdout.write(f"  AI-generated:        {report['ai_generated_count']}")
        self.stdout.write(f"  Template fallback:   {report['template_fallback_count']}")
        self.stdout.write("")
        for result in report["results"]:
            source = "AI" if result["generated_by_ai"] else "template"
            self.stdout.write(f"  [{source}] {result['label']}")
            self.stdout.write(f"      {result['message']}")
