# PT-02 PIN Verification Retest (Dean's letter item #111)

## What the Dean's comment asks for

> The original result was 2.15 seconds, while the retest reported 0.726 seconds for server-side processing only. Repeat the full end-to-end transaction under comparable conditions, including network transmission and page rendering.

The 0.726s figure that drew this comment was measured entirely inside the Django view (server-side processing only) and never included network transmission or browser rendering, so it was not comparable to the original 2.15s, which a tester experienced as wall-clock time on a real screen.

## The tool

`apps/accounts/management/commands/time_pin_verification.py` (Revision #111) closes that gap. It drives a real headless Chromium browser (via Playwright) through the actual PIN-unlock flow against a **running instance** of SanServeAll — not a unit test calling the view function directly — so the timed window includes:

- the network round trip for the PIN-submit POST request,
- Django's view and lockout-check processing (the same 0.726s this is meant to supersede, not replace), and
- the browser receiving and rendering the next page.

Each repetition opens a **fresh browser context** (no reused session or cookie) and logs in from scratch, exactly like a cashier starting a new shift. The clock starts only once the PIN screen has finished loading and stops once the next page (the POS screen) has finished loading — see the command's own module docstring for the precise boundaries.

The pure statistics (mean/median/p95/environment summary) are computed by `apps.accounts.services.summarize_pin_timings`, which is unit-tested independently in `apps/accounts/tests/test_pin_timing_service.py`. The command's own browser-driving logic is tested in `apps/accounts/tests/test_time_pin_verification_command.py`.

## Usage

Against a running instance, with a cashier (`BRANCH_STAFF`) account that has exactly one assigned branch and a known PIN already provisioned:

```bash
python manage.py time_pin_verification \
    --base-url https://<the deployed instance's URL> \
    --username <cashier_username> --password <password> --pin <raw_pin> \
    --repetitions 20 \
    --output pt02_retest_report.json
```

`--repetitions 20` matches the sample size convention already used elsewhere in this project's retest evidence (see `PinTimingReport`'s percentile calculation, which needs a reasonable sample to be meaningful). The `--output` JSON file is the artifact to attach as retest evidence for Table B-14.

## Local smoke-test run (this sandbox, 2026-12-12)

Before asking anyone to run this against the real deployed system, it was smoke-tested here against a local `manage.py runserver` instance with a disposable local-only test account (`ct_retest_cashier`, local dev database, never touches staging or production), to confirm the tool itself works end-to-end:

```
Repetitions requested: 20
Repetitions completed: 20
Failures:              0
min:  516.81 ms
p50:  529.63 ms
p95:  540.1 ms
max:  562.68 ms
mean: 532.04 ms
```

All 20 repetitions completed with zero failures, and the spread (516.81ms–562.68ms) is tight, confirming the tool's logic and the PIN-unlock flow it drives are both sound.

**This local number is not the PT-02 retest figure and must not be quoted in the manuscript.** It was produced on this sandbox's local SQLite database and local hardware, on a request path that could not reach the external CDN hosts (Bootstrap CSS/JS, Google Fonts) the page normally loads from — it is a test of the *tool*, not a measurement of the *deployed system* the Dean's comment is about.

## What's still needed

Run the exact command above against the actual deployed instance (the same one the original 2.15s and the 0.726s figures came from) with a real cashier account, and record:

- the full JSON report (`--output`), as the evidentiary artifact for Table B-14, and
- the date, the device/network the request path reflects (even though the browser itself is headless Chromium, the server is reached over the real deployed instance's network path), and the exact `--repetitions` count used.

Suggested manuscript wording for Table B-14's PT-02 row:

> PT-02 was retested on the deployed system on [date] using a Playwright-driven browser against the live PIN-unlock flow (20 repetitions, fresh login each time): mean end-to-end latency (network + server + render) was [x.xx] s, [within / above] the 2 s target. Full report: [attach JSON].
