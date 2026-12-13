# Forecast Rounding/Clamping Asymmetry (Revision #60)

## The question

Revision #60 (Negative and Fractional Forecasts) flagged that it was
unclear whether forecast output is rounded, floored, or clamped to
non-negative values, and specifically asked which adjustment applies
where. The honest answer is: it depends on whether you're looking at
the production forecast path or the accuracy-evaluation path, and they
are deliberately *not* the same.

## Production path: rounded to 2 decimals, then clamped to >= 0

`apps/forecasting/ml/forecast_model.py::generate_forecast` (the path
used by the nightly `run_forecast_job` and any manual forecast
generation):

```python
predicted_values = [round(float(v), 2) for v in holt_winters.forecast(fit_result, steps)]
# Holt-Winters can occasionally predict negative demand on a
# noisy/short series, which is meaningless for physical unit
# sales -- clamped to zero rather than reported as-is.
predicted_values = [max(0.0, v) for v in predicted_values]
```

Rounding happens first (to 2 decimal places -- fractional quantities
are kept, never floored to a whole unit, since a forecast of "2.4 cups/day"
is more informative than silently truncating to 2), then the clamp to
`>= 0.0` is applied. A worked example: a noisy short series could
produce a raw Holt-Winters output of `-0.3217`; this becomes `-0.32`
after rounding, then `0.0` after the clamp. The stored/displayed
`Forecast.predicted_quantity` is always this final, clamped, rounded
value.

## Evaluation path: raw, unrounded, unclamped

`apps/forecasting/ml/forecast_model.py::_compute_holdout_errors` (via
`_mae_and_nmae`), used for every MAE/NMAE accuracy figure (Forecast.mae,
nmae, naive_mae, naive_nmae, and the `generate_accuracy_report` tool
from Revision #58):

```python
predicted = np.array(holt_winters.forecast(fit_result, holdout_days))
mae, nmae = _mae_and_nmae(predicted, actual)
```

`holt_winters.forecast()`'s raw return value is used directly -- no
`round()`, no `max(0.0, ...)` clamp. Continuing the example above, if
the actual holdout value for that day was `0.0`, the evaluation path's
absolute error for that point is `abs(-0.3217 - 0.0) = 0.3217` (using
the raw, more-negative number), while a hypothetical "production-style"
evaluation would have used the clamped `0.0` and scored a perfect `0.0`
error for that point instead.

## Why this is deliberate, not a bug

Evaluating on the raw, unadjusted model output measures Holt-Winters'
actual statistical accuracy -- clamping before scoring would let a
model that systematically predicts small negative numbers look
artificially better than it really is, because every negative
miss would be rounded away to a "perfect" zero. The clamp exists purely
so the production-facing number shown to a cashier or Commissary Staff
member ("Predicted demand: 0 units") is physically meaningful, not to
flatter the accuracy metric. In short: **evaluate honestly, display
sensibly** -- these are two different jobs for the same raw forecast,
and conflating them would make the reported accuracy look better than
the system actually performs in production.

No source code changed; this is a documentation clarification only.
