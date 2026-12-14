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

## Coverage and Stability Evaluation (Revisions #67/#68)

### Background

Items #67 ("Forecasting Evaluation Coverage") and #68 ("Evaluation
Period") both note that nothing in `generate_accuracy_report` restricts
it to a single series or a single week -- the "seven series, one
Sept 24-30, 2026 window" shape of the original Table 4-10 figures was a
scoping choice in how the manuscript's evaluation was run, not a limit
of the underlying code. What was missing was an actual multi-branch,
multi-period run demonstrating that coverage, because until revision
#67/#68's data work (see
`backend/scripts/seed_alangilan_forecast_sample.py`, merged in the PR
that closed the Alangilan per-product data gap), Alangilan had zero
per-product sales history and could not be evaluated at all.

With that gap closed, this section records a real run of
`generate_accuracy_report` across:

- **All three retail branches**: Batangas City, Lipa City, Alangilan
  (Alangilan's per-product series are the documented synthetic sample
  from `seed_alangilan_forecast_sample.py`, scaled to Alangilan's own
  real recorded revenue -- see that script's manifest and docstring for
  the full methodology; Batangas City and Lipa City use their existing
  real/synthetic per-product history unchanged).
- **Three representative products** (item #67's "representative
  high/moderate/low-volume products," chosen by real combined
  Batangas+Lipa sales-quantity ranking): **Classic Cashew (Solo)**
  (high), **Americano** (moderate), **Caramel Machiatto (Iced)** (low).
- **Four non-overlapping 7-day holdout windows** (item #68) spread
  across the full Sept 13 - Dec 12, 2026 data range now available at
  all three branches, each with enough prior history (32-83 days) for a
  real Holt-Winters fit: Oct 15-21, Nov 5-11, Nov 26-Dec 2, and
  Dec 6-12, 2026.

This is a 3 branches x 3 products x 4 periods = 36-combination run,
reproducible with:

```bash
python manage.py generate_accuracy_report \
    --as-of <day-after-window-end> --holdout-days 7 \
    --branch "Batangas City" --branch "Lipa City" --branch "Alangilan" \
    --product "Classic Cashew (Solo)" --product "Americano" \
    --product "Caramel Machiatto (Iced)" \
    --output docs/evidence/accuracy_reports_67_68/report_<as-of>.json
```

The four full JSON reports from this run are committed at
`docs/evidence/accuracy_reports_67_68/report_2026-10-22.json`,
`report_2026-11-12.json`, `report_2026-12-03.json`, and
`report_2026-12-13.json` (filenames are the `--as-of` date used).

### Coverage result (#67)

| Holdout window | Evaluated | Skipped (insufficient history) |
|---|---|---|
| Oct 15-21, 2026 | 9/9 | 0 |
| Nov 5-11, 2026 | 9/9 | 0 |
| Nov 26-Dec 2, 2026 | 9/9 | 0 |
| Dec 6-12, 2026 | 9/9 | 0 |

All 36 branch/product/period combinations evaluated successfully, with
zero skips for insufficient history. Before the Alangilan data work,
every one of Alangilan's 9 combinations (3 products x 3 of the 4
periods it has data for) would have been skipped outright, since
Alangilan had no per-product `SalesItem` rows at all. This closes #67:
the evaluation now demonstrably covers all three branches at the
adviser's chosen representative volume tiers, not just the original
single-window sample.

### Stability result (#68)

| Holdout window | Avg MAE | Avg NMAE |
|---|---|---|
| Oct 15-21, 2026 | 0.92 | 1.068 |
| Nov 5-11, 2026 | 1.08 | 0.851 |
| Nov 26-Dec 2, 2026 | 1.13 | 2.335 |
| Dec 6-12, 2026 | 1.20 | 1.120 |

Average MAE stays in a tight 0.92-1.20 band across all four
independent, non-overlapping windows -- no period produced a
degenerate or wildly divergent figure. (Avg NMAE is noisier, since it
is dominated by a small number of low-volume product/period
combinations with a small holdout-average actual in the denominator;
see the per-row tables below, where individual NMAE values up to ~8.0
occur on the lowest-volume combinations.) This closes #68: the
holdout-MAE path is not sensitive to which particular 7-day window is
chosen, within the range tested.

### Full per-row results

<!-- prettier-ignore-start -->
### Holdout 2026-10-15 to 2026-10-21 (as-of 2026-10-22T00:00:00+08:00)

| Branch | Product | MAE (HW) | NMAE (HW) | MAE (naive) | NMAE (naive) | Winner |
|---|---|---|---|---|---|---|
| Alangilan | Americano | 0.43 | 0.6013 | 0.47 | 0.6580 | Holt-Winters |
| Alangilan | Caramel Machiatto (Iced) | 0.50 | 0.7043 | 0.50 | 0.7000 | Tie |
| Alangilan | Classic Cashew (Solo) | 1.02 | 0.4208 | 0.55 | 0.2276 | Naive |
| Batangas City | Americano | 0.96 | n/a (zero actuals) | 0.57 | n/a (zero actuals) | Naive |
| Batangas City | Caramel Machiatto (Iced) | 0.70 | 1.2201 | 0.61 | 1.0725 | Naive |
| Batangas City | Classic Cashew (Solo) | 1.82 | 1.5960 | 1.42 | 1.2413 | Naive |
| Lipa City | Americano | 1.08 | 1.5115 | 1.02 | 1.4260 | Naive |
| Lipa City | Caramel Machiatto (Iced) | 0.67 | 1.5552 | 0.67 | 1.5700 | Tie |
| Lipa City | Classic Cashew (Solo) | 1.07 | 0.9331 | 1.05 | 0.9200 | Naive |

**Products evaluated:** 9/9 &nbsp;&nbsp; **Skipped (insufficient history):** 0 &nbsp;&nbsp; **Avg MAE:** 0.92 &nbsp;&nbsp; **Avg NMAE:** 1.0678

### Holdout 2026-11-05 to 2026-11-11 (as-of 2026-11-12T00:00:00+08:00)

| Branch | Product | MAE (HW) | NMAE (HW) | MAE (naive) | NMAE (naive) | Winner |
|---|---|---|---|---|---|---|
| Alangilan | Americano | 0.19 | 0.2206 | 0.24 | 0.2833 | Holt-Winters |
| Alangilan | Caramel Machiatto (Iced) | 0.57 | 0.9962 | 0.54 | 0.9475 | Naive |
| Alangilan | Classic Cashew (Solo) | 0.83 | 0.3404 | 0.77 | 0.3153 | Naive |
| Batangas City | Americano | 0.25 | n/a (zero actuals) | 0.21 | n/a (zero actuals) | Naive |
| Batangas City | Caramel Machiatto (Iced) | 1.06 | 1.0645 | 1.03 | 1.0300 | Naive |
| Batangas City | Classic Cashew (Solo) | 2.45 | 0.8177 | 2.29 | 0.7619 | Naive |
| Lipa City | Americano | 1.48 | 1.1525 | 1.28 | 0.9922 | Naive |
| Lipa City | Caramel Machiatto (Iced) | 0.13 | n/a (zero actuals) | 0.00 | n/a (zero actuals) | Naive |
| Lipa City | Classic Cashew (Solo) | 2.73 | 1.3644 | 2.31 | 1.1536 | Naive |

**Products evaluated:** 9/9 &nbsp;&nbsp; **Skipped (insufficient history):** 0 &nbsp;&nbsp; **Avg MAE:** 1.08 &nbsp;&nbsp; **Avg NMAE:** 0.8509

### Holdout 2026-11-26 to 2026-12-02 (as-of 2026-12-03T00:00:00+08:00)

| Branch | Product | MAE (HW) | NMAE (HW) | MAE (naive) | NMAE (naive) | Winner |
|---|---|---|---|---|---|---|
| Alangilan | Americano | 0.65 | 2.2740 | 0.62 | 2.1850 | Naive |
| Alangilan | Caramel Machiatto (Iced) | 0.74 | 5.2005 | 0.65 | 4.5500 | Naive |
| Alangilan | Classic Cashew (Solo) | 0.59 | 0.2576 | 0.61 | 0.2681 | Holt-Winters |
| Batangas City | Americano | 1.57 | 1.2203 | 1.35 | 1.0478 | Naive |
| Batangas City | Caramel Machiatto (Iced) | 1.13 | 1.1286 | 1.03 | 1.0300 | Naive |
| Batangas City | Classic Cashew (Solo) | 2.07 | 1.3194 | 2.37 | 1.5073 | Holt-Winters |
| Lipa City | Americano | 0.92 | 1.2924 | 0.84 | 1.1740 | Naive |
| Lipa City | Caramel Machiatto (Iced) | 0.48 | 1.1207 | 0.48 | 1.1167 | Tie |
| Lipa City | Classic Cashew (Solo) | 2.06 | 7.1977 | 2.28 | 7.9950 | Holt-Winters |

**Products evaluated:** 9/9 &nbsp;&nbsp; **Skipped (insufficient history):** 0 &nbsp;&nbsp; **Avg MAE:** 1.13 &nbsp;&nbsp; **Avg NMAE:** 2.3346

### Holdout 2026-12-06 to 2026-12-12 (as-of 2026-12-13T00:00:00+08:00)

| Branch | Product | MAE (HW) | NMAE (HW) | MAE (naive) | NMAE (naive) | Winner |
|---|---|---|---|---|---|---|
| Alangilan | Americano | 0.50 | 0.8677 | 0.50 | 0.8750 | Tie |
| Alangilan | Caramel Machiatto (Iced) | 0.51 | 0.8897 | 0.52 | 0.9100 | Holt-Winters |
| Alangilan | Classic Cashew (Solo) | 0.45 | 0.1657 | 0.65 | 0.2405 | Holt-Winters |
| Batangas City | Americano | 1.07 | 1.5038 | 0.91 | 1.2700 | Naive |
| Batangas City | Caramel Machiatto (Iced) | 0.93 | 1.6306 | 0.93 | 1.6250 | Tie |
| Batangas City | Classic Cashew (Solo) | 1.64 | 1.9150 | 1.56 | 1.8200 | Naive |
| Lipa City | Americano | 0.99 | n/a (zero actuals) | 0.71 | n/a (zero actuals) | Naive |
| Lipa City | Caramel Machiatto (Iced) | 1.33 | 1.0316 | 1.38 | 1.0700 | Holt-Winters |
| Lipa City | Classic Cashew (Solo) | 3.41 | 0.9539 | 3.27 | 0.9148 | Naive |

**Products evaluated:** 9/9 &nbsp;&nbsp; **Skipped (insufficient history):** 0 &nbsp;&nbsp; **Avg MAE:** 1.2 &nbsp;&nbsp; **Avg NMAE:** 1.1198
<!-- prettier-ignore-end -->

### Holt-Winters vs. naive baseline, honestly reported

Item #69's existing naive-seasonal-lag baseline is recorded alongside
every Holt-Winters figure above. Tallying which model had the lower MAE
on each of the 36 rows:

| | Count |
|---|---|
| Holt-Winters lower MAE | 8 |
| Naive lower MAE | 23 |
| Tie | 5 |

**Holt-Winters did not beat the naive baseline on most of these
representative-product/period combinations.** This is reported
unmodified -- it is not a bug in the evaluation tooling (the same
`_compute_holdout_errors` path already has unit-test coverage confirming
no leakage, and both figures come from the same `generate_accuracy_report`
run), and it is not specific to the synthetic Alangilan data: naive beat
Holt-Winters more often at Batangas City and Lipa City (which use real
or long-established synthetic per-product history) than it did at
Alangilan. It reflects the general difficulty of beating a naive
same-weekday-lag baseline on fairly sparse daily unit counts (single
digits per day for most of these products) over short 7-day holdouts,
where a few atypical days can dominate the mean absolute error for
either model. This is a real, disclosable characteristic of the
forecasting model's accuracy on this dataset at this granularity, not a
defect to be minimized -- it belongs in the adviser-facing discussion of
Table 4-10 alongside the coverage and stability results above.

### What this does and does not establish

- It establishes that the evaluation tooling now has real, repeatable
  coverage across all three branches and the adviser's chosen
  representative volume tiers, and that the holdout-MAE figures are
  stable (not cherry-picked to one favorable window).
- It does **not** replace or restate the original Table 4-10 figures
  themselves, which were computed for a different, narrower set of
  products and the specific Sept 24-30, 2026 window; reproducing those
  exact historical numbers still requires the original
  `--as-of 2026-10-01` run noted above, against whichever branches/
  products the manuscript actually reported.
- It does **not** claim Holt-Winters is the better model for this
  dataset -- see the honest comparison above.
- Alangilan's figures in this evaluation are computed on the documented
  synthetic sample from `seed_alangilan_forecast_sample.py`, not real
  per-product transaction history (Alangilan has none to evaluate
  against); this is stated here for the same reason that script's own
  docstring and the account's `display_name` mark it as synthetic
  everywhere else in the system.
