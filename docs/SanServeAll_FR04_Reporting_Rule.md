# FR-04 Central Reporting: The COMPLETED-Only Rule (Revision #30)

## The rule

Every reporting function in `apps/analytics/services.py` --
`get_sales_summary`, `get_sales_summary_with_toggles`, the branch/
product performance breakdowns, the resource-consumption report, and
every other revenue/count aggregation in the module -- filters
consistently on `SalesTransaction.Status.COMPLETED` (and, where it
joins through a transaction, `transaction__status=COMPLETED`). A
repo-wide check of the module confirms every `SalesTransaction`-based
query in it applies this same filter; there is no reporting function
that accidentally includes DRAFT, CANCELLED, or any other non-finalized
transaction in a revenue or count figure.

This matters because a DRAFT transaction (an order a cashier has
started but not yet taken payment for) carries real `SalesItem` rows
with real prices -- without the COMPLETED filter, an in-progress order
at the register would inflate a report's numbers before the customer
has actually paid.

## Shared FKs across native-POS and KaHero rows

`SalesTransaction.branch` and `.product` (via `SalesItem`) are the same
foreign keys regardless of whether the row originated from a live POS
sale or a KaHero-imported batch (`kahero_import_key` just marks which
rows came from an import, it doesn't change what they join against).
This means every reporting function above already reports uniformly
across both native-POS and KaHero-imported branches without any
per-source branching logic -- a report run for "all branches" or for
Alangilan (the KaHero-imported branch) uses the exact same code path.

## Manuscript correction

Table 3-2 should state this rule explicitly: all central reporting is
scoped to `status=COMPLETED` transactions only, and native-POS vs.
KaHero-imported data is reported through the identical schema and
query path, not merged or reconciled after the fact. No source code
changed.
