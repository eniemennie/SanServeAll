"""
Revision #110 (Performance Testing -- Table B-4): build and run an actual
reproducible load test, and record environment, dataset size, repetitions,
and which requests were exercised -- replacing the unsupported "0.8% error
rate" manuscript claim with a real, reproducible measurement.

Usage (against a running instance, e.g. `manage.py runserver` in one
terminal):

    python manage.py run_load_test \\
        --base-url http://localhost:8000 \\
        --username <owner_admin_username> --password <password> \\
        --concurrency 10 --requests 20

Only unauthenticated/GET-safe pages are hit by default (see
DEFAULT_ENDPOINTS below) -- this is a read-only load test. It never issues
a write (POST/PUT/DELETE) against POS, inventory, or any other mutating
endpoint, so it is safe to run against a database you care about, including
production-like data, without --username/--password (the public landing
page and login page alone already exercise authentication-adjacent paths).
Passing --username/--password additionally logs in once up front and adds
the authenticated dashboard pages to the run.

This command intentionally contains the *only* unauthenticated-wall-clock,
network-calling code in the fix -- see apps/core/services/load_testing.py
for the pure, unit-tested statistics it calls into.
"""

from __future__ import annotations

import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import django
import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.core.services.load_testing import RequestResult, build_report, utcnow

# (method, path, requires_login) -- a small, representative slice of the
# app's own read-only pages, not an exhaustive crawl. Picked to cover the
# three role-facing surfaces this capstone actually has: the public/auth
# entry points everyone hits, and (once logged in) the owner/admin
# dashboards that do the heaviest DB aggregation work (sales trend,
# forecasting, KaHero reconciliation summaries) -- the pages most likely to
# show up under load, as opposed to a static page like the landing screen.
DEFAULT_ENDPOINTS = [
    ("GET", "/", False),
    ("GET", "/accounts/login/", False),
    ("GET", "/analytics/sales/", True),
    ("GET", "/forecasting/forecast/", True),
    ("GET", "/forecasting/resources/", True),
    ("GET", "/kahero/dashboard/", True),
]


class Command(BaseCommand):
    help = (
        "Run a reproducible concurrent load test against a running SanServeAll "
        "instance and record latency/error-rate statistics (Revision #110)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--base-url",
            default="http://localhost:8000",
            help="Base URL of the running instance to load-test (default: %(default)s).",
        )
        parser.add_argument(
            "--username",
            default=None,
            help="Optional login username; enables the authenticated endpoints too.",
        )
        parser.add_argument("--password", default=None, help="Password for --username.")
        parser.add_argument(
            "--concurrency",
            type=int,
            default=10,
            help="Number of concurrent worker threads per endpoint (default: %(default)s).",
        )
        parser.add_argument(
            "--requests",
            type=int,
            default=20,
            dest="requests_per_endpoint",
            help="Number of requests to issue per endpoint (default: %(default)s).",
        )
        parser.add_argument(
            "--timeout",
            type=float,
            default=15.0,
            help="Per-request timeout in seconds (default: %(default)s).",
        )
        parser.add_argument(
            "--output",
            default=None,
            help="Optional file path to also write the JSON report to.",
        )

    def handle(self, *args, **options):
        base_url = options["base_url"].rstrip("/")
        concurrency = options["concurrency"]
        requests_per_endpoint = options["requests_per_endpoint"]
        timeout = options["timeout"]

        if concurrency < 1 or requests_per_endpoint < 1:
            raise CommandError("--concurrency and --requests must both be >= 1.")

        session = requests.Session()
        authenticated = False
        if options["username"]:
            if not options["password"]:
                raise CommandError("--password is required when --username is given.")
            authenticated = self._login(session, base_url, options["username"], options["password"])
            if not authenticated:
                self.stderr.write(
                    self.style.WARNING(
                        "Login failed -- continuing with unauthenticated endpoints only."
                    )
                )

        endpoints = [
            (method, path)
            for method, path, needs_login in DEFAULT_ENDPOINTS
            if (not needs_login) or authenticated
        ]
        if not endpoints:
            raise CommandError(
                "No endpoints to test (login failed and no public endpoints configured)."
            )

        self.stdout.write(
            f"Running load test against {base_url} -- {len(endpoints)} endpoint(s), "
            f"concurrency={concurrency}, requests/endpoint={requests_per_endpoint} ..."
        )

        started_at = utcnow()
        start_perf = time.perf_counter()
        results_by_endpoint: dict[tuple[str, str], list[RequestResult]] = {}
        for method, path in endpoints:
            results_by_endpoint[(method, path)] = self._hammer_endpoint(
                session, base_url, method, path, concurrency, requests_per_endpoint, timeout
            )
        duration_seconds = time.perf_counter() - start_perf

        environment = self._describe_environment(base_url, authenticated)
        report = build_report(
            started_at=started_at,
            duration_seconds=duration_seconds,
            concurrency=concurrency,
            requests_per_endpoint=requests_per_endpoint,
            results_by_endpoint=results_by_endpoint,
            environment=environment,
        )

        report_dict = report.to_dict()
        self._print_summary(report_dict)

        if options["output"]:
            out_path = Path(options["output"])
            out_path.write_text(json.dumps(report_dict, indent=2))
            self.stdout.write(f"\nFull JSON report written to {out_path}")

    # -- helpers ----------------------------------------------------------

    def _login(
        self, session: requests.Session, base_url: str, username: str, password: str
    ) -> bool:
        login_url = f"{base_url}/accounts/login/"
        try:
            get_resp = session.get(login_url, timeout=15)
            match = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', get_resp.text)
            if not match:
                return False
            csrf_token = match.group(1)
            post_resp = session.post(
                login_url,
                data={
                    "username": username,
                    "password": password,
                    "csrfmiddlewaretoken": csrf_token,
                },
                headers={"Referer": login_url},
                timeout=15,
                allow_redirects=True,
            )
            # A failed login re-renders the same login form (200, form
            # errors); a successful one redirects through to a different
            # page. The login view's own template name is the clearest
            # unambiguous signal post-redirect-following.
            return post_resp.status_code < 400 and "login" not in post_resp.url
        except requests.RequestException:
            return False

    def _hammer_endpoint(
        self,
        session: requests.Session,
        base_url: str,
        method: str,
        path: str,
        concurrency: int,
        requests_per_endpoint: int,
        timeout: float,
    ) -> list[RequestResult]:
        url = f"{base_url}{path}"
        results: list[RequestResult] = []

        def make_request() -> RequestResult:
            start = time.perf_counter()
            try:
                resp = session.request(method, url, timeout=timeout, allow_redirects=True)
                elapsed = time.perf_counter() - start
                return RequestResult(
                    endpoint=path,
                    method=method,
                    status_code=resp.status_code,
                    elapsed_seconds=elapsed,
                )
            except requests.RequestException as exc:
                elapsed = time.perf_counter() - start
                return RequestResult(
                    endpoint=path,
                    method=method,
                    status_code=None,
                    elapsed_seconds=elapsed,
                    error=str(exc),
                )

        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = [pool.submit(make_request) for _ in range(requests_per_endpoint)]
            for future in as_completed(futures):
                results.append(future.result())
        return results

    def _describe_environment(self, base_url: str, authenticated: bool) -> dict:
        # Dataset size matters for interpreting a load test's results (the
        # same endpoint is cheaper against an empty table than a
        # production-sized one) -- the adviser's note specifically asked
        # for this to be recorded, not just the latency numbers.
        from apps.inventory.models import Product
        from apps.pos.models import SalesTransaction

        try:
            dataset_size = {
                "products": Product.objects.count(),
                "sales_transactions": SalesTransaction.objects.count(),
            }
        except Exception:  # pragma: no cover - defensive only
            dataset_size = {"error": "could not query dataset size"}

        return {
            "base_url": base_url,
            "authenticated": authenticated,
            "python_version": sys.version.split()[0],
            "django_version": django.get_version(),
            "settings_module": settings.SETTINGS_MODULE,
            "debug": settings.DEBUG,
            "dataset_size": dataset_size,
        }

    def _print_summary(self, report_dict: dict) -> None:
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("Load test complete."))
        self.stdout.write(f"  Started at:        {report_dict['started_at']}")
        self.stdout.write(f"  Duration:          {report_dict['duration_seconds']}s")
        self.stdout.write(f"  Concurrency:       {report_dict['concurrency']}")
        self.stdout.write(f"  Requests/endpoint: {report_dict['requests_per_endpoint']}")
        self.stdout.write(f"  Total requests:    {report_dict['total_requests']}")
        self.stdout.write(f"  Total errors:      {report_dict['total_errors']}")
        self.stdout.write(f"  Overall error rate: {report_dict['overall_error_rate_pct']}%")
        self.stdout.write(f"  Dataset size:      {report_dict['environment'].get('dataset_size')}")
        self.stdout.write("")
        self.stdout.write(
            f"  {'Method':<6} {'Endpoint':<40} {'Count':>6} {'Err%':>6} "
            f"{'p50ms':>8} {'p95ms':>8} {'p99ms':>8}"
        )
        for e in report_dict["endpoints"]:
            self.stdout.write(
                f"  {e['method']:<6} {e['endpoint']:<40} {e['count']:>6} {e['error_rate_pct']:>6} "
                f"{e['p50_ms']:>8} {e['p95_ms']:>8} {e['p99_ms']:>8}"
            )
