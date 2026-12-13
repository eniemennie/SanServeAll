# GCash Recording: Scope Clarification (Revision #92)

## What exists

No payment-gateway integration code exists anywhere in the repository
for GCash (or Card, or Other Digital Banks). `complete_sale_payment`
simply stores the chosen `payment_method` and sets
`amount_tendered = total` for all three non-cash methods (see
`docs/SanServeAll_FR01_Payment_Processing_Scope.md`, Revision #27, for
the full payment-processing picture). There is no API call to GCash, no
webhook, no transaction reference returned by a payment processor --
"GCash" here means "the cashier selected the GCash button and the sale
is recorded as having been paid via GCash," nothing more.

## Duplicate-payment protection

This still benefits from the same protection every sale gets: the
atomic DRAFT -> COMPLETED transition with `select_for_update()`
(Revision #93/the POS Double-submission guard) blocks a transaction
from being finalized twice, regardless of payment method. So while
there's no gateway to reconcile against, there's also no way for a
GCash-marked sale to be double-recorded through this system.

## Manuscript correction

The manuscript should not describe this as "GCash integration," since
no integration with GCash's actual systems exists. It should instead
describe it accurately as payment-method *recording*: a cashier marks
how a sale was paid, with no verification against GCash itself. No
source code changed functionally -- this is a wording-only correction.
