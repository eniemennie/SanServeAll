"""
Tests for the pure benchmark-comparison statistics (Revision #116,
Performance Improvement Claims (~30x)). These exercise the aggregation
math (mean timing, speedup factor) against synthetic in-memory
BenchmarkRunTiming data -- the database-touching half (creating the
synthetic dataset, running both code paths, cleaning up) lives in the
benchmark_sales_aggregation management command and is covered separately
in test_benchmark_sales_aggregation_command.py, which does exercise a
real (test) database.
"""

from datetime import datetime, timezone

import pytest

from apps.analytics.services import BenchmarkRunTiming, summarize_benchmark_run


def _timing(label, rep=1, elapsed=0.1, queries=1):
    return BenchmarkRunTiming(
        label=label, repetition=rep, elapsed_seconds=elapsed, query_count=queries
    )


class TestSummarizeBenchmarkRun:
    def test_computes_mean_timings_and_speedup_factor(self):
        original = [_timing("original", rep=i, elapsed=0.3, queries=101) for i in range(1, 4)]
        optimized = [_timing("optimized", rep=i, elapsed=0.01, queries=2) for i in range(1, 4)]

        report = summarize_benchmark_run(
            original,
            optimized,
            started_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
            dataset_size={"transactions": 100, "items_per_transaction": 4},
            repetitions=3,
            environment={"db_engine": "sqlite"},
        )

        assert report.original_mean_ms == pytest.approx(300.0, abs=0.01)
        assert report.optimized_mean_ms == pytest.approx(10.0, abs=0.01)
        assert report.speedup_factor == pytest.approx(30.0, abs=0.01)
        assert report.original_query_count == 101
        assert report.optimized_query_count == 2
        assert report.is_synthetic_benchmark is True

    def test_to_dict_always_labels_itself_as_synthetic(self):
        report = summarize_benchmark_run(
            [_timing("original", elapsed=0.2, queries=51)],
            [_timing("optimized", elapsed=0.02, queries=2)],
            started_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
            dataset_size={"transactions": 50, "items_per_transaction": 4},
            repetitions=1,
            environment={},
        )

        as_dict = report.to_dict()
        assert as_dict["is_synthetic_benchmark"] is True
        assert "SYNTHETIC BENCHMARK" in as_dict["label"]
        assert "not live client data" in as_dict["label"]
        assert as_dict["started_at"] == "2026-12-09T00:00:00+00:00"

    def test_requires_both_original_and_optimized_timings(self):
        with pytest.raises(ValueError):
            summarize_benchmark_run(
                [],
                [_timing("optimized")],
                started_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
                dataset_size={},
                repetitions=1,
                environment={},
            )
        with pytest.raises(ValueError):
            summarize_benchmark_run(
                [_timing("original")],
                [],
                started_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
                dataset_size={},
                repetitions=1,
                environment={},
            )

    def test_query_count_is_taken_from_first_repetition_not_averaged(self):
        # Query counts are deterministic given the code path and dataset
        # size -- they shouldn't vary repetition to repetition the way
        # wall-clock timing does, so the report just reports the first one
        # rather than an average that could obscure a real discrepancy.
        original = [
            _timing("original", rep=1, queries=101),
            _timing("original", rep=2, queries=101),
        ]
        optimized = [_timing("optimized", rep=1, queries=2), _timing("optimized", rep=2, queries=2)]

        report = summarize_benchmark_run(
            original,
            optimized,
            started_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
            dataset_size={},
            repetitions=2,
            environment={},
        )

        assert report.original_query_count == 101
        assert report.optimized_query_count == 2
