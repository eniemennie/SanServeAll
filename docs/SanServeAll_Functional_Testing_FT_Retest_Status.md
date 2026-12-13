# Functional Testing — FT-15/16/17 Retest Status (Table 4-6, Item #106)

**Adviser's ask (item #106, `[SYSTEM]`):** "Reconcile the 117 of 120
initially passed functional tests with the corresponding defect
corrections. Provide the actual retest evidence for FT-15, FT-16 and
FT-17."

## FT-15 — resolved, with evidence

Already addressed and merged in PR #269 (branch
`fix/ft-15-retest-export-date-labels`, commit `bc124bf`): retested and
documented that exported week/date labels in sales-trend exports are
plain text, not misrendered dates — the original FT-15 failure
scenario ("Export October sales ... the date shows wrong"). Evidence:
`apps/analytics/tests/test_analytics_module.py`, the test(s) under the
`"""Retest evidence for FT-15 ..."""` docstring.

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

## FT-17 — status: unidentified, genuinely blocked

Unlike FT-15 and FT-16, nothing in this codebase, its commit history,
or any document available in this sandbox names or describes what
FT-17's original test case was. The adviser's revision-request letter
(`SanServeAll_FINAL.pdf`) only references it by number, not by
description — that description lives in the manuscript's own Appendix
B (the full manual test-case list), which is not among the project
files available in this environment.

**This cannot be honestly resolved here.** Retesting FT-17 requires
first knowing what FT-17's original scenario was, which requires the
actual Appendix B content (or the client/adviser naming it directly).
Guessing at a plausible scenario and testing that instead would
misrepresent what was actually verified — exactly the kind of gap the
adviser's broader "reconcile claimed results with actual evidence"
concern is about.

**Next step:** pull FT-17's original description from the manuscript's
Appendix B (or ask the adviser/client directly which functional test
case FT-17 refers to), then this doc can be completed the same way
FT-15 and FT-16 were.

## Reconciling 117 of 120

The manuscript's claimed "117 of 120 initially passed" figure describes
a specific historical manual test run (Table 4-6) that this sandbox has
no record of — the 3 originally-failed cases are presumably FT-15,
FT-16, and FT-17 themselves, which would make this document's
per-case breakdown the actual reconciliation once FT-17 is identified.
No other technical reconciliation is possible without the original
manual test-case records (Table 4-4/4-5, item #105 — a documentary
requirement, not something generated here).
