"""
Revision #111 (PIN Verification Retest -- PT-02): re-time the full
end-to-end PIN flow (network + render + server) under conditions
comparable to the original 2.15s measurement, replacing the "0.726s"
figure that was explicitly server-side-only by construction.

Usage (against a running instance, e.g. `manage.py runserver` in one
terminal, with a cashier account and a known PIN already provisioned --
see docs/SanServeAll_PIN_Verification_Timing.md for exact steps):

    python manage.py time_pin_verification \\
        --base-url http://localhost:8000 \\
        --username <cashier_username> --password <password> --pin <raw_pin> \\
        --repetitions 20

Each repetition opens a *fresh* browser context (so no session/cookie is
reused between repetitions -- every run logs in from scratch, exactly like
a cashier starting their shift), logs in, lets the branch-selection step
auto-redirect through (the cashier test account is set up with exactly one
assigned branch), and only starts the clock once the PIN screen has
loaded. The timed window runs from the PIN submit click to the next
page finishing its load -- network request, Django's view/lockout-check
processing, and the browser receiving and rendering the response are all
inside that window, which is what "end-to-end" means here and is exactly
what the previous server-side-only figure was missing.

This is the browser-driving half of the fix; see
apps/accounts/services.py's PinAttemptTiming/PinTimingReport/
summarize_pin_timings for the pure, unit-tested statistics it calls into.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import django
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.services import PinAttemptTiming, pin_timing_utcnow, summarize_pin_timings


class Command(BaseCommand):
    help = (
        "Drive a real browser through the PIN-unlock flow against a running SanServeAll "
        "instance and record end-to-end (network + render + server) timing (Revision #111)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--base-url",
            default="http://localhost:8000",
            help="Base URL of the running instance to time against (default: %(default)s).",
        )
        parser.add_argument(
            "--username", required=True, help="Cashier (BRANCH_STAFF) login username."
        )
        parser.add_argument("--password", required=True, help="That account's login password.")
        parser.add_argument(
            "--pin", required=True, help="That account's current (known) raw cashier PIN."
        )
        parser.add_argument(
            "--repetitions",
            type=int,
            default=20,
            help="Number of fresh end-to-end repetitions to time (default: %(default)s).",
        )
        parser.add_argument(
            "--output",
            default=None,
            help="Optional file path to also write the JSON report to.",
        )

    def handle(self, *args, **options):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover - environment-dependent
            raise CommandError(
                "Playwright is required for this command (pip install playwright && "
                "playwright install chromium)."
            ) from exc

        base_url = options["base_url"].rstrip("/")
        repetitions = options["repetitions"]
        if repetitions < 1:
            raise CommandError("--repetitions must be >= 1.")

        self.stdout.write(
            f"Timing the PIN-unlock flow against {base_url} -- {repetitions} repetition(s) ..."
        )

        started_at = pin_timing_utcnow()
        timings = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                for i in range(repetitions):
                    timings.append(
                        self._time_one_repetition(
                            browser,
                            base_url,
                            options["username"],
                            options["password"],
                            options["pin"],
                            repetition=i + 1,
                        )
                    )
            finally:
                browser.close()

        environment = {
            "base_url": base_url,
            "python_version": sys.version.split()[0],
            "django_version": django.get_version(),
            "settings_module": settings.SETTINGS_MODULE,
            "debug": settings.DEBUG,
            "browser": "chromium (headless, Playwright)",
        }
        report = summarize_pin_timings(
            timings,
            started_at=started_at,
            repetitions_requested=repetitions,
            environment=environment,
        )
        report_dict = report.to_dict()
        self._print_summary(report_dict, timings)

        if options["output"]:
            out_path = Path(options["output"])
            out_path.write_text(json.dumps(report_dict, indent=2))
            self.stdout.write(f"\nFull JSON report written to {out_path}")

    # -- helpers ----------------------------------------------------------

    def _time_one_repetition(self, browser, base_url, username, password, raw_pin, *, repetition):
        context = browser.new_context()
        try:
            page = context.new_page()

            # Log in and let branch-selection auto-redirect through (this
            # setup work happens before the clock starts -- only the PIN
            # submit itself is timed).
            page.goto(f"{base_url}/accounts/login/", wait_until="load")
            page.fill("input[name=username]", username)
            page.fill("input[name=password]", password)
            with page.expect_navigation(wait_until="load"):
                page.click("button[type=submit]")

            if "/accounts/pin/" not in page.url:
                return PinAttemptTiming(
                    repetition=repetition,
                    elapsed_seconds=0.0,
                    succeeded=False,
                    error=f"Did not land on the PIN screen after login (ended up at {page.url}).",
                )

            page.fill("input[name=pin]", raw_pin)

            start = time.perf_counter()
            with page.expect_navigation(wait_until="load"):
                page.click("button[type=submit]")
            elapsed = time.perf_counter() - start

            if "/pos/" not in page.url:
                return PinAttemptTiming(
                    repetition=repetition,
                    elapsed_seconds=elapsed,
                    succeeded=False,
                    error=f"PIN submit did not reach the POS screen (ended up at {page.url}).",
                )

            return PinAttemptTiming(repetition=repetition, elapsed_seconds=elapsed, succeeded=True)
        except Exception as exc:  # noqa: BLE001 - a browser-automation failure is a recorded result
            return PinAttemptTiming(
                repetition=repetition, elapsed_seconds=0.0, succeeded=False, error=str(exc)
            )
        finally:
            context.close()

    def _print_summary(self, report_dict, timings):
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("PIN-verification timing complete."))
        self.stdout.write(f"  Started at:            {report_dict['started_at']}")
        self.stdout.write(f"  Repetitions requested: {report_dict['repetitions_requested']}")
        self.stdout.write(f"  Repetitions completed: {report_dict['repetitions_completed']}")
        self.stdout.write(f"  Failures:              {report_dict['failures']}")
        self.stdout.write(f"  Environment:           {report_dict['environment']}")
        self.stdout.write("")
        self.stdout.write("  End-to-end PIN-submit latency (network + server + render):")
        self.stdout.write(f"    min:  {report_dict['min_ms']} ms")
        self.stdout.write(f"    p50:  {report_dict['p50_ms']} ms")
        self.stdout.write(f"    p95:  {report_dict['p95_ms']} ms")
        self.stdout.write(f"    max:  {report_dict['max_ms']} ms")
        self.stdout.write(f"    mean: {report_dict['mean_ms']} ms")

        failed = [t for t in timings if not t.succeeded]
        if failed:
            self.stdout.write("")
            self.stdout.write(
                self.style.WARNING(f"  {len(failed)} repetition(s) did not complete:")
            )
            for t in failed:
                self.stdout.write(f"    #{t.repetition}: {t.error}")
