# Table B-9 Test Coverage Correction (Revision #77)

## The mismatch

Table B-9 (Inventory Risk Validation) reports 6 sample cases as the
evidence for the rule-based risk classifier's correctness. The actual
automated test suite covers substantially more ground than 6 samples,
and does so as a maintained, re-runnable regression suite rather than a
one-time manual sample set.

## What's actually covered

`apps/forecasting/tests/test_risk_and_insights.py` includes, among
others:

- **`TestRuleBasedLabel`** -- every boundary of the risk rule itself:
  zero stock (always HIGH regardless of demand), no measurable demand
  (always LOW regardless of stock), few days of stock left (HIGH),
  medium days left (MEDIUM), many days left (LOW).
- **`TestClassifyInventoryRows`** -- an empty queryset (no crash, empty
  result), a single row processed directly, an out-of-stock item
  correctly classified HIGH, a material with a real (non-integer)
  decimal consumption value (no crash), and the explicit
  zero-demand -> `days_of_stock_left=None` case (no division attempted).
- **`TestComputeAverageDailyDemand`** -- demand computed correctly (and
  distinctly) for finished goods (sales-based), materials
  (production-consumption-based) and packaging (packaging- and
  production-consumption-based), including the zero-usage and
  zero-sales edge cases for each.
- **`TestInventoryRiskScoreDisplayQuantity`** -- a negative inventory
  snapshot displays as zero rather than a confusing negative number,
  while a genuinely positive snapshot displays its real value.
- **`TestRunRiskClassificationForAllInventory`** -- a full run across
  all inventory rows, an empty-inventory no-op case, and correct
  exclusion of discontinued products.

This is both broader (covers the demand-computation and
end-to-end classification paths, not just the labeling rule in
isolation) and more precise (each case is a named, independently
re-runnable assertion, not a hand-compiled sample table) than the 6
samples Table B-9 currently cites.

## Recommended change

Relabel Table B-9 as automated rule-conformance testing and cite
`apps/forecasting/tests/test_risk_and_insights.py` (the classes listed
above) as its evidence, in place of the 6 manually-compiled samples.
No source code or test changed for this revision -- the existing suite
already exceeds what Table B-9 asks for; only the manuscript's citation
needs updating.
