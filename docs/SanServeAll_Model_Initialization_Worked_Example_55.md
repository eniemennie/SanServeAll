# Tracker item #55 — Holt-Winters Model Initialization Worked Example

## Scope of this document

The manuscript's Forecasting Module chapter describes `holt_winters.py`'s
initialization step (`_initial_components()`), which implements the
standard Hyndman & Athanasopoulos additive-decomposition method (first
season's average as the level, the per-period change between the first
two seasons' averages as the trend, centered detrended averages as the
seasonal indices). The code itself was already covered by unit tests, but
no **worked numeric example** — showing the real arithmetic against real
data — existed for the manuscript to cite.

This document, and the management command and tests behind it, close that
gap. It establishes:

- The exact numbers `_initial_components()` produces against a real
  product's real sales series in this system.
- An honest account of what the *live production pipeline* actually
  initializes from today, including a genuine characteristic of its
  current windowing that is worth flagging in the write-up.

It does **not** establish, and is explicitly out of scope:

- Any change to `forecast_model.py`'s windowing behavior (see "What this
  does and does not fix," below).
- Business Owner review or sign-off on forecasting accuracy generally —
  that is tracked separately.

## Data source — what this worked example is and is not built from

Per item #126's own finding, there is **no genuine real per-product
historical series** anywhere in this system: the real data migrated from
the client's own pre-system daily sales workbooks
(`historical_import_batangas/lipa/alangilan`, 3,444 rows matching the
figures the Dean's letter itself cites) is daily **revenue-total** rows
with `product=None` — it cannot feed a per-product Holt-Winters series at
all, no matter how it's queried.

This worked example is instead built from a real daily sales series
already present in this system's own demo/seed dataset, for:

- **Branch:** Batangas City
- **Product:** Classic Cashew (Solo) — the same representative product
  already used by items #67/#68/#126's evaluations, chosen for
  consistency with that prior work, not cherry-picked for this one.

The series itself is produced by the real, unmodified
`apps.forecasting.ml.data_prep.build_daily_sales_series()` function — the
exact function the live pipeline calls — run against this product's real
rows in the database. Nothing about the series was hand-edited or
invented to produce a clean result; the numbers below are whatever this
function actually returns.

## Finding: the live pipeline's actual initialization window is all-zero for this product

`forecast_model.py`'s `generate_forecast()` builds a 365-day series via
`build_daily_sales_series(branch, product, days_history=365)` and passes
the **entire series** — not a sub-window — into `holt_winters.fit()`.
`_initial_components()` always uses the **first 14 observations** of
whatever series it receives (two 7-day seasons).

For "Classic Cashew (Solo)" at "Batangas City," this product's real
seed-data sales activity does not begin until partway through the
365-day lookback window. As a direct, verifiable consequence, the first
14 days of that window are **genuinely all zero**:

| | |
|---|---|
| Window | 2025-12-14 to 2025-12-27 |
| Values | all 0.0 |
| `level0` | 0.0 |
| `trend0` | 0.0 |
| `seasonal0` | all 0.0 |

This is a real, observed characteristic of the current
`days_history=365` windowing for a product whose sales history doesn't
span the full year — **not a bug being introduced or fixed by this
item**, and not something this item's approved scope covers correcting.
It is reported here plainly, as the honest answer to "what does the live
pipeline actually initialize from for this product today," rather than
silently substituted with a cleaner number.

## The worked example (what the manuscript is actually asking to see demonstrated)

Separately from the live-pipeline finding above, the manuscript's own
ask — a worked arithmetic example of the textbook method — is served by
the same real product's **most recent complete 4 weeks of real demand**,
a window chosen only by recency as of when the command was run, not
hand-picked for a clean result.

| | |
|---|---|
| Window | 2026-11-16 to 2026-12-13 (28 days) |
| Season 1 values (days 1–7) | 0, 0, 1, 0, 2, 6, 1 |
| Season 2 values (days 8–14) | 0, 3, 0, 2, 0, 9, 0 |
| Season 1 average | 1.4286 |
| Season 2 average | 2.0000 |
| **level0** (= season 1 average) | **1.428571** |
| **trend0** (= (season 2 avg − season 1 avg) / 7) | **0.081633** |
| **seasonal0** | −1.4694, −0.0510, −1.1327, −0.7143, −0.7959, 5.6224, −1.4592 |
| Seasonal indices sum (centering check) | ≈ 0 (6.66e-16, floating-point zero) |

This shows the textbook method end to end on real data: `level0` is
literally season 1's average demand; `trend0` is the per-period change
between the two seasons' averages; `seasonal0` is each day's average
deviation from its season's level, centered so the seven indices sum to
zero (the additive-decomposition constraint the unit tests already check
at the function level — here verified through the real management
command on real data, not a synthetic fixture).

The full real JSON report (live-pipeline window and worked example, in
full) is checked in at
`docs/evidence/model_initialization_worked_example_55/worked_example.json`.

## How this was produced

A new Django management command,
`apps/forecasting/management/commands/generate_model_initialization_worked_example.py`,
runs the real, unmodified `_initial_components()` and
`build_daily_sales_series()` functions against the database and reports
both windows above. It follows the same reproducible-evidence pattern as
the pre-existing `generate_accuracy_report` and
`generate_gemini_validation_report` commands (a `Command(BaseCommand)`
with `--branch`/`--product`/`--output` arguments, a `handle()` built
entirely from real ORM/function calls, and a `--output` flag to write the
full JSON report).

```
python manage.py generate_model_initialization_worked_example \
    --branch "Batangas City" --product "Classic Cashew (Solo)" \
    --output worked_example.json
```

## Test evidence

`apps/forecasting/tests/test_generate_model_initialization_worked_example_command.py`
adds 5 tests:

- `test_unknown_branch_raises_command_error` / `test_unknown_product_raises_command_error`
  — the command fails loudly on bad input rather than silently.
- `test_runs_and_prints_a_summary` — the command runs end to end against
  a deterministic, test-created series and prints a human-readable
  summary.
- `test_worked_example_seasonal_indices_sum_to_zero` — verifies the
  additive-decomposition centering property end to end through the real
  command (not just at the `holt_winters.py` unit level).
- `test_live_pipeline_window_reports_all_zero_when_no_early_sales` —
  verifies the command honestly reports an all-zero live-pipeline window
  when a product's real sales only exist in the recent part of the
  365-day lookback, rather than masking or silently reporting something
  else.

Full module suite: `apps/forecasting/` — 242/242 passed (up from 237).
Full project suite re-run with no regressions.

`black` and `flake8` both run clean on the new command and its test file
(one `# noqa: E203` on a black-formatted slice expression, matching the
existing precedent at
`apps/core/tests/test_sanserveall_filters.py:120`).

## What this document does and does not establish

**Establishes:**
- The real numeric worked example the manuscript needs, using this
  system's own real (seed) data for a representative product, not
  invented numbers.
- An honest, verifiable account of what the live production pipeline's
  initialization step actually does for a product whose real activity is
  concentrated late in the 365-day lookback window.
- Reproducible evidence: a checked-in management command, tests, and the
  real JSON output.

**Does not establish:**
- Any correction to `forecast_model.py`'s windowing (using the whole
  365-day series rather than, say, the most recent complete seasons) —
  that is a separate, unscoped decision flagged here for awareness, not
  acted on.
- Forecast accuracy or Business Owner review of forecasting results in
  general (tracked separately).
- Anything about the real production/client per-product data gap
  described in item #126, which this document does not attempt to close
  and explicitly does not claim to.
