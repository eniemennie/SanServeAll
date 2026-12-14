# Backup & Restore Drill — Evidence (Item #129)

**Date:** December 14, 2026
**Scope:** Verifies `backend/scripts/backup_media_and_db.sh` and documents scheduled-job failure/alert behavior, per the Dean's Dec 12 compliance letter ("do not treat 'the script exits 0' as sufficient proof of a working backup" — `deployment/backup/cron_backup_setup.md`).

**What this does and does not cover:** this drill runs against the local development SQLite database only (`backend/db.sqlite3`), not the deployed PythonAnywhere environment. Per the standing instruction, all PythonAnywhere deployment/sync work (item #72) stays deferred until development tasks are complete, so capturing the scheduler's actual execution logs from the live deployed environment and identifying a maintenance owner remain open — see "What remains" below. What this drill establishes is that the backup script itself, unmodified, produces a valid, restorable database snapshot, and it documents the existing (already-implemented, item #40) failure-alerting behavior from the code.

## 1. Backup script run

The script was run exactly as shipped, no source changes, with only its documented `SQLITE_DB_PATH` environment variable pointed at the local dev database instead of its production default:

```
SQLITE_DB_PATH="/home/claude/sanserveall/backend/db.sqlite3" \
  bash backend/scripts/backup_media_and_db.sh
```

Result: exit 0, producing
- `database/backups/media_20261214_220836.tar.gz` (28 KB)
- `database/backups/db_20261214_220836.sqlite3` (6.4 MB, via the script's `sqlite3 ... ".backup ..."` command — the WAL-safe online-backup path, not a raw file copy)

Both files are written under `database/backups/`, which is gitignored (`database/backups/*` with `!database/backups/.gitkeep`) — confirmed via `git status` that nothing from this drill is staged or trackable; the backup files stay local, consistent with the script's own design ("Backups — never committed, only ever local/temporary").

## 2. Backup verification (not just "exit 0")

| Check | Source DB | Backup DB | Result |
|---|---|---|---|
| `PRAGMA integrity_check` | — | `ok` | Pass |
| `accounts_user` count | 11 | 11 | Match |
| `accounts_branch` count | 7 | 7 | Match |
| `pos_salestransaction` count | 6,233 | 6,233 | Match |
| `pos_salesitem` count | 9,967 | 9,967 | Match |
| SHA-256 of full `.dump` (all tables, all rows) | `4d77cb75...19f3419` | `4d77cb75...19f3419` | Identical |

The full-database dump checksum matching exactly confirms the WAL-safe `.backup` snapshot captured every row with no truncation, corruption, or mid-write inconsistency — the specific risk the script's own comments call out for a live WAL-mode database.

The `media_*.tar.gz` archive was extracted separately and its contents (the `kahero_imports/` tree) compared against the live `media/` directory — same directory structure and files present.

## 3. Restoration drill

The backup file was copied to a fresh, unrelated location (`/tmp/restore_drill/restored_test.sqlite3`, outside the project entirely, simulating recovery onto a new environment) and opened two ways:

1. **`sqlite3 ... "PRAGMA integrity_check;"`** on the copied file independently of the original → `ok`.
2. **A real Django ORM session**, with `DATABASES["default"]["NAME"]` pointed at the restored copy (not the original dev DB), successfully:
   - started (including Django's app-ready hooks, which bring up the APScheduler jobstore against the restored file with no errors),
   - queried `User`, `Branch`, `SalesTransaction`, and `SalesItem` through the ORM, returning the same row counts as above,
   - fetched a real row (`User.objects.first()` → `_pintest_cashier`) — confirming the restored file isn't just byte-valid SQLite but a fully functional Django database that the application itself can run against.

This is a genuine restore drill, not a file-copy check: a fresh process, a fresh file path, and the real Django ORM reading real rows back out of it.

## 4. Scheduled-job failure/alert behavior (item #40, already implemented — documented here for the Dean's ask)

Confirmed by reading `backend/config/scheduler.py` and `backend/apps/forecasting/jobs.py` / `backend/apps/inventory/jobs.py`:

- **Persistence:** the scheduler (APScheduler `BackgroundScheduler`) uses a `SQLAlchemyJobStore` pointed at the same database Django uses, so scheduled jobs survive a process/server restart rather than being silently dropped (this is also why the same backup covers job-schedule state, not just business data).
- **Execution window:** only while the web process is running — there is no separate always-on worker. This is a known, accepted constraint of the SQLite + APScheduler architecture documented in `config/scheduler.py`'s own module docstring (Celery+Redis deliberately not used "at this scale").
- **On failure, each job:**
  1. logs the exception with `logger.exception(...)` (so it's visible in server/application logs), and
  2. calls `_send_failure_alert(...)`, which emails `SystemConfiguration.admin_alert_email` if one is configured, falling back to Django's `ADMINS`/`mail_admins` otherwise — and is itself wrapped in a `try/except` so a broken mail configuration can never additionally crash the job it's reporting on.
  3. re-raises, so the failure is still visible to anything else watching the process (e.g. a platform-level error tracker), not swallowed.
- **Duration tracking:** each job logs its elapsed time on both success and failure (item #40's fix — previously no duration metric existed, so a job quietly getting slower over time would have gone unnoticed).

This is existing, already-completed code (item #40) — nothing was changed here. It is restated in this evidence doc because the Dean's letter asks specifically what happens when a scheduled job fails, and the prior item #40 write-up did not include this failure-path detail explicitly.

## 5. What this drill does and does not establish

**Established:**
- The backup script, as shipped, runs cleanly and produces a verifiably complete, restorable database snapshot and a complete media snapshot.
- A restored snapshot is not merely valid SQLite — it is a working Django database the application can run against.
- The existing scheduled-job code already logs and emails on failure, with duration tracking, and the alerting path cannot itself crash a job.

**Not established by this drill (requires the deployed environment, deferred per the standing instruction to finish development work before touching PythonAnywhere — item #72):**
- Actual execution logs from the live PythonAnywhere Scheduled Task (confirming the cron actually fires nightly as configured).
- A restore drill against the real production/staging SQLite file (this used the local dev DB as a safe stand-in, per the user's explicit instruction).
- Confirmation that `sqlite3` CLI and sufficient disk headroom are present in the PythonAnywhere account (this sandbox needed `apt-get install sqlite3`; PythonAnywhere's environment has not been checked).
- The off-server backup copy the script's own `# TODO` flags as still missing — backups currently only live on the same disk as the live system.
- Identification of a specific maintenance owner responsible for verifying backups going forward (an organizational/process decision, not a code or testing question).

## 6. Recommended path forward

Once item #72 (PythonAnywhere deployment/sync) is underway: re-run this same `SQLITE_DB_PATH`-pointed drill against the actual production backup file (using a copy, never the live file, as done here), capture one real nightly Scheduled Task log, decide on and implement the off-server copy step the script's `TODO` already flags, and name a maintenance owner. None of this requires a hosting or database-technology change — consistent with the Dean's letter, which asks only for verification and documentation of what already exists.
