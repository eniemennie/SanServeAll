# Tracker item #72 — Deployed Forecasting Implementation (PythonAnywhere verification)

## Scope of this document

Item #72 asks for hard evidence that the forecasting/risk-classification
pipeline described in the manuscript is not just correct in the dev-side
test suite, but actually running, as deployed, against the real production
system the client uses day to day.

Everything in this document was captured **live, on the client's actual
PythonAnywhere account** (`sanserveall.pythonanywhere.com`), on
2026-12-15, with the client at the keyboard running every command
themselves and pasting back the real terminal output at each step. Nothing
here was reproduced, simulated, or run in the sandbox/dev database.

## 1. Bringing the deployed server up to date

Before this item could be verified, the deployed server had to actually be
running the current code. It was found to be **~28 PRs behind**:

| | Commit | PR |
|---|---|---|
| Deployed server (before) | `2febf02` | #268 |
| `origin/staging` (current) | `b1e8adf` | #296 |

Steps taken (all on the live server, via its own Bash console):

1. `git pull origin staging` — clean fast-forward from `2febf02` to
   `b1e8adf`, 89 files changed, 10,615 insertions / 61 deletions, **no
   conflicts**. Before pulling, every untracked file already present on the
   server (the client's real raw Excel source-data workbooks under
   `backend/data_imports/`, plus eight small ad-hoc Python scripts) was
   confirmed, by diffing `2febf02..origin/staging` in a separate sandbox
   clone, to not be touched by any of the incoming 28 PRs — so the pull was
   safe regardless of what those untracked files contained. (The eight
   ad-hoc scripts themselves — `diagnostic_audit.py`,
   `diagnostic_audit_2.py`, `fix_batangas_stock.py`,
   `generate_demo_data.py`, `seed_alangilan_transfers.py`,
   `seed_branches.py`, `seed_lab_test_data.py`,
   `scripts/debug_hero_lookup.py` — were deliberately **not** read or
   executed as part of this item; their content remains an open,
   non-blocking follow-up, flagged separately below.)
2. `python manage.py migrate --settings=config.settings.production` —
   initially failed with `ImproperlyConfigured: SECRET_KEY environment
   variable is not set`, because a fresh interactive Bash console session
   does not auto-load the production `.env` the way the running web app
   process does. Fixed with `set -a; source .env; set +a` (loads the real
   `.env` into that shell session only; does not touch the file or the
   running app), then the migration succeeded: applied
   `system_config.0002_systemconfiguration_forecast_accuracy_nmae_threshold`.
3. Web app reloaded via the PythonAnywhere **Web** tab.

The deployed server is now running the exact same code as `origin/staging`
at `b1e8adf` (the commit that includes items #55 and #74 from this same
engagement).

## 2. Real forecast accuracy, run against the live production database

With the server caught up, the same accuracy-evaluation tool used for
Table 4-10 and items #67/#68 was run directly against the real production
database (`config.settings.production`), with no `--branch`/`--product`
filters (matching the exact convention used for all prior evidence in this
engagement — full evaluation across every active branch × every active
product, letting the tool itself skip pairs with insufficient history) and
no `--as-of` (so it reflects "now", not a reproduction of a past date):

```
python manage.py generate_accuracy_report --settings=config.settings.production --holdout-days 7 --output accuracy_report_deployed_72.json
```

This is read-only: a holdout evaluation plus a JSON report write. No data
was created, modified, or deleted.

**Real result** (full terminal output and the full JSON report are saved at
`docs/evidence/deployed_forecasting_verification_72/`):

- **Holdout window:** 2026-12-08 to 2026-12-14 (7 days)
- **Evaluated:** 58 branch/product pairs (14 at Alangilan, 32 at Batangas
  City, 12 at Lipa)
- **Skipped (insufficient history):** 884 pairs — consistent with item
  #126's already-established finding that most products in the real client
  data do not yet have enough continuous sales history to forecast
- **Avg MAE:** 0.33
- **Avg NMAE:** 2.0091 (computed over the 15 of the 58 evaluated pairs for
  which an NMAE could be computed at all — NMAE is undefined, and reported
  as `null`, whenever the naive baseline's own MAE is zero)

The highest-error pairs, reported honestly rather than only citing the
average:

| Branch | Product | MAE | NMAE |
|---|---|---|---|
| Lipa | Classic Sans Rival (slice) | 1.84 | 6.4529 |
| Lipa | Spanish Latte | 2.28 | — |
| Batangas City | Brownies | 0.70 | 2.4385 |
| Alangilan | Americano | 1.06 | 3.7161 |
| Lipa | Banana Bread | 0.42 | 2.9063 |

These are real, not cherry-picked to look good or bad — they are simply
the pairs where the live deployed model currently performs worst, over a
7-day holdout, against genuine recent client sales.

## 3. The four nightly scheduled jobs: real run history

The PythonAnywhere **Tasks** tab was checked directly (screenshot taken by
the client) to confirm the jobs described in the manuscript actually exist
as configured, server-side scheduled tasks — not just as management
commands that could in principle be run manually:

| Job | Time (UTC) | Frequency | Expiry |
|---|---|---|---|
| `run_nightly_forecast` | 18:00 | Daily | never |
| `run_nightly_risk_classification` | 18:30 | Daily | never |
| `run_nightly_insight_generation` | 19:00 | Daily | never |
| `run_low_stock_alert` | 22:00 | Daily | never |

Each job's real run log was then pulled directly from the PythonAnywhere
dashboard (not reconstructed or summarized from memory) and is saved in
full at `docs/evidence/deployed_forecasting_verification_72/scheduled_task_logs/`.

### `run_nightly_forecast` — 41 days of history (2026-11-04 → 2026-12-14)

**41/41 runs succeeded**, return code 0 every single day. The number of
branch/product pairs forecast grew from 9 on the first captured day to 66
most recently, tracking the real, growing volume of client sales history
as it accumulates day over day.

### `run_nightly_risk_classification` — 41 days of history (2026-11-04 → 2026-12-14)

**40/41 runs succeeded.** One real failure, on 2026-11-15:
`sqlite3.OperationalError: locking protocol` — a transient SQLite
lock-contention error (something else briefly held a lock on the single
SQLite file at that exact moment), not a defect in the risk-classification
logic itself. The job self-recovered cleanly the very next day (699 items
scored, 104 high-risk, return code 0) and the error has not recurred once
in the month since. Items scored grew from 528 to 699 over the period,
again tracking real inventory growth.

This is worth flagging as a known, inherent limitation of running a
production Django app against a single SQLite file under any concurrent
access, rather than something specific to this job — it is the kind of
thing that would recur under heavier concurrent load, and is a separate,
larger topic (database choice) outside this item's scope.

### `run_nightly_insight_generation` — 2-day sample (2026-12-13, 2026-12-14)

Both sampled runs **completed with return code 0**, but a real, concrete
issue shows up in the logs: **the live Gemini API call is frequently
failing** (read timeouts against `generativelanguage.googleapis.com`, and
a `503 Service Unavailable` from the Gemini endpoint itself), and the job
silently falls back to template-only insight text when it does:

- **2026-12-13:** 3 insights generated, **0 from a live AI call** (all
  three were template fallbacks)
- **2026-12-14:** 3 insights generated, **2 from a live AI call** (one
  fallback)

This is directly relevant to the engagement's upcoming item **#84**
(Business Owner review of the real #128 Gemini outputs): whatever the
Business Owner reviews under #84 may, on any given day, be partly or
entirely template-fallback text rather than live Gemini-generated content.
This should be called out explicitly when #84 is scoped, so the review
accounts for it rather than assuming every insight shown came from the
live model.

The job's own fallback behavior (returning a usable template message
instead of crashing or returning nothing) is itself working as intended —
the concern is specifically about the underlying Gemini API's reliability
in production, not a bug in this codebase.

### `run_low_stock_alert` — 6-day sample (2026-12-09 → 2026-12-14)

**6/6 runs succeeded**, return code 0 every day, consistently alerting 3
branches each run.

## 4. Test evidence

No source code was changed for this item (it is a verification-only task
against the live deployed system), so no new or modified tests apply. The
dev-side test suite was not re-run as part of this item.

## 5. What this document does and does not establish

**This document establishes:**
- The deployed PythonAnywhere production server is now running the same
  code as `origin/staging` (commit `b1e8adf`, through PR #296).
- The forecasting pipeline's accuracy-evaluation tool runs successfully
  against the real production database and produces real, reproducible
  numbers (not simulated or copied from a dev run).
- All four nightly scheduled jobs described in the manuscript are
  genuinely configured as PythonAnywhere scheduled tasks, and three of the
  four have run successfully every single day over the periods sampled.
- One genuine, self-recovering transient failure (SQLite lock
  contention) and one genuine, ongoing reliability issue (Gemini API
  timeouts/503s causing template fallback) were found and are reported
  here honestly rather than omitted.

**This document does not establish:**
- That the forecast accuracy numbers (Avg MAE 0.33, Avg NMAE 2.0091) meet
  any particular quality bar — no such bar has been defined by the client,
  and this is a measurement, not a judgment of "good enough."
- That the eight untracked ad-hoc scripts found on the production server
  are safe, correct, or still needed — their content has not yet been
  reviewed; this remains a separate, non-blocking follow-up.
- Anything about the reliability of the Gemini API beyond the 2-day sample
  captured here; a longer observation window would be needed to say how
  often it fails over time.
