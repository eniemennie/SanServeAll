"""
Item #55 (manuscript requirement): the manuscript asks for a worked
example of Holt-Winters' initialization step (holt_winters.py::
_initial_components()) using "one real historical product series" --
code already implements the standard Hyndman & Athanasopoulos textbook
method (confirmed by unit tests), but no worked numeric example existed.

Per item #126's own finding, there is no genuine real *per-product*
historical series in this system: the real imported historical data
(historical_import_batangas/lipa/alangilan, 3,444 rows matching the
Dean's own cited figures) is daily-REVENUE-total rows with product=None,
not per-product quantities, so it cannot feed a per-product Holt-Winters
series at all. This command is therefore explicit about its data source:
it runs the *real, unmodified* _initial_components() function against a
*real* daily sales series already in this database (from the system's
own demo/seed dataset, apps/accounts' cashier_batangas identity, same
representative product already used by items #67/#68/#126's evaluation),
not a fabricated or hand-picked series -- the numbers below are whatever
this system's own data actually produces, not invented to look clean.

Two things are reported, for honesty:

1. What the LIVE PIPELINE actually initializes from. generate_forecast()
   builds a 365-day series (data_prep.build_daily_sales_series) and
   passes the WHOLE thing to holt_winters.fit(), whose
   _initial_components() call always uses the FIRST 14 observations of
   whatever series it's given -- for a product whose real seed-data
   activity only starts partway through that 365-day window, that first-
   14-day slice can be an all-zero lead-in (a real, observable
   characteristic of the current days_history=365 windowing, not a bug
   being introduced or fixed here -- flagged honestly for the write-up,
   left as-is since fixing it is out of this item's scope).
2. The STANDARD TEXTBOOK worked example (Hyndman & Athanasopoulos'
   method, which is what the manuscript is actually asking to see
   demonstrated): the same real product's most recent complete 4 weeks
   of real demand, a window chosen only by "most recent complete weeks
   as of when this command runs" -- not hand-picked for a clean result.

Usage:

    python manage.py generate_model_initialization_worked_example \\
        --branch "Batangas City" --product "Classic Cashew (Solo)" \\
        --output worked_example.json
"""

import json
from pathlib import Path

import numpy as np
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import Branch
from apps.forecasting.ml.data_prep import build_daily_sales_series
from apps.forecasting.ml.holt_winters import _initial_components
from apps.inventory.models import Product

SEASONAL_PERIOD = 7  # matches holt_winters.fit()'s default m=7 (weekly)
WORKED_EXAMPLE_WEEKS = 4  # 2 seasons x 2, enough to show both initial seasons


class Command(BaseCommand):
    help = (
        "Builds a worked Holt-Winters initialization example (item #55) from a "
        "real product series already in this database, and reports what the "
        "live pipeline's own 365-day window actually initializes from."
    )

    def add_arguments(self, parser):
        parser.add_argument("--branch", default="Batangas City")
        parser.add_argument("--product", default="Classic Cashew (Solo)")
        parser.add_argument("--output", default=None)

    def handle(self, *args, **options):
        try:
            branch = Branch.objects.get(name=options["branch"])
        except Branch.DoesNotExist:
            raise CommandError(f"No branch named {options['branch']!r}.")
        try:
            product = Product.objects.get(name=options["product"])
        except Product.DoesNotExist:
            raise CommandError(f"No product named {options['product']!r}.")

        series = build_daily_sales_series(branch, product, days_history=365)
        y = series.values.astype(float)

        # Part 1: the live pipeline's actual first-14-day window.
        live_window = y[: 2 * SEASONAL_PERIOD]
        live_dates = series.index[: 2 * SEASONAL_PERIOD]
        live_all_zero = bool(np.all(live_window == 0))
        live_level0, live_trend0, live_seasonal0 = _initial_components(live_window, SEASONAL_PERIOD)

        # Part 2: the pedagogical worked example -- most recent complete
        # 4 weeks of real demand as of whenever this command is run.
        worked_days = WORKED_EXAMPLE_WEEKS * SEASONAL_PERIOD
        worked_window = y[-worked_days:]
        worked_dates = series.index[-worked_days:]
        worked_level0, worked_trend0, worked_seasonal0 = _initial_components(
            worked_window, SEASONAL_PERIOD
        )
        season1 = worked_window[:SEASONAL_PERIOD]
        season2 = worked_window[SEASONAL_PERIOD : 2 * SEASONAL_PERIOD]  # noqa: E203

        report = {
            "branch": branch.name,
            "product": product.name,
            "data_source": (
                "This system's own demo/seed sales dataset (not fabricated for "
                "this report) -- the same representative product already used "
                "by items #67/#68/#126's evaluations. No genuine real per-"
                "product historical series exists in this system (item #126): "
                "the real imported historical data is daily-revenue totals "
                "with no product reference."
            ),
            "live_pipeline_initialization": {
                "description": (
                    "What holt_winters.fit() actually initializes from today, "
                    "unmodified: the first 14 days of the 365-day window "
                    "data_prep.build_daily_sales_series() builds."
                ),
                "window_start": str(live_dates[0].date()),
                "window_end": str(live_dates[-1].date()),
                "values": [float(v) for v in live_window],
                "all_zero": live_all_zero,
                "level0": live_level0,
                "trend0": live_trend0,
                "seasonal0": [float(s) for s in live_seasonal0],
            },
            "worked_example": {
                "description": (
                    "Standard Hyndman & Athanasopoulos textbook worked example: "
                    "this product's most recent complete 4 weeks of real demand "
                    "(chosen only by recency as of this run, not hand-picked)."
                ),
                "window_start": str(worked_dates[0].date()),
                "window_end": str(worked_dates[-1].date()),
                "values": [float(v) for v in worked_window],
                "season_1_values": [float(v) for v in season1],
                "season_2_values": [float(v) for v in season2],
                "season_1_average": float(season1.mean()),
                "season_2_average": float(season2.mean()),
                "level0": worked_level0,
                "trend0": worked_trend0,
                "seasonal0": [float(s) for s in worked_seasonal0],
                "seasonal0_sum_check": float(np.sum(worked_seasonal0)),
            },
        }

        self._print_summary(report)

        if options["output"]:
            out_path = Path(options["output"])
            out_path.write_text(json.dumps(report, indent=2))
            self.stdout.write(f"\nFull JSON report written to {out_path}")

    def _print_summary(self, report):
        self.stdout.write(self.style.SUCCESS("Model initialization worked example complete."))
        self.stdout.write(f"  Branch:  {report['branch']}")
        self.stdout.write(f"  Product: {report['product']}")
        self.stdout.write("")
        live = report["live_pipeline_initialization"]
        self.stdout.write(f"  Live pipeline window: {live['window_start']} to {live['window_end']}")
        self.stdout.write(f"    all-zero: {live['all_zero']}")
        self.stdout.write(f"    level0={live['level0']}, trend0={live['trend0']}")
        self.stdout.write("")
        worked = report["worked_example"]
        self.stdout.write(
            f"  Worked example window: {worked['window_start']} to {worked['window_end']}"
        )
        self.stdout.write(
            f"    season 1 avg={worked['season_1_average']:.4f}, "
            f"season 2 avg={worked['season_2_average']:.4f}"
        )
        self.stdout.write(f"    level0={worked['level0']}, trend0={worked['trend0']}")
        self.stdout.write(f"    seasonal0={[round(s, 4) for s in worked['seasonal0']]}")
