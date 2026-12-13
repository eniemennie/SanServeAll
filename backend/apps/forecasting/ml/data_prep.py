"""
Data preparation for Holt-Winters forecasting (Row 10.1). Pure
pandas/numpy work here -- no Django ORM writes, no model-fitting --
this module's only job is turning raw sales rows into a clean,
regularly-spaced time series that statsmodels can actually work with.
"""

import pandas as pd
from django.utils import timezone

from apps.pos.models import SalesItem, SalesTransaction


def build_daily_sales_series(branch, product, days_history=365, as_of=None):
    """Returns a pandas Series indexed by date (daily frequency), values
    are total units of `product` sold at `branch` that day.

    The window covers complete days only -- up through YESTERDAY relative
    to `as_of` (defaulting to now, i.e. real "yesterday"), not including
    the `as_of` day itself, since it isn't a finished day yet and would
    understate demand if treated as a normal data point. All boundaries
    are normalized to midnight and kept timezone-aware throughout, so the
    DB filter and the reindex target line up exactly -- a mismatch here
    would silently zero out every real data point on reindex.

    `as_of` (Revision #58, adviser's request to pin down the exact
    train/test split behind Table 4-10's reported figures): lets a
    reproducibility report build the EXACT SAME series that would have
    existed on a specific past date, rather than always ending at
    whatever "today" happens to be when the report is run. Defaults to
    None, meaning "now" -- the original, unchanged behavior for every
    other caller (the live forecasting pipeline, the nightly job).

    Days with ZERO sales are filled in explicitly -- Holt-Winters needs a
    regular, gap-free time index. A day with no sales is a real data
    point (demand was zero that day), not a missing one.

    `days_history` default widened from 90 to 365 (capstone panel
    revision, 2026-11-14): the 90-day window was discarding real sales
    history past ~3 months back even though the client's actual imported
    data runs Jan 2024-Sept 2026. Widening to a full year surfaces real,
    already-existing data to Holt-Winters -- a longer, more convincing
    trend and a fuller weekly-seasonality picture -- without fabricating
    anything. No other code needed to change: has_sufficient_history's
    14-day/3-non-zero-day floor and forecast_model.MINIMUM_SEASONAL_CYCLES
    are both independent of window length, and holt_winters.fit/forecast
    already work for any window length, not just 90 (see that module's
    own docstring on the seasonal-phase-alignment fix, which generalizes
    to any `len(series) % m`, not just 90 % 7).
    """
    reference_time = as_of if as_of is not None else timezone.now()
    today_midnight = reference_time.replace(hour=0, minute=0, second=0, microsecond=0)
    end_date = today_midnight  # exclusive upper bound
    start_date = end_date - pd.Timedelta(days=days_history)
    full_date_index = pd.date_range(start=start_date, end=end_date - pd.Timedelta(days=1), freq="D")

    items = SalesItem.objects.filter(
        transaction__branch=branch,
        transaction__status=SalesTransaction.Status.COMPLETED,
        transaction__completed_at__gte=start_date,
        transaction__completed_at__lt=end_date,
        product=product,
    ).values_list("transaction__completed_at", "quantity")

    if not items:
        return pd.Series(0.0, index=full_date_index)

    df = pd.DataFrame(items, columns=["completed_at", "quantity"])
    # `completed_at` comes back tz-aware in whatever zone Django stored it
    # in (UTC). `full_date_index` is built from `end_date`, which is UTC
    # when `as_of` is None (timezone.now() is always UTC) but can be any
    # zone when a caller passes an explicit `as_of` (e.g. Revision #58's
    # management command builds local-midnight datetimes). Normalizing
    # without first converting to that same zone would silently misalign
    # every row on reindex -- a UTC "day" and a local "day" don't share
    # the same midnight, so none of them would match and the series would
    # come back all zero despite the DB query finding real rows.
    df["date"] = pd.to_datetime(df["completed_at"]).dt.tz_convert(full_date_index.tz).dt.normalize()
    daily_totals = df.groupby("date")["quantity"].sum()

    series = daily_totals.reindex(full_date_index, fill_value=0.0).astype(float)
    return series


def has_sufficient_history(series, minimum_days=14):
    """Holt-Winters can technically run on very short series, but the
    result is not meaningful -- this is the single place that general
    decision is made, so forecast_model.py doesn't need its own opinion
    about what "enough data" means. (Holt-Winters' seasonal component has
    its own, stricter requirement on top of this -- see
    forecast_model.MINIMUM_SEASONAL_CYCLES.)"""
    non_zero_days = int((series != 0).sum())
    return len(series) >= minimum_days and non_zero_days >= 3
