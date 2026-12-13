# FR-03: Forecasting & Decision Support Components (Revision #29)

## The mismatch

FR-03's manuscript wording describes a single "trained AI model" that
handles forecasting and decision support. The actual system is made of
four distinct, independently-testable components, only one of which
involves anything resembling model fitting, and none of which is a
machine-learned model in the sense of being trained on a held-out
dataset ahead of time and then shipped as a static artifact. This
document names each component individually so the manuscript can stop
describing the system as one monolithic model.

## The four components

### 1. Holt-Winters exponential smoothing (`apps/forecasting/ml/holt_winters.py`, `forecast_model.py`)

A hand-written additive Holt-Winters implementation (replacing an
earlier ARIMA(1,1,1) model -- the cafe's own daily sales show genuine
weekly seasonality that Holt-Winters' seasonal component models
directly). This is the component closest to "trained": for each
product/branch series, it fits level, trend and seasonal components via
a parameter grid search (Revision #56, 125 combinations minimizing
in-sample SSE) *at forecast time*, on that series' own history. There is
no persisted model file and no training phase separate from inference --
every forecast run re-fits from scratch on the data available that day.
Falls back to a naive 14-day average (`_naive_forecast`) when there
isn't enough history for a meaningful seasonal fit.

### 2. Rule-based inventory risk classifier (`apps/forecasting/ml/risk_classifier.py`)

`rule_based_label` is explicit if/else logic over `days_of_stock_left`
against two configurable thresholds (`SystemConfiguration.high_risk_days_threshold`,
`medium_risk_days_threshold`). Nothing here is fit to data or learned --
it's a deterministic decision rule that a person could read off a flowchart.

### 3. Gemini insight generator (`apps/forecasting/ml/insight_generator.py`)

A third-party large language model (Google Gemini, confirmed deviation
from FR-04's originally-specified provider, approved with the project
owner for the group's own hosting-cost reasons) that converts
already-computed numeric forecast/risk output into a one-sentence
natural-language recommendation. It does not perform forecasting or
risk classification itself -- it only phrases results that components
1 and 2 already produced, and falls back to a deterministic template
when no API key is configured or the call fails.

### 4. Replenishment recommendation formula (`apps/forecasting/services.py::calculate_recommended_reorder_quantity`)

A plain arithmetic formula (`max(0, round(avg_daily_demand * target_days - quantity_on_hand))`)
built from trailing average demand and current stock -- deliberately
decoupled from the Holt-Winters forecast (see
`docs/SanServeAll_Replenishment_Logic.md`, Revision #79). Not a model
of any kind.

## Recommended manuscript wording

Replace any FR-03 language implying one trained AI model with a
description naming these four pieces individually: a per-run-fitted
statistical forecasting model (Holt-Winters), a deterministic
rule-based risk classifier, a third-party LLM used only for phrasing
(with a template fallback), and a deterministic reorder-quantity
formula. This is a documentation correction only -- no source code
changed.
