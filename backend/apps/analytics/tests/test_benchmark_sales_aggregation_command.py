"""
Tests for the benchmark_sales_aggregation management command (Revision
#116, Performance Improvement Claims (~30x)). Unlike the Revision #110/
#111 integration tools (which need a live server or a real browser and so
have their network/browser layer stubbed out in tests), this command only
touches the database through the ORM -- which pytest-django already gives
every test a real (test) database for -- so these tests run the command
for real, with a small synthetic dataset, and check its actual behavior:
that it reports more SQL queries for the "original" path than the
"optimized" one, that it cleans up every row it created, and that it
never touches real data outside what it made itself.
"""

import io
import json

import pytest
from django.core.management import CommandError, call_command

from apps.accounts.models import Branch
from apps.analytics.management.commands.benchmark_sales_aggregation import (
    BENCHMARK_BRANCH_NAME,
    BENCHMARK_CASHIER_USERNAME,
)
from apps.pos.models import SalesItem, SalesTransaction

pytestmark = pytest.mark.django_db


def _run(**options):
    out = io.StringIO()
    call_command(
        "benchmark_sales_aggregation",
        transactions=5,
        items_per_transaction=3,
        repetitions=2,
        stdout=out,
        **options,
    )
    return out.getvalue()


class TestBenchmarkSalesAggregationCommand:
    def test_reports_more_queries_for_the_original_path_than_optimized(self):
        out = _run()

        assert "SYNTHETIC BENCHMARK" in out
        # 5 transactions without prefetch_related: 1 query to list them +
        # 1 query per transaction for its items = 6; with
        # prefetch_related: 1 + 1 = 2, regardless of transaction count.
        assert "6 SQL queries" in out
        assert "2 SQL queries" in out
        assert "Speedup factor:" in out

    def test_cleans_up_every_row_it_created(self):
        _run()

        assert not Branch.objects.filter(name=BENCHMARK_BRANCH_NAME).exists()
        from django.contrib.auth import get_user_model

        assert not get_user_model().objects.filter(username=BENCHMARK_CASHIER_USERNAME).exists()
        assert not SalesTransaction.objects.filter(branch__name=BENCHMARK_BRANCH_NAME).exists()
        assert SalesItem.objects.count() == 0

    def test_cleans_up_even_when_a_later_repetition_raises(self, monkeypatch):
        from apps.analytics.management.commands import benchmark_sales_aggregation as cmd_module

        call_count = {"n": 0}
        original_method = cmd_module.Command._time_optimized_path

        def _boom(self, transaction_ids, *, repetition):
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise RuntimeError("simulated failure mid-benchmark")
            return original_method(self, transaction_ids, repetition=repetition)

        monkeypatch.setattr(cmd_module.Command, "_time_optimized_path", _boom)

        with pytest.raises(RuntimeError):
            _run()

        assert not Branch.objects.filter(name=BENCHMARK_BRANCH_NAME).exists()
        assert SalesTransaction.objects.filter(branch__name=BENCHMARK_BRANCH_NAME).count() == 0

    def test_does_not_touch_pre_existing_real_sales_data(self, django_user_model):
        from apps.accounts.models import Role

        role, _ = Role.objects.get_or_create(name=Role.BRANCH_STAFF)
        real_branch = Branch.objects.create(
            name="Real Branch", code="REALBRANCH", is_active=True, is_commissary=False
        )
        real_cashier = django_user_model.objects.create(
            username="real_cashier", role=role, branch=real_branch
        )
        real_txn = SalesTransaction.objects.create(
            branch=real_branch,
            cashier=real_cashier,
            status=SalesTransaction.Status.COMPLETED,
        )
        SalesItem.objects.create(
            transaction=real_txn, custom_name="Real item", unit_price="50.00", quantity=1
        )

        _run()

        assert SalesTransaction.objects.filter(pk=real_txn.pk).exists()
        assert SalesItem.objects.filter(transaction=real_txn).count() == 1

    def test_writes_json_report_with_synthetic_label(self, tmp_path):
        out_file = tmp_path / "benchmark_report.json"

        _run(output=str(out_file))

        assert out_file.exists()
        report = json.loads(out_file.read_text())
        assert report["is_synthetic_benchmark"] is True
        assert "SYNTHETIC BENCHMARK" in report["label"]
        assert report["dataset_size"]["transactions"] == 5
        assert report["dataset_size"]["items_per_transaction"] == 3
        assert report["original_query_count"] == 6
        assert report["optimized_query_count"] == 2

    def test_rejects_non_positive_arguments(self):
        with pytest.raises(CommandError):
            call_command(
                "benchmark_sales_aggregation",
                transactions=0,
                items_per_transaction=3,
                repetitions=1,
            )
        with pytest.raises(CommandError):
            call_command(
                "benchmark_sales_aggregation",
                transactions=5,
                items_per_transaction=0,
                repetitions=1,
            )
        with pytest.raises(CommandError):
            call_command(
                "benchmark_sales_aggregation",
                transactions=5,
                items_per_transaction=3,
                repetitions=0,
            )
