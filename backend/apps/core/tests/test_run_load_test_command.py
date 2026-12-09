"""
Tests for the run_load_test management command (Revision #110,
Performance Testing -- Table B-4). The command's own job is just to wire
real HTTP calls to the pure statistics module (apps.core.services.
load_testing, covered separately) and record the environment alongside
them, so these tests stub out `requests.Session` entirely -- no live
server is started, and no actual network call is made. That keeps the
command's control flow (login handling, endpoint selection, argument
validation, output formatting) covered by the ordinary test suite, while
the real run against a genuinely running instance -- the one the adviser
asked be reproducible -- stays a by-hand step, recorded separately.
"""

import io
import json
from unittest.mock import patch

import pytest
from django.core.management import CommandError, call_command

pytestmark = pytest.mark.django_db


class _FakeResponse:
    def __init__(self, status_code=200, text="", url="http://testserver/"):
        self.status_code = status_code
        self.text = text
        self.url = url


class _FakeSession:
    """Stands in for requests.Session without touching the network."""

    LOGIN_PAGE_HTML = '<input type="hidden" name="csrfmiddlewaretoken" value="abc123">'

    def __init__(self, login_succeeds=True, raise_on_request=False):
        self.login_succeeds = login_succeeds
        self.raise_on_request = raise_on_request
        self.requests_made = []

    def get(self, url, timeout=None):
        self.requests_made.append(("GET", url))
        if "/accounts/login/" in url:
            return _FakeResponse(status_code=200, text=self.LOGIN_PAGE_HTML, url=url)
        return _FakeResponse(status_code=200, url=url)

    def post(self, url, data=None, headers=None, timeout=None, allow_redirects=True):
        self.requests_made.append(("POST", url))
        if self.login_succeeds:
            return _FakeResponse(status_code=200, url="http://testserver/accounts/select-branch/")
        return _FakeResponse(status_code=200, url=url)  # re-renders the login form

    def request(self, method, url, timeout=None, allow_redirects=True):
        self.requests_made.append((method, url))
        if self.raise_on_request:
            import requests

            raise requests.ConnectionError("simulated connection failure")
        return _FakeResponse(status_code=200, url=url)


def _run(fake_session, **extra_options):
    out = io.StringIO()
    err = io.StringIO()
    with patch(
        "apps.core.management.commands.run_load_test.requests.Session", return_value=fake_session
    ):
        call_command(
            "run_load_test",
            concurrency=2,
            requests_per_endpoint=3,
            stdout=out,
            stderr=err,
            **extra_options,
        )
    return out.getvalue(), err.getvalue()


class TestRunLoadTestCommand:
    def test_runs_public_endpoints_only_without_credentials(self):
        fake_session = _FakeSession()

        out, _err = _run(fake_session)

        assert "Load test complete." in out
        assert "Total requests:    6" in out  # 2 public endpoints * 3 requests each
        assert "Overall error rate: 0.0%" in out
        assert "Dataset size:" in out

    def test_login_success_adds_authenticated_endpoints(self):
        fake_session = _FakeSession(login_succeeds=True)

        out, _err = _run(fake_session, username="owner", password="correct-password")

        # 2 public + 4 authenticated endpoints from DEFAULT_ENDPOINTS, 3 requests each.
        assert "Total requests:    18" in out

    def test_login_failure_warns_and_falls_back_to_public_endpoints(self):
        fake_session = _FakeSession(login_succeeds=False)

        out, err = _run(fake_session, username="owner", password="wrong-password")

        assert "Login failed" in err
        assert "Total requests:    6" in out

    def test_password_required_with_username(self):
        fake_session = _FakeSession()
        with patch(
            "apps.core.management.commands.run_load_test.requests.Session",
            return_value=fake_session,
        ):
            with pytest.raises(CommandError):
                call_command(
                    "run_load_test", username="owner", concurrency=2, requests_per_endpoint=3
                )

    def test_rejects_non_positive_concurrency_or_request_count(self):
        fake_session = _FakeSession()
        with patch(
            "apps.core.management.commands.run_load_test.requests.Session",
            return_value=fake_session,
        ):
            with pytest.raises(CommandError):
                call_command("run_load_test", concurrency=0, requests_per_endpoint=3)
            with pytest.raises(CommandError):
                call_command("run_load_test", concurrency=2, requests_per_endpoint=0)

    def test_connection_errors_are_recorded_as_failed_requests_not_raised(self):
        fake_session = _FakeSession(raise_on_request=True)

        out, _err = _run(fake_session)

        assert "Load test complete." in out
        assert "Overall error rate: 100.0%" in out

    def test_writes_json_report_to_output_path(self, tmp_path):
        fake_session = _FakeSession()
        out_file = tmp_path / "report.json"

        out, _err = _run(fake_session, output=str(out_file))

        assert out_file.exists()
        report = json.loads(out_file.read_text())
        assert report["total_requests"] == 6
        assert "environment" in report
        assert "dataset_size" in report["environment"]
        assert f"written to {out_file}" in out
