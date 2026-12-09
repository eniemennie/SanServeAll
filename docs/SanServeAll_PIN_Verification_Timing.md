# PIN Verification End-to-End Timing (Revision #111, PT-02)

## Background

The adviser's review found that the manuscript's "0.726s" PIN-verification
figure was explicitly server-side-only by construction -- no end-to-end
timing instrumentation existed anywhere in the repo -- so it could not be
compared like-for-like against the original "2.15s" measurement, which
(being the pre-optimization baseline) necessarily included the full round
trip a cashier actually experiences: network latency, Django's own request
handling, *and* the browser rendering the next screen.

This revision replaces that gap with an actual tool
(`python manage.py time_pin_verification`, see
`backend/apps/accounts/management/commands/time_pin_verification.py`) that
drives a real, headless browser (Playwright/Chromium) through the real
login -> branch-selection -> PIN screens and times the window from the PIN
submit click to the next page finishing its load -- network, server
processing (including the PIN lockout check), and render are all inside
that measured window, which is what "end-to-end" means here.

## What the tool does

- Opens a fresh, cookie-less browser context per repetition (every
  repetition logs in from scratch, like a cashier starting a new shift).
- Logs in and lets branch-selection auto-redirect through (the test
  account should have exactly one assigned branch, so no branch-picker
  form is shown) -- none of this setup is inside the timed window.
- Starts the clock only once the PIN screen has loaded, fills in the
  known PIN, clicks submit, and stops the clock when the resulting page
  (the POS ordering screen) finishes loading.
- Repeats this for `--repetitions` fresh attempts (default 20) and reports
  min/p50/p95/max/mean latency in milliseconds, plus how many repetitions
  failed to reach the expected screen (recorded, not silently dropped).
- Records the run's environment (Python/Django version, settings module,
  `DEBUG` state, browser) alongside the numbers.
- Can write the full report as JSON (`--output <path>`) for archiving.

The statistics (percentile math, success/failure aggregation) are pure,
unit-tested functions in `backend/apps/accounts/services.py`
(`PinAttemptTiming`, `PinTimingReport`, `summarize_pin_timings` --
`apps/accounts/tests/test_pin_timing_service.py`); the command itself,
which does the actual browser automation, is covered by
`apps/accounts/tests/test_time_pin_verification_command.py` with
Playwright fully stubbed out (no test launches a real browser or server).

## Provisioning a test cashier account

The tool needs a BRANCH_STAFF account with exactly one assigned branch and
a known (plaintext) PIN, so it can actually log in and submit that PIN.
This is **not** something the tool creates itself (it only drives the UI,
the same way a real cashier would) -- provision one by hand, e.g. via
`manage.py shell`:

```python
from django.contrib.auth import get_user_model
from apps.accounts.models import Role, Branch, CashierPIN

User = get_user_model()
role, _ = Role.objects.get_or_create(name=Role.BRANCH_STAFF)
branch = Branch.objects.filter(is_active=True, is_commissary=False).first()  # or create one

user, _ = User.objects.get_or_create(username="_pintest_cashier", defaults={"role": role, "branch": branch})
user.role, user.branch = role, branch
user.set_password("<a throwaway password>")
user.save()

pin, _ = CashierPIN.objects.get_or_create(user=user)
pin.set_pin("4321")  # whatever raw PIN you pass to --pin
pin.is_active, pin.failed_attempts, pin.locked_until = True, 0, None
pin.save()
```

## Running it

```bash
python manage.py time_pin_verification \
    --base-url http://localhost:8000 \
    --username _pintest_cashier --password '<password>' --pin 4321 \
    --repetitions 20 \
    --output pin_timing_run_$(date +%Y-%m-%d).json
```

## Baseline run (recorded, this revision)

Run against a local instance of this exact codebase (not staging -- this
sandbox has no network path to the hosted staging deployment described in
`deployment/staging/notes.md`), to confirm the tool works end to end:

```
Environment:
  python_version:    3.13.18
  django_version:    5.2.17
  settings_module:   config.settings.development
  debug:              True
  browser:            chromium (headless, Playwright)

Run parameters:
  repetitions requested: 20
  repetitions completed: 20
  failures:              0

End-to-end PIN-submit latency (network + server + render):
  min:  539.27 ms
  p50:  575.46 ms
  p95:  623.63 ms
  max:  637.54 ms
  mean: 584.09 ms
```

**This is evidence the tool works, not a claim about the original
manuscript's 2.15s/0.726s figures.** It ran on this sandbox's local
hardware against an empty local database, which is a different machine,
network path, and dataset than whatever produced the original
measurements. A genuinely comparable re-time needs this same command run
against the real staging deployment (or wherever the original 2.15s figure
was measured), with a representative dataset in place -- at that point its
p50/p95 numbers are the direct, apples-to-apples replacement for both the
old "0.726s" (server-side-only) and "2.15s" (pre-optimization baseline)
figures.
