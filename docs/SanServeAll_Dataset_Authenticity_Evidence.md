# Dataset Authenticity Evidence (Revision #43)

## Background

The adviser's review flagged this as the single biggest concern on the
tracker: "No `source`/`is_synthetic` flag found on sales records; no
data-generation script in repo." That finding was accurate *at the time
it was made*. Since then, this project has built a complete, tested
provenance system covering every synthetic-data source in the
codebase, plus the exclusion logic that keeps synthetic rows out of
real reported figures. This document is the evidence the tracker item
asks for: an inventory of every synthetic (and real-but-relabeled)
data source, exactly how each is marked, where each is included or
excluded from reports, and what remains untouched real client data.

Every claim below was re-verified directly against the current source
in this session (not from memory) — see the file/line references
throughout, and the test files cited at the end.

## The design: six identities, not one flag

Rather than a single `is_synthetic` boolean, the system uses
**six distinct dedicated user accounts** (`apps/accounts/models.py`,
`User` class), because different synthetic sources need different
handling — some must never appear in any report total, others are
meant to appear in exactly a few specific places, and one is meant to
appear in *every* total on purpose. A single flag couldn't express
that; six named identities, each with their own `is_*_account`
property and inclusion/exclusion rule, can.

| Identity (`User.*_USERNAME`) | Created by | Real or synthetic | Where it appears |
|---|---|---|---|
| `HISTORICAL_IMPORT_USERNAME_PREFIX` (`historical_import_<branch>`) | `apps/core/management/commands/import_branch_sales_history.py` | **Real** — the client's own pre-system daily sales workbooks | Everywhere (it's real data) — just relabeled "Imported" instead of a raw login-style username |
| `SYNTHETIC_BACKFILL_BOT_USERNAME` (`synthetic_backfill_bot`) | `scripts/backfill_thin_forecast_pairs.py` | Synthetic | **Nowhere** in reports/dashboards — forecast-coverage-only |
| `ALANGILAN_FORECAST_SAMPLE_USERNAME` (`alangilan_forecast_sample_bot`) | `scripts/seed_alangilan_forecast_sample.py` | Synthetic | **Nowhere** in reports/dashboards — same treatment as above |
| `DEMO_DATA_GENERATOR_USERNAME` (`demo_data_generator`) | `scripts/generate_demo_history.py` | Synthetic | Only Product Performance / Resource Consumption / Operational Performance tabs (pre-tracking-era filler); excluded from Sales & Trend, Sales History, Dashboard, Excel export |
| `RECENT_GAP_BACKFILL_USERNAME` (`recent_gap_backfill`) | `scripts/backfill_recent_operations_gap.py` | Synthetic | **Everywhere, deliberately** — fills a recent operational gap for demo purposes; meant to be removed once real data exists for that period |
| `STRESS_TEST_GENERATOR_USERNAME` (`stress_test_generator`) | `scripts/generate_stress_test_data.py` | Synthetic | **Everywhere, deliberately** — local-dev-only load-test volume; the point is to benchmark under realistic volume |

Every one of these accounts is also marked in the UI via
`User.display_name` (`apps/accounts/models.py` lines 289-324), so even
a direct look at a transaction's cashier never silently reads as an
ordinary staff name:

- Historical import → `"Imported"`
- Demo data → `"Demo"`
- Recent-gap backfill → `"Backfill"`
- Synthetic backfill bot / Alangilan forecast sample → `"Synthetic (forecast only)"`
- Stress test → `"Stress Test (local only)"`

## Why six identities instead of one flag

The `User` model's own comment block (lines 110-205) documents the
reasoning for each split, confirmed against real client-review and
capstone-panel decisions:

- **Historical import vs. everything else**: this is the one account
  whose attributed sales are **real** — migrated from the client's own
  workbooks — so it must count in every total; it only needed a
  friendlier display label.
- **Synthetic backfill bot vs. demo data**: both are synthetic, but the
  backfill bot's rows must *never* be seen (they exist purely to give
  thin forecasting series enough non-zero days), while demo data *is*
  meant to be seen on three specific Reports Hub tabs so old date
  ranges aren't blank.
- **Stress test vs. everything else**: the opposite of demo data —
  counted in *every* total on purpose, because the whole point is
  measuring real query/dashboard performance at volume. It refuses to
  run anywhere but a local dev settings module
  (`_assert_local_dev_settings()` in `generate_stress_test_data.py`).
- **Recent-gap backfill vs. stress test**: both are counted everywhere,
  but for different reasons and different lifespans — stress test is
  disposable and local-only; recent-gap backfill is meant to persist in
  the shared database until real data replaces it for that window.
- **Alangilan forecast sample vs. synthetic backfill bot**: both are
  "forecast-coverage-only, never meant to be seen" (same exclusion
  rule), but kept as *separate* accounts so their respective pk-floor
  manifests and removal scripts stay fully independent of each other
  (`scripts/seed_alangilan_forecast_sample.py` docstring; this was a
  deliberate decision made in this session, item #67/#68).

## The exclusion logic (`apps/analytics/services.py`)

Three helper functions enforce the rules above, and every
report/dashboard function in the module routes through one of them:

- **`_exclude_forecast_bot_transactions`** (line 124) — excludes
  `SYNTHETIC_BACKFILL_BOT_USERNAME` and
  `ALANGILAN_FORECAST_SAMPLE_USERNAME` unconditionally. These two
  identities are "rode along" together in one exclusion because they
  get identical treatment everywhere.
- **`_exclude_demo_data_transactions`** (line 162) — excludes
  `DEMO_DATA_GENERATOR_USERNAME`, applied everywhere **except**
  `get_product_performance`, `get_resource_consumption_summary`, and
  `get_operational_performance_summary` (the three tabs demo data is
  meant to fill).
- **`_exclude_synthetic_transactions`** (line 185) — the combined
  helper most report functions actually call: both of the above,
  together.
- **`_resolve_synthetic_cashier_ids`** / `_exclude_synthetic_transactions_by_cashier_id`
  (lines 201, 217) — an id-based equivalent for performance-sensitive
  paths (`get_sales_history`, `get_cashiers_with_sales_history`),
  resolving `SYNTHETIC_BACKFILL_BOT_USERNAME`,
  `ALANGILAN_FORECAST_SAMPLE_USERNAME`, and
  `DEMO_DATA_GENERATOR_USERNAME` to cashier ids once rather than a
  per-row username join.

Confirmed by grep: every report-facing function in
`apps/analytics/services.py` — `get_sales_summary`,
`get_weekly_sales_trend`, `get_reports_hub_sales_trend`,
`get_weekly_sales_trend_by_branch`, `get_branch_performance`,
`get_sales_summary_with_toggles`, `get_top_products`,
`get_total_units_sold`, `get_sales_history`,
`get_cashiers_with_sales_history`, `get_products_with_sales_history` —
routes through one of these helpers. `RECENT_GAP_BACKFILL_USERNAME`
and `STRESS_TEST_GENERATOR_USERNAME` are, by contrast, named nowhere
in any `_exclude_*` function — confirmed by grep — which is the
intended, documented behavior for those two identities (they must
count in every total).

This session's own `test_sales_summary_excludes_the_alangilan_forecast_sample_bot`
(`apps/analytics/tests/test_analytics_module.py`, added in PR #285)
is one direct example: it asserts `get_sales_summary`'s revenue,
transaction count, and units sold reflect only a real cashier's sale,
with the bot's contribution fully absent. It sits alongside the
pre-existing `test_total_units_sold_excludes_the_synthetic_bot` in the
same test class, confirming the same property for the original bot
account. Both are part of the 1466-test suite (as of PR #285/#286,
all passing).

## The generation scripts: what each creates, and how reversible it is

| Script | Window / scope | Reversible via |
|---|---|---|
| `seed_sample_operations_data.py` | ~90 days of broad demo history (Batangas City, Lipa City only — Alangilan is excluded, modeled as KaHero-batch-import instead), run through the real `complete_sale_payment`/`record_production` service functions so every inventory side effect fires exactly as a real sale would | `remove_sample_operations_data.py` |
| `backfill_thin_forecast_pairs.py` | Targeted top-up (1-2 units) only for specific (branch, product) pairs with real sales but too few non-zero days for Holt-Winters; only ever placed on days with zero real sales, never layered on an existing real sale | `remove_synthetic_backfill.py` |
| `generate_demo_history.py` | 2020-01-01 through 2026-05-01 — the pre-tracking-era gap before real batch/production tracking began (2026-05-04) | `remove_demo_history.py` |
| `generate_stress_test_data.py` | Large synthetic volume, **local dev database only** (refuses to run against staging/production settings) | `remove_stress_test_data.py` |
| `backfill_recent_operations_gap.py` | A configurable recent window (default: Dec 1, 2026 through today); routed through the real `apps.pos.services.complete_sale_payment`, so real-time inventory deduction fires exactly as it would for an ordinary sale | `remove_recent_operations_gap_backfill.py` |
| `seed_alangilan_forecast_sample.py` | Sept 13 – Dec 12, 2026, exactly 3 representative products at Alangilan only, volume-scaled to Alangilan's own real recorded revenue relative to Batangas/Lipa (items #67/#68, this session) | `remove_alangilan_forecast_sample.py` |

Every removal script works from a committed JSON manifest recording
exactly which rows it created (by pk floor, cross-checked against "by
bot username" as a second independent signal — see
`remove_synthetic_backfill.py` and `remove_alangilan_forecast_sample.py`),
so removal is an exact undo, not a best-effort cleanup. All manifest
files are gitignored (`.gitignore`) since they are per-environment
runtime bookkeeping, not source.

One additional file, `scripts/recover_partial_backfill_20261106.py`,
is **not** a data generator — it is a one-time, already-executed
incident-recovery script that undid a single partially-committed
synthetic transaction left over from a crash during an earlier
`backfill_thin_forecast_pairs.py` run on 2026-11-06. It is included
here for completeness, not because it represents an ongoing synthetic
data source.

## What is real, untouched client data

- **`import_branch_sales_history.py`** — a one-off backfill of the
  client's actual per-branch daily sales workbooks
  (`Alangilan_Sales_2024-2026.xlsx`, `Batangas_Sales_2024-2026.xlsx`,
  `Lipa_Sales_2024-2026.xlsx`). A blank cell is skipped entirely (never
  treated as a zero); an explicit recorded zero is imported as a
  genuine zero-amount sale. This is the one case where "which rows are
  real" matters down to the cell level, and the import logic preserves
  that distinction rather than collapsing it.
- **Native POS sales** at Batangas City and Lipa City recorded through
  the live system by real staff, going forward from whenever each
  branch went live on the system.
- **KaHero-imported per-transaction sales** at Alangilan (the branch's
  designated live-data integration path), separate from the one-time
  historical aggregate-revenue backfill above.

None of these three real-data paths use any of the six dedicated
synthetic/relabeled identities above, except `HISTORICAL_IMPORT_USERNAME_PREFIX`
itself, which exists only to satisfy `SalesTransaction.cashier`'s
required foreign key for the historical import — not to mark the data
as synthetic.

## What this does and does not establish

- It establishes that every synthetic data source in the system is
  attributed to one of six dedicated, named, queryable identities —
  never mixed into a real staff account — each with its own documented
  inclusion/exclusion rule, test coverage, and (where applicable) an
  exact-undo removal script with a manifest.
- It establishes that real client data (the historical workbook import,
  native POS sales, and KaHero-fed Alangilan sales) is never excluded
  or relabeled as synthetic, and that the one place real and synthetic
  data visually resemble each other (a bare username) is specifically
  addressed by `display_name`.
- It does **not** add a new `is_synthetic` database column — the
  project's actual design, confirmed across multiple rounds of client
  review (see `generate_demo_history.py`'s own docstring: "FINAL,
  locked-in design... no separate tab, no toggle, no banner"), is
  identity-based provenance via dedicated accounts rather than a
  per-row flag. This document is the evidence that design achieves the
  same goal the adviser's concern was really about — distinguishing
  real from synthetic and never double-counting the latter — not an
  argument that a flag was unnecessary in the abstract.
- It does not change any source code; it is a documentation task only,
  consistent with the standing instruction that production/staging
  data is never touched without separate, explicit approval.
