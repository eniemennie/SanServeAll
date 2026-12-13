"""
Revision #58 (adviser's finding, also referenced from item #67/#68): the
manuscript's Table 4-10 forecasting-accuracy figures, including the
specific Sept 24-30, 2026 evaluation window, had no checked-in script or
recorded run behind them -- `_compute_holdout_mae`/`_compute_holdout_errors`
already train strictly on data before the holdout window (no leakage in
the general code path), but nothing pinned down exactly which products,
branches, and dates produced the reported numbers.

This command is that reproducible entry point: it runs the identical,
already-unit-tested holdout evaluation the live forecasting pipeline uses
(apps.forecasting.services.generate_accuracy_report), for an explicit set
of products/branches and an explicit `--as-of` cutoff date, and writes a
report that records exactly what was evaluated.

Usage (run from a shell with DB access -- no running server required,
unlike run_load_test/time_pin_verification, since this reads directly
from the ORM rather than exercising HTTP endpoints):

    python manage.py generate_accuracy_report \\
        --as-of 2026-10-01 --holdout-days 7 \\
        --branch "Lipa City" --product "Iced Latte" \\
        --output accuracy_report.json

Omitting --branch/--product evaluates every active, non-commissary branch
against every active product -- usually what you want for a full Table
4-10 run; pass them (repeatably) to scope to the adviser's chosen
"representative high/moderate/low-volume products" (item #67) instead.
--as-of defaults to now, i.e. "as of today" -- pass the real historical
date (the day AFTER the holdout window ends, since the window is the
`--holdout-days` days strictly before it) to reproduce a past reported
figure exactly.
"""

import datetime
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.accounts.models import Branch
from apps.forecasting import services
from apps.inventory.models import Product


class Command(BaseCommand):
    help = (
        "Runs a reproducible holdout-accuracy evaluation (MAE/NMAE) for an "
        "explicit set of products/branches and date range (Revision #58)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--as-of",
            default=None,
            help="Date (YYYY-MM-DD) to evaluate as of -- the holdout window is the "
            "--holdout-days days strictly before this date. Default: today.",
        )
        parser.add_argument(
            "--holdout-days",
            type=int,
            default=7,
            help="Size of the held-out evaluation window, in days (default: %(default)s).",
        )
        parser.add_argument(
            "--branch",
            action="append",
            dest="branch_names",
            default=None,
            help="Branch name to include (repeatable). Default: all active, "
            "non-commissary branches.",
        )
        parser.add_argument(
            "--product",
            action="append",
            dest="product_names",
            default=None,
            help="Product name to include (repeatable). Default: all active products.",
        )
        parser.add_argument(
            "--output",
            default=None,
            help="Optional file path to also write the JSON report to.",
        )

    def handle(self, *args, **options):
        as_of = None
        if options["as_of"]:
            try:
                naive_date = datetime.datetime.strptime(options["as_of"], "%Y-%m-%d")
            except ValueError:
                raise CommandError("--as-of must be in YYYY-MM-DD format.")
            as_of = timezone.make_aware(naive_date)

        if options["holdout_days"] < 1:
            raise CommandError("--holdout-days must be >= 1.")

        branches = None
        if options["branch_names"]:
            branches = list(Branch.objects.filter(name__in=options["branch_names"]))
            found_names = {b.name for b in branches}
            missing = set(options["branch_names"]) - found_names
            if missing:
                raise CommandError(f"Unknown branch name(s): {', '.join(sorted(missing))}")

        products = None
        if options["product_names"]:
            products = list(Product.objects.filter(name__in=options["product_names"]))
            found_names = {p.name for p in products}
            missing = set(options["product_names"]) - found_names
            if missing:
                raise CommandError(f"Unknown product name(s): {', '.join(sorted(missing))}")

        self.stdout.write(
            f"Running accuracy report "
            f"(as of {as_of.date() if as_of else 'today'}, "
            f"holdout={options['holdout_days']} days) ..."
        )

        report = services.generate_accuracy_report(
            branches=branches,
            products=products,
            holdout_days=options["holdout_days"],
            as_of=as_of,
        )

        self._print_summary(report)

        if options["output"]:
            out_path = Path(options["output"])
            out_path.write_text(json.dumps(report, indent=2))
            self.stdout.write(f"\nFull JSON report written to {out_path}")

    def _print_summary(self, report):
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("Accuracy report complete."))
        self.stdout.write(
            f"  Holdout window:    {report['holdout_start_date']} to {report['holdout_end_date']} "
            f"({report['holdout_days']} days)"
        )
        self.stdout.write(f"  Evaluated:         {report['products_evaluated']}")
        self.stdout.write(f"  Skipped (no hist): {report['products_skipped_insufficient_history']}")
        self.stdout.write(f"  Avg MAE:           {report['avg_mae']}")
        self.stdout.write(f"  Avg NMAE:          {report['avg_nmae']}")
        self.stdout.write("")
        self.stdout.write(f"  {'Branch':<20} {'Product':<30} {'MAE':>8} {'NMAE':>8}")
        for row in report["rows"]:
            mae = row["mae"] if row["mae"] is not None else "--"
            nmae = row["nmae"] if row["nmae"] is not None else "--"
            self.stdout.write(f"  {row['branch']:<20} {row['product']:<30} {mae!s:>8} {nmae!s:>8}")
