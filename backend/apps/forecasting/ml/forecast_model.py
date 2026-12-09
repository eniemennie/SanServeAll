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


def _mae_and_nmae(predicted, actual):
    """Shared error computation for both Holt-Winters and the naive
    baseline, so the two are measured the exact same way on the exact
    same held-out data -- the only honest basis for comparing them
    (Revision #69, adviser's final review)."""
    mae = float(np.mean(np.abs(predicted - actual)))
    mean_actual_demand = float(np.mean(actual))
    nmae = round(mae / mean_actual_demand, 4) if mean_actual_demand > 0 else None
    return round(mae, 2), nmae


_EMPTY_HOLDOUT_ERRORS = {
    "mae": None,
    "nmae": None,
    "naive_mae": None,
    "naive_nmae": None,
}


def _compute_holdout_errors(series, holdout_days=7):
    """Fits on all but the last `holdout_days`, forecasts that many steps
    ahead, and compares against what actually happened -- a genuine
    accuracy check against real held-out data, not a number invented
    after the fact. Also runs the naive 14-day-average method over the
    exact same train/holdout split, so Holt-Winters' accuracy can be
    compared against that simpler baseline on equal footing rather than
    just asserted (Revision #69).

    Returns {"mae", "nmae", "naive_mae", "naive_nmae"}, each float | None.

    NMAE (Normalized MAE = MAE / mean actual demand over the holdout
    window) is what the adviser's final review (Revision #66) asked for
    alongside raw MAE: a scale-free error that's actually comparable
    across products with very different demand levels, which a raw MAE
    in units is not (an MAE of 1.9 units/day means something very
    different for a product selling 50/day than for one selling 3/day).
    The same NMAE definition is applied to the naive baseline's error so
    the two columns stay comparable to each other too.

    Both NMAE values are explicitly None when mean actual demand over the
    holdout window is 0 -- dividing by zero demand would either crash or
    produce a meaningless/infinite ratio, so "undefined" is reported
    honestly rather than silently substituting a number. This is also why
    NMAE is used here instead of MAPE: MAPE divides every individual day
    by that day's own actual value, so a single zero-demand day inside
    the window (not just an all-zero window) already makes it undefined;
    NMAE only needs the *mean* over the window to be nonzero.

    Returns all four as None when there isn't enough history to hold
    anything out without starving the fit -- an honest "we don't know
    yet" rather than a fabricated score.
    """
    if len(series) < holdout_days * 3:
        return dict(_EMPTY_HOLDOUT_ERRORS)

    train = series.iloc[:-holdout_days]
    actual_holdout = series.iloc[-holdout_days:]

    if not has_sufficient_history(train) or not _has_enough_for_seasonal_fit(train):
        return dict(_EMPTY_HOLDOUT_ERRORS)

    actual = actual_holdout.to_numpy(dtype=float)

    try:
        fit_result = _fit_holtwinters(train)
        predicted = np.array(holt_winters.forecast(fit_result, holdout_days))
        mae, nmae = _mae_and_nmae(predicted, actual)
    except Exception:
        # A holdout-validation failure shouldn't block the real forecast
        # from being generated -- it just means we report no error
        # metrics for it.
        return dict(_EMPTY_HOLDOUT_ERRORS)

    # The naive baseline over the identical train/holdout split -- same
    # inputs Holt-Winters just used, so this is a fair comparison, not a
    # different (easier or harder) test.
    naive_predicted = np.array(_naive_forecast(train, holdout_days))
    naive_mae, naive_nmae = _mae_and_nmae(naive_predicted, actual)

    return {"mae": mae, "nmae": nmae, "naive_mae": naive_mae, "naive_nmae": naive_nmae}


def generate_forecast(series, steps=7):
    """Produces `steps` days of forecasted demand from a daily sales
    series (see data_prep.build_daily_sales_series).

    Returns a dict: {"predicted_values": [...], "model_used": str,
    "mae": float | None, "nmae": float | None, "naive_mae": float | None,
    "naive_nmae": float | None}. NMAE (Normalized MAE, Revision #66) is
    MAE divided by mean actual demand over the holdout window.
    naive_mae/naive_nmae (Revision #69) are the same two metrics for the
    naive 14-day-average method over that identical holdout window --
    the baseline Holt-Winters is meant to improve on, measured the same
    way so the comparison is fair. See _compute_holdout_errors for why
    all four are reported this way and when each is None. Falls back to
    a naive average when there isn't enough history for Holt-Winters to
    fit meaningfully (either the general data-sufficiency floor, or
    specifically not enough for the seasonal component), rather than
    forcing a sophisticated-looking model onto data that can't support
    one -- in that case there's no fitted model to compare a baseline
    against either, so all four error fields are None.
    """
    if not has_sufficient_history(series) or not _has_enough_for_seasonal_fit(series):
        return {
            "predicted_values": _naive_forecast(series, steps),
            "model_used": "NAIVE_AVERAGE",
            "mae": None,
            "nmae": None,
            "naive_mae": None,
            "naive_nmae": None,
        }

    errors = _compute_holdout_errors(series)
    mae = errors["mae"]
    nmae = errors["nmae"]
    naive_mae = errors["naive_mae"]
    naive_nmae = errors["naive_nmae"]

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
        naive_mae = None
        naive_nmae = None

    return {
        "predicted_values": predicted_values,
        "model_used": model_used,
        "mae": mae,
        "nmae": nmae,
        "naive_mae": naive_mae,
        "naive_nmae": naive_nmae,
    }
