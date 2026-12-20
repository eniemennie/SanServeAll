# SanServeAll — Maintenance & Support Plan

Prepared: 2026-12-20, in response to the Dean's 3rd compliance review,
concern #5 ("Identify who will be responsible for system maintenance,
scheduled tasks, backups, and restoration after turnover").

This document describes the system's actual, already-built maintenance
mechanisms (how failures are detected and surfaced, what the backup/restore
process is, and what the four scheduled jobs do), and then names the open
decision that still needs the client's input: **who at Jorge's Casa de Sans
Rival will own these responsibilities after turnover.**

## 1. What the system already does on its own

SanServeAll does not require someone to manually watch it day-to-day. Four
scheduled jobs run automatically every night/morning (all times are server
local time, config/scheduler.py):

| Job | Schedule | Purpose |
|---|---|---|
| Nightly forecast | 2:00 AM | Generates demand forecasts for all products |
| Nightly risk classification | 2:30 AM | Scores inventory risk (Low/Medium/High) using the fresh forecast |
| Nightly insight generation | 3:00 AM | Generates Gemini-powered (or template-fallback) decision-support insights |
| Daily low-stock alert | 6:00 AM | Checks stock levels before opening hours, so a shortage can still be acted on same-day |

**If a job fails**, it does not fail silently. Per `apps/forecasting/jobs.py`
and `apps/inventory/jobs.py`: every job logs its own duration and outcome
(item #40), and on failure sends an email alert automatically — to
whatever address is set in `SystemConfiguration.admin_alert_email` (editable
by an Owner/Admin in the system itself, no code change needed), or to
Django's `ADMINS` setting if that field is left blank. The job itself still
re-raises the error after sending the alert, so the failure stays visible
in server logs too — it's never swallowed silently.

**Jobs also survive server restarts.** The scheduler (APScheduler) uses a
persistent job store in the same database Django already uses, so a
PythonAnywhere restart doesn't drop a pending scheduled run.

## 2. Backups and restoration

A backup script (`backend/scripts/backup_media_and_db.sh`) exists and has
been verified end-to-end (item #129, PR #291):

- Takes a live-safe SQLite backup (using `sqlite3 .backup`, not a raw file
  copy — the deployment runs in WAL mode, so a plain copy can capture a
  database mid-write and produce a corrupt snapshot).
- Also archives the `media/` folder (uploaded files).
- A real restoration drill confirmed the backup is genuinely restorable:
  integrity check passed, row counts matched the source, and a fresh copy
  opened correctly through a live Django session.

**What is not yet in place:** the script currently writes backups to the
same server the live system runs on — there is a `TODO` in the script
itself noting that an on-server-only backup doesn't protect against disk
failure. Copying backups to a second, off-server location (e.g., cloud
storage) is the recommended next step, and running this script itself as a
scheduled task (it is currently a manual/cron-invokable script, not yet
wired into PythonAnywhere's own Scheduled Tasks) is part of the same
decision below.

## 3. What still needs a decision from the client

The system's technical safety nets (alerting, logging, a tested backup/
restore process) are already built and verified. What is **not** a
technical question, and genuinely needs the Business Owner's decision, is:

- **Who receives the failure-alert emails after turnover?** (Set via
  `SystemConfiguration.admin_alert_email` in the system's own settings —
  takes one person a minute to configure once a name is decided.)
- **Who is responsible for periodically checking that scheduled jobs are
  still running** (e.g., glancing at PythonAnywhere's Tasks tab, or simply
  watching for the alert emails above)?
- **Who runs or verifies backups**, and how often should the off-server
  copy step be added to the routine?
- **Who has the technical ability (or a support contact) to perform a
  restore** if it's ever needed?

> **Maintenance Owner:** _[Name/role — pending Business Owner confirmation]_
> **Backup Verification Owner:** _[Name/role — pending Business Owner confirmation]_
> **Escalation contact (if the above is unavailable):** _[pending]_

Once the Business Owner names the responsible party/parties, this section
can be filled in directly — no further technical work is needed to support
whatever answer they give.
