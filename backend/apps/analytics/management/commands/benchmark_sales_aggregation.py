"""
Revision #116 (Performance Improvement Claims (~30x)): identify the
optimized module, re-run original vs. optimized paths with the same
dataset/repetitions, record real timings, and label clearly as a
synthetic benchmark (not live client data).

The optimized module is apps/analytics/services.py's get_sales_summary
and its siblings: they compute revenue by iterating COMPLETED
transactions' grand_total in Python (the discount math isn't a plain SQL
SUM()), and that iteration touches every transaction's line items via
`self.items.all()` (SalesTransaction.total_amount) -- which, on an
un-prefetched queryset, is a fresh query PER transaction (classic N+1).
These functions prefetch_related("items") specifically to collapse that
into one extra query no matter how many transactions there are. This
command benchmarks exactly that: the same synthetic dataset, queried both
ways, with real measured wall-clock time and real SQL query counts (not
estimated) for each.

**All data this command creates and queries is synthetic and throwaway
-- a dedicated benchmark branch/cashier/transactions it creates up front
and deletes again at the end.** It never reads or reports on real sales
data, and its numbers are not a live-traffic measurement. Every line of
its output says so.

Usage:

    python manage.py benchmark_sales_aggregation \\
        --transactions 500 --items-per-transaction 4 --repetitions 5 \\
        --output benchmark_run_$(date +%Y-%m-%d).json
"""

from __future__ import annotations

import json
import sys
import time
from decimal import Decimal
from pathlib import Path

import django
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import Branch, Role
from apps.analytics.services import BenchmarkRunTiming, benchmark_utcnow, summarize_benchmark_run
from apps.pos.models import SalesItem, SalesTransaction

BENCHMARK_BRANCH_NAME = "_BENCHMARK_sales_aggregation_branch"
BENCHMARK_CASHIER_USERNAME = "_benchmark_sales_aggregation_cashier"


class Command(BaseCommand):
    help = (
        "Benchmark the original (no prefetch_related) vs. optimized (prefetch_related, "
        "as shipped) sales-aggregation code path on a synthetic dataset (Revision #116)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--transactions",
            type=int,
            default=500,
            help="Number of synthetic COMPLETED transactions to generate (default: %(default)s).",
        )
        parser.add_argument(
            "--items-per-transaction",
            type=int,
            default=4,
            dest="items_per_transaction",
            help="Number of line items per synthetic transaction (default: %(default)s).",
        )
        parser.add_argument(
            "--repetitions",
            type=int,
            default=5,
            help="Number of timed repetitions per code path (default: %(default)s).",
        )
        parser.add_argument(
            "--output",
            default=None,
            help="Optional file path to also write the JSON report to.",
        )

    def handle(self, *args, **options):
        num_transactions = options["transactions"]
        items_per_transaction = options["items_per_transaction"]
        repetitions = options["repetitions"]

        if num_transactions < 1 or items_per_transaction < 1 or repetitions < 1:
            raise CommandError(
                "--transactions, --items-per-transaction, and --repetitions must all be >= 1."
            )

        self.stdout.write(
            self.style.WARNING(
                "SYNTHETIC BENCHMARK -- creating a throwaway dataset, not touching or reading any "
                "real sales data."
            )
        )
        self.stdout.write(
            f"Generating {num_transactions} synthetic transaction(s) x "
            f"{items_per_transaction} item(s) each ..."
        )

        started_at = benchmark_utcnow()
        branch, cashier, transaction_ids = self._create_synthetic_dataset(
            num_transactions, items_per_transaction
        )
        try:
            original_timings = [
                self._time_original_path(transaction_ids, repetition=i + 1)
                for i in range(repetitions)
            ]
            optimized_timings = [
                self._time_optimized_path(transaction_ids, repetition=i + 1)
                for i in range(repetitions)
            ]
        finally:
            self._delete_synthetic_dataset(branch, cashier)

        environment = {
            "python_version": sys.version.split()[0],
            "django_version": django.get_version(),
            "settings_module": settings.SETTINGS_MODULE,
            "db_engine": connection.settings_dict.get("ENGINE"),
        }
        report = summarize_benchmark_run(
            original_timings,
            optimized_timings,
            started_at=started_at,
            dataset_size={
                "transactions": num_transactions,
                "items_per_transaction": items_per_transaction,
                "total_items": num_transactions * items_per_transaction,
            },
            repetitions=repetitions,
            environment=environment,
        )
        report_dict = report.to_dict()
        self._print_summary(report_dict)

        if options["output"]:
            out_path = Path(options["output"])
            out_path.write_text(json.dumps(report_dict, indent=2))
            self.stdout.write(f"\nFull JSON report written to {out_path}")

    # -- dataset setup/teardown --------------------------------------------

    def _create_synthetic_dataset(self, num_transactions, items_per_transaction):
        role, _ = Role.objects.get_or_create(name=Role.BRANCH_STAFF)
        branch, _ = Branch.objects.get_or_create(
            name=BENCHMARK_BRANCH_NAME,
            defaults={"code": "BENCHMARK", "is_active": False, "is_commissary": False},
        )
        User = get_user_model()
        cashier, _ = User.objects.get_or_create(
            username=BENCHMARK_CASHIER_USERNAME,
            defaults={"role": role, "branch": branch, "is_active": False},
        )

        now = benchmark_utcnow()
        transactions = SalesTransaction.objects.bulk_create(
            [
                SalesTransaction(
                    branch=branch,
                    cashier=cashier,
                    status=SalesTransaction.Status.COMPLETED,
                    dining_option=SalesTransaction.DiningOption.TAKE_OUT,
                    payment_method=SalesTransaction.PaymentMethod.CASH,
                    completed_at=now,
                )
                for _ in range(num_transactions)
            ]
        )
        transaction_ids = [t.pk for t in transactions]

        items = []
        for transaction_id in transaction_ids:
            for n in range(items_per_transaction):
                items.append(
                    SalesItem(
                        transaction_id=transaction_id,
                        custom_name=f"_benchmark item {n}",
                        unit_price=Decimal("100.00"),
                        quantity=1,
                    )
                )
        SalesItem.objects.bulk_create(items)

        return branch, cashier, transaction_ids

    def _delete_synthetic_dataset(self, branch, cashier):
        # Items cascade-delete with their transaction.
        SalesTransaction.objects.filter(branch=branch).delete()
        cashier.delete()
        branch.delete()

    # -- the two code paths being compared ----------------------------------

    def _time_original_path(self, transaction_ids, *, repetition):
        """The 'before' path: the exact same aggregation, but WITHOUT
        prefetch_related -- every transaction's .items.all() (inside
        total_amount/grand_total) issues its own query."""
        # connection.queries_log is a fixed-size deque (default maxlen
        # 9000) shared across the whole run; CaptureQueriesContext only
        # remembers *how many* entries existed at __enter__ time and
        # slices from there at __exit__, so once enough queries pile up
        # across repetitions to evict earlier entries, that stored index
        # no longer lines up with the (shorter) deque and silently
        # undercounts -- clearing it before each capture keeps every
        # repetition's own count accurate regardless of how many came
        # before it.
        connection.queries_log.clear()
        with CaptureQueriesContext(connection) as ctx:
            start = time.perf_counter()
            transactions = list(SalesTransaction.objects.filter(pk__in=transaction_ids))
            total = sum((t.grand_total for t in transactions), Decimal("0.00"))
            elapsed = time.perf_counter() - start
        assert total >= Decimal("0.00")  # noqa: S101 - sanity check, not a test assertion
        return BenchmarkRunTiming(
            label="original",
            repetition=repetition,
            elapsed_seconds=elapsed,
            query_count=len(ctx.captured_queries),
        )

    def _time_optimized_path(self, transaction_ids, *, repetition):
        """The 'after' path: as shipped in get_sales_summary --
        prefetch_related("items") collapses the per-transaction item
        queries into one extra query total."""
        connection.queries_log.clear()  # see the comment in _time_original_path
        with CaptureQueriesContext(connection) as ctx:
            start = time.perf_counter()
            transactions = list(
                SalesTransaction.objects.filter(pk__in=transaction_ids).prefetch_related("items")
            )
            total = sum((t.grand_total for t in transactions), Decimal("0.00"))
            elapsed = time.perf_counter() - start
        assert total >= Decimal("0.00")  # noqa: S101 - sanity check, not a test assertion
        return BenchmarkRunTiming(
            label="optimized",
            repetition=repetition,
            elapsed_seconds=elapsed,
            query_count=len(ctx.captured_queries),
        )

    def _print_summary(self, report_dict):
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(report_dict["label"]))
        self.stdout.write(f"  Started at:        {report_dict['started_at']}")
        self.stdout.write(f"  Dataset size:      {report_dict['dataset_size']}")
        self.stdout.write(f"  Repetitions:       {report_dict['repetitions']}")
        self.stdout.write(f"  Environment:       {report_dict['environment']}")
        self.stdout.write("")
        self.stdout.write(
            f"  Original (no prefetch_related):   {report_dict['original_mean_ms']} ms mean, "
            f"{report_dict['original_query_count']} SQL queries"
        )
        self.stdout.write(
            f"  Optimized (prefetch_related):     {report_dict['optimized_mean_ms']} ms mean, "
            f"{report_dict['optimized_query_count']} SQL queries"
        )
        self.stdout.write(f"  Speedup factor:                    {report_dict['speedup_factor']}x")
