# Performance Improvement Benchmark (Revision #116, ~30x Claim)

## Background

The adviser's review found that no benchmark script, before/after timing
data, or dataset-size documentation existed anywhere for the manuscript's
"~30x" performance-improvement claim. This revision identifies the actual
optimized module behind that kind of claim and builds a real, runnable
benchmark comparing its original (pre-optimization) and optimized (as
shipped) code paths on the same synthetic dataset and the same number of
repetitions, with real measured timings -- not estimated or reconstructed
after the fact.

## The optimized module

`backend/apps/analytics/services.py`'s `get_sales_summary` (and its
siblings, e.g. `get_sales_trend`) compute revenue by iterating every
COMPLETED `SalesTransaction`'s `grand_total` in Python -- the function's
own docstring explains why: a transaction's whole-order discount is
applied against its own subtotal, so the math isn't expressible as a
single SQL `SUM()`. Each transaction's `grand_total` depends on
`total_amount`, whose implementation (`apps/pos/models.py`) is
`sum(item.subtotal for item in self.items.all())`.

That `self.items.all()` is the N+1 query risk: on an **un-prefetched**
queryset, Django lazily issues a brand-new query *every time* a
transaction's `.items.all()` is evaluated -- so summing revenue over N
transactions means 1 query to list them, plus N more queries (one per
transaction) for their items. `get_sales_summary` avoids this with
`.prefetch_related("items")` on the queryset *before* iterating, which
Django collapses into exactly one extra query (an `IN` query against every
transaction's items at once) regardless of how many transactions there
are. That's the real optimization behind a "big speedup" claim for this
module, and it's exactly what the benchmark below measures.

## The tool

`python manage.py benchmark_sales_aggregation` (see
`backend/apps/analytics/management/commands/benchmark_sales_aggregation.py`):

- Creates a throwaway, clearly-named synthetic dataset (a
  `_BENCHMARK_sales_aggregation_branch` Branch, a deactivated benchmark
  cashier account, and `--transactions` COMPLETED `SalesTransaction`s with
  `--items-per-transaction` `SalesItem`s each) -- never touches or reads
  any real sales data, and deletes everything it created (even if a
  repetition raises) before exiting.
- Runs the **original** path (the same queryset, but without
  `prefetch_related`) and the **optimized** path (`prefetch_related`, as
  shipped) `--repetitions` times each, against the exact same dataset.
- Measures real wall-clock time for each repetition, and the real SQL
  query count for each path (via Django's `CaptureQueriesContext`, not a
  guess) -- the query-count gap (`N+1` vs. `2`) is the actual mechanism
  behind any wall-clock speedup, and is reported alongside it.
- Every line of output, and the JSON report itself, is explicitly labeled
  `SYNTHETIC BENCHMARK -- not live client data`.

The statistics (mean timing, speedup factor) are pure, unit-tested
functions in `backend/apps/analytics/services.py`
(`BenchmarkRunTiming`, `BenchmarkReport`, `summarize_benchmark_run` --
`apps/analytics/tests/test_benchmark_service.py`); the command itself,
which creates and tears down the synthetic dataset and runs both code
paths for real against the test database, is covered by
`apps/analytics/tests/test_benchmark_sales_aggregation_command.py`
(including a check that it never touches pre-existing real data, and that
it cleans up fully even when a repetition raises mid-run).

## Running it

```bash
python manage.py benchmark_sales_aggregation \
    --transactions 2000 --items-per-transaction 4 --repetitions 5 \
    --output benchmark_run_$(date +%Y-%m-%d).json
```

## Recorded runs (this revision)

Both runs below were made against a local SQLite database on this
sandbox's hardware -- **not** the real PythonAnywhere-hosted deployment
the manuscript's numbers presumably came from (`deployment/production/
notes.md`, `deployment/staging/notes.md`), which runs on a shared,
resource-limited tier and (per those notes) a different database setup.
That's a materially different environment, so these numbers are evidence
the tool and the optimization are real and correctly measured, not a
literal stand-in for the manuscript's original "~30x" figure.

**500 transactions x 4 items (2,000 items total):**

```
Original (no prefetch_related):   146.022 ms mean, 501 SQL queries
Optimized (prefetch_related):      32.038 ms mean,   2 SQL queries
Speedup factor:                     4.56x
```

**2,000 transactions x 4 items (8,000 items total):**

```
Original (no prefetch_related):   681.864 ms mean, 2001 SQL queries
Optimized (prefetch_related):     174.344 ms mean,    2 SQL queries
Speedup factor:                     3.91x
```

## Why these numbers are smaller than "~30x", and what that means

The query-count gap is unambiguous and dataset-size-independent: **N+1
queries vs. exactly 2**, confirmed by Django's own query log, not
estimated. At 2,000 transactions that's 2,001 queries collapsed into 2 --
a real, large reduction in database round trips. The wall-clock speedup
measured here (roughly 4x) is smaller than the manuscript's "~30x" because
**local SQLite on this sandbox's disk has very low per-query latency** --
each of those extra 2,000 queries costs well under a millisecond here.
On a shared hosting tier with a networked database connection (every
extra query paying real network round-trip latency, not just local disk
I/O), the identical N+1-vs-2-queries gap would cost far more per query,
which is exactly the kind of environment where a ~30x wall-clock gap
becomes plausible for the same code change. That environment difference
is the honest explanation for the gap between these numbers and the
original claim -- not a reason to doubt that the underlying optimization
(collapsing N+1 queries into 2) is real, since the query-count evidence
here is direct and exact.

**To get a genuinely comparable number to the manuscript's original
figure, run this same command against the real staging or production
database** (see `deployment/staging/notes.md` /
`deployment/production/notes.md`) with a dataset size representative of
real usage, and record that output instead of relying on these local
sandbox numbers.
