# Tracker item #89 — Discount Computation (SC2/PWD2 and related category codes)

## Scope of this document

Item #89 flags that discount-capping and VAT-exemption logic is implemented
and tested in code, but the real PH discount-category codes it uses
(`SC2`, `PWD2`, `CSC`, `CPWD`, `EMP`, `SD`, `FAMILY`, `SPECIAL_DISCOUNT`)
had never been confirmed against the client's actual branch policy or BIR
requirements — the code's own docstring says exactly this
(`apps/pos/models.py`, `DiscountCategory.__doc__`).

This document narrows that open question to what could actually be
verified from the code, the UI, and the real dev database, and states
plainly what is still left for the client/adviser to confirm.

## 1. Legal basis for SC2/PWD2 — confirmed correct

Republic Act No. 9994 (Expanded Senior Citizens Act) and Republic Act No.
10754 (expanding PWD benefits) entitle Senior Citizens and PWDs to a 20%
discount **and** VAT exemption on covered goods and services for personal
use (BIR Revenue Memorandum Circular No. 71-2022).

The code's `VAT_EXEMPT_DISCOUNT_CATEGORIES` (`apps/pos/models.py`) treats
exactly `SC2` and `PWD2`, and only those two, as VAT-exempt — the whole
sale, not just the discounted amount. This matches the law. **No code
change is needed for this part.**

## 2. CSC/CPWD are not duplicates of SC2/PWD2 — already handled correctly

The original open question included whether `CSC` and `CPWD` might be
alternate labels for the same Senior Citizen / PWD exemption, which would
make their current "ordinary discount, VAT still applied" treatment a bug.

Checking the UI itself resolves this. The ordering screen's own help text
(`templates/pos/pos_ordering.html`, saved verbatim in
`docs/evidence/discount_computation_verification_89/pos_ordering_help_text.html.txt`)
already states:

> "SC2 = Senior Citizen (20% discount, VAT-exempt), PWD2 = PWD (20%
> discount, VAT-exempt). For CSC, CPWD, EMP, SD, and Family, check your
> branch's posted discount policy for the applicable rate before
> applying."

So `CSC`, `CPWD`, `EMP`, `SD`, and `FAMILY` were deliberately built as
**branch-level / store promo discounts** — rate set by branch policy, not
by law — distinct from the two government-mandated exemptions. Treating
them as ordinary (VAT-applied) discounts is correct as designed, not a
bug. **No code change is needed for this part either.**

## 3. Real usage in the system today

Querying the dev database directly (full queries and output saved in
`docs/evidence/discount_computation_verification_89/real_discount_usage_queries.txt`):

- **Transaction-level discounts:** only `SC2` has ever been used —
  **366 transactions**. `PWD2`, `CSC`, `CPWD`, `EMP`, `SD`, `FAMILY`, and
  `SPECIAL_DISCOUNT` have **zero** uses anywhere in the database.
- **Item-level (per-product) discounts:** zero uses of any discount
  category at all.
- Of those 366 `SC2` transactions, every single one traces to the demo
  seed cashier accounts established in item #126
  (`cashier_batangas`: 174, `cashier_lipa`: 192) — **not** confirmed real
  client transactions. There is currently no evidence that any discount
  category, including `SC2`, has been used on a genuine client sale.

## 4. What remains open for the client/adviser

This narrows the original six-code open question down to three concrete
points, none of which code or data alone can resolve:

1. Confirm `SC2`/`PWD2` are the labels staff should see and that the 20%
   VAT-exempt treatment matches how the client's branches actually apply
   the Senior Citizen / PWD discount at the register.
2. Confirm whether `CSC`, `CPWD`, `EMP`, `SD`, `FAMILY`, and
   `SPECIAL_DISCOUNT` are real discount types the client's branches
   currently use (and at what rates, per branch policy), or whether some
   or all are unused placeholders from the reference design that should
   be trimmed from the dropdown.
3. Confirm whether the 20% SC2/PWD2 discount should be system-enforced
   (auto-applied, not manually typed) rather than left as free-text entry
   — the code currently never assumes a rate; the cashier types an amount
   or percentage every time.

## 5. Test evidence

No source code was changed for this item (it is a verification-only
task), so no new or modified tests apply. The existing discount/VAT logic
is already covered by the pre-existing test suite
(`apps/pos/tests/test_payment_and_inventory.py` and related).

## 6. What this document does and does not establish

**This document establishes:**
- SC2/PWD2's VAT-exempt treatment is legally correct under RA 9994/RA
  10754.
- CSC/CPWD are intentionally distinct from SC2/PWD2 in the code and UI,
  not a bug.
- The real, current usage of every discount category in the dev database.

**This document does not establish:**
- Whether `CSC`, `CPWD`, `EMP`, `SD`, `FAMILY`, or `SPECIAL_DISCOUNT` are
  actually needed by the client's branches — that is a business-policy
  question for the client/adviser, not something derivable from code or
  data.
- Whether the 20% rate should become system-enforced — a product decision
  for the client to make, not a code defect to fix unilaterally.
- Anything about real-world discount usage, since the only discount
  activity found in the database traces to demo/seed accounts, not
  confirmed real client transactions (consistent with item #126's
  broader data-provenance finding).
