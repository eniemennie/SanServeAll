"""
Item #74 (manuscript Table 3-6 -- adviser's finding): the inventory risk
classifier's Low/Medium/High thresholds are implemented in code (and
tunable at runtime via SystemConfiguration, Row 12.2) and are covered by
unit tests, but the DEFAULT values (3 days / 10 days) have never been
validated against the client's actual purchasing/production cadence --
nobody has confirmed those specific numbers are the right cutoffs for how
often this business actually restocks.

That confirmation needs the client's own real purchasing/restocking
cadence data, which does not exist in this system (there is no
"reorder lead time" or "restocking frequency" record anywhere in the
schema) -- so it cannot be produced here, and stays open as a separate,
non-technical follow-up.

What CAN be produced honestly, without fabricating client data, is a
threshold SENSITIVITY analysis: this command runs the real, unmodified
risk-classification feature computation (apps.forecasting.ml.
risk_classifier.compute_features, exactly what the live nightly job
calls) against this system's real current inventory and sales-derived
demand data, then re-applies the classification rule across a GRID of
candidate threshold pairs -- never touching SystemConfiguration itself --
to show how the HIGH/MEDIUM/LOW split of real inventory shifts as the
thresholds move.

This is explicitly NOT a validation of 3/10 as "correct" -- it shows how
SENSITIVE the classification is to that choice, which is useful context
for the manuscript while the real confirmation is pending. The
classification logic applied per grid cell below mirrors
risk_classifier.rule_based_label()'s three conditions exactly (zero stock
-> HIGH; no measurable demand -> LOW; else compare days_of_stock_left
against the grid's high/medium pair) -- read-only, no SystemConfiguration
writes, and cross-checked by this command's own tests against the real
function's output at the system's actual configured thresholds.

Usage:

    python manage.py generate_risk_threshold_sensitivity_report \\
        --high-thresholds 1,2,3,5,7 --medium-thresholds 7,10,14,21 \\
        --output risk_sensitivity_74.json
"""

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.forecasting.ml.risk_classifier import compute_features
from apps.inventory.models import Inventory

DEFAULT_HIGH_THRESHOLDS = [1, 2, 3, 5, 7]
DEFAULT_MEDIUM_THRESHOLDS = [7, 10, 14, 21]


def _classify_for_grid_cell(quantity_on_hand, avg_daily_demand, days_of_stock_left, high, medium):
    """Mirrors risk_classifier.rule_based_label()'s three conditions
    exactly, but takes explicit (high, medium) thresholds instead of
    reading them from SystemConfiguration -- so the grid can be swept
    without ever writing to that table. See module docstring."""
    if quantity_on_hand <= 0:
        return "HIGH"
    if days_of_stock_left is None:
        return "LOW"
    if days_of_stock_left < high:
        return "HIGH"
    if days_of_stock_left < medium:
        return "MEDIUM"
    return "LOW"


def _parse_int_list(raw, option_name):
    try:
        values = sorted({int(v.strip()) for v in raw.split(",") if v.strip()})
    except ValueError:
        raise CommandError(
            f"{option_name} must be a comma-separated list of integers, got {raw!r}."
        )
    if not values:
        raise CommandError(f"{option_name} must contain at least one integer.")
    return values


class Command(BaseCommand):
    help = (
        "Reports how the real inventory's HIGH/MEDIUM/LOW risk split shifts across a "
        "grid of candidate threshold pairs (item #74). Read-only -- never writes "
        "SystemConfiguration or any inventory data."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--high-thresholds",
            default=",".join(str(v) for v in DEFAULT_HIGH_THRESHOLDS),
            help="Comma-separated candidate HIGH-risk day thresholds (default: "
            f"{','.join(str(v) for v in DEFAULT_HIGH_THRESHOLDS)}).",
        )
        parser.add_argument(
            "--medium-thresholds",
            default=",".join(str(v) for v in DEFAULT_MEDIUM_THRESHOLDS),
            help="Comma-separated candidate MEDIUM-risk day thresholds (default: "
            f"{','.join(str(v) for v in DEFAULT_MEDIUM_THRESHOLDS)}).",
        )
        parser.add_argument("--output", default=None)

    def handle(self, *args, **options):
        high_thresholds = _parse_int_list(options["high_thresholds"], "--high-thresholds")
        medium_thresholds = _parse_int_list(options["medium_thresholds"], "--medium-thresholds")

        # Same real queryset the live nightly job scores (see
        # apps.forecasting.services.run_risk_classification_for_all_inventory) --
        # real inventory, real active products, no fabricated rows.
        inventory_rows = list(
            Inventory.objects.select_related("branch", "product").filter(product__is_active=True)
        )
        if not inventory_rows:
            raise CommandError(
                "No active Inventory rows found -- nothing to run a sensitivity "
                "analysis against."
            )

        # Compute each row's real features ONCE (this is the expensive part --
        # it queries sales/production/consumption history per row) and reuse
        # across every grid cell, rather than recomputing per cell.
        features = [
            {
                "branch": inv.branch.name,
                "product": inv.product.name,
                "product_type": inv.product.product_type,
                **dict(
                    zip(
                        ("quantity_on_hand", "avg_daily_demand", "days_of_stock_left"),
                        compute_features(inv),
                    )
                ),
            }
            for inv in inventory_rows
        ]

        grid = []
        for high in high_thresholds:
            for medium in medium_thresholds:
                if high >= medium:
                    # Same invariant SystemConfiguration.clean() enforces --
                    # skip invalid pairs rather than report a meaningless split.
                    continue
                counts = {"HIGH": 0, "MEDIUM": 0, "LOW": 0}
                for row in features:
                    level = _classify_for_grid_cell(
                        row["quantity_on_hand"],
                        row["avg_daily_demand"],
                        row["days_of_stock_left"],
                        high,
                        medium,
                    )
                    counts[level] += 1
                grid.append(
                    {
                        "high_threshold": high,
                        "medium_threshold": medium,
                        "counts": counts,
                        "total": len(features),
                    }
                )

        report = {
            "scope": (
                "Sensitivity analysis only -- NOT a validation of any threshold pair "
                "as correct. See this command's module docstring and the item #74 "
                "evidence doc for why: no real client purchasing/restocking cadence "
                "data exists in this system to validate against."
            ),
            "inventory_rows_evaluated": len(features),
            "high_thresholds_tested": high_thresholds,
            "medium_thresholds_tested": medium_thresholds,
            "grid": grid,
        }

        self._print_summary(report)

        if options["output"]:
            out_path = Path(options["output"])
            out_path.write_text(json.dumps(report, indent=2))
            self.stdout.write(f"\nFull JSON report written to {out_path}")

    def _print_summary(self, report):
        self.stdout.write(
            self.style.SUCCESS(
                "Risk threshold sensitivity analysis complete "
                "(sensitivity only -- not a validation)."
            )
        )
        self.stdout.write(f"  Inventory rows evaluated: {report['inventory_rows_evaluated']}")
        self.stdout.write(f"  High thresholds tested: {report['high_thresholds_tested']}")
        self.stdout.write(f"  Medium thresholds tested: {report['medium_thresholds_tested']}")
        self.stdout.write("")
        for cell in report["grid"]:
            counts = cell["counts"]
            self.stdout.write(
                f"  high<{cell['high_threshold']}d, medium<{cell['medium_threshold']}d: "
                f"HIGH={counts['HIGH']} MEDIUM={counts['MEDIUM']} LOW={counts['LOW']} "
                f"(of {cell['total']})"
            )
