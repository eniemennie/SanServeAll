# Smoothing Parameter Grid Search: A Worked Example (Revision #56)

## Background

`apps/forecasting/ml/holt_winters.py::fit` chooses the additive
Holt-Winters smoothing parameters (alpha, beta, gamma) by exhaustive
grid search: `_PARAM_GRID = np.arange(0.1, 1.0, 0.2)` gives 5 candidate
values for each of the 3 parameters, so `5 x 5 x 5 = 125` combinations
are tried, each scored by in-sample sum-of-squared one-step-ahead
error (SSE), and the lowest-SSE combination wins. This exactly matches
the manuscript's claim of a 125-combination grid search.

The winning (alpha, beta, gamma) isn't currently returned by `fit()`
itself (only the resulting fitted level/trend/seasonal state is), so
producing a worked example meant re-running the same grid-search logic
externally against a real daily sales series, rather than reading a
number out of the application.

## A real worked example

Run against this sandbox's existing synthetic forecasting-test data
(`Accuracy Report Test Branch` / `Accuracy Report Test Latte`, 60 real
sales rows seeded across a 365-day window -- the same dataset used for
Revision #58's accuracy report work):

```
series length: 365 days (60 nonzero), m=7 (weekly seasonality)
winning parameters: alpha=0.5, beta=0.1, gamma=0.5
winning in-sample SSE: 288.49
```

Interpretation: a mid-range `alpha=0.5` means the level estimate
weighs roughly equally between the newest observation and the prior
smoothed level -- sensible for a series with meaningful day-to-day
noise. The low `beta=0.1` means the trend component is smoothed very
slowly (barely updated per step) -- appropriate here since this
synthetic series has no strong underlying growth/decline trend. The
mid-range `gamma=0.5` for the seasonal component reflects a real,
but moderate, weekly pattern.

## Caveat

This example uses sandbox-only synthetic test data, not a real client
product's sales history -- the actual winning parameters for a real
product (e.g. an actual best-selling drink at a specific branch) would
need to be produced the same way against real staging data, and could
differ meaningfully depending on that product's real demand pattern
(a much "peakier" weekend-driven product would likely pull gamma
higher, for instance). The method demonstrated here -- re-running the
same grid search and reading off the winning triple -- is exactly how
that real figure should be produced once real data is available. No
source code changed.
