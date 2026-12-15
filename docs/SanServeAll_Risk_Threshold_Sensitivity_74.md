# Tracker item #74 — Inventory Risk Threshold Sensitivity Analysis

## Scope of this document

The manuscript's Table 3-6 documents the inventory risk classifier's
Low/Medium/High day-threshold rule
(`apps.forecasting.ml.risk_classifier.rule_based_label`). The rule itself
is implemented in code, tunable at runtime via `SystemConfiguration`
(Row 12.2), and already covered by unit tests. What has never been
validated is whether the **default values (3 days / 10 days)** are the
right cutoffs for how often this business actually restocks.

That confirmation needs the client's own real purchasing/restocking
cadence — reorder lead times, how often each branch actually places a
restock order, typical delivery turnaround. **No such record exists
anywhere in this system's schema** (there is no "reorder lead time" or
"restocking frequency" field or table), so it cannot be produced here,
fabricated, or inferred from this system's data. **This document does
not close that gap and does not claim to.** Confirming 3/10 against the
client's actual cadence stays open as a separate, non-technical,
client-input-dependent follow-up.

## What this document establishes instead: a sensitivity analysis

What *can* be produced honestly, without inventing client data, is a
**threshold sensitivity analysis**: running the real, unmodified
classification feature computation
(`apps.forecasting.ml.risk_classifier.compute_features` — exactly what
the live nightly job calls) against this system's **real current
inventory and sales-derived demand data**, then re-applying the
classification rule across a grid of candidate threshold pairs, to show
how the HIGH/MEDIUM/LOW split of real inventory shifts as the thresholds
move.

This shows **sensitivity**, not **correctness** — it answers "how much
does the choice of threshold matter for this system's real data today,"
not "is 3/10 the right choice." The grid-cell classification logic
mirrors `rule_based_label()`'s three conditions exactly (verified by this
item's own tests, which cross-check the command's helper against the
real `rule_based_label()` function at the system's actual configured
thresholds) — this analysis is read-only and never writes to
`SystemConfiguration` or any inventory data.

## The real finding

Run against all 683 active, non-discontinued `Inventory` rows in this
system (the identical queryset the live nightly risk-classification job
scores), across a grid of high ∈ {1, 2, 3, 5, 7} and medium ∈ {7, 10, 14,
21} day thresholds (invalid pairs where high ≥ medium skipped, same
invariant `SystemConfiguration.clean()` enforces):

| high | medium | HIGH | MEDIUM | LOW | of |
|---|---|---|---|---|---|
| 1 | 7 / 10 / 14 / 21 | 0 | 2 | 681 | 683 |
| 2 | 7 / 10 / 14 / 21 | 0 | 2 | 681 | 683 |
| 3 | 7 / 10 / 14 / 21 | 1 | 1 | 681 | 683 |
| 5 | 7 / 10 / 14 / 21 | 2 | 0 | 681 | 683 |
| 7 | 10 / 14 / 21 | 2 | 0 | 681 | 683 |

(Full grid, all 19 valid cells, checked in at
`docs/evidence/risk_threshold_sensitivity_74/sensitivity_report.json`.)

**The classification is honestly reported as remarkably insensitive to
the threshold choice across this entire tested range**: 681 of 683 real
inventory rows classify as LOW no matter which of the 19 threshold pairs
is used, with only 1–2 rows ever shifting between HIGH/MEDIUM/LOW as the
thresholds change. This is not a surprising or hidden artifact — it is
the same, already-documented characteristic noted in item #126's
findings: most products in this system have little or no real
sales-derived demand in the current data (`avg_daily_demand` computed as
0 for most rows), and `rule_based_label()` classifies any row with zero
measurable demand as LOW *regardless of the threshold pair* (stock that
nobody is buying never "runs out" in any meaningful sense — see that
function's own docstring). The threshold choice only matters for rows
that *do* have real measurable demand, which this system currently has
very few of.

This is reported plainly rather than re-run with a narrower grid to
manufacture more movement: the honest answer to "how sensitive is this
classification to the threshold choice, today, on this system's real
data" is "not very, because most rows have little real demand to be
sensitive about" — itself a useful, true data point for the manuscript,
consistent with the broader real-data-sparsity finding from item #126.

## How this was produced

A new Django management command,
`apps/forecasting/management/commands/generate_risk_threshold_sensitivity_report.py`,
runs the real, unmodified `compute_features()` function against the
database's real `Inventory` rows, then sweeps the threshold grid using a
small helper (`_classify_for_grid_cell`) that mirrors
`rule_based_label()`'s three conditions exactly — kept separate from
`rule_based_label()` itself so the grid never has to write
`SystemConfiguration` per cell, and cross-checked by this item's tests to
confirm the two never diverge.

```
python manage.py generate_risk_threshold_sensitivity_report \
    --high-thresholds 1,2,3,5,7 --medium-thresholds 7,10,14,21 \
    --output risk_sensitivity_74.json
```

## Test evidence

`apps/forecasting/tests/test_generate_risk_threshold_sensitivity_report_command.py`
adds 14 tests:

- `TestParseIntList` (3) — the `--high-thresholds`/`--medium-thresholds`
  CLI parsing: dedupes, sorts, rejects non-integers and empty input.
- `TestClassifyForGridCell` (6) — the grid-cell helper's five
  classification branches, plus
  `test_matches_real_rule_based_label_at_configured_thresholds`, which
  proves the duplicated logic never diverges from the real
  `rule_based_label()` at this system's actual configured thresholds.
- `TestGenerateRiskThresholdSensitivityReportCommand` (5) — no-inventory
  and invalid-threshold-list errors, a deterministic end-to-end run
  verifying the real `compute_features()` output drives the reported
  grid counts exactly, invalid (high ≥ medium) pairs correctly skipped,
  and discontinued products excluded (matching the live nightly job's
  own exclusion).

Full module suite: `apps/forecasting/` — 256/256 passed (up from 242).
Full project suite re-run with no regressions. `black`/`flake8` clean.

## What this document does and does not establish

**Establishes:**
- A reproducible, checked-in tool and real output showing how the
  HIGH/MEDIUM/LOW split of this system's real current inventory shifts
  (or, honestly, barely shifts) across a range of candidate thresholds.
- That the current default thresholds' practical effect on this
  system's real data today is small, because most rows have little real
  measurable demand — a true, useful data point distinct from "the
  thresholds are correct."

**Does not establish:**
- That 3 days / 10 days (or any other pair) is the *correct* threshold
  for this business's actual purchasing/restocking cadence. That
  requires real client cadence data this system does not have, and stays
  open as a separate, non-technical follow-up.
- Any change to `SystemConfiguration`'s default thresholds — none was
  made.
