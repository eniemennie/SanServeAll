# Days of Stock Remaining: Formula and Demand Window (Revision #75)

## The formula

`apps/forecasting/ml/risk_classifier.py`:

```
days_of_stock_left = quantity_on_hand / avg_daily_demand
```

Both sides use the product's own native unit of measure -- there is no
cross-unit conversion or mixing (a packaging material counted in
pieces is never divided by a demand figure computed in, say, liters).

## The demand window

`compute_average_daily_demand(branch, product, days_history=30)`
defaults to a 30-day trailing window, with the actual data source
depending on the product's type:

- **Finished goods**: summed from `SalesItem` quantities on
  `COMPLETED` transactions over the window.
- **Raw materials**: summed from `IngredientUsage.quantity_used`
  (actual production consumption -- see
  `docs/SanServeAll_Material_Demand_Source.md`, Revision #78).
- **Packaging**: summed from `InventoryTransaction` rows of type
  `PACKAGING_CONSUMPTION` and `PRODUCTION_CONSUMPTION`.

The result is `total_consumed_over_window / 30`.

## Edge cases (already handled, confirmed by tests)

- **Zero demand** (`avg_daily_demand == 0`): `days_of_stock_left` is
  explicitly set to `None` rather than attempting a division -- no
  div-by-zero path exists. The risk rule then classifies this as LOW
  risk regardless of stock level (there's nothing moving, so there's no
  stockout risk to flag).
- **Zero stock** (`quantity_on_hand == 0`, with nonzero demand): always
  HIGH risk, checked before the days-remaining calculation, so a
  stocked-out item is never masked by whatever its demand-based score
  would otherwise be.

## Manuscript correction

Document the formula and the 30-day window explicitly, noting the
per-product-type demand source difference (finished goods vs. materials
vs. packaging) and the two zero-value edge cases above. No source code
changed.
