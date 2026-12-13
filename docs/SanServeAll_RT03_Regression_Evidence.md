# Regression Testing — RT-03 Retest Evidence (Table 4-7, Item #107)

**Adviser's ask (item #107, `[SYSTEM]`):** "Demonstrate the correction for
RT-03, where the dashboard showed ₱500 revenue for a discounted
transaction charged at ₱400. Verify that revenue, discount and VAT
computations remain consistent across receipts and reports."

## The original defect and its fix

Confirmed via `git log` (PR #58/#59, merged 2026-10-13, commit
`ca1bf66`): `get_sales_summary`, `get_weekly_sales_trend`,
`get_weekly_sales_trend_by_branch`, and `get_branch_performance` all
summed `SalesItem(quantity * unit_price)` — the pre-discount subtotal —
instead of each transaction's discount-aware `grand_total`, overstating
revenue by the full discount amount on any whole-order-discounted sale.
The commit message itself cites the exact RT-03 numbers: "a Php500
subtotal / 20% discount / Php400 actually-collected sale showed as
Php500 on the dashboard."

That fix already has thorough **unit-level** coverage in
`apps/analytics/tests/test_analytics_module.py` — each of the four
affected functions has its own
`test_revenue_reflects_transaction_wide_discount` test, built directly
against the ORM.

## What was still missing, and what this pass adds

No existing test took **one real transaction** through the actual POS
checkout flow and then confirmed that the *same* transaction's figure
agrees across every surface a person could look at it on: the printed
receipt, the Sales Analytics Dashboard, and the Reports Hub (including
its Excel export). That end-to-end agreement is the literal RT-03
scenario — not "does this one function compute the right number in
isolation," but "do the dashboard, the receipt and the reports ever
disagree about the same sale."

`backend/apps/analytics/tests/test_rt03_cross_surface_consistency.py`
(new, this pass) reproduces RT-03's own numbers almost exactly — a
₱500.00 item, a 20% transaction-wide discount, landing on ₱400.00 — via
`pos.services.add_catalog_item` → `apply_transaction_discount` →
`complete_sale_payment`, the same service calls the real POS screens
use, then checks:

| Test | Surface checked | Result |
|---|---|---|
| `test_the_transaction_itself_landed_on_the_discounted_total` | The transaction model itself | `total_amount` = ₱500.00, `grand_total` = ₱400.00 |
| `test_receipt_shows_the_discounted_total_not_the_subtotal` | `pos:receipt` (the actual receipt page a cashier hands over) | Shows ₱400.00; the original ₱500.00 figure does not reappear |
| `test_sales_analytics_dashboard_shows_the_discounted_total` | `get_sales_summary` + `analytics:sales_dashboard` | ₱400.00 |
| `test_reports_hub_shows_the_same_discounted_total_as_the_dashboard` | `analytics:reports_hub` | ₱400.00, and explicitly asserted equal to the dashboard's own figure |
| `test_reports_hub_excel_export_also_matches` | `analytics:reports_hub_export` (the downloadable Excel report, Table 4-10) | ₱400.00 present, ₱500.00 absent, in the actual exported workbook |

All 5 pass. `black`/`flake8` clean. No application code was changed —
the fix already existed and was already unit-tested; this pass only
adds the cross-surface, end-to-end regression evidence and documents it.
