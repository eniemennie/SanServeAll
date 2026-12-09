"""
Tests for the time_pin_verification management command (Revision #111,
PIN Verification Retest -- PT-02). The command's own job is to drive a
real browser (via Playwright) through the login -> PIN-unlock flow and
feed the measured timings to the pure statistics in apps.accounts.services
(covered separately in test_pin_timing_service.py), so these tests stub
out Playwright entirely -- no real browser is launched and no live server
is started. That keeps the command's control flow (repetition handling,
success/failure detection, argument validation, output formatting)
covered by the ordinary test suite, while the real timing run against a
genuinely running instance -- the one the adviser asked be comparable to
the original 2.15s measurement -- stays a by-hand step, recorded
separately in the docs.
"""

import io
import json
import sys
from unittest.mock import patch

import pytest
from django.core.management import CommandError, call_command

BASE_URL = "http://testserver"


class _NavCtx:
    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class _FakePage:
    def __init__(self, login_ok=True, pin_ok=True):
        self.url = ""
        self.login_ok = login_ok
        self.pin_ok = pin_ok

    def goto(self, url, wait_until=None):
        self.url = url

    def fill(self, selector, value):
        pass

    def click(self, selector):
        if self.url.endswith("/accounts/login/"):
            self.url = (
                f"{BASE_URL}/accounts/pin/" if self.login_ok else f"{BASE_URL}/accounts/login/"
            )
        elif self.url.endswith("/accounts/pin/"):
            self.url = f"{BASE_URL}/pos/ordering/" if self.pin_ok else f"{BASE_URL}/accounts/pin/"

    def expect_navigation(self, wait_until=None):
        return _NavCtx()


class _FakeContext:
    def __init__(self, page_factory):
        self._page = page_factory()

    def new_page(self):
        return self._page

    def close(self):
        pass


class _FakeBrowser:
    def __init__(self, page_factory):
        self._page_factory = page_factory

    def new_context(self):
        return _FakeContext(self._page_factory)

    def close(self):
        pass


class _FakeChromium:
    def __init__(self, page_factory):
        self._page_factory = page_factory

    def launch(self, headless=True):
        return _FakeBrowser(self._page_factory)


class _FakePlaywright:
    def __init__(self, page_factory):
        self.chromium = _FakeChromium(page_factory)


class _FakeSyncPlaywrightCtx:
    def __init__(self, page_factory):
        self._page_factory = page_factory

    def __enter__(self):
        return _FakePlaywright(self._page_factory)

    def __exit__(self, *exc_info):
        return False


def _fake_sync_playwright_factory(page_factory):
    def _fake_sync_playwright():
        return _FakeSyncPlaywrightCtx(page_factory)

    return _fake_sync_playwright


def _run(page_factory, **extra_options):
    out = io.StringIO()
    err = io.StringIO()
    with patch("playwright.sync_api.sync_playwright", _fake_sync_playwright_factory(page_factory)):
        call_command(
            "time_pin_verification",
            base_url=BASE_URL,
            username="cashier1",
            password="pw",
            pin="1234",
            stdout=out,
            stderr=err,
            **extra_options,
        )
    return out.getvalue(), err.getvalue()


@pytest.mark.django_db
class TestTimePinVerificationCommand:
    def test_all_repetitions_succeed(self):
        out, _err = _run(lambda: _FakePage(login_ok=True, pin_ok=True), repetitions=5)

        assert "PIN-verification timing complete." in out
        assert "Repetitions completed: 5" in out
        assert "Failures:              0" in out

    def test_login_failure_is_recorded_as_a_failed_repetition_not_raised(self):
        out, _err = _run(lambda: _FakePage(login_ok=False), repetitions=2)

        assert "PIN-verification timing complete." in out
        assert "Repetitions completed: 2" in out
        assert "Failures:              2" in out
        assert "Did not land on the PIN screen" in out

    def test_pin_rejection_is_recorded_as_a_failed_repetition_not_raised(self):
        out, _err = _run(lambda: _FakePage(login_ok=True, pin_ok=False), repetitions=1)

        assert "Failures:              1" in out
        assert (
            "did not reach the POS screen" in out
        )  # lower-case here: mid-sentence in the f-string

    def test_rejects_non_positive_repetitions(self):
        with patch(
            "playwright.sync_api.sync_playwright",
            _fake_sync_playwright_factory(lambda: _FakePage()),
        ):
            with pytest.raises(CommandError):
                call_command(
                    "time_pin_verification",
                    base_url=BASE_URL,
                    username="cashier1",
                    password="pw",
                    pin="1234",
                    repetitions=0,
                )

    def test_missing_playwright_raises_a_clear_command_error(self):
        with patch.dict(sys.modules, {"playwright": None, "playwright.sync_api": None}):
            with pytest.raises(CommandError):
                call_command(
                    "time_pin_verification",
                    base_url=BASE_URL,
                    username="cashier1",
                    password="pw",
                    pin="1234",
                    repetitions=1,
                )

    def test_writes_json_report_to_output_path(self, tmp_path):
        out_file = tmp_path / "pin_timing_report.json"

        out, _err = _run(
            lambda: _FakePage(login_ok=True, pin_ok=True), repetitions=3, output=str(out_file)
        )

        assert out_file.exists()
        report = json.loads(out_file.read_text())
        assert report["repetitions_completed"] == 3
        assert report["failures"] == 0
        assert "environment" in report
        assert f"written to {out_file}" in out
