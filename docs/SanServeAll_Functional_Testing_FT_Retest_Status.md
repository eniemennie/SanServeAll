# Functional Testing — FT-15/16/17 Retest Status (Table 4-6, Item #106)

**Adviser's ask (item #106, `[SYSTEM]`):** "Reconcile the 117 of 120
initially passed functional tests with the corresponding defect
corrections. Provide the actual retest evidence for FT-15, FT-16 and
FT-17."

**Status: all three resolved.** FT-15 and FT-16 were already addressed
in earlier passes; FT-17 (the item blocking item #106) is closed out in
this pass, now that the manuscript's own Appendix B (Table B-1 /
Table B-14) supplied FT-17's original test case description. The
Dean's December 12 compliance letter also asked for two further checks
on FT-15/FT-16 specifically — see those sections below.

## FT-15 — resolved, with evidence

Already addressed and merged in PR #269 (branch
`fix/ft-15-retest-export-date-labels`, commit `bc124bf`): retested and
documented that exported week/date labels in sales-trend exports are
plain text, not misrendered dates — the original FT-15 failure
scenario ("Export October sales ... the date shows wrong"). Evidence:
`apps/analytics/tests/test_analytics_module.py`, the test(s) under the
`"""Retest evidence for FT-15 ..."""` docstring.

**Dean's Dec 12 check — FT-15 retest date:** the updated manuscript's
own text (3.5.4 Deployment, Maintenance, and Turnover) states plainly:
*"The dates of the FT-15 correction and retest ... were not
confirmed."* This is the manuscript's own admission, not a gap in this
codebase's evidence — the retest itself (PR #269, commit `bc124bf`) is
dated by the commit and PR merge timestamp, which this repo does have;
what is unconfirmed is the *original manual* retest date the
manuscript's narrative text would cite. Flagging this plainly rather
than inferring a date the manuscript itself says is unconfirmed.

## FT-16 — resolved, with evidence (identified and cross-referenced this pass)

Item #99's own PDF text ("KaHero Duplicate Import Prevention") names
FT-16 explicitly: "Demonstrate the correction implemented under FT-16.
Include repeated uploads, partially overlapping files and corrected
historical exports." That correction is the duplicate-import-key
detection in `apps/kahero_integration` (`_build_import_key` +
unique-per-branch lookup in `_ingest_rows`, PR #125, commit `083cc5a`,
"Detect and skip duplicate KaHero import rows"), which already has its
own dedicated tests covering repeated uploads and partial-overlap
scenarios (see item #99 in category table D).

This pass's contribution is establishing that cross-reference
explicitly: #99's existing tests *are* FT-16's retest evidence, rather
than FT-16 appearing unaddressed in this tracker for lack of an
explicit pointer to where its evidence already lives. No new code or
tests were needed — the correction and its verification already
existed.

**Dean's Dec 12 check — FT-16 reflected in the deployed version:** the
fix (PR #125, commit `083cc5a`) is in this repo's `staging` branch and
covered by passing tests, confirming it's present in the development
codebase. Confirming it is also live on the actual PythonAnywhere
deployment requires deployment access and stays deferred to item #72
(PythonAnywhere deployment/sync), per the standing instruction to
finish development-side work first.

## FT-17 — resolved, with evidence

**Original test case** (manuscript Appendix B, Table B-1, pulled from
the updated manuscript PDF the client supplied): "Low-stock alert at
threshold" — set a material's stock equal to its configured reorder
level. Expected result: an alert shown at or below the reorder level.
Actual result in the October 2026 test run: the alert only fired
strictly below the level — a stock quantity exactly equal to the
reorder threshold was silently missed. **Failed.**

**Fix:** per the manuscript's deployment/maintenance narrative,
"Patch FT-17" was applied October 16, 2026. In the current codebase
this is `Inventory.is_low_stock` (`apps/inventory/models.py`):

```python
@property
def is_low_stock(self):
    if self.reorder_threshold <= 0:
        return False
    return 0 < self.quantity_on_hand <= self.reorder_threshold
```

The comparison is `<=` against `reorder_threshold` — at-or-below
triggers, matching the expected behavior, not the strictly-below bug
the original test caught. This is the single source of truth the rest
of the system uses: `get_resource_status_summary` and
`get_low_stock_alerts_for_all_branches` (`apps/inventory/services.py`)
both classify items via this same property, and the scheduled
`run_low_stock_alert_job` (`apps/inventory/jobs.py`) runs on top of
`get_low_stock_alerts_for_all_branches` — so the Dashboard, the
Monitoring screen, and the scheduled email alert all agree by
construction; there is no separate, divergent threshold check
anywhere else to regress.

**Retest evidence:**
- `apps/inventory/tests/test_inventory_module.py::TestInventoryModelStatus::test_stock_at_or_below_threshold_is_low_stock` —
  already existing, asserts the exact boundary (`quantity_on_hand == reorder_threshold`)
  produces `is_low_stock == True` and `status_label == "Low Stock"`.
- `apps/inventory/tests/test_jobs.py::TestRunLowStockAlertJob::test_ft17_stock_at_or_below_reorder_level_triggers_the_email_alert` —
  added this pass, end-to-end: the same exact boundary case run through
  the real scheduled job (`run_low_stock_alert_job`) produces a real
  alert entry and sends a real email, not just a `True` property value.

Both pass against the current codebase (confirmed: `pytest
apps/inventory/tests/test_jobs.py apps/inventory/tests/test_inventory_module.py` —
all green), and the manuscript's own Table B-14 independently records
FT-17 as retested and passed on October 15–16, 2026.

## Reconciling 117 of 120

The manuscript's claimed "117 of 120 initially passed" figure describes
a specific historical manual test run (Table 4-6) that this sandbox has
no record of — the 3 originally-failed cases are presumably FT-15,
FT-16, and FT-17 themselves, which would make this document's
per-case breakdown the actual reconciliation once FT-17 is identified.
No other technical reconciliation is possible without the original
manual test-case records (Table 4-4/4-5, item #105 — a documentary
requirement, not something generated here).
