"""Dated, sourced evidence about one lead.

docs/features/run-pipeline-v2-lead-evidence.md. P0.3 of
docs/program/run-pipeline-v2/STEPS.yaml.

WHY ITS OWN TABLE. The obvious home for "what we found out about this lead"
is `leads.enrichment_json`, and it is the wrong one: every lead stage rewrites
that blob wholesale, so one stage's write erases another's (MEMORY M-52), and
the merge rule that would stop that is deferred (P0.5). A row here cannot be
overwritten by a stage that knows nothing about it.

WHY EVERY ROW IS DATED AND SOURCED. `observed_at` is when the thing was
observed to be true, not when we wrote it down, and `source` is who says so.
Without the first, a problem found three years ago and long since fixed is
indistinguishable from one found this morning; without the second, nothing can
be checked. Both are NOT NULL in the schema and refused here as well, because
a row missing either is worth nothing and is worse than no row -- it reads as
evidence.

NOTHING HERE DECIDES ANYTHING. This module stores and reads observations. It
holds no freshness threshold and no send rule: whether a stale or fixed
problem may be mailed about is a product decision that is not taken here
(R-C1).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import Lead, LeadEvidence, User
from app.services import crm_service

logger = get_logger(__name__)

# `lead_evidence.kind`. Lengths asserted against the column in
# tests/test_lead_evidence.py (M-100: SQLite does not enforce String(n)).
PAIN = "pain"
WEBSITE_PROBLEM = "website_problem"
HIRING_SIGNAL = "hiring_signal"
FUNDING = "funding"
TECH_STACK = "tech_stack"
NEWS = "news"
KINDS: tuple[str, ...] = (PAIN, WEBSITE_PROBLEM, HIRING_SIGNAL, FUNDING, TECH_STACK, NEWS)

# `lead_evidence.source`: who says so. Not a closed set -- a named provider
# added later is a string, not a migration -- but these are the ones in use,
# and their lengths are asserted too.
SOURCE_WEBSITE = "company_website"
SOURCE_APOLLO = "apollo"
SOURCE_HUNTER = "hunter"
SOURCE_NEWSAPI = "newsapi"
SOURCE_DATASET = "licence_registry"
SOURCE_OPERATOR = "operator"
SOURCES: tuple[str, ...] = (SOURCE_WEBSITE, SOURCE_APOLLO, SOURCE_HUNTER,
                            SOURCE_NEWSAPI, SOURCE_DATASET, SOURCE_OPERATOR)


def _now(now: datetime | None = None) -> datetime:
    return now or datetime.now(timezone.utc)


def record(db: Session, lead: Lead, *, kind: str, source: str,
           observed_at: datetime | None, summary: str | None = None,
           source_ref: str | None = None, detail: dict | None = None,
           pipeline_run_id: uuid.UUID | None = None,
           now: datetime | None = None, commit: bool = True) -> LeadEvidence:
    """Store one observation, or refresh the one already stored.

    The same (lead, kind, source, observed_at) seen again on a later run is the
    SAME observation: its text and detail are refreshed and `observed_at` is
    left alone, because re-reading a page today does not make what it describes
    newly true.
    """
    if kind not in KINDS:
        raise ValueError(f"unknown evidence kind: {kind!r}")
    if not (source or "").strip():
        raise ValueError("evidence needs a source: who says so")
    if observed_at is None:
        raise ValueError("evidence needs observed_at: when it was observed to be true")

    existing = db.execute(select(LeadEvidence).where(
        LeadEvidence.lead_id == lead.id, LeadEvidence.kind == kind,
        LeadEvidence.source == source,
        LeadEvidence.observed_at == observed_at)).scalars().first()
    if existing is not None:
        if summary is not None:
            existing.summary = summary
        if source_ref is not None:
            existing.source_ref = source_ref
        if detail is not None:
            existing.detail_json = detail
        if pipeline_run_id is not None:
            existing.pipeline_run_id = pipeline_run_id
        if commit:
            db.commit()
            db.refresh(existing)
        return existing

    row = LeadEvidence(lead_id=lead.id, pipeline_run_id=pipeline_run_id, kind=kind,
                       source=source, source_ref=source_ref, observed_at=observed_at,
                       recorded_at=_now(now), summary=summary, detail_json=detail)
    db.add(row)
    if commit:
        db.commit()
        db.refresh(row)
    else:
        db.flush()
    # No summary, no reference and no lead identifier in the log line (R-S5,
    # GAP-SEC-01): the kind and the source are not personal data.
    logger.info("lead_evidence_recorded", kind=kind, source=source,
                observed_at=observed_at.isoformat())
    return row


def mark_fixed(db: Session, evidence: LeadEvidence, *, now: datetime | None = None,
               commit: bool = True) -> LeadEvidence:
    """Record that the observed problem was seen to be put right.

    The FIRST such sighting stands: a later one does not move the date, or a
    repeated check would keep reporting the problem as newly fixed.
    """
    if evidence.fixed_at is None:
        evidence.fixed_at = _now(now)
        if commit:
            db.commit()
            db.refresh(evidence)
    return evidence


def for_lead(db: Session, lead_id: uuid.UUID, user: User, *,
             kind: str | None = None, limit: int = 200) -> list[LeadEvidence]:
    """One lead's evidence, newest observation first.

    Owner-scoped through `crm_service.owned_lead`, which answers 404 for
    another account's lead and runs BEFORE the query, so not one row of
    another account is read (R-C4).
    """
    crm_service.owned_lead(db, lead_id, user)
    query = select(LeadEvidence).where(LeadEvidence.lead_id == lead_id)
    if kind is not None:
        query = query.where(LeadEvidence.kind == kind)
    return list(db.execute(query.order_by(LeadEvidence.observed_at.desc())
                           .limit(limit)).scalars().all())


def live_for_lead(db: Session, lead_id: uuid.UUID, *,
                  limit: int = 200) -> list[LeadEvidence]:
    """The observations not yet seen to be fixed, newest first.

    No owner check and no freshness rule: an internal read for the pipeline,
    which already holds the lead it is working on. Reaching it from a route or
    a connector tool goes through `for_lead`.
    """
    return list(db.execute(
        select(LeadEvidence).where(LeadEvidence.lead_id == lead_id,
                                   LeadEvidence.fixed_at.is_(None))
        .order_by(LeadEvidence.observed_at.desc()).limit(limit)).scalars().all())


def count_for_lead(db: Session, lead_id: uuid.UUID) -> int:
    return db.execute(select(func.count()).select_from(LeadEvidence)
                      .where(LeadEvidence.lead_id == lead_id)).scalar_one()
