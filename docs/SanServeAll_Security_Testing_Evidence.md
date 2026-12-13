# Security Testing — Table B-5 Adversarial Demonstration (Item #112)

**Adviser's ask (item #112, `[SYSTEM]`):** "Demonstrate that unauthorized
users cannot access other branches' records by changing URLs, request
parameters or session information. Verify the enforcement of role and
branch permissions at the backend."

This documents the automated, repeatable evidence for that demonstration
— a real Django test client acting as a logged-in, PIN-unlocked Branch
Staff/Cashier attacker, hitting real URLs through the real middleware and
view stack, not a description of the code in the abstract.

## What enforces this at the backend

- **`apps.core.middleware.BranchScopingMiddleware`** re-validates the
  session's `selected_branch_id` against the authenticated user's actual
  assigned branch on *every* request (not only at the moment a branch is
  first selected). A non-Owner/Admin user whose session branch doesn't
  match their own assignment has `request.selected_branch` reset to
  `None` and both `selected_branch_id` and `pos_unlocked` are scrubbed
  from the session outright.
- **View-level ownership filters** (`pos.views.receipt`,
  `pos.views.receipt_escpos_payload`) look sales up by
  `cashier=request.user, branch=request.selected_branch` together, so a
  valid transaction id alone is never enough — it must also belong to
  both the requesting user and their current branch, or the lookup 404s.
- **Service-level re-validation on write paths**
  (`pos.services.add_catalog_item`, `pos.services.add_customized_item`)
  re-resolve the submitted `product_id` against
  `inventory__branch=draft.branch` themselves, rather than trusting that
  a product id reaching the view must have come from that branch's own
  (already-filtered) catalog screen.

## Automated adversarial evidence

### New this pass — `apps/pos/tests/test_security_tampering.py`

A dedicated, explicitly-adversarial test module, run through the full
Django test client against two separately seeded branches/cashiers:

| Test | Attack simulated | Result |
|---|---|---|
| `test_cannot_view_another_branchs_receipt_by_guessing_its_url` | URL tampering: cashier at Branch A requests Branch B's completed-sale receipt URL directly | `404`, no leaked content |
| `test_cannot_pull_another_branchs_receipt_as_the_bluetooth_payload` | Same, against the Bluetooth-print JSON sibling endpoint | `404` |
| `test_tampered_session_branch_is_rejected_on_the_very_next_request` | Session tampering: `selected_branch_id` edited to another branch mid-session, then a real request made | Redirected to branch selection, Branch B's catalog never shown |
| `test_tampered_session_is_scrubbed_not_just_redirected_around` | Same | The poisoned session value is actually cleared (`selected_branch_id`, `pos_unlocked` both removed), not merely worked around for one request |
| `test_tampered_session_never_exposes_the_other_branchs_catalog_content` | Same | Response body never contains the other branch's product name |
| `test_product_never_shown_at_this_branch_does_not_appear_in_its_catalog` | Control check confirming the attack is real (the UI genuinely never offers the other branch's product) | Confirmed absent from the catalog page |
| `test_posting_another_branchs_product_id_does_not_add_it_to_the_cart` | Request-parameter tampering: a crafted POST to `add_catalog_item` names a product id never provisioned at this branch | No line item created for the tampered product |
| `test_posting_another_branchs_product_id_via_customized_item_also_fails_closed` | Same attack against the Customization modal's own submit endpoint | No line item created |

All 8 pass. `black`/`flake8` clean. Full suite: 1445 passed (no
regressions — see the merge PR for the exact count).

### Already covered elsewhere in the suite (not duplicated)

- `apps/accounts/tests/test_rbac_and_2fa.py::TestBranchScopingMiddleware`
  — unit-level proof of the middleware's own re-validation logic
  (`test_branch_staff_with_mismatched_session_branch_is_rejected_and_cleared`).
- `apps/pos/tests/test_payment_and_inventory.py::TestReceiptView
  ::test_cannot_view_another_cashiers_receipt` — same-branch,
  cross-cashier URL tampering on the primary HTML receipt view.
- `apps/pos/tests/test_bluetooth_printing.py::TestReceiptEscposPayloadView`
  — both cross-cashier and cross-branch tampering against the
  Bluetooth-payload endpoint, end-to-end through the real client.

Together, these plus the new module give URL, session, and
request-parameter tampering coverage across both the primary receipt
view and the order-building endpoints, for both the cross-cashier and
cross-branch cases — directly matching the three attack vectors the
adviser's item names.

## What this does not cover

This is POS/receipt/catalog-scoped, the clearest and most
data-sensitive branch boundary in the system. It does not re-run the
same drill against every other branch-scoped screen (e.g. Inventory
Monitoring, Production). Those use the same
`request.selected_branch`/`BranchScopingMiddleware` mechanism verified
here, so the same protection applies, but a dedicated test for each
screen was out of scope for this pass. No source code was changed to
produce this evidence — the protections described above already
existed; this pass only added the adversarial tests themselves.
