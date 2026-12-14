"""
Orchestrates the KaHero batch-import pipeline (Row 7.3): validate file ->
stage rows -> ingest into pos models -> mark KaheroImportBatch
complete/failed.

Critical rule: rows ingested here become COMPLETED SalesTransaction/
SalesItem rows directly -- they do NOT go through pos.services.
complete_sale_payment(), because that function's real-time inventory
deduction hook must never run for KaHero-branch sales (Phase 2/3
architecture decision, already enforced once in pos/services.py). This
pipeline creates already-completed historical sales; there is nothing to
deduct in real time for data that describes the past.
"""

import logging
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta

from django.db import transaction as db_transaction
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from apps.inventory.models import Product
from apps.kahero_integration.models import KaheroImportBatch
from apps.kahero_integration.parsers import ParseError, parse_kahero_file
from apps.pos.models import SalesItem, SalesTransaction

logger = logging.getLogger(__name__)


def _resolve_product(product_name):
    """Looks up a product by name, case-insensitive. Returns None if no
    match -- callers treat this as a row-level error rather than silently
    auto-creating a product from what might be a typo in the export."""
    return Product.objects.filter(name__iexact=product_name.strip()).first()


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
            # parse_datetime only handles full datetimes; a date-only
            # string like "2026-08-01" needs parse_date + combining with
            # a time component before it's usable here.
            parsed_date = parse_date(str(raw_value))
            if parsed_date is None:
                return None
            naive = datetime.combine(parsed_date, datetime.min.time())

    if timezone.is_aware(naive):
        return naive
    return timezone.make_aware(naive)


def _fail_batch(batch, message):
    """Backend gap assessment item 27: the one, final line of defense.
    Forces the batch to a terminal FAILED status with the error logged,
    rather than letting an unanticipated exception propagate into an
    uncaught 500 -- which would also leave the batch stuck at
    PROCESSING forever, since the normal completion code below would
    never run to move it anywhere else."""
    batch.status = KaheroImportBatch.Status.FAILED
    batch.error_log = [{"row": None, "message": message}]
    batch.completed_at = timezone.now()
    batch.save()
    return batch


def process_kahero_upload(branch, uploaded_by, uploaded_file):
    """Entry point for Row 7.1's upload view. Creates the audit batch
    record first (so even a file that fails to parse at all still leaves
    a record of the attempt), then parses and ingests.

    Backend gap assessment item 27: file-level parse errors and
    per-row ingestion errors were already handled gracefully, but
    nothing caught an unanticipated exception mid-parse or mid-batch
    (e.g. a DB issue) -- that would crash the whole request with an
    uncaught 500 and leave the batch stuck at PROCESSING forever
    instead of a terminal state. This function now never raises: any
    unexpected exception is logged and converted into a FAILED batch,
    same as a normal, anticipated failure.
    """
    batch = KaheroImportBatch.objects.create(
        branch=branch,
        uploaded_by=uploaded_by,
        uploaded_file=uploaded_file,
        original_filename=uploaded_file.name,
        status=KaheroImportBatch.Status.PROCESSING,
    )

    try:
        uploaded_file.seek(0)  # the batch's FileField save above already
        # consumed this stream once to write it to disk -- must rewind
        # before pandas can read it too.
        valid_rows, parse_errors = parse_kahero_file(uploaded_file)
    except ParseError as exc:
        return _fail_batch(batch, str(exc))
    except Exception:
        logger.exception(
            "KaHero import batch #%s: unexpected error while parsing the file", batch.pk
        )
        return _fail_batch(
            batch, "An unexpected error occurred while reading this file. Check the server logs."
        )

    try:
        ingested_count, ingestion_errors = _ingest_rows(batch, valid_rows)
    except Exception:
        logger.exception("KaHero import batch #%s: unexpected error during ingestion", batch.pk)
        return _fail_batch(
            batch, "An unexpected error occurred while importing this file. Check the server logs."
        )

    all_errors = [{"row": None, "message": msg} for msg in parse_errors] + ingestion_errors
    batch.total_rows = len(valid_rows) + len(parse_errors)
    batch.success_count = ingested_count
    batch.error_count = batch.total_rows - ingested_count
    batch.error_log = all_errors
    batch.status = (
        KaheroImportBatch.Status.COMPLETED
        if ingested_count > 0
        else KaheroImportBatch.Status.FAILED
    )
    batch.completed_at = timezone.now()
    batch.save()

    return batch


def _build_import_key(product, transaction_date, quantity, unit_price):
    """Backend gap assessment item 4 (Phase 1, critical): KaHero exports
    carry no real external/natural ID, so a re-uploaded (or
    re-processed) file would otherwise re-ingest every row as brand-new
    sales. Builds a composite key from the fields that together
    identify a real-world sale row, stable enough to catch an exact
    re-upload without being so loose it flags two genuinely distinct
    sales (e.g. two different customers buying the same drink on the
    same day) as duplicates."""
    return f"{product.pk}|{transaction_date.isoformat()}|{quantity}|{unit_price}"


def _ingest_rows(batch, rows):
    """Creates a COMPLETED SalesTransaction+SalesItem per valid row.
    Each row is its own atomic unit -- one bad row (e.g. an unmatched
    product) doesn't roll back the rows around it.

    Backend gap assessment item 27: the whole per-row body is wrapped in
    a broad except Exception, so an unanticipated error (a DB issue, a
    malformed row missing an expected key, etc.) is logged and recorded
    as a normal row-level error instead of propagating up and aborting
    every row still left in the batch.
    """
    ingested_count = 0
    errors = []

    for row in rows:
        try:
            product = _resolve_product(row["product_name"])
            if product is None:
                errors.append(
                    {
                        "row": None,
                        "message": (
                            f"Product '{row['product_name']}' not found in catalog -- "
                            "row skipped."
                        ),
                    }
                )
                continue

            try:
                unit_price = Decimal(str(row["unit_price"]))
            except InvalidOperation:
                errors.append(
                    {"row": None, "message": f"Invalid price for '{row['product_name']}'."}
                )
                continue

            transaction_date = _parse_transaction_date(row["transaction_date"])
            if transaction_date is None:
                errors.append(
                    {
                        "row": None,
                        "message": (
                            f"Unreadable or missing transaction date for "
                            f"'{row['product_name']}' ({row['transaction_date']!r}) -- "
                            "row skipped."
                        ),
                    }
                )
                continue

            import_key = _build_import_key(product, transaction_date, row["quantity"], unit_price)

            if SalesTransaction.objects.filter(
                branch=batch.branch, kahero_import_key=import_key
            ).exists():
                errors.append(
                    {
                        "row": None,
                        "message": (
                            f"Duplicate of an already-imported sale for "
                            f"'{row['product_name']}' on {transaction_date.date()} -- "
                            "row skipped."
                        ),
                    }
                )
                continue

            with db_transaction.atomic():
                sales_transaction = SalesTransaction.objects.create(
                    branch=batch.branch,
                    cashier=batch.uploaded_by,
                    status=SalesTransaction.Status.COMPLETED,
                    payment_method=SalesTransaction.PaymentMethod.CASH,
                    amount_tendered=unit_price * row["quantity"],
                    completed_at=transaction_date,
                    kahero_import_key=import_key,
                )
                SalesItem.objects.create(
                    transaction=sales_transaction,
                    product=product,
                    unit_price=unit_price,
                    quantity=row["quantity"],
                )
            ingested_count += 1
        except Exception:
            logger.exception("KaHero import batch #%s: unexpected error ingesting a row", batch.pk)
            errors.append(
                {
                    "row": None,
                    "message": "An unexpected error occurred importing this row -- row skipped.",
                }
            )

    return ingested_count, errors


# Revision #100 (adviser's final review, KaHero Reconciliation): imports
# are manual, periodic file uploads (not a live feed), so flagging a
# branch as "stale" after a single ordinary business day would make the
# badge meaningless noise. A week with no fresh import is a genuine sign
# nobody has synced recently.
KAHERO_STALE_AFTER = timedelta(days=7)


def get_latest_sync(branch):
    """The "latest successful sync" the adviser asked for (Revision #100):
    the completed_at of this branch's most recent COMPLETED
    KaheroImportBatch, or None if it has never had one. A batch that
    finished with warnings (has_warnings) still counts -- it did
    genuinely complete and import real rows; only a FAILED/PENDING/
    PROCESSING batch does not."""
    latest = (
        KaheroImportBatch.objects.filter(branch=branch, status=KaheroImportBatch.Status.COMPLETED)
        .order_by("-completed_at")
        .first()
    )
    return latest.completed_at if latest else None


def is_kahero_sync_stale(branch):
    """True when `branch` is the one branch fed by the KaHero batch-import
    pipeline and its data is stale: no completed import has ever run, or
    the latest one is older than KAHERO_STALE_AFTER. Revision #100 asks
    for this to feed a visible warning on forecasting/analytics screens,
    since a forecast for this branch is only as fresh as its last import
    -- a non-KaHero branch (real-time POS) is never "stale" in this
    sense, so this is always False for one."""
    if not branch or not branch.is_kahero_branch:
        return False
    last_sync = get_latest_sync(branch)
    if last_sync is None:
        return True
    return (timezone.now() - last_sync) > KAHERO_STALE_AFTER


def reconcile_batch(batch):
    """Revision #100 (KaHero Reconciliation): "a report comparing imported
    revenue/qty/transaction counts against the original export file."

    batch.success_count/error_count only ever reflect what happened at
    ingestion time -- they can't catch a sales record later edited or
    deleted through POS/admin screens after the import. This instead
    re-parses the batch's own stored export file (uploaded_file is kept
    on disk, not discarded after ingestion -- see KaheroImportBatch.
    uploaded_file) and, for each row that resolves cleanly (same product/
    price checks _ingest_rows applies), checks whether a matching
    SalesTransaction still exists right now, using the identical
    composite kahero_import_key _ingest_rows itself builds and dedupes
    on.

    Returns a dict:
      - file_total_rows: every row the file has (resolvable or not)
      - file_unresolved_rows: rows that still fail to resolve to a real
        product/valid price today (may differ from the original import's
        error_count if the catalog changed since -- itself worth knowing)
      - matched_in_db: resolvable rows with a live matching transaction
      - missing_from_db: resolvable rows with NO matching transaction
        anymore -- the real reconciliation signal (something that was
        imported has since been removed or never made it in)
      - file_revenue: quantity * unit_price summed over every resolvable
        row, as the file itself states them
      - db_revenue: amount_tendered summed over only the matched
        transactions
      - revenue_diff: db_revenue - file_revenue (0 when nothing drifted;
        negative means the database is missing revenue the file records)

    Returns None when the original file is no longer available on disk
    (e.g. media storage was cleared) -- there is nothing to re-derive
    from, and that absence is itself worth surfacing rather than crashing.
    """
    try:
        if not batch.uploaded_file or not batch.uploaded_file.storage.exists(
            batch.uploaded_file.name
        ):
            return None
    except (ValueError, OSError):
        return None

    try:
        batch.uploaded_file.seek(0)
        valid_rows, parse_errors = parse_kahero_file(batch.uploaded_file)
    except ParseError:
        return None

    unresolved_rows = 0
    matched_in_db = 0
    missing_from_db = 0
    file_revenue = Decimal("0.00")
    db_revenue = Decimal("0.00")

    for row in valid_rows:
        product = _resolve_product(row["product_name"])
        if product is None:
            unresolved_rows += 1
            continue

        try:
            unit_price = Decimal(str(row["unit_price"]))
        except InvalidOperation:
            unresolved_rows += 1
            continue

        transaction_date = _parse_transaction_date(row["transaction_date"])
        if transaction_date is None:
            # Same rejection _ingest_rows applies -- a row with an
            # unreadable date was never actually imported, so it
            # shouldn't count toward file_revenue or be looked up by a
            # key it was never assigned.
            unresolved_rows += 1
            continue

        import_key = _build_import_key(product, transaction_date, row["quantity"], unit_price)
        row_revenue = unit_price * row["quantity"]
        file_revenue += row_revenue

        transaction = SalesTransaction.objects.filter(
            branch=batch.branch, kahero_import_key=import_key
        ).first()
        if transaction is None:
            missing_from_db += 1
        else:
            matched_in_db += 1
            db_revenue += transaction.amount_tendered or Decimal("0.00")

    return {
        "file_total_rows": len(valid_rows) + len(parse_errors),
        "file_unresolved_rows": unresolved_rows,
        "matched_in_db": matched_in_db,
        "missing_from_db": missing_from_db,
        "file_revenue": file_revenue,
        "db_revenue": db_revenue,
        "revenue_diff": db_revenue - file_revenue,
    }
