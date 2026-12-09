"""
Load/performance testing (Revision #110, Performance Testing -- Table B-4).

The adviser's finding: no load/performance-testing script or tool existed
anywhere in the repo (no Locust/k6/JMeter/custom concurrency script), so an
earlier manuscript claim of "0.8% error rate" under load had nothing behind
it -- no recorded environment, dataset size, repetition count, or even which
requests produced that figure.

This module is the reusable, unit-testable half of the fix: pure functions
that turn a list of individual request results into the latency/error-rate
statistics a load test report needs. It has no network or Django-request
code in it on purpose, so it can be exercised with synthetic data in tests
without needing a live server. The `run_load_test` management command (in
`apps/core/management/commands/run_load_test.py`) is the half that actually
issues concurrent HTTP requests against a running instance and calls into
this module to summarize what happened; that half is an integration tool,
run by hand against a real environment, not something a unit test can cover.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class RequestResult:
    """The outcome of one HTTP request made during a load test run."""

    endpoint: str
    method: str
    status_code: int | None
    elapsed_seconds: float
    error: str | None = None

    @property
    def is_error(self) -> bool:
        # A request is an error if it raised (no status code at all, e.g. a
        # connection error or timeout) or if the server returned a non-2xx
        # status. 3xx is deliberately NOT counted as an error: several of
        # this app's own GET views redirect (e.g. to a login or branch
        # selection screen) as part of normal, successful navigation.
        if self.error is not None or self.status_code is None:
            return True
        return not (200 <= self.status_code < 400)


@dataclass
class EndpointStats:
    endpoint: str
    method: str
    count: int
    error_count: int
    error_rate_pct: float
    min_ms: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    max_ms: float
    mean_ms: float


@dataclass
class LoadTestReport:
    """A complete, serializable report for one load test run."""

    started_at: datetime
    duration_seconds: float
    concurrency: int
    requests_per_endpoint: int
    total_requests: int
    total_errors: int
    overall_error_rate_pct: float
    endpoints: list[EndpointStats] = field(default_factory=list)
    environment: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "started_at": self.started_at.isoformat(),
            "duration_seconds": round(self.duration_seconds, 3),
            "concurrency": self.concurrency,
            "requests_per_endpoint": self.requests_per_endpoint,
            "total_requests": self.total_requests,
            "total_errors": self.total_errors,
            "overall_error_rate_pct": round(self.overall_error_rate_pct, 3),
            "environment": self.environment,
            "endpoints": [
                {
                    "endpoint": e.endpoint,
                    "method": e.method,
                    "count": e.count,
                    "error_count": e.error_count,
                    "error_rate_pct": round(e.error_rate_pct, 3),
                    "min_ms": round(e.min_ms, 2),
                    "p50_ms": round(e.p50_ms, 2),
                    "p95_ms": round(e.p95_ms, 2),
                    "p99_ms": round(e.p99_ms, 2),
                    "max_ms": round(e.max_ms, 2),
                    "mean_ms": round(e.mean_ms, 2),
                }
                for e in self.endpoints
            ],
        }


def _percentile(sorted_values: list[float], pct: float) -> float:
    """Nearest-rank percentile; `sorted_values` must already be sorted."""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = math.ceil(pct / 100 * len(sorted_values)) - 1
    rank = min(max(rank, 0), len(sorted_values) - 1)
    return sorted_values[rank]


def summarize_endpoint(endpoint: str, method: str, results: list[RequestResult]) -> EndpointStats:
    if not results:
        raise ValueError(f"No results recorded for {method} {endpoint}")
    latencies_ms = sorted(r.elapsed_seconds * 1000 for r in results)
    errors = [r for r in results if r.is_error]
    return EndpointStats(
        endpoint=endpoint,
        method=method,
        count=len(results),
        error_count=len(errors),
        error_rate_pct=(len(errors) / len(results)) * 100,
        min_ms=latencies_ms[0],
        p50_ms=_percentile(latencies_ms, 50),
        p95_ms=_percentile(latencies_ms, 95),
        p99_ms=_percentile(latencies_ms, 99),
        max_ms=latencies_ms[-1],
        mean_ms=statistics.fmean(latencies_ms),
    )


def build_report(
    *,
    started_at: datetime,
    duration_seconds: float,
    concurrency: int,
    requests_per_endpoint: int,
    results_by_endpoint: dict[tuple[str, str], list[RequestResult]],
    environment: dict,
) -> LoadTestReport:
    """
    Aggregate every endpoint's raw results into a single LoadTestReport.

    `results_by_endpoint` keys are (method, endpoint) tuples so the same
    path can be tested under more than one HTTP method in one run.
    """
    endpoint_stats = [
        summarize_endpoint(endpoint, method, results)
        for (method, endpoint), results in results_by_endpoint.items()
    ]
    all_results = [r for results in results_by_endpoint.values() for r in results]
    total_errors = sum(1 for r in all_results if r.is_error)
    total_requests = len(all_results)
    overall_error_rate = (total_errors / total_requests * 100) if total_requests else 0.0

    return LoadTestReport(
        started_at=started_at,
        duration_seconds=duration_seconds,
        concurrency=concurrency,
        requests_per_endpoint=requests_per_endpoint,
        total_requests=total_requests,
        total_errors=total_errors,
        overall_error_rate_pct=overall_error_rate,
        endpoints=endpoint_stats,
        environment=environment,
    )


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
