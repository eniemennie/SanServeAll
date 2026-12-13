# Stock Transfers: Manual/Documentation Accuracy Check (Revision #95)

## What actually happens

`apps/production/models.py::StockTransferOrder` tracks finished goods
moving from the Commissary to a branch through a real, enforced
lifecycle -- not just a logged request:

- **PROCESSING**: stock leaves the commissary's `Inventory` the moment
  the transfer order is created. Once dispatched, it is no longer
  counted as available there.
- **IN_TRANSIT**: while in this state, the quantity is accounted for
  by the `StockTransferOrder` row alone -- not double-counted as
  available at either the source or destination branch.
- **DELIVERED**: only at this point is the destination branch's
  `Inventory` actually credited. This is the ledger-confirmed moment --
  nothing lands in the receiving branch's usable stock until delivery
  is explicitly confirmed.

Status only moves forward (`advance_stock_transfer_status`):
PROCESSING -> IN_TRANSIT -> DELIVERED. This directly resolves any
"not tied to physical delivery" concern -- a transfer can't silently
credit a branch's inventory before the goods have actually arrived.

## Manuscript / Installation-User-Manual correction

Any lingering wording describing stock transfers as merely "tracking
requests" should be corrected to describe the actual three-stage,
ledger-enforced lifecycle above, with the explicit note that
destination-branch inventory is only credited at DELIVERED. No source
code changed -- the behavior itself already matches what's described
here; only the user-facing documentation needed correcting.
