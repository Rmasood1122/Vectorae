"""Feature Group 9: the daily sending-domain health + blacklist sweep.

On the `default` queue -- outbound DNS/API lookups for one user at a time,
like the other integration checks. Beat runs it once a day; the check is also
available on demand (POST /deliverability/check).
"""

from __future__ import annotations

import logging

from app.db.base import SessionLocal
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(name="app.workers.deliverability_tasks.run_daily_checks")
def run_daily_checks() -> dict:
    from app.services import deliverability  # noqa: PLC0415

    session = SessionLocal()
    try:
        return deliverability.run_all(session)
    finally:
        session.close()


@celery_app.task(name="app.workers.deliverability_tasks.refresh_mailbox_health")
def refresh_mailbox_health() -> dict:
    """Part 1 Feature 4: the per-mailbox health sweep.

    Runs every few hours rather than daily, because the two signals it exists
    to catch -- a complaint spike and a volume spike -- do their damage inside
    a day. The DOMAIN sweep above stays daily: DNS records and blocklist
    entries do not change between breakfast and lunch.

    It also asks again about link hosts that stopped answering, so one that
    recovers is used again without anybody pressing Verify.
    """
    from app.services import link_domains, mailbox_health  # noqa: PLC0415

    session = SessionLocal()
    try:
        result = mailbox_health.refresh_all(session)
        try:
            result["link_domains"] = link_domains.recheck_failing(session)
        except Exception:  # noqa: BLE001 -- the health result stands without it
            logger.exception("link domains could not be rechecked")
            session.rollback()
            result["link_domains"] = None
        return result
    finally:
        session.close()


@celery_app.task(name="app.workers.deliverability_tasks.import_postmaster_spam_rates")
def import_postmaster_spam_rates() -> dict:
    """F03: the daily Google Postmaster Tools import of the real Gmail spam
    rate. A no-op unless BOTH deliverability_autopilot_enabled and
    postmaster_import_enabled are on (the importer is UNVERIFIED against a
    live account -- see docs/features/f03-deliverability-autopilot.md)."""
    from app.services import deliverability_autopilot  # noqa: PLC0415

    session = SessionLocal()
    try:
        return deliverability_autopilot.import_all(session)
    finally:
        session.close()
