# Forecasting Dataset — Product-Level Authenticity Evidence

**Tracker item:** #126 (Forecasting Dataset — Product-Level Authenticity [MAJOR CONCERN], added from the Dean's Dec 12, 2026 "Second Compliance Checking" email, concern #1)

**Scope of this document:** this is a direct, independent count against the current local development database, answering exactly what the Dean's letter asked for — how many per-product sales records that feed the forecasting pipeline are real client transactions versus generated/synthetic data, and the exact usable count. No source code, database records, or the manuscript were changed to produce these numbers; this is a read-only data-provenance audit.

**Relationship to item #43:** item #43 (closed, PR #287) inventoried the *identity-based provenance system* — the six dedicated synthetic accounts and their exclusion rules used by `apps/analytics/services.py`'s report aggregates. This document answers a narrower, different question that #43 did not: of the sales data that actually reaches the **forecasting** pipeline specifically (`apps.forecasting.ml.data_prep.build_daily_sales_series`), how much is real versus synthetic at the **per-product** level. The two questions turn out to have different answers, as explained below.

## Key finding: the forecasting pipeline applies no real/synthetic filter at all

`apps/forecasting/ml/data_prep.py::build_daily_sales_series(branch, product, ...)` — the single function that turns raw sales rows into the time series Holt-Winters fits — queries `SalesItem` directly by `branch`, `product`, and `status=COMPLETED`. It does not call `_exclude_synthetic_transactions` or any of the other provenance-exclusion helpers that `apps/analytics/services.py`'s *reporting* aggregates use. This is a legitimate design choice for most of the synthetic identities (e.g. the forecast-coverage bots are deliberately fed through this same pipeline so #67/#68 could evaluate it), but it means **no automatic mechanism currently separates real client sales from generated sales before they reach the forecast** — the separation has to be done by inspecting the underlying rows' provenance directly, which is what this audit does.

## Where each branch's per-product data actually comes from

A full query of this dev database's `SalesItem` rows (status=COMPLETED), broken down by source identity, found exactly **four** sources for every per-product row in the entire database — no fifth, unaccounted-for source exists:

| Source (cashier / import identity) | Nature | Per-product SalesItem rows (DB-wide) |
|---|---|---|
| `cashier_batangas` | Demo seed script (`scripts/seed_sample_operations_data.py`) — ~90 days of simulated sales, run through the real POS service layer under an ordinary-looking branch cashier account | 3,065 |
| `cashier_lipa` | Same seed script, Lipa City | 3,206 |
| `alangilan_forecast_sample_bot` | Dedicated synthetic bot added for items #67/#68's forecast-coverage evaluation | 192 |
| `accrpt_cashier` | Test fixture for the "Accuracy Report Test Branch" (item #58's reproducibility test harness) — not a real operating branch | 60 |

**Zero per-product SalesItem rows in this database trace to any other source.** In particular, the `historical_import_batangas` / `historical_import_lipa` / `historical_import_alangilan` accounts — which hold the client's real, migrated historical sales workbooks — together account for exactly **3,444 completed transactions** (matching the Dean's own cited figure precisely: 1,695 at Batangas, 1,017 at Lipa, 732 at Alangilan, spanning Jan 2024–Sept 2026). Reading `apps/core/management/commands/import_branch_sales_history.py` confirms why, independent of the Dean's description: every one of these 3,444 transactions imports a **daily revenue-stream total** (Store Sales / Cafe AM Sales / Cafe PM Sales / Cafe Total Sales) as a single `SalesItem` row with **`product=None`** and a synthetic `custom_name` label such as `"Store Sales (Imported)"` — never a real `Product` foreign key. A direct query confirms all 3,444 of these rows have `product=None`; none are usable for product-level forecasting, exactly as the Dean's letter states, and this is a structural property of how the source workbooks were shaped (daily totals, not per-transaction line items), not a bug to fix.

A second, unrelated finding worth flagging on its own: the demo seed script's two cashier accounts (`cashier_batangas`, `cashier_lipa`) are **ordinary-looking branch cashier identities**, not one of the six dedicated synthetic accounts documented in item #43. They are excluded from nothing — not from analytics reports, and not from forecasting. If the client's real staff were to log real post-turnover sales under these same accounts (the natural thing to do, since no separate "real" cashier login exists per branch), those real rows would be structurally indistinguishable, by identity alone, from this script's simulated rows. In the current database this risk is latent rather than realized: there is exactly one cashier account per native branch, and every row under it falls inside the seed script's own rolling 90-day window (confirmed below) — but the moment real operational use begins, this stops being a safe assumption.

## The exact usable-real-record count for the representative products already evaluated in #67/#68

Querying the same three representative products #67/#68 used (Classic Cashew (Solo), Americano, Caramel Machiatto (Iced)), across all three branches:

| Branch | Product | SalesItem rows | Source |
|---|---|---:|---|
| Batangas City | Classic Cashew (Solo) | 91 | 100% `cashier_batangas` (seed script) |
| Batangas City | Americano | 26 | 100% `cashier_batangas` (seed script) |
| Batangas City | Caramel Machiatto (Iced) | 20 | 100% `cashier_batangas` (seed script) |
| Lipa City | Classic Cashew (Solo) | 80 | 100% `cashier_lipa` (seed script) |
| Lipa City | Americano | 21 | 100% `cashier_lipa` (seed script) |
| Lipa City | Caramel Machiatto (Iced) | 13 | 100% `cashier_lipa` (seed script) |
| Alangilan | Classic Cashew (Solo) | 91 | 100% `alangilan_forecast_sample_bot` (synthetic) |
| Alangilan | Americano | 60 | 100% `alangilan_forecast_sample_bot` (synthetic) |
| Alangilan | Caramel Machiatto (Iced) | 41 | 100% `alangilan_forecast_sample_bot` (synthetic) |

**Exact usable real-record count, per the Dean's request: 0.** Every one of these 9 branch/product series — the same ones #67/#68 ran its forecast-coverage evaluation against — is built entirely from simulated or synthetic rows in this database. None of the 3,444 real imported historical transactions can contribute, because they carry no product reference.

This is not a statement about the client's real-world operations — it is a statement about what this development database currently contains. The demo seed script's cashier accounts' rows span a rolling window of roughly Sept 13 – Dec 12, 2026 (confirmed by querying `completed_at` min/max per account), which overlaps the period since the Nov 5, 2026 turnover; this database has no separate account or marker that would let a genuinely real post-turnover sale be told apart from this script's simulated one if both existed side by side under the same cashier login.

## What this does and does not establish

**Establishes:**
- The forecasting pipeline itself applies no real/synthetic filter (a structural fact about the code, true regardless of which database it runs against).
- In this development database specifically, the real imported historical data (3,444 rows, matching the manuscript's own figure) is daily-total-only and structurally unusable for per-product forecasting — confirmed by direct inspection of the import script and the data, not assumed from the Dean's description.
- In this development database specifically, 100% of the per-product rows behind the #67/#68 representative-product evaluation are simulated or synthetic; the real usable count is exactly zero.
- A latent (not yet realized) provenance gap: the seed script's per-branch cashier accounts are not one of the tracked synthetic identities and are excluded from nothing, so real and simulated sales under the same login would be indistinguishable if both existed.

**Does not establish:**
- Anything about whether the client's *production* system (on PythonAnywhere, or wherever it is actually deployed and used) holds real per-product, per-transaction data today. That requires checking the live deployment directly, which is covered by the deferred item #72 and the separate utilization item #118 — not by this development-database audit.
- Whether a real KaHero per-transaction import (as opposed to the historical daily-totals backfill) has ever actually been run for Alangilan — this database shows `kahero_import_key` blank on every transaction, i.e. no KaHero import has populated this dev database at all.

## Recommended path forward (for item #131, manuscript)

Per the Dean's explicit instruction, the answer to an insufficient real per-product count is **not** to generate more synthetic data. Two honest options, consistent with that instruction:

1. If the client's production deployment (once checked under #72/#118) holds real per-transaction, per-product data — from native POS logs or an actual KaHero per-transaction export — that is the dataset that should back any product-level forecasting claim in the manuscript, and the evaluation in #127 should be re-run against it once available.
2. If it does not yet hold enough such data, the manuscript (#131) should state this limitation plainly: the forecasting feature has been validated functionally and mathematically (Holt-Winters implementation, accuracy metrics, baseline comparison — all independently confirmed as correct in items #55–#69), but accuracy claims against real-world demand cannot yet be substantiated, and a transition plan is to begin logging real per-product sales (via the native POS or a true KaHero per-transaction import) going forward so a real accuracy evaluation becomes possible after a sufficient real operating period.
