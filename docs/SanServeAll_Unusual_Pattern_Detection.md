# Unusual-Pattern Detection Methodology vs. Manuscript Wording (Revision #87)

## The mismatch

The manuscript describes SanServeAll's unusual-sales-pattern detection
as flagging a product when its sales fall more than **two standard
deviations outside a 30-day baseline**. The code does not do this.
`detect_unusual_patterns()` (`apps/forecasting/services.py`) instead
compares **yesterday's units sold for a product to that same
weekday's average over the last 4 weeks**, and flags it when the
deviation exceeds **±50%**. These are genuinely different statistical
methods, not just a wording difference, so (per tracker item #87) this
needed a decision: implement the manuscript's stated std-dev method, or
correct the manuscript to describe the as-built, weekday-matched rule.

The team's call (this revision), consistent with Revision #79's
replenishment-logic decision: **document the as-built method, not
change it.**

## Why the as-built, weekday-matched method is the better fit

- **A food-service business has a real weekly demand cycle** --
  weekday sales and weekend sales are not drawn from the same
  distribution. Comparing yesterday to a flat 30-day mean/standard
  deviation would blend quiet weekdays and busy weekends into one
  baseline, making an ordinary Tuesday look anomalous next to an
  average pulled up by Saturdays, and vice versa. Matching on the same
  weekday controls for this by construction -- it's a stronger, more
  relevant comparison than the manuscript's stated method, not a weaker
  one.
- **A standard-deviation-based rule is more fragile for a low-volume
  product.** With only a handful of same-weekday observations, a
  sample standard deviation can be tiny or zero, which either triggers
  spurious flags on the slightest change or (near zero) produces a
  threshold so tight that almost any change trips it. The as-built
  ±50%-of-baseline-average rule degrades more gracefully for a
  slow-moving item.
- **This exact function was just rewritten and performance-hardened**
  (capstone panel revision, Dr. Rowell M. Hernandez, 2026-11-27) to fix
  a documented ~3,000x slowdown at ~270,000 rows -- and the anomaly
  math itself was explicitly preserved "byte-for-byte unchanged" during
  that rewrite, verified against the pre-existing test suite.
  Reopening the core detection logic again immediately after that
  effort, to match a std-dev formula with no demonstrated accuracy
  advantage here, reintroduces real regression risk for no clear
  benefit.

## What the function actually does

```python
def detect_unusual_patterns(branch=None, weeks_of_history=4):
    ...
```

In words, for each product that sold at least once in the comparison
window:

1. Take yesterday's total units sold.
2. Look back over the last `weeks_of_history` (4) occurrences of
   **the same weekday** as yesterday (e.g. if yesterday was a
   Saturday, the last 4 Saturdays), and average their totals -- the
   `baseline_average`.
3. If every one of those same-weekday totals was zero (no real
   baseline to compare against), skip the product -- no false "100%
   deviation" from a baseline of zero.
4. Compute `deviation_pct = (yesterday_units - baseline_average) /
   baseline_average * 100`. If `abs(deviation_pct) > 50`, the product
   is flagged.

**Honest limitation, stated plainly rather than silently left out:**
there is no explicit minimum-observations floor beyond requiring at
least one non-zero same-weekday data point. A product with exactly one
qualifying same-weekday observation in the window can still be
flagged, with a baseline built from a single day rather than a genuine
4-week average. This is a real characteristic of the current rule, not
a bug introduced by this revision -- it's called out here so it's
documented rather than assumed away.

**What this flag means, and what it doesn't:** a flagged product is a
**signal for a human to review**, not a confirmed problem. The
function makes no claim about *why* the deviation happened -- a
genuine demand spike, a data-entry error, a stockout that suppressed
sales, or a one-off event (a holiday, a promotion) could all produce
the same flag. It narrows what a manager looks at; it does not replace
their judgment.

## Worked numeric example

A product's unit sales, where yesterday was a Saturday:

| Comparison day | Units sold |
| --- | --- |
| Saturday, 4 weeks ago | 40 |
| Saturday, 3 weeks ago | 45 |
| Saturday, 2 weeks ago | 38 |
| Saturday, 1 week ago | 42 |
| **Yesterday (Saturday)** | **70** |

```
baseline_average = (40 + 45 + 38 + 42) / 4 = 165 / 4 = 41.25
deviation_pct = (70 - 41.25) / 41.25 * 100 = 69.7%
```

Since `|69.7%| > 50%`, this product is flagged as an unusual pattern:
yesterday's 70 units were about 70% above the recent same-Saturday
average of 41.25 -- a real, meaningfully large deviation from this
product's own weekly rhythm, worth a manager's look, but not by itself
evidence of any particular cause.

## What changes, and what doesn't

- **No source code changed for this revision.** `detect_unusual_patterns()`
  and its existing tests (`TestDetectUnusualPatterns` in
  `apps/forecasting/tests/test_ai_dashboards.py`) are unchanged.
- **What needs to change is the manuscript's wording**, wherever it
  currently states "two standard deviations over 30 days," to instead
  describe the as-built, same-weekday-matched ±50%-deviation rule
  above: the monitored variable (daily units sold per product), the
  comparison window (same weekday, trailing 4 weeks), the threshold
  (±50% of the weekday baseline average), the zero-baseline skip, the
  single-observation limitation, and the explicit "a flag is a signal
  for review, not a confirmed problem" framing.
