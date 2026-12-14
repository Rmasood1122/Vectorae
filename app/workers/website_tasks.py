"""Celery task for the lead website reader (docs/features/lead-website-reader.md).

One hourly beat entry, `lead-website-reader`, on the `default` queue so it
never sits in front of a send. Does nothing while `website_reader_enabled` is
off, which is the default.

Each run settles ONE lead completely and commits before the next (M-92), so a
run that is stopped loses nothing it finished, and stops by itself at a soft
time budget well under the task's limit.

THE SWEEP IS NOT THE ONLY CALLER ANY MORE. The same reader also runs as a
stage of the lead run, per batch, bounded by its own budget
(`leadpilot.leads.websites` in app/workers/lead_tasks.py;
docs/features/run-pipeline-v2-website-stage.md). Both are gated by the one
`website_reader_enabled` flag and both go through `lead_website.settle`, so
neither can read a site the other may not, and a lead the run has just opened
is fresh and the sweep skips it. Nothing here changed when the stage was
added except the one helper it shares.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import select

from app.core.logging import get_logger
from app.workers.celery_app import celery_app

logger = get_logger("workers.website_tasks")

TASK_NAME = "leadpilot.leads.read_websites"
# One lead costs at most five fetches (robots.txt, a second robots.txt when
# the home page redirects to another host of the same site, and three pages).
# safe_fetch.TIMEOUT_SECONDS is a PER-PHASE httpx timeout (connect, then each
# read), not a ceiling on a whole fetch, and the DNS lookup before it has no
# timeout of its own, so no worst case per lead is claimed here. A lead is
# only STARTED inside the budget; a lead that overruns the task's soft limit
# is abandoned unrecorded (SoftTimeLimitExceeded) and read on a later run.
SOFT_BUDGET_SECONDS = 150.0
# Whatever an operator types into website_reader_leads_per_run.
MAX_LEADS_PER_RUN = 200


def _now() -> datetime:
    """The one wall-clock read. Tests pass `now` instead (R-G6)."""
    return datetime.now(timezone.utc)


def _clock() -> float:
    """Elapsed-time clock for the budget. Tests replace it."""
    return time.monotonic()


def _whole_number(value, default: int) -> int:
    # A hand-edited row can hold anything (M-82): fall back to the default,
    # never to "unlimited". The same reading as the run's website stage, which
    # is why it lives in the service (docs/features/run-pipeline-v2-website-
    # stage.md): one rule, read by both callers.
    from app.services import lead_website  # noqa: PLC0415

    return lead_website.whole_number(value, default)


def read_websites_impl(db, *, now: datetime | None = None) -> dict:
    from app.db.models import Lead, LeadStatus  # noqa: PLC0415
    from app.services import lead_website, system_settings  # noqa: PLC0415

    if system_settings.get(db, "website_reader_enabled") is not True:
        return {"skipped": "disabled"}
    defaults = system_settings.DEFAULTS
    per_run = min(_whole_number(system_settings.get(db, "website_reader_leads_per_run"),
                                defaults["website_reader_leads_per_run"][0]),
                  MAX_LEADS_PER_RUN)
    if per_run <= 0:
        return {"skipped": "zero_per_run"}
    refresh_days = _whole_number(system_settings.get(db, "website_reader_refresh_days"),
                                 defaults["website_reader_refresh_days"][0])
    now = now or _now()
    started = _clock()
    counts = {"read": 0, "ok": 0, "copied": 0, "errors": 0, "stopped_early": False}
    lead_ids = lead_website.due_lead_ids(db, now=now, refresh_days=refresh_days,
                                         limit=per_run)
    for lead_id in lead_ids:
        if _clock() - started > SOFT_BUDGET_SECONDS:
            counts["stopped_early"] = True
            break
        try:
            lead = db.execute(select(Lead).where(Lead.id == lead_id)).scalar_one_or_none()
            if lead is None:
                continue
            # A lead the query picked whose domain value cannot be read (a
            # number, blanks) is still SETTLED: it gets a `no_domain` record,
            # or it would be picked first every hour and starve the rest.
            if lead_website.lead_domain(lead) and not lead_website.is_due(
                    lead, now=now, refresh_days=refresh_days):
                continue
            if lead.status is LeadStatus.DROPPED:
                continue
            outcome = lead_website.settle(db, lead, now=now, refresh_days=refresh_days)
            db.commit()
        except SoftTimeLimitExceeded:
            # Out of time mid-lead: nothing of this lead is stored, the leads
            # before it are committed, and the next run starts with this one.
            db.rollback()
            counts["stopped_early"] = True
            break
        except Exception as exc:  # noqa: BLE001 -- one lead never stops the run
            db.rollback()
            counts["errors"] += 1
            # The class only: the text can quote a row or a page.
            logger.error("lead_website_settle_failed", lead_id=str(lead_id),
                         error=type(exc).__name__)
            continue
        if outcome == "copied":
            counts["copied"] += 1
        else:
            counts["read"] += 1
            counts["ok"] += outcome == lead_website.OK
    logger.info("lead_website_run_complete", **counts)
    return counts


@celery_app.task(name=TASK_NAME, bind=True, max_retries=0)
def read_websites(self) -> dict:
    """Hourly: read the websites of a few leads that have none on record.

    Not retried: the next hour's run picks up whatever this one left."""
    from app.db import base  # noqa: PLC0415

    with base.SessionLocal() as db:
        return read_websites_impl(db)
