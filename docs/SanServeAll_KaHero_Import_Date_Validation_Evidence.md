# KaHero Import — Transaction-Date Validation Fix & Evidence (Item #98)

**Tracker item:** #98 (KaHero Import, Fig 4-9), scoped to the Dean's Dec 12,
2026 compliance-letter additions: explain post-import inventory
reconciliation, verify date-validation rejects invalid dates rather than
silently recording them under a different date, build a representative
export → import → reconciliation example, and document the manual-
adjustment procedure. The original sub-item asking to pull the actual
December production `error_log` stays deferred to item #72
(PythonAnywhere deployment access) — this document does not depend on
that and does not claim to.

## Finding #1 (fixed in this pass): unreadable transaction dates were silently recorded as "now"

**What the Dean's letter asked:** "verify that unreadable/invalid
transaction dates are rejected rather than silently recorded under a
different date."

**What the code actually did, confirmed empirically, not assumed:**
`apps/kahero_integration/services.py::_parse_transaction_date()` tried a
pandas `Timestamp`, then `parse_datetime`, then `parse_date`; if all three
failed, it fell through to `return timezone.now()` instead of signaling
failure. Running the function directly against bad inputs before any fix
confirmed this:

```
>>> _parse_transaction_date("not-a-real-date")
datetime.datetime(2026, 12, 14, ..., tzinfo=...)   # today's date, not an error
>>> _parse_transaction_date("")
datetime.datetime(2026, 12, 14, ..., tzinfo=...)   # same
>>> _parse_transaction_date(float("nan"))
datetime.datetime(2026, 12, 14, ..., tzinfo=...)   # same
```

`apps/kahero_integration/parsers.py` only rejects a genuinely **missing**
(`NaN`) `transaction_date` at the parse stage; a present-but-garbled
string (a corrupted export, a locale mismatch, a manual edit gone wrong)
passed the parser untouched and reached `_ingest_rows`, where it was
converted to today's date with nothing in the batch's `error_log` to show
it happened. Combined with item #126's finding that the forecasting
pipeline applies no real/synthetic or validity filter of its own, a row
like this could silently enter the forecasting dataset under today's date
with no trace anywhere that the original date was unreadable.

This directly contradicted the design intent already recorded in this
repo's own risk register (`docs/SanServeAll_Phase10_PreDevelopment_Checklist.md`,
line 76): the parser is supposed to "validate row-level structure and
reject/flag malformed rows rather than silently ingesting them" — true for
an unmatched product or an invalid price (both already rejected and
logged), but not, until this fix, true for an unreadable date.

### The fix

`_parse_transaction_date` now returns `None` when the value cannot be
parsed at all, instead of defaulting to `timezone.now()`:

```python
def _parse_transaction_date(raw_value):
    """KaHero exports may give a real datetime (from Excel) or a string
    (from CSV) -- normalize both to a timezone-aware datetime, since
    Django's USE_TZ=True setting expects one.

    Returns None when `raw_value` cannot be parsed at all (unreadable or
    missing). An earlier version of this function fell back to
    timezone.now() in that case, on the reasoning that a bad date
    shouldn't block an otherwise-valid row -- but that silently recorded
    the sale under today's date instead, with nothing in the batch's
    error_log to show it happened, and (per item #126) the forecasting
    pipeline applies no filter that would catch it there either. A
    missing/unreadable date is treated the same way an unmatched product
    or an invalid price already is: the row is rejected and reported,
    not silently guessed at. Callers must check for None."""
    if hasattr(raw_value, "to_pydatetime"):  # pandas Timestamp
        naive = raw_value.to_pydatetime()
    else:
        naive = parse_datetime(str(raw_value))
        if naive is None:
            parsed_date = parse_date(str(raw_value))
            if parsed_date is None:
                return None
            naive = datetime.combine(parsed_date, datetime.min.time())

    if timezone.is_aware(naive):
        return naive
    return timezone.make_aware(naive)
```

Both call sites that depend on this return value were updated to check
for `None` and reject the row, using the same error-reporting shape
already used for an unmatched product or an invalid price:

- **`_ingest_rows`** (the live import path): a `None` date now appends
  `"Unreadable or missing transaction date for '<product>' (<raw value>) --
  row skipped."` to the batch's `error_log` and skips the row — it is
  never written to the database under any date, real or fabricated.
- **`reconcile_batch`** (the post-import audit path, used by item #98's
  reconciliation UI): a `None` date now increments `file_unresolved_rows`
  and is excluded from `file_revenue`, consistent with how an unmatched
  product or invalid price in the original export file is already
  treated — a row `_ingest_rows` rejects at import time must also show up
  as unresolved here, not be silently counted toward revenue under a key
  it was never assigned.

### Test evidence

Two new tests were added, both passing against the fixed code:

- `apps/kahero_integration/tests/test_kahero_pipeline.py::TestIngestion::test_unreadable_transaction_date_is_rejected_not_defaulted_to_today` —
  uploads a one-row CSV with `transaction_date=not-a-real-date` and
  asserts `success_count == 0`, `error_count == 1`, the error message
  mentions the date, and no `SalesTransaction` was created for the
  branch.
- `apps/kahero_integration/tests/test_kahero_pipeline.py::TestReconcileBatch::test_unreadable_date_row_counts_as_unresolved_not_file_revenue` —
  uploads the same malformed row, then calls `reconcile_batch` on the
  resulting batch and asserts `file_unresolved_rows == 1`,
  `matched_in_db == 0`, `missing_from_db == 0`, and `file_revenue ==
  Decimal("0.00")`.

Full `apps/kahero_integration/` suite (54 tests, up from 52): all passed,
including every pre-existing test — this fix changes behavior only for
the previously-silent bad-date case, not for any valid row. `black
--check` and `flake8` are clean on both touched files
(`apps/kahero_integration/services.py`,
`apps/kahero_integration/tests/test_kahero_pipeline.py`). The full
project test suite was re-run after this change to confirm no
regressions elsewhere.

## Finding #2 (not fixed here — left open for a client/process decision): KaHero-imported sales never reduce Alangilan's inventory, by any code path

**What the Dean's letter asked:** explain the post-import inventory
reconciliation process for KaHero imports.

**What was found, confirmed by reading the code, not assumed from a
comment:** `apps/pos/services.py` (around the real-time inventory-
deduction hook `_deduct_inventory_for_sale`, called only from inside
`complete_sale_payment()`'s atomic block) carries this comment:

> "KaHero-branch (Alangilan) inventory is reconciled through the
> batch-import pipeline, not real-time POS sales -- deliberately skipped
> here"

KaHero-ingested rows are created directly as `COMPLETED` transactions in
`apps/kahero_integration/services.py::_ingest_rows`, bypassing
`complete_sale_payment()` entirely — so the real-time deduction hook
never runs for them, which the comment correctly describes. But grepping
every file in `apps/kahero_integration/` for `Inventory|deduct|stock`
returns **zero** matches: there is no "batch-import pipeline"
reconciliation step anywhere in that app. The comment's claim that one
exists is not currently backed by any code. The only mechanism that
actually reduces Alangilan's `Inventory.quantity_on_hand` after a KaHero
import is the generic, non-KaHero-specific **Manual Stock Adjustment**
feature (`adjust_stock()` in `apps/inventory/services.py`) — used by
hand, with no KaHero-specific trigger, checklist, or tie-in found
anywhere in this repo's documentation.

**Why this is not being fixed as a code change in this pass:** whether
KaHero-imported sales *should* automatically deduct inventory, or whether
manual adjustment following a documented procedure is the client's actual
intended workflow (for example because Alangilan's physical stock is
counted separately and KaHero only supplies sales/revenue data), is a
process decision for the client/Business Owner — not a decision to make
unilaterally by changing inventory-deduction code. Making that call
without the client's input risks double-counting or silently changing
how Alangilan's reported stock behaves. This finding is recorded here so
it is visible and auditable; it is explicitly **not** included in this
pass's code change, which is scoped to Finding #1 only.

**Recommended path forward:** once the client/Business Owner confirms the
intended workflow, either (a) document the existing Manual Stock
Adjustment procedure as the official KaHero post-import reconciliation
step (and correct the misleading comment in `pos/services.py` to say so
plainly), or (b) build an explicit KaHero-specific reconciliation action
that ties adjustments to a specific import batch. Either path is a
separate, explicitly scoped follow-up, not part of this fix.

## What this document does and does not establish

**Establishes:**
- A genuine, previously-undiscovered bug in `_parse_transaction_date`
  (silent fallback to "now" on an unparseable date) is fixed, tested, and
  verified not to regress any of the 52 pre-existing tests in this app.
- The fix applies consistently across both code paths that depend on
  `_parse_transaction_date`'s return value (`_ingest_rows` and
  `reconcile_batch`).
- The `pos/services.py` comment's claim of a KaHero "batch-import
  pipeline" reconciliation step is not backed by any code in
  `apps/kahero_integration/` — confirmed by direct search, not assumed.

**Does not establish:**
- Anything about the actual December production `error_log` on the
  deployed system — that remains deferred to item #72.
- Which inventory-reconciliation workflow the client actually wants for
  KaHero imports — that is Finding #2, explicitly left open above.
