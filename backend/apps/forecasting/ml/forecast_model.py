"""
Holt-Winters Exponential Smoothing time-series forecasting (Row 10.2).
Replaces the earlier ARIMA(1,1,1) model -- see below for why.

Uses a hand-written additive Holt-Winters implementation
(apps.forecasting.ml.holt_winters) rather than
statsmodels.tsa.holtwinters.ExponentialSmoothing. The algorithm is the
same; what changed is the dependency footprint. statsmodels pulls in
scipy purely to run its parameter optimizer, and on PythonAnywhere's free
tier that's ~168MB of a 512MB total disk quota for one function call --
see apps/forecasting/ml/holt_winters.py's module docstring for the full
reasoning and what's different about how the smoothing parameters get
chosen.

Why Holt-Winters over ARIMA: the cafe's own daily sales genuinely show
weekly seasonality (weekend spikes -- see the Weekly Demand Pattern
chart on the Demand Forecasting screen, which plots exactly this).
ARIMA(1,1,1) never explicitly modeled that weekly cycle; Holt-Winters'
seasonal component does, directly.

Additive (not multiplicative) trend and seasonal components: real sales
data includes genuine zero-sales days, and multiplicative decomposition
divides by the seasonal/trend level, which is undefined (or requires
special-casing) at zero. Additive has no such restriction.
"""

import numpy as np

from apps.forecasting.ml import holt_winters
from apps.forecasting.ml.data_prep import has_sufficient_history

# Weekly seasonality (7-day cycle), matching the cafe's own observed
# demand pattern. Additive trend + seasonal, no damping -- a reasonable
# general-purpose default for daily retail sales without hand-tuning per
# product, same spirit as the ARIMA(1,1,1) default it replaces.
SEASONAL_PERIODS = 7

# Holt-Winters' seasonal component needs at least 2 full seasonal cycles
# to estimate reliably -- below this, the fit either isn't meaningful or
# can't be computed at all (holt_winters.fit needs 2*m points just for
# its initialization step). has_sufficient_history's own 14-day floor
# already happens to satisfy this (2 x 7), which is convenient but not a
# coincidence worth relying on if SEASONAL_PERIODS ever changes -- this
# constant exists so the two stay connected on purpose, not by accident.
MINIMUM_SEASONAL_CYCLES = 2


def _naive_forecast(series, steps):
    """Fallback when there isn't enough history to fit Holt-Winters
    meaningfully -- the average of the last 14 days (or however much
    history exists), repeated forward. Simple, honest, and clearly
    labeled as such rather than dressing up a low-confidence guess as a
    real model result."""
    recent_window = series.tail(min(14, len(series)))
    average = float(recent_window.mean()) if len(recent_window) else 0.0
    return [round(average, 2)] * steps


def _has_enough_for_seasonal_fit(series):
    """Holt-Winters with a 7-day seasonal period needs at least
    MINIMUM_SEASONAL_CYCLES x SEASONAL_PERIODS real data points to
    estimate the seasonal component at all -- fitting on less either
    fails outright or silently produces a degenerate seasonal estimate.
    Checked explicitly here rather than letting the fit fail
    unpredictably."""
    return len(series) >= MINIMUM_SEASONAL_CYCLES * SEASONAL_PERIODS


def _fit_holtwinters(series):
    values = series.to_numpy(dtype=float)
    return holt_winters.fit(values, m=SEASONAL_PERIODS)


def _compute_holdout_errors(series, holdout_days=7):
    """Fits on all but the last `holdout_days`, forecasts that many steps
    ahead, and compares against what actually happened -- a genuine
    accuracy check against real held-out data, not a number invented
    after the fact.

    Returns {"mae": float | None, "nmae": float | None}. NMAE (Normalized
    MAE = MAE / mean actual demand over the holdout window) is what the
    adviser's final review (Revision #66) asked for alongside raw MAE: a
    scale-free error that's actually comparable across products with very
    different demand levels, which a raw MAE in units is not (an MAE of
    1.9 units/day means something very different for a product selling
    50/day than for one selling 3/day).

    NMAE is explicitly None when mean actual demand over the holdout
    window is 0 -- dividing by zero demand would either crash or produce
    a meaningless/infinite ratio, so "undefined" is reported honestly
    rather than silently substituting a number. This is also why NMAE is
    used here instead of MAPE: MAPE divides every individual day by that
    day's own actual value, so a single zero-demand day inside the window
    (not just an all-zero window) already makes it undefined; NMAE only
    needs the *mean* over the window to be nonzero.

    Returns {"mae": None, "nmae": None} when there isn't enough history
    to hold anything out without starving the fit -- an honest "we don't
    know yet" rather than a fabricated score.
    """
    if len(series) < holdout_days * 3:
        return {"mae": None, "nmae": None}

    train = series.iloc[:-holdout_days]
    actual_holdout = series.iloc[-holdout_days:]

    if not has_sufficient_history(train) or not _has_enough_for_seasonal_fit(train):
        return {"mae": None, "nmae": None}

    try:
        fit_result = _fit_holtwinters(train)
        predicted = np.array(holt_winters.forecast(fit_result, holdout_days))
        actual = actual_holdout.to_numpy(dtype=float)
        mae = float(np.mean(np.abs(predicted - actual)))

        mean_actual_demand = float(np.mean(actual))
        nmae = round(mae / mean_actual_demand, 4) if mean_actual_demand > 0 else None

        return {"mae": round(mae, 2), "nmae": nmae}
    except Exception:
        # A holdout-validation failure shouldn't block the real forecast
        # from being generated -- it just means we report no error
        # metrics for it.
        return {"mae": None, "nmae": None}


def generate_forecast(series, steps=7):
    """Produces `steps` days of forecasted demand from a daily sales
    series (see data_prep.build_daily_sales_series).

    Returns a dict: {"predicted_values": [...], "model_used": str,
    "mae": float | None, "nmae": float | None}. NMAE (Normalized MAE,
    Revision #66) is MAE divided by mean actual demand over the holdout
    window -- see _compute_holdout_errors for why it's reported this way
    and when it's None. Falls back to a naive average when there isn't
    enough history for Holt-Winters to fit meaningfully (either the
    general data-sufficiency floor, or specifically not enough for the
    seasonal component), rather than forcing a sophisticated-looking
    model onto data that can't support one.
    """
    if not has_sufficient_history(series) or not _has_enough_for_seasonal_fit(series):
        return {
            "predicted_values": _naive_forecast(series, steps),
            "model_used": "NAIVE_AVERAGE",
            "mae": None,
            "nmae": None,
        }

    errors = _compute_holdout_errors(series)
    mae = errors["mae"]
    nmae = errors["nmae"]

    try:
        fit_result = _fit_holtwinters(series)
        predicted_values = [round(float(v), 2) for v in holt_winters.forecast(fit_result, steps)]
        # Holt-Winters can occasionally predict negative demand on a
        # noisy/short series, which is meaningless for physical unit
        # sales -- clamped to zero rather than reported as-is.
        predicted_values = [max(0.0, v) for v in predicted_values]
        model_used = f"HoltWinters(seasonal={SEASONAL_PERIODS})"
    except Exception:
        # A genuine fitting failure (e.g. a pathological series
        # Holt-Winters can't converge on) falls back to the same naive
        # method rather than propagating an exception into the
        # scheduled job.
        predicted_values = _naive_forecast(series, steps)
        model_used = "NAIVE_AVERAGE"
        mae = None
        nmae = None

    return {
        "predicted_values": predicted_values,
        "model_used": model_used,
        "mae": mae,
        "nmae": nmae,
    }
