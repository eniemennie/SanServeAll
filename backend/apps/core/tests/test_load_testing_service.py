"""
Tests for the pure load-test statistics helpers (Revision #110,
Performance Testing -- Table B-4). These exercise the aggregation math
(percentiles, error-rate computation) against synthetic in-memory
RequestResult data, independent of any real network call -- the network-
calling half lives in the run_load_test management command and is a
by-hand integration tool, not something a unit test can exercise without
a live server.
"""

from datetime import datetime, timezone

import pytest

from apps.core.services.load_testing import (
    RequestResult,
    build_report,
    summarize_endpoint,
)


def _result(status_code=200, elapsed=0.1, error=None):
    return RequestResult(
        endpoint="/example/",
        method="GET",
        status_code=status_code,
        elapsed_seconds=elapsed,
        error=error,
    )


class TestRequestResultIsError:
    def test_2xx_is_not_an_error(self):
        assert _result(status_code=200).is_error is False
        assert _result(status_code=204).is_error is False

    def test_3xx_redirect_is_not_an_error(self):
        # Several of this app's own GET views redirect as part of normal,
        # successful navigation (e.g. an unauthenticated hit to a
        # @login_required view redirects to the login screen).
        assert _result(status_code=302).is_error is False

    def test_4xx_and_5xx_are_errors(self):
        assert _result(status_code=404).is_error is True
        assert _result(status_code=500).is_error is True

    def test_a_raised_exception_with_no_status_code_is_an_error(self):
        assert _result(status_code=None, error="Connection timed out").is_error is True


class TestSummarizeEndpoint:
    def test_computes_min_max_mean_and_percentiles(self):
        # 10 requests at 100ms except one slow outlier at 1000ms.
        results = [_result(elapsed=0.1) for _ in range(9)] + [_result(elapsed=1.0)]

        stats = summarize_endpoint("/analytics/sales/", "GET", results)

        assert stats.count == 10
        assert stats.error_count == 0
        assert stats.error_rate_pct == 0.0
        assert stats.min_ms == pytest.approx(100.0, abs=0.01)
        assert stats.max_ms == pytest.approx(1000.0, abs=0.01)
        # The slow outlier should show up in p95/p99 but not drag p50 up.
        assert stats.p50_ms == pytest.approx(100.0, abs=0.01)
        assert stats.p95_ms == pytest.approx(1000.0, abs=0.01)
        assert stats.p99_ms == pytest.approx(1000.0, abs=0.01)

    def test_error_rate_counts_only_error_responses(self):
        results = [_result(status_code=200) for _ in range(8)] + [
            _result(status_code=500) for _ in range(2)
        ]

        stats = summarize_endpoint("/analytics/sales/", "GET", results)

        assert stats.count == 10
        assert stats.error_count == 2
        assert stats.error_rate_pct == pytest.approx(20.0)

    def test_raises_on_empty_results(self):
        with pytest.raises(ValueError):
            summarize_endpoint("/analytics/sales/", "GET", [])


class TestBuildReport:
    def test_aggregates_across_multiple_endpoints(self):
        results_by_endpoint = {
            ("GET", "/analytics/sales/"): [_result(status_code=200) for _ in range(5)],
            ("GET", "/forecasting/dashboard/"): (
                [_result(status_code=200) for _ in range(4)] + [_result(status_code=500)]
            ),
        }

        report = build_report(
            started_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
            duration_seconds=2.5,
            concurrency=10,
            requests_per_endpoint=5,
            results_by_endpoint=results_by_endpoint,
            environment={"dataset_size": {"products": 3}},
        )

        assert report.total_requests == 10
        assert report.total_errors == 1
        assert report.overall_error_rate_pct == pytest.approx(10.0)
        assert len(report.endpoints) == 2

        as_dict = report.to_dict()
        assert as_dict["started_at"] == "2026-12-09T00:00:00+00:00"
        assert as_dict["total_requests"] == 10
        assert as_dict["environment"]["dataset_size"]["products"] == 3
        endpoint_names = {e["endpoint"] for e in as_dict["endpoints"]}
        assert endpoint_names == {"/analytics/sales/", "/forecasting/dashboard/"}

    def test_empty_run_does_not_divide_by_zero(self):
        report = build_report(
            started_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
            duration_seconds=0.0,
            concurrency=1,
            requests_per_endpoint=0,
            results_by_endpoint={},
            environment={},
        )

        assert report.total_requests == 0
        assert report.overall_error_rate_pct == 0.0
