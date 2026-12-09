"""
Tests for the pure PIN-flow timing statistics (Revision #111, PIN
Verification Retest -- PT-02). These exercise the aggregation math
(percentiles, success/failure handling) against synthetic in-memory
PinAttemptTiming data, independent of any real browser -- the
browser-driving half lives in the time_pin_verification management
command and is a by-hand integration tool, not something a unit test can
exercise without a live server and a real browser.
"""

from datetime import datetime, timezone

import pytest

from apps.accounts.services import PinAttemptTiming, summarize_pin_timings


def _timing(rep=1, elapsed=0.1, succeeded=True, error=None):
    return PinAttemptTiming(
        repetition=rep, elapsed_seconds=elapsed, succeeded=succeeded, error=error
    )


class TestSummarizePinTimings:
    def test_computes_percentiles_from_successful_repetitions(self):
        timings = [_timing(rep=i, elapsed=0.1) for i in range(1, 10)] + [
            _timing(rep=10, elapsed=1.0)
        ]

        report = summarize_pin_timings(
            timings,
            started_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
            repetitions_requested=10,
            environment={"browser": "chromium"},
        )

        assert report.repetitions_completed == 10
        assert report.failures == 0
        assert report.min_ms == pytest.approx(100.0, abs=0.01)
        assert report.max_ms == pytest.approx(1000.0, abs=0.01)
        assert report.p50_ms == pytest.approx(100.0, abs=0.01)
        assert report.p95_ms == pytest.approx(1000.0, abs=0.01)

    def test_failed_repetitions_are_excluded_from_latency_stats_but_counted(self):
        timings = [_timing(rep=1, elapsed=0.2), _timing(rep=2, elapsed=0.2)] + [
            _timing(rep=3, succeeded=False, error="PIN submit did not reach the POS screen")
        ]

        report = summarize_pin_timings(
            timings,
            started_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
            repetitions_requested=3,
            environment={},
        )

        assert report.repetitions_completed == 3
        assert report.failures == 1
        # Only the two successful 200ms repetitions feed the latency stats.
        assert report.mean_ms == pytest.approx(200.0, abs=0.01)

    def test_all_repetitions_failing_returns_zeroed_stats_without_crashing(self):
        timings = [
            _timing(rep=1, succeeded=False, error="boom"),
            _timing(rep=2, succeeded=False, error="boom"),
        ]

        report = summarize_pin_timings(
            timings,
            started_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
            repetitions_requested=2,
            environment={},
        )

        assert report.repetitions_completed == 2
        assert report.failures == 2
        assert report.mean_ms == 0.0
        assert report.p50_ms == 0.0

    def test_to_dict_round_trips_environment_and_timestamp(self):
        report = summarize_pin_timings(
            [_timing(elapsed=0.3)],
            started_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
            repetitions_requested=1,
            environment={"browser": "chromium (headless, Playwright)"},
        )

        as_dict = report.to_dict()
        assert as_dict["started_at"] == "2026-12-09T00:00:00+00:00"
        assert as_dict["environment"]["browser"] == "chromium (headless, Playwright)"
        assert as_dict["mean_ms"] == pytest.approx(300.0, abs=0.01)
