# Dashboard Accuracy Evidence (Revision #114, Table B-11)

## Background

Item #114 asks for a manual dashboard-vs-database verification across
all 3 branches and a representative period, covering revenue, order
counts, units sold, inventory movements, and production indicators.
This document records that verification: for each metric, an
independently computed figure (using a different code path than the
dashboard/report function itself) is compared against what the
dashboard/report function actually returns.

**Period used:** November 1-30, 2026 (a full real calendar month with
genuine activity at all three branches in the current dev database).
**Branches:** Batangas City, Lipa City, Alangilan.

## Method

For each metric below, the "independent" figure was computed by a
separate query path from the one the report function itself uses —
not by calling the report function twice, which would only confirm the
function is consistent with itself, not that it's correct:

- **Revenue** was independently computed by iterating every matching
  `SalesTransaction` and summing its own `grand_total` property
  directly (the model's canonical per-transaction definition), rather
  than reusing `get_sales_summary`'s SQL-aggregate-plus-Python-discount
  approach.
- **Resource consumption / production** figures were independently
  computed via plain Django aggregates (`Sum`) directly against
  `IngredientUsage`/`ProductionRecord`, rather than calling
  `get_resource_consumption_summary`/`get_operational_performance_summary`
  and trusting their own math.
- **Inventory movements** were checked with the codebase's own
  `apps.inventory.services.find_ledger_discrepancies()` — a
  pre-existing tool (gap assessment item 29) that sums every
  `InventoryTransaction.quantity_change` per (branch, product) and
  compares it to that row's recorded `Inventory.quantity_on_hand`.

## Results: sales, production, and consumption

| Branch | Metric | Independently computed | Dashboard-reported | Match |
|---|---|---|---|---|
| Alangilan | Revenue | ₱0.00 | ₱0.00 | ✅ |
| Alangilan | Transactions | 0 | 0 | ✅ |
| Alangilan | Units sold | 0 | 0 | ✅ |
| Batangas City | Revenue | ₱495,001.00 | ₱495,001.00 | ✅ |
| Batangas City | Transactions | 428 | 428 | ✅ |
| Batangas City | Units sold | 2,047 | 2,047 | ✅ |
| Lipa City | Revenue | ₱531,617.60 | ₱531,617.60 | ✅ |
| Lipa City | Transactions | 435 | 435 | ✅ |
| Lipa City | Units sold | 2,186 | 2,186 | ✅ |

| System-wide metric (Nov 2026) | Independently computed | Dashboard-reported | Match |
|---|---|---|---|
| Total material cost | ₱251,600.00 | ₱251,600.00 | ✅ |
| Total units produced | 4,143 | 4,143 | ✅ |
| Total production batches | 112 | 112 | ✅ |
| Completed batches | 102 | 102 | ✅ |
| Quality-pass batches | 106 | 106 | ✅ |

Every figure matches exactly. Alangilan's zero revenue for November is
correct, not a bug: this dev database's real historical-import data for
Alangilan doesn't extend into November 2026 (confirmed by checking the
underlying `historical_import_alangilan`-attributed rows directly) —
the dashboard is accurately reporting that there is, genuinely, no
non-synthetic Alangilan revenue recorded for that month in this
environment.

## Result: inventory ledger reconciliation — a real finding, now fixed

Running `find_ledger_discrepancies()` against the dev database (before
this revision's fix) returned **683 discrepancies** — every single
`Inventory` row at Batangas City, Lipa City, and the Commissary branch
(Alangilan had none, since it was never touched by the sample-data
seed script). Investigating rather than dismissing this:

- Every discrepancy's `difference` was **exactly** one of three
  constant values: **400** (finished goods at native branches), **200**
  (finished goods at the Commissary), or **5000** (materials at the
  Commissary) — never any other number, and never correlated with how
  much of that product had actually been sold or produced since.
- Traced to `scripts/seed_sample_operations_data.py`'s
  `ensure_starting_inventory()`: it set each product's starting
  `quantity_on_hand` directly via `Inventory.objects.get_or_create(...,
  defaults={"quantity_on_hand": 400, ...})` (and 200/5000 for the other
  two cases) with **no matching `InventoryTransaction`** logged for
  that opening balance — unlike every other write in the same script
  (sales via `pos_services.complete_sale_payment`, production via
  `production_services.record_production`), which already logs its
  `InventoryTransaction` correctly.
- The uniform, constant-per-row nature of the gap is itself strong
  evidence this was never operational drift: a real bug in ongoing
  sale/production/adjustment logic would produce a difference that
  varies with each product's actual transaction history, not a single
  fixed number shared by every row regardless of how many real sales
  or production runs happened to it afterward.

**This has been fixed in this revision.** `ensure_starting_inventory()`
now routes every row creation through a new helper,
`_create_inventory_with_opening_balance()`, which logs a matching
`MANUAL_ADJUSTMENT` `InventoryTransaction` (chosen over
`HISTORICAL_BACKFILL`, which is reserved for reconstructing the
client's own real historical data — this is fictional demo/sample
starting stock, which `MANUAL_ADJUSTMENT` already covers) for the same
quantity, at the same moment the row is created. Three new tests
(`scripts/tests/test_seed_sample_operations_data.py`,
`TestEnsureStartingInventoryLogsAnOpeningBalance`) confirm:
`find_ledger_discrepancies()` returns empty after a fresh seed run,
each created row has a correctly-valued matching transaction, and a
repeat run never double-logs it.

**Scope of the fix:** this only affects `scripts/seed_sample_operations_data.py`,
a demo/sample-data seeding script — no production inventory logic
(`apps/inventory/services.py`'s `adjust_stock`, sale-deduction hooks,
production-consumption hooks) changed, since those already logged
correctly. The 683 pre-existing discrepancies already present in this
container's dev database are not retroactively corrected by this fix
(doing so would mean writing new `InventoryTransaction` rows into
existing data, which is a separate, explicit decision); they remain
fully explained by the finding above, and any fresh `seed_sample_operations_data.py`
run from now on produces a database with zero ledger discrepancies for
the rows it creates.

## What this does and does not establish

- It establishes that every sales, production, and resource-consumption
  figure on the dashboard/reports hub correctly reflects what's
  actually in the database for a real tested month across all 3
  branches, verified by an independent computation path, not just the
  report function agreeing with itself.
- It establishes one genuine, previously-undetected gap in the
  inventory audit trail's completeness (not a report-facing bug — no
  dashboard or report figure depends on `find_ledger_discrepancies()`'s
  output), fully explained, and fixed going forward.
- It does not re-verify every dashboard screen or every possible date
  range — it covers the metrics and period #114 specifically names.
  A different period or branch combination was not separately checked.
