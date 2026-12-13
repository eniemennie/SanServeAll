# FR-01 POS: Payment Processing Scope (Revision #27)

## What the code actually does

`apps/pos/services.py::complete_sale_payment` handles all four payment
modes (Cash, GCash, Debit/Credit Card, Other Digital Banks) uniformly
for the purposes of finalizing a sale -- customization, discounts,
inventory deduction, and the transaction record itself all work
identically regardless of method. The one place they genuinely differ:

- **CASH** is the only method that actually validates the tendered
  amount (`amount_tendered >= total`, rejecting the payment otherwise)
  and computes real change due.
- **GCASH / CARD / OTHER_DIGITAL_BANKS** have no "change" concept --
  the cashier charges the exact total, so the amount actually recorded
  is always exactly `total` regardless of whatever (if anything) was
  posted for `amount_tendered`. No external payment gateway is called
  for any of these (see `docs/SanServeAll_GCash_Recording_Scope.md`,
  Revision #92, for the GCash-specific detail).

## Manuscript correction

FR-01 should state explicitly that only Cash is "processed" in the
sense of a validated amount/change calculation; the other three modes
are "recorded" -- the system logs which method was used and the exact
amount charged, but does not validate an input amount or perform any
gateway integration for them. This is not a functional gap: none of
the three has anything to validate (the amount is always the fixed
total), so there's nothing a cashier could enter incorrectly for GCash/
Card/Other beyond picking the right button. No source code changed.
