# Tracker item #90 — VAT and Receipt Computation (Fig 4-4)

## Scope of this document

This document verifies, against the real codebase and the real dev database, how VAT is computed and shown on receipts, and narrows the tracker's existing note — "client's accounting staff has not yet formally confirmed the treatment" — down to the specific question that staff needs to confirm. No source code was changed to produce this document; it is evidence-and-writeup only, following the same approach already used for items #72 and #89.

## 1. How VAT is computed — confirmed from the real code

`SalesTransaction.vat_breakdown()` (`backend/apps/pos/models.py`, lines 202-224) takes `grand_total` as VAT-**inclusive** pricing and splits it:

```
VAT-exclusive sales = grand_total / (1 + rate)
VAT amount          = grand_total − VAT-exclusive sales
```

See `docs/evidence/vat_receipt_verification_90/vat_breakdown_method.py.txt` for the full method, including its own in-code explanation of why it takes the rate as a parameter and why SC2/PWD2 are a full-exemption special case.

**The rate is not hardcoded.** It comes from `BusinessSettings.tax_rate_percent` (`backend/apps/system_config/models.py`, line 41), a `DecimalField` that defaults to **12.00%** (the Philippine standard VAT rate) and is editable at runtime by the Owner/Admin through the System Settings screen — not a constant baked into the code:

```html
<label class="form-label small fw-semibold">Tax Rate (%)</label>
<input type="number" step="0.01" min="0" name="tax_rate_percent" class="form-control" value="{{ settings.tax_rate_percent }}">
<div class="form-text">Used for VAT breakdown on every receipt (checkout, Reports, Dashboard toggles).</div>
```

(full excerpt: `docs/evidence/vat_receipt_verification_90/system_settings_tax_rate_field.html.txt`, field definition: `docs/evidence/vat_receipt_verification_90/business_settings_tax_rate_field.py.txt`). In the dev database today this is still at its default, 12.00%, and the system has never been reconfigured to a different rate.

## 2. SC2/PWD2 full VAT exemption — same rule already confirmed for #89

When the whole-order discount category is `SC2` (Senior Citizen) or `PWD2` (PWD), `vat_breakdown()` returns `(grand_total, 0.00)` instead of splitting — the entire sale is VAT-exempt, not merely VAT computed on a discounted amount. This is the identical `VAT_EXEMPT_DISCOUNT_CATEGORIES` rule already verified against RA 9994 / RA 10754 / BIR RMC No. 71-2022 in `docs/SanServeAll_Discount_Computation_Verification_89.md` (item #89, PR #298) — it is not re-derived here, only re-confirmed as the same code path feeding both the discount computation and the VAT breakdown on the receipt.

## 3. Used consistently everywhere a receipt is produced

The same `vat_breakdown()` call, with the same `settings_obj.tax_rate_percent`, feeds:

- The **thermal/ESC-POS printed receipt** (`backend/apps/pos/printing.py`, lines 135-150) — prints "VATable Sales" + "VAT (N%)" lines when VAT applies, or a single "VAT-Exempt Sales" line when it doesn't. Excerpt: `docs/evidence/vat_receipt_verification_90/printing_vat_lines.py.txt`. The code comment there is explicit that this exists specifically so the printed figures can never drift from the digital ones.
- The **HTML receipt and live order summary** (`backend/apps/pos/views.py`, lines 54, 82-104, 281-300) — same model method, same settings object, passed into `receipt.html` and the order-summary template.

There is one formula, one source of the rate, and one place SC2/PWD2 exemption is decided; nothing duplicates or re-derives the computation elsewhere.

## 4. Real output against the real dev database

Running `vat_breakdown()` against the 8 most recent real `COMPLETED` transactions in `backend/db.sqlite3`, using the system's actual configured rate (12.00%), produces:

| id | grand_total | discount_cat | vat_exclusive | vat_amount |
|---|---|---|---|---|
| 4562 | 1200.00 | — | 1071.43 | 128.57 |
| 4561 | 1080.00 | — | 964.29 | 115.71 |
| 4560 | 1080.00 | — | 964.29 | 115.71 |
| 4559 | 840.00 | — | 750.00 | 90.00 |
| 4558 | 480.00 | — | 428.57 | 51.43 |
| 4557 | 1200.00 | — | 1071.43 | 128.57 |
| 4556 | 1440.00 | — | 1285.71 | 154.29 |
| 4555 | 1080.00 | — | 964.29 | 115.71 |

Across all 6,231 real `COMPLETED` transactions in the dev database, 366 (all SC2, per the #89 findings) are fully VAT-exempt under this rule; the rest are split at the configured 12% rate as shown above. Full query and output: `docs/evidence/vat_receipt_verification_90/real_vat_breakdown_dev_db.txt`.

## 5. What remains open for the client's accounting staff

The computation is implemented, consistent across every receipt surface, and tested — but it still needs the client's accounting staff to formally confirm:

1. **Does the VAT-inclusive-price split formula match how they actually compute VAT on their receipts today?** (i.e., prices already include VAT, and VAT is backed out of the total, rather than VAT being added on top of a VAT-exclusive price.)
2. **Is 12% the correct rate for their business right now?** It is the Philippine standard VAT rate and is what the system is currently configured to, but accounting staff should confirm this matches their actual BIR registration/filing status (e.g., not VAT-exempt as a small business, not subject to any special rate).
3. **Does the SC2/PWD2 full-exemption treatment match how they currently handle Senior Citizen/PWD sales in their own VAT filings**, consistent with the #89 findings?

None of these three points can be resolved from the code or the dev database alone — they depend on the client's actual accounting practice and BIR registration, which only their accounting staff can confirm.

## 6. Test evidence

No source code was changed for this verification. The existing, passing test suite already covers this logic directly:

- `test_vat_breakdown_matches_the_reference_exactly`
- `test_vat_is_fully_exempt_for_senior_and_pwd_discounts[SC2]`
- `test_vat_is_fully_exempt_for_senior_and_pwd_discounts[PWD2]`
- `test_vat_is_still_split_normally_for_non_exempt_discount_categories`
- `test_shows_vat_breakdown_when_cart_has_items`
- `test_no_vat_breakdown_shown_for_empty_cart`

(all in `backend/apps/pos/tests/test_order_summary.py`), plus receipt-level coverage in `test_payment_and_inventory.py` and `test_bluetooth_printing.py`. Re-run during this verification: all 6 of the `test_order_summary.py` VAT tests pass.

## 7. What this document does and does not establish

**Establishes:** the VAT computation formula, its configurability, the SC2/PWD2 exemption path, and its consistent use across every receipt surface are all real, working, and tested as implemented. The 12% default in the dev database has not been changed from its out-of-the-box value.

**Does not establish:** whether 12% (or the VAT-inclusive-split method itself) is actually correct for this specific client's registered tax status and accounting practice — that determination rests with the client's accounting staff, not with this codebase or this document.
