# Tracker item #102 — Objective 2: Inventory Accuracy (stock count tooling)

## Scope of this document

Item #102 itself — "conduct an actual physical stock count for representative products/ingredients/packaging per branch and compare to system balances" — is a real-world field task: someone has to physically count stock at each branch. That can't be done from this codebase. What this document covers is the supporting tooling built so that field task has something to actually use: a way to export a count sheet, and a way to record the results and see the variance once the count is done. It does not claim the count itself has happened.

## What was found before building

- `backend/apps/inventory/management/commands/reconcile_inventory.py` already exists, but checks something different: whether `Inventory.quantity_on_hand` matches the sum of its own `InventoryTransaction` ledger entries — an internal bookkeeping consistency check, not a comparison against a real physical count.
- No model, admin screen, or command anywhere in the codebase supported recording a physical count or comparing it to the system's balance.

## What was built

Two new management commands, following the same CLI-report convention already used by `reconcile_inventory` and the forecasting app's nightly-job commands:

1. **`export_stock_count_sheet`** (`backend/apps/inventory/management/commands/export_stock_count_sheet.py`) — exports a CSV with one row per `Inventory` record (optionally filtered to one branch with `--branch <code>`): `Branch, Product, Product Type, Unit, System Quantity On Hand, Physical Count, Notes`. The last two columns are left blank for someone to fill in while counting stock at a branch.
2. **`record_stock_count --input <filled-csv>`** (`backend/apps/inventory/management/commands/record_stock_count.py`) — reads the filled-in sheet back and compares each physical count to the *current* system balance (looked up fresh at the time the command runs, not the sheet's own now-possibly-stale snapshot — real sales/restocks can happen in the time between exporting the sheet and finishing a count). Reports every discrepancy in the same style `reconcile_inventory` already uses, exits with status 1 if any are found. Rows left blank in "Physical Count" are skipped (not counted as zero), since a count sheet covering every product isn't necessarily filled in all at once for "representative" items per the tracker's own wording.

## Real end-to-end verification against the dev database

Ran both commands for real against `backend/db.sqlite3` (not just under mocked tests):

```
$ python3 manage.py export_stock_count_sheet --branch BATANGAS --output /tmp/smoke_sheet.csv
Wrote 113 row(s) to /tmp/smoke_sheet.csv.
```

Filled in 2 of the 113 real rows (one matching exactly, one with a real −5 discrepancy introduced), then:

```
$ python3 manage.py record_stock_count --input /tmp/smoke_sheet_filled.csv
111 row(s) had no Physical Count -- skipped.
Stock count reconciliation: 1 discrepancy(ies) found:
  - Almond (7in Square) @ Batangas City: system balance is 15.000, physical count is 10.0 (difference: -5.0)
```
(exit code 1)

Full output: `docs/evidence/stock_count_tooling_102/real_smoke_test_output.txt`. Sample exported sheet (first 5 rows, real data): `docs/evidence/stock_count_tooling_102/sample_exported_sheet_head.csv`.

## Test evidence

9 new tests in `backend/apps/inventory/tests/test_stock_count_commands.py`:
- Export: writes one row per `Inventory` record with blank count columns, `--branch` filters correctly, an unknown branch code raises a clear error.
- Record: matches report no discrepancy; a real discrepancy against the *current* (not stale) system balance is correctly reported; blank Physical Count rows are skipped, not treated as zero; a row with no matching current `Inventory` record is reported, not crashed; a missing input file and a non-numeric Physical Count both raise clear errors instead of a traceback.

`black --check` and `flake8`: clean. Full project suite: **1,505/1,505 passed** (up from 1,496).

## What this document does and does not establish

**Establishes:** the system now has working, tested tooling to export a count sheet from real current balances and to record a real physical count's variance against the system — ready to use once someone actually performs a count.

**Does not establish:** that any physical stock count has been performed at any branch. Item #102 remains open until that real, in-person count happens and its results are run through `record_stock_count` for real branches/products.
