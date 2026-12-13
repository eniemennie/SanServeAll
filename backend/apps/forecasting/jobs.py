"""
Scheduled-job entrypoints registered in config/scheduler.py (Row 10.3,
Row 11.1, Row 11.2). This module is intentionally thin -- logging and
failure-alerting live here; the actual logic lives in services.py so it
can be tested directly without going through APScheduler at all.
"""

import logging
import time

from django.core.mail import mail_admins, send_mail

logger = logging.getLogger(__name__)


def _send_failure_alert(subject, message):
    """Sends a job-failure alert to SystemConfiguration.admin_alert_email
    (Row 12.2) when one is configured; falls back to Django's ADMINS
    setting (mail_admins) otherwise. Never lets an alerting failure
    itself crash the job."""
    try:
        from apps.system_config.models import SystemConfiguration

        config = SystemConfiguration.load()
        if config.admin_alert_email:
            send_mail(
                subject=subject,
                message=message,
                from_email=None,  # uses DEFAULT_FROM_EMAIL
                recipient_list=[config.admin_alert_email],
            )
        else:
            mail_admins(subject=subject, message=message)
    except Exception:
        # If email isn't configured at all (e.g. local dev), don't let
        # the alerting mechanism itself crash the job.
        logger.exception("Failed to send failure-alert email")


def run_forecast_job():
    """The actual scheduled entry point. Wraps run_forecast_for_all_products
    with logging and an admin email alert on failure (Phase 3 revision:
    a silently-broken scheduled job going unnoticed for weeks is a real
    production risk once this is a live business system).

    Revision #40: logs how long the job actually took (start to finish,
    success or failure) -- previously nothing recorded a processing-
    duration metric anywhere, so a job silently getting slower over time
    (e.g. as the product/branch count grows) would go unnoticed until it
    started missing its scheduled window entirely."""
    from apps.forecasting.services import run_forecast_for_all_products
    from apps.system_config.models import SystemConfiguration

    start = time.perf_counter()
    try:
        config = SystemConfiguration.load()
        results = run_forecast_for_all_products(steps=config.default_forecast_days)
        elapsed = time.perf_counter() - start
        logger.info(
            "Forecast job completed in %.2fs: %s succeeded, %s failed",
            elapsed,
            results["succeeded"],
            len(results["failed"]),
        )
        if results["failed"]:
            logger.warning("Forecast job had failures: %s", results["failed"])
        return results
    except Exception:
        elapsed = time.perf_counter() - start
        logger.exception("Forecast job failed entirely after %.2fs", elapsed)
        _send_failure_alert(
            "SanServeAll: Forecast job failed",
            "The scheduled Holt-Winters forecast job raised an unhandled exception. Check logs.",
        )
        raise


def run_risk_classification_job():
    """Scheduled entry point for Row 11.1. Same logging/alerting pattern
    as run_forecast_job, including the Revision #40 duration logging."""
    from apps.forecasting.services import run_risk_classification_for_all_inventory

    start = time.perf_counter()
    try:
        scores = run_risk_classification_for_all_inventory()
        elapsed = time.perf_counter() - start
        high_risk_count = sum(1 for s in scores if s.risk_level == "HIGH")
        logger.info(
            "Risk classification job completed in %.2fs: %s items scored, %s high-risk",
            elapsed,
            len(scores),
            high_risk_count,
        )
        return scores
    except Exception:
        elapsed = time.perf_counter() - start
        logger.exception("Risk classification job failed entirely after %.2fs", elapsed)
        _send_failure_alert(
            "SanServeAll: Risk classification job failed",
            "The scheduled inventory risk classification job raised an "
            "unhandled exception. Check logs.",
        )
        raise


def run_insight_generation_job():
    """Scheduled entry point for Row 11.2. Runs after risk classification
    (see config/scheduler.py job ordering) so it summarizes fresh data.
    Includes the Revision #40 duration logging."""
    from apps.forecasting.services import generate_insights_for_all_branches

    start = time.perf_counter()
    try:
        insights = generate_insights_for_all_branches()
        elapsed = time.perf_counter() - start
        ai_generated_count = sum(1 for i in insights if i.generated_by_ai)
        logger.info(
            "Insight generation job completed in %.2fs: %s insights, %s from live AI call",
            elapsed,
            len(insights),
            ai_generated_count,
        )
        return insights
    except Exception:
        elapsed = time.perf_counter() - start
        logger.exception("Insight generation job failed entirely after %.2fs", elapsed)
        _send_failure_alert(
            "SanServeAll: Insight generation job failed",
            "The scheduled AI insight generation job raised an unhandled " "exception. Check logs.",
        )
        raise
