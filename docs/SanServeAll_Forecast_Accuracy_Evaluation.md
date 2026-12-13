# Pinning Down the Table 4-10 Holdout Evaluation (Revision #58)

## Background

The adviser's review found that the manuscript's Table 4-10
forecasting-accuracy figures, including the specific Sept 24-30, 2026
evaluation window, had no checked-in script or recorded run behind
them. The holdout-evaluation math itself was never in question --
`_compute_holdout_errors` in `apps/forecasting/ml/forecast_model.py`
already trains strictly on data before the holdout window and evaluates
only on the held-out days, with existing unit tests confirming there is
no leakage -- but nothing in the repo let anyone re-run that exact
evaluation for an explicit set of branches/products and an explicit
date, and get back the same numbers.

This revision adds that reproducible entry point:

- `apps.forecasting.services.generate_accuracy_report(branches=None,
  products=None, holdout_days=7, as_of=None)` -- a thin wrapper that
  calls the existing, already-tested `_compute_holdout_errors` for every
  (branch, product) pair, and returns a structured report (per-row MAE/
  NMAE plus naive-baseline comparisons, and aggregate averages).
- `python manage.py generate_accuracy_report` -- a CLI around that
  function, so a specific run can be scripted, dated, and saved rather
  than re-typed by hand.
- `build_daily_sales_series(branch, product, days_history=365,
  as_of=None)` (`apps/forecasting/ml/data_prep.py`) gained the `as_of`
  parameter this all depends on: it lets the series be built exactly as
  it would have looked on a specific past date, instead of always ending
  at whatever "today" happens to be when the report is run. `as_of=None`
  (the default) is unchanged behavior for every other caller -- the live
  forecasting pipeline and the nightly job never pass it.

## A real bug this surfaced, and the fix

Adding `as_of` exposed a latent timezone bug in
`build_daily_sales_series` that the original code never hit. The
function builds a `pandas` daily index (`full_date_index`) from
`end_date`, and separately builds a `date` column from each sale's
`completed_at` by calling `.dt.normalize()` on it. Normalizing only
zeroes a timestamp's time-of-day *in whatever timezone it's already
in* -- it does not convert timezones. The two sides happened to always
agree before: `completed_at` comes back from the database tz-aware in
UTC, and the only `end_date` that existed was built from
`timezone.now()`, which is also always UTC-aware, so both sides
normalized to UTC midnight and lined up.

`--as-of` broke that coincidence: the management command parses a plain
`YYYY-MM-DD` date with `timezone.make_aware()`, which (with no explicit
timezone argument) uses the project's local zone, `Asia/Manila`
(`settings.TIME_ZONE`). That made `full_date_index` Manila-aware while
`completed_at` was still being normalized in UTC -- a UTC midnight and
a Manila midnight are different instants, so the two indexes never
overlapped on `reindex`, and the series silently came back all zeros
even though the underlying sales rows were really there. This was
caught during manual verification of this revision (a direct ORM query
against the exact same date bounds the function computes internally
returned 59 matching rows, while the function's own output was all
zero), not by a reported bug.

The fix converts the sales timestamps into the *same* timezone as the
index before normalizing:

```python
df["date"] = pd.to_datetime(df["completed_at"]).dt.tz_convert(full_date_index.tz).dt.normalize()
```

For every existing caller (`as_of=None`) this is a no-op, since
`full_date_index.tz` is already UTC there -- so the fix only changes
behavior for the new `as_of` code path, which previously had no
coverage at all.

## Running it

```bash
python manage.py generate_accuracy_report \
    --as-of 2026-10-01 --holdout-days 7 \
    --branch "Lipa City" --product "Iced Latte" \
    --output accuracy_report.json
```

Omitting `--branch`/`--product` evaluates every active, non-commissary
branch against every active product -- the shape of a full Table 4-10
run. `--as-of` is the day *after* the holdout window ends (the window
is the `--holdout-days` days strictly before it); pass the real
historical date to reproduce a specific past reported figure exactly.
Products or branches with insufficient sales history for the requested
window are reported as skipped, not fabricated with a placeholder
error figure.

## Sample run (recorded, this revision)

Run against a temporary synthetic branch/product seeded in this
container's local dev database (60 days of generated sales, _not_ the
client's real data and not committed anywhere), purely to confirm the
tool and the `as_of` fix work end to end:

```
Running accuracy report (as of 2026-12-12, holdout=7 days) ...

Accuracy report complete.
  Holdout window:    2026-12-05 to 2026-12-11 (7 days)
  Evaluated:         1
  Skipped (no hist): 0
  Avg MAE:           0.79
  Avg NMAE:          0.0988

  Branch                      Product                             MAE     NMAE
  Accuracy Report Test Branch Accuracy Report Test Latte         0.79   0.0988
```

JSON (`--output`) form of the same run:

```json
{
  "as_of": "2026-12-12T00:00:00+08:00",
  "holdout_start_date": "2026-12-05",
  "holdout_end_date": "2026-12-11",
  "holdout_days": 7,
  "rows": [
    {
      "branch": "Accuracy Report Test Branch",
      "product": "Accuracy Report Test Latte",
      "mae": 0.79,
      "nmae": 0.0988,
      "naive_mae": 1.43,
      "naive_nmae": 0.1786
    }
  ],
  "products_evaluated": 1,
  "products_skipped_insufficient_history": 0,
  "avg_mae": 0.79,
  "avg_nmae": 0.0988
}
```

**This run is only evidence that the tool and the `as_of` fix work, not
a replacement for Table 4-10's figures.** It used synthetic,
randomly-generated sales for one invented branch/product, not the
client's real transaction history, and it does not reproduce the
original Sept 24-30, 2026 window. Reproducing the actual Table 4-10
numbers requires running this exact command against the real,
populated staging/production database with `--as-of 2026-10-01`
(the day after that window) and the adviser's chosen representative
products (item #67), and recording that output -- the same
"run it for real against real data" gap noted in
`SanServeAll_Performance_Testing.md` for the load-test tool.
