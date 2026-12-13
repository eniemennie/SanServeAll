# Gemini Recommendation Validation (Revision #83, Table B-10)

## Background

The adviser's review found that no test or tool evaluated Gemini's
actual recommendations across a representative set of realistic
scenarios: the existing unit tests
(`TestInsightGenerator` in `apps/forecasting/tests/test_risk_and_insights.py`)
only mock the mechanical paths of the API wrapper itself --
success, API failure, and no API key configured -- never the two real
insight types with varied, realistic inputs, and never log what Gemini
actually said.

This revision adds `python manage.py generate_gemini_validation_report`
(`apps/forecasting/management/commands/generate_gemini_validation_report.py`):
a reproducible tool that runs a fixed, representative battery of
scenarios through the real `generate_insight()` entry point -- the
exact function the nightly insight-generation job calls, not a mock --
and logs each scenario's prompt context, the resulting message, and
whether it came from a live Gemini call or the template fallback.

## What the battery covers

The system has exactly **two** insight types in code: `STOCKOUT_WARNING`
(used by the live nightly job, `generate_insights_for_all_branches`) and
`DEMAND_SUMMARY` (defined and unit-tested, not currently wired into a
scheduled job). There is no separate "production" insight type despite
the adviser's "inventory/forecast/production scenarios" phrasing --
this battery honestly covers the two that actually exist, rather than
inventing a third to match the wording.

Eight scenarios, a representative spread rather than an exhaustive
sweep (the same "representative" framing used for Revision #58's
accuracy-report tool, item #67):

| # | Insight type | Scenario |
| --- | --- | --- |
| 1 | `STOCKOUT_WARNING` | A single HIGH-risk item |
| 2 | `STOCKOUT_WARNING` | Several HIGH-risk items at once |
| 3 | `STOCKOUT_WARNING` | A mix of HIGH and MEDIUM risk items |
| 4 | `STOCKOUT_WARNING` | A lone MEDIUM-risk item |
| 5 | `DEMAND_SUMMARY` | A rising demand trend |
| 6 | `DEMAND_SUMMARY` | A falling demand trend |
| 7 | `DEMAND_SUMMARY` | A flat/stable demand trend |
| 8 | `DEMAND_SUMMARY` | A volatile/spiky demand trend |

## Running it

```bash
python manage.py generate_gemini_validation_report --output gemini_report.json
```

Whether any scenario is actually AI-generated depends entirely on
whether a real `GEMINI_API_KEY` is configured in the environment's
settings (see `apps/forecasting/ml/insight_generator.py`'s own module
docstring on the free-tier Gemini setup). With no key, or if the live
API call fails for any reason, every scenario correctly falls back to
the template message (`generated_by_ai: false`) -- this is itself a
real, observable exercise of the graceful-degradation behavior Phase 3
"Responsible Use of AI" calls for, just not evidence of what Gemini
itself says.

## Sample run (recorded, this revision)

This container has **no `GEMINI_API_KEY` configured** (confirmed via
`settings.GEMINI_API_KEY` before writing this tool) and has no network
path to Google's API in any case -- so this run demonstrates the
harness and the fallback behavior, not Gemini's real output:

```
Running 8 Gemini validation scenarios ...
Gemini validation report complete.
  Scenarios run:       8
  AI-generated:        0
  Template fallback:   8

  [template] Stockout: single HIGH-risk item
      Lipa City: the following items are at risk of running out soon -- Spanish Latte (HIGH). Consider restocking soon.
  [template] Stockout: several HIGH-risk items
      Batangas City: the following items are at risk of running out soon -- Spanish Latte (HIGH), Iced Americano (HIGH), Croissant (HIGH), Whole Milk (HIGH). Consider restocking soon.
  [template] Stockout: mixed HIGH and MEDIUM risk items
      Lemery: the following items are at risk of running out soon -- White Sugar (HIGH), Iced Latte (MEDIUM), Paper Cups (MEDIUM). Consider restocking soon.
  [template] Stockout: lone MEDIUM-risk item
      Lipa City: the following items are at risk of running out soon -- Caramel Syrup (MEDIUM). Consider restocking soon.
  [template] Demand summary: rising trend
      Lipa City 7-day forecast: Spanish Latte demand forecast to rise from 18 to 31 units/day over the next 7 days.
  [template] Demand summary: falling trend
      Batangas City 7-day forecast: Iced Americano demand forecast to fall from 40 to 22 units/day over the next 7 days.
  [template] Demand summary: flat/stable trend
      Lemery 7-day forecast: Croissant demand forecast to stay steady around 12 units/day over the next 7 days.
  [template] Demand summary: volatile/spiky trend
      Lipa City 7-day forecast: Whole Milk demand forecast to swing between 10 and 45 units/day over the next 7 days, with no clear direction.
```

**This run is only evidence that the tool and the fallback path work,
not a validation of Gemini's actual recommendations.** Every result
above is the plain, rule-based template message, not an AI-generated
one -- expected and correct given no API key is available here, and
consistent with the system's documented graceful-degradation design.
Producing real Table B-10 evidence of what Gemini actually recommends
requires running this exact command in an environment with a real
`GEMINI_API_KEY` configured (ideally the staging deployment, following
the same "run it for real against real data/credentials" gap already
noted for the load-testing tool in `SanServeAll_Performance_Testing.md`
and the accuracy-report tool in
`SanServeAll_Forecast_Accuracy_Evaluation.md`), and recording that
output -- ideally via `--output` -- as the expanded Table B-10 evidence
the adviser asked for.
