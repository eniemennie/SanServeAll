# Tracker item #102 — Inventory Accuracy: documented limitation (Dean's concern #7 fallback)

## Scope of this document

Item #102 (Objective 2 — Inventory Accuracy) required a real physical stock count at one or more branches, compared against system balances. The supporting tooling for that comparison was built, tested, and merged in PR #301 (`docs/SanServeAll_Stock_Count_Tooling_102.md`), but the physical count itself has not yet been performed: it requires coordinating with the Business Owner, who is currently out of town, before anyone can get into a branch to count stock.

The Dean's December 12, 2026 compliance email, concern #7 ("Inventory Accuracy and Achievement of Objectives"), explicitly provides for this situation:

> "Coordinate with the client and conduct a simple representative stock reconciliation, **if feasible**. [...] **If a formal before-and-after comparison cannot be conducted, clearly identify this limitation in your conclusions.**"

This document provides the two concrete pieces needed to take that documented-limitation path honestly: the limitation statement for the manuscript's conclusions, and a draft Compliance Matrix entry for concern #7. Both are written here as source material — inserting them into the actual manuscript and Compliance Matrix documents is manuscript-editing work (items #131/#132), not something done from this repository.

## 1. Limitation statement — for the manuscript's Conclusion No. 2 / Section 5.2

Suggested text (edit to match the manuscript's own voice/tense as needed):

> A formal physical stock count was not conducted as part of this study. Verifying inventory accuracy through a representative physical-versus-system reconciliation requires coordinating directly with the Business Owner to gain access to branch stock for counting; at the time of this writing, the Business Owner is out of town and this coordination has not yet been possible within the project's remaining timeline. To ensure this reconciliation can still be performed once that coordination occurs, the system was extended with dedicated tooling (`export_stock_count_sheet` and `record_stock_count`) that exports a count sheet of current system balances per branch and compares any physical count entered against the system's live balance, reporting every discrepancy. This tooling was built, tested (9 automated tests), and verified end-to-end against real system data, but has not yet been exercised with an actual physical count. Accordingly, the successful inventory deduction and reconciliation tests reported elsewhere in this study establish that stock levels are recorded correctly and consistently within the system's own records, but do not by themselves establish that those recorded levels match real, physical stock on hand at the branches.

## 2. Draft Compliance Matrix entry — concern #7

Following the exact format requested in the Dean's concern #13 (Specific correction made / Actual result or supporting evidence / Updated manuscript section and page number / Status of verification):

| Field | Content |
|---|---|
| **Specific correction made** | Built and merged dedicated stock-count tooling (`export_stock_count_sheet`, `record_stock_count`) to support a representative physical-vs-system inventory reconciliation. The physical count itself has not yet been performed, pending coordination with the Business Owner (currently out of town). |
| **Actual result or supporting evidence** | PR #301 (merged); `docs/SanServeAll_Stock_Count_Tooling_102.md` (full writeup, including a real end-to-end smoke test against the dev database: 113 real rows exported for one branch, a real introduced discrepancy correctly detected and reported). 9 new automated tests, full project suite passing (1,505/1,505). |
| **Updated manuscript section and page number** | Section 4.3; Table B-12; Section 5.2, Conclusion No. 2 *(page numbers to be filled in by whoever finalizes the manuscript — items #131/#132)* |
| **Status of verification** | Tooling: verified and complete. Physical reconciliation: not yet performed — documented as a limitation per the Dean's own concern #7 ("if a formal before-and-after comparison cannot be conducted, clearly identify this limitation in your conclusions"). |

## What this document does and does not establish

**Establishes:** a complete, honest, Dean-sanctioned way to close out item #102 for this submission cycle without a physical count having happened, with the real reason stated plainly (Business Owner coordination, not avoidable on the project's timeline) and the supporting tooling's real, tested state documented.

**Does not establish:** that inventory accuracy has actually been verified against physical stock. If the Business Owner becomes available before final submission, the physical count should still be done — the tooling is ready and waiting for that to happen.
