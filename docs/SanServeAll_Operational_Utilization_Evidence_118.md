# Tracker item #118 — Actual Operational Utilization: real evidence and documented limitation (Dean's concern #8)

## Scope of this document

Item #118 required dated evidence of actual real-world use of SanServeAll by Jorge's Café, following the system's turnover on November 5, 2026: native POS transactions, KaHero imports, inventory updates, commissary production records, and branch/personnel utilization, per the Dean's December 12, 2026 compliance email, concern #8 ("Actual System Utilization"):

> "Provide dated evidence of actual native POS transactions, KaHero imports, inventory updates, commissary production records, and management dashboard utilization since the system's turnover. Identify the specific branches and personnel involved, and secure a brief certification from the client confirming actual use. [...] **Kung mayroon na kayong existing evidence, organize and submit it. Hindi kailangan gumawa ng panibagong demonstration.** (If you already have existing evidence, organize and submit it. There is no need to create a new demonstration.)"

Per the Dean's own instruction, and per this project's standing commitment to never fabricate, backdate, or stage data to satisfy a compliance requirement, this document compiles **only what a direct, read-only audit of the real production database actually found**, distinguishes it clearly from synthetic/demo data using the system's own built-in signatures (not guesses), and states plainly what the real data does not yet show. No data was created, modified, or backdated to produce this document; every query is reproducible and documented below.

## 1. What the real production data actually shows

A full audit methodology, query commands, and raw output are preserved in `docs/evidence/operational_utilization_118/`. Summary:

### Real evidence found

| Evidence category (Dean's concern #8) | Real finding |
|---|---|
| KaHero imports | **3 real `KaheroImportBatch` records** exist in production. |
| Real historical sales data | **3,444 real `SalesItem` rows** carry the verified import signature (`"<Stream> (Imported)"`) from `import_branch_sales_history` (PR #86) — a one-time migration of the client's genuine historical sales records, not native day-to-day POS use. |
| Native POS transactions, personnel, branches | **12 real native transactions**, dated **Oct 30 – Nov 5, 2026**, under two real per-branch staff logins (`batangas_cashier`, `lipa_cashier` — distinct from the demo-seed accounts `cashier_batangas`/`cashier_lipa`). Spacing (45 seconds to ~4 days apart), mixed payment methods (CASH/GCASH), and one abandoned draft are consistent with genuine human use of the native POS, concentrated in the week immediately before the official Nov 5 turnover date. |
| Commissary production records | Of 15,191 total `ProductionRecord` rows in production, only **134 (0.9%)** are not attributable to a known synthetic/demo identity. This category does not currently provide usable utilization evidence (see Section 2). |

### A finding explicitly excluded from this evidence

A further 13 `SalesTransaction` rows (Nov 10, 2026, Alangilan branch) are attributed to the real owner/admin account `SanServeAll`, which is not a demo or bot identity. However, all 13 are timestamped **roughly 0.1–0.2 seconds apart (13 transactions in 1.4 seconds total)** — a pattern no human checkout flow can produce. This is almost certainly a script or bulk-insert run under a real login, not a genuine sale. It is named here and excluded rather than silently dropped, so it is never later cited as real evidence by mistake. (Full timestamps in `docs/evidence/operational_utilization_118/03_native_pos_transactions_production.txt`.)

One further account, the demo-seed identity `cashier_lipa`, shows a real login and a two-transaction session on Dec 10, 2026, immediately after that login. Because this is the seed script's own demo identity rather than a real staff account, it is **not** counted as evidence of real operational use either way — it is noted here for completeness, not relied upon.

## 2. What the real data does not yet show

- No sustained **native** POS use by real branch-staff accounts after the Nov 5, 2026 turnover currently exists in production. The only real native-POS evidence (`batangas_cashier`/`lipa_cashier`) is concentrated in the pre-turnover pilot week.
- Commissary production records are overwhelmingly synthetic (99.1%) and cannot presently support the "commissary production records" evidence category.
- No client certification of actual use has been secured, per the Dean's request.

The most direct, honest explanation for this gap, previously established in this engagement: Jorge's Café currently runs its real day-to-day sales through its own existing, already BIR-accredited POS, separate from SanServeAll. SanServeAll's native POS has so far been used for a pre-launch pilot and the one-time historical-data migration, not as a full replacement for daily operations.

## 3. Limitation statement — suggested text for the manuscript (Conclusion / Section covering Objective on system utilization)

> Dated evidence of a brief native-POS pilot by real branch staff (October 30 – November 5, 2026, at the Batangas City and Lipa branches) and of a real historical sales-data migration (3,444 transaction records) and three real KaHero import batches was found in the system's production database through direct, read-only audit. Sustained native use of SanServeAll's POS by branch personnel beyond this pilot period, and dated commissary production records attributable to real staff, were not found. This reflects the practical reality that Jorge's Café's day-to-day sales currently continue to run through its existing, already BIR-accredited point-of-sale system, separate from SanServeAll; a full operational transition had not yet occurred at the time of this writing. No additional usage evidence was generated to fill this gap, in keeping with the principle that supporting evidence must reflect actual system use. Should the Business Owner confirm a transition to native SanServeAll use, or authorize a parallel-use pilot, before final submission, this section should be updated with that evidence.

## 4. Draft Compliance Matrix entry — concern #8

Following the format requested in the Dean's concern #13 (Specific correction made / Actual result or supporting evidence / Updated manuscript section and page number / Status of verification):

| Field | Content |
|---|---|
| **Specific correction made** | Conducted a direct, read-only audit of the real production database to compile genuine evidence of system utilization, distinguishing real records from synthetic/demo data by the system's own built-in signatures. No new data was generated or staged. |
| **Actual result or supporting evidence** | 3 real KaHero import batches; 3,444 real imported historical `SalesItem` rows (PR #86); 12 real native POS transactions by real branch staff, Oct 30 – Nov 5, 2026 (pre-turnover pilot). Full queries and raw output in `docs/evidence/operational_utilization_118/`. |
| **Updated manuscript section and page number** | Section covering Objective/system utilization; Conclusions *(page numbers to be filled in by whoever finalizes the manuscript — items #131/#132)* |
| **Status of verification** | Real evidence: verified directly against the live production database. Sustained post-turnover native use and commissary production evidence: not found — documented as a limitation per the Dean's own concern #8 instruction to organize existing evidence rather than stage a new demonstration. |

## What this document does and does not establish

**Establishes:** a complete, honest, Dean-sanctioned accounting of what real operational evidence exists in SanServeAll's production database as of December 16, 2026, with the real reason for the gap (Jorge's Café's continued use of its own accredited POS) stated plainly, and one potential false-positive (the Nov 10 scripted burst) explicitly identified and excluded rather than left for someone else to discover later.

**Does not establish:** that SanServeAll has been adopted for sustained daily operations. If the Business Owner becomes available and authorizes a real, honestly-dated parallel-use period before final submission, that would be the strongest way to close this gap — the pilot-week evidence here shows the native POS already works end-to-end for real users.
