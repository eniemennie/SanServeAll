# Performance / Load Testing (Revision #110, Table B-4)

## Background

The adviser's review found that no load/performance-testing script or tool
existed anywhere in the repo (no Locust, k6, JMeter, or custom concurrency
script) -- so an earlier manuscript claim of a "0.8% error rate" under load
had nothing reproducible behind it: no recorded environment, no dataset
size, no repetition count, and no indication of which specific requests
produced that figure, or whether writes (POS checkout, inventory
adjustments, etc.) were included.

This revision replaces that unsupported claim with an actual, reproducible
tool (`python manage.py run_load_test`, see
`backend/apps/core/management/commands/run_load_test.py`) plus one real,
recorded baseline run (below) -- and is explicit that **a meaningful
load-test number for this system has to come from running the tool against
the real staging deployment**, not this repo's own dev database, which this
container has no network path or credentials to reach (see
`deployment/staging/notes.md`).

## What the tool does

- Issues concurrent HTTP `GET` requests (via a configurable thread pool)
  against a running SanServeAll instance and measures per-request latency
  and status code.
- **Read-only by design.** The endpoint list
  (`DEFAULT_ENDPOINTS` in the command) only ever exercises `GET` views --
  the public landing page and login screen, plus (once logged in) the
  heaviest owner/admin dashboard pages: Sales Analytics, the AI Forecast
  dashboard, Resource Management, and the KaHero batch dashboard. It never
  issues a POS checkout, an inventory adjustment, or any other mutating
  request, so it's safe to run against a database you actually care about.
  **No writes are included in any of this tool's numbers.**
- Optionally logs in once up front (`--username`/`--password`) to unlock the
  authenticated dashboard pages; without credentials it only hits the two
  public pages.
- Aggregates results per endpoint into min/p50/p95/p99/max latency and an
  error rate (a request counts as an error if it raised, e.g. a connection
  error or timeout, or if the server returned a non-2xx/3xx status).
- Records the run's **environment** alongside the numbers: Python version,
  Django version, the settings module in use, `DEBUG` state, and the
  **dataset size** at the time of the run (product count, completed
  sales-transaction count) -- exactly the context the adviser's note said
  was missing.
- Can write the full report as JSON (`--output <path>`) for archiving
  alongside a specific run.

The statistics (percentiles, error-rate aggregation) are pure, unit-tested
functions in `backend/apps/core/services/load_testing.py`
(`apps/core/tests/test_load_testing_service.py`); the command itself, which
does the actual networking, is covered by
`apps/core/tests/test_run_load_test_command.py` with the HTTP layer
stubbed out (no test makes a real network call).

## Running it against real staging

```bash
python manage.py run_load_test \
    --base-url https://<your-staging-app>.pythonanywhere.com \
    --username <a real owner/admin account on staging> \
    --password <its password> \
    --concurrency 10 \
    --requests 20 \
    --output performance_run_$(date +%Y-%m-%d).json
```

Increase `--concurrency`/`--requests` to simulate heavier load; keep a copy
of each run's `--output` file so later runs (e.g. after a schema change or
before a release) can be compared against a known baseline rather than
against an unrecorded, one-off number.

## Baseline run (recorded, this revision)

Run against a local instance of this exact codebase (not staging -- this
container cannot reach the hosted staging deployment), to confirm the tool
itself works end to end and to establish the report format:

```
Environment:
  python_version:    3.13.18
  django_version:    5.2.17
  settings_module:   config.settings.development
  debug:              True
  dataset_size:       {"products": 0, "sales_transactions": 0}  <- empty dev DB

Run parameters:
  concurrency:        10
  requests/endpoint:  20
  total_requests:     120
  duration:           3.501s

Results:
  Method  Endpoint                          Count  Err%   p50ms   p95ms   p99ms
  GET     /                                   20    0.0   113.58  202.59  210.85
  GET     /accounts/login/                    20    0.0   135.74  242.94  259.04
  GET     /analytics/sales/                   20    0.0   271.61  347.90  353.07
  GET     /forecasting/forecast/              20    0.0   299.09  381.04  416.85
  GET     /forecasting/resources/             20    0.0   323.64  434.74  524.84
  GET     /kahero/dashboard/                  20    0.0   311.18  513.25  524.93

Overall error rate: 0.0%
```

**This baseline is only evidence that the tool works, not a claim about
staging performance.** It ran against an empty local database with zero
products and zero sales transactions, so it says nothing about how these
pages behave under a realistic, populated dataset or real concurrent user
traffic. The adviser's original ask -- a number that can stand in for the
previous "0.8% error rate" claim -- has to come from running this same
command against the actual staging deployment with its real dataset size,
and recording that output (ideally via `--output`) the same way.
