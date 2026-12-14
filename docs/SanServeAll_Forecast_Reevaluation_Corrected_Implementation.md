# Forecasting Re-evaluation on the Corrected Implementation + Holt-Winters vs. Fallback Comparison

**Tracker item:** #127 (added from the Dean's Dec 12, 2026 compliance email, concerns #2 and #3)

**What this answers:** the Dean's letter asked for two things together: (1) re-run the originally reported Table 4-10 evaluation on the system as it stands today — after the Nov 4, 2026 day-of-week alignment fix and the Nov 14, 2026 90→365-day training-window change — rather than relying on the stale Oct 15–16 pre-correction figures; and (2) compare Holt-Winters against the existing 14-day-average fallback on the *same* products and period, not the mismatched product sets Table 4-11 currently uses. Both are answered below from one run.

## A real constraint, stated up front

Item #58 (closed) already established that **no script, product list, or recorded run behind the manuscript's original Table 4-10 figures exists anywhere in this repository** — the adviser's own review found this, which is why #58 built the reproducible `generate_accuracy_report` tool in the first place. That means this re-evaluation cannot reproduce the literal "same seven products" the original Table 4-10 used, because that list was never checked in or otherwise recoverable here. Two things are done instead, both more defensible than guessing at the original seven:

1. **Every active product with sufficient history** is evaluated for the period, not a cherry-picked seven — a strictly more complete comparison.
2. The **three representative products** #67/#68 already established (Classic Cashew (Solo), Americano, Caramel Machiatto (Iced) — chosen for high/moderate/low sales volume) are called out specifically below, for direct continuity with that prior evidence.

## Methodology

- **Tool:** `apps.forecasting.services.generate_accuracy_report` (item #58), run via `python manage.py generate_accuracy_report`, against the codebase as it stands today (Dec 14, 2026) — i.e. with both the Nov 4 day-of-week alignment fix and the Nov 14 90→365-day training-window widening already in effect. This is "the corrected implementation" the Dean's letter refers to.
- **Period:** `--as-of 2026-10-01 --holdout-days 7`, reproducing the manuscript's own cited **Sept 24–30, 2026** holdout window (confirmed in `docs/SanServeAll_Forecast_Accuracy_Evaluation.md`, item #58) — the closest the repository lets us get to "the original period."
- **Scope:** all three real branches (Batangas City, Lipa City, Alangilan), every active product.
- **Comparison:** `generate_accuracy_report` evaluates Holt-Winters and the naive 14-day-average fallback (item #61's `_naive_forecast()`, confirmed to match the manuscript's stated fallback method) over the **identical holdout split** for every product, per item #69's Baseline Comparison work — no separate run, no different products, no different period between the two methods.
- **Raw output:** `docs/evidence/accuracy_report_127/sept24_30_2026_all_products.json` (full per-product, per-branch results, committed alongside this document).

## Results

Of 354 (branch, product) combinations, **89 had sufficient history** (≥14 days, ≥3 non-zero days) for a 7-day holdout ending Sept 30, 2026; 265 were skipped — expected, since most of this dataset's history (seed-script simulation, forecast-sample bot) only begins around mid-September 2026 (see item #126), so a window this far back has little to draw on for most products.

### Aggregate, across all 89 evaluated products

| Metric | Holt-Winters | 14-day-average fallback |
|---|---:|---:|
| Average MAE | 1.48 | 1.01 |
| Average NMAE | 2.886 | 1.669 |
| Median MAE | 1.15 | 0.89 |
| Products where this method had the lower (better) MAE | 16 / 89 (18.0%) | 71 / 89 (79.8%) |
| Ties | 2 / 89 (2.2%) | — |
| Products meeting the system's configured NMAE ≤ 0.20 accuracy threshold | **0 / 89** | n/a (fallback has no configured threshold) |

**The 14-day-average fallback was more accurate than Holt-Winters on this dataset, for this period, by a wide margin** — lower MAE on 80% of evaluated products, and a ~32% lower average NMAE. **Zero of the 89 evaluated products met the manuscript's/system's own configured 0.20 NMAE accuracy threshold**, on either method.

### The three #67/#68 representative products specifically

| Branch | Product | HW MAE | HW NMAE | Naive MAE | Naive NMAE | Better method |
|---|---|---:|---:|---:|---:|---|
| Alangilan | Americano | 0.51 | 0.900 | 0.51 | 0.893 | Tie |
| Alangilan | Caramel Machiatto (Iced) | 0.46 | 1.611 | 0.41 | 1.435 | Naive |
| Alangilan | Classic Cashew (Solo) | 1.01 | 0.414 | 0.50 | 0.205 | Naive |
| Batangas City | Americano | 1.97 | 0.918 | 2.08 | 0.971 | Holt-Winters |
| Batangas City | Caramel Machiatto (Iced) | — (insufficient history at this earlier date) | — | — | — | — |
| Batangas City | Classic Cashew (Solo) | 2.44 | 0.947 | 2.41 | 0.937 | Naive (narrowly) |
| Lipa City | Americano | — (insufficient history) | — | — | — | — |
| Lipa City | Caramel Machiatto (Iced) | — (insufficient history) | — | — | — | — |
| Lipa City | Classic Cashew (Solo) | 1.95 | 0.759 | 2.30 | 0.893 | Holt-Winters |

Of the 6 combinations with enough history at this earlier date, Holt-Winters wins 2, the fallback wins 3, and 1 is a tie — essentially a wash at this small sample size, which is why the full 89-product comparison above is the more informative number.

## Interpretation

This is a genuine, unflattering-but-honest finding, not a system defect: `holt_winters.py` and `_naive_forecast()` were both independently confirmed correct in items #55–#61, and `_compute_holdout_mae` was confirmed leak-free in item #58. The result says that, for this dataset's actual demand patterns and volumes (mostly low-single-digit units/day — see item #127's related finding on the Dean's threshold concern), a simple trailing average currently predicts next-week demand better than the fitted Holt-Winters model more often than not. Plausible reasons (not independently tested here, offered as context): with per-product demand this low and volatile, Holt-Winters' trend/seasonal components can over-fit short-term noise that a flat average smooths out; and because much of the underlying history is simulated (item #126), its day-to-day pattern may not have the kind of stable weekly seasonality Holt-Winters is designed to exploit.

Per the Dean's explicit instruction, this does not call for a new algorithm. It calls for an honest report to the adviser/client and a decision on an acceptable error threshold — the manuscript's current 10 units/day (or the system's configured 0.20 NMAE) criterion is not realistic against actual demand levels this low, and on this evidence neither method reliably clears it. Where forecasts don't clear a jointly agreed threshold, they should be presented as **advisory estimates requiring management review**, exactly as the Dean's letter proposes, rather than as a pass/fail accuracy claim.

## What this does and does not establish

**Establishes:**
- A reproducible, dated re-run of the Table 4-10 holdout window on the corrected (post-Nov 4/Nov 14) implementation — something that did not exist before this item, since #58 found no such script ever existed for the original figures.
- A same-products, same-period, same-holdout-split comparison of Holt-Winters against the system's actual fallback method (item #69's machinery), at a scale (89 products) far larger than the original Table 4-10's seven.
- That the system's configured accuracy threshold is not met by either method on this dataset.

**Does not establish:**
- The literal change from the manuscript's originally reported MAE ≈ 1.9/day figure, since the specific products and exact methodology behind that number were never recoverable (item #58).
- Anything about accuracy against the client's real-world demand, since the underlying per-product data is confirmed synthetic/simulated (item #126) — this is a comparison of methods against each other on the data this system currently has, not a validation against real client sales.

## Recommended path forward (for item #131, manuscript)

- Replace the stale Oct 15–16 pre-correction figures in Table 4-10 with this run's results, dated and reproducible (`docs/evidence/accuracy_report_127/sept24_30_2026_all_products.json`).
- Rebuild Table 4-11 (Baseline Comparison) from the same-products/same-period numbers above, rather than the current mismatched product sets.
- Raise the threshold question with the adviser/client explicitly, and record whichever outcome follows (a revised numeric threshold, or framing forecasts as advisory estimates) in Chapter V's conclusions — per the Dean's "Final Reminders" priority order, this is priority #3 on her list, directly after dataset authenticity and the corrected-implementation re-run.
