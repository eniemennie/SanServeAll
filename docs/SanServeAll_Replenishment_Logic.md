# Replenishment Recommendation Logic vs. Forecast Wording (Revision #79)

## The mismatch

The manuscript's wording implies that SanServeAll's restocking
recommendations are driven by the Holt-Winters demand forecast. The
code does not do this, and the decision to keep the two separate was
deliberate, not an oversight: `calculate_recommended_reorder_quantity`
(`apps/forecasting/services.py`) explicitly runs on
`InventoryRiskScore.avg_daily_demand` -- a 30-day trailing **actual
sales/consumption** average (see `ml/risk_classifier.py`) -- never on
`Forecast.predicted_quantity`, the Holt-Winters model's own output
(shown separately on the Forecasting Dashboard). The function's own
docstring and the module code are explicit that this is intentional:
a reorder suggestion should reflect what has actually been selling,
not a short-horizon statistical prediction that can be noisy for a
slow-moving or newly-launched product.

Per the adviser's note (tracker item #79), this needed a decision:
either change the code so the forecast actually feeds the
recommendation, or correct the manuscript wording to describe what the
system really does and show it is defensible. The team's call (this
revision) is the second: **document the as-built logic, not change
it.**

## Why the decoupling is the right design, not a gap

- Decoupling reorder math from the forecast is a standard,
  well-established inventory-planning pattern. Reorder-point and
  safety-stock formulas commonly use trailing consumption rates
  precisely *because* they shouldn't swing on a short-horizon
  statistical prediction that can be wrong, especially for a
  low-volume or recently-launched product where Holt-Winters has
  little history to work with (see
  `apps/forecasting/ml/data_prep.has_sufficient_history`'s own 14-day/
  3-non-zero-day floor -- many real menu items at many branches never
  clear that bar).
- Changing the recommendation to consume the forecast this late would
  be a real behavior change to a function that already drives live
  restocking alerts Owners/Admins act on (`get_critical_alerts`,
  the Decision Support "Critical: Restock Needed" cards, and the
  Resource Management dashboard) -- a materially bigger, riskier change
  than correcting a wording mismatch, for no proven accuracy benefit
  (a forecast with no sufficient history, or a high NMAE per Revision
  #63, would make the recommendation less reliable, not more).
- The UI is already explicit about this separation: the Forecasting
  Dashboard's forecast figures and the Decision Support / Resource
  Management pages' reorder recommendations are presented as separate
  features (`templates/forecasting/decision_support.html`,
  `resource_management_dashboard.html`), so a reader of the live
  system would not be misled -- only the manuscript's wording needs
  correcting to match.

## What the formula actually does

```python
def calculate_recommended_reorder_quantity(avg_daily_demand, quantity_on_hand, target_days=14):
    if avg_daily_demand <= 0:
        return 0
    needed = (avg_daily_demand * target_days) - quantity_on_hand
    return max(0, round(needed))
```

In words: order enough to cover `target_days` (14, by default) of
recent average daily demand, net of what's already on hand, floored at
zero (never recommends a negative/"de-stocking" order). `avg_daily_demand`
is computed by `compute_average_daily_demand` as a 30-day trailing
average of what actually left inventory at that branch for that
product -- POS sales for finished goods, `IngredientUsage` for raw
materials consumed in production, and the sum of packaging/production
consumption transactions for packaging materials (each product type
reads from the data source that actually reflects how it leaves
inventory; see that function's own docstring for why the raw-material
and packaging code paths exist).

The recommendation is only surfaced for items the risk classifier
(`rule_based_label`, same file) has already flagged `HIGH` risk --
either zero stock on hand, or fewer days of stock remaining than
`SystemConfiguration.high_risk_days_threshold` (default 3 days).
Medium/low-risk items receive no reorder recommendation at all, by
design -- this is a restocking *alert*, not a general inventory
planning report.

## Worked numeric example

A branch's espresso beans:

| Input | Value |
| --- | --- |
| 30-day trailing sales total | 210 units |
| `avg_daily_demand` (210 / 30) | 7.0 units/day |
| `quantity_on_hand` | 12 units |
| `days_of_stock_left` (12 / 7.0) | 1.71 days |
| `high_risk_days_threshold` (default) | 3 days |

Since 1.71 days < 3 days, `rule_based_label` classifies this item
**HIGH risk** and it is surfaced on the Decision Support page.

`calculate_recommended_reorder_quantity(7.0, 12, target_days=14)`:

```
needed = (7.0 * 14) - 12
       = 98 - 12
       = 86
recommended_reorder_quantity = max(0, round(86)) = 86 units
```

The system recommends ordering **86 units** -- enough, at the recent
trailing demand rate, to cover 14 days of consumption on top of the 12
already on hand. Nowhere in this calculation does the Holt-Winters
7-day forecast (`Forecast.predicted_quantity`) appear; it is computed,
stored, and displayed entirely separately on the Forecasting Dashboard
for the same branch/product.

## What changes, and what doesn't

- **No source code changed for this revision.** `calculate_recommended_reorder_quantity`,
  `rule_based_label`, and `compute_average_daily_demand` are unchanged
  and already covered by existing tests
  (`apps/forecasting/tests/test_ai_dashboards.py`,
  `apps/forecasting/tests/test_forecasting_core.py`).
- **What needs to change is the manuscript's wording**, wherever it
  currently implies the forecast drives the replenishment
  recommendation, to instead describe the as-built, trailing-demand +
  risk-classification logic above, and to state the design rationale
  (noisy short-horizon forecasts vs. stable trailing consumption) as a
  deliberate choice rather than a limitation.
