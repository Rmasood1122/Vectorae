"""Lead pipeline — the sourcing chain as Celery tasks.

Chain per batch:  source_leads -> enrich_leads -> qualify_leads
                  -> find_missing_emails -> verify_emails -> finalize_lead_batch

Guarantees (mirroring the M1 engine's resumability rule):
- Idempotent: every stage selects work by lead status, and dedupe is
  enforced both in code and by the DB's unique constraints — re-running a
  stage never duplicates a lead.
- Resumable: each lead commits individually as it advances; a crashed
  stage re-runs and continues with whatever leads are still behind.
- Suppression list is checked at sourcing time AND again whenever a new
  email/phone is discovered. No exceptions — compliance rule.
- F05 Guardrails Studio (system setting guardrails_enabled): the owning
  account's exclusion lists are checked at the same three points.

Each task body is a plain `_impl` function taking a Session, so the test
suite exercises the real logic with SQLite + fake adapters and zero
broker/API usage.
"""

import logging
import time
import uuid
from datetime import datetime, timezone

from celery import chain
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.db.base import SessionLocal
from app.db.models import BatchStage, Lead, LeadBatch, LeadStatus, SuppressionEntry
from app.integrations.base import (
    EmailVerifier,
    LeadSource,
    RawLead,
    get_email_verifier,
    get_lead_source,
)

# Importing the adapter modules registers them.
# Note: Apollo has been removed (open sources only, dataset + Hunter for email verification)
import app.services.dataset_lead_source  # noqa: F401  (lead source "dataset", local DB only)
import app.integrations.hunter  # noqa: F401
from app.integrations.hunter import DataSubjectOptedOut, VerificationPending
from app.integrations.plumbing import CircuitOpenError, ExternalAPIError, RateLimitExceeded

from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------
# Provider factories (tests monkeypatch these two functions)
# --------------------------------------------------------------------------


def _get_source(batch: LeadBatch) -> LeadSource:
    provider = batch.source_provider or settings.lead_source_provider
    if provider == "dataset":
        # The shared business dataset reads the database, and skips the
        # records this strategy already has (docs/features/business-dataset.md).
        from sqlalchemy.orm import object_session  # noqa: PLC0415

        return get_lead_source(provider, session=object_session(batch),
                               strategy_id=batch.strategy_id)
    return get_lead_source(provider)


def _get_verifier(batch: LeadBatch) -> EmailVerifier:
    return get_email_verifier(batch.verifier_provider or settings.email_verifier_provider)


# --------------------------------------------------------------------------
# Suppression — always checked, no exceptions
# --------------------------------------------------------------------------


def suppression_phone(phone: str | None) -> str | None:
    """The ONE form a phone is written to suppression_list in: '+<digits>'.

    A value with no digits at all is kept as given (stripped) -- there is
    nothing to normalise, and the row must still be writable.
    """
    from app.integrations.whatsapp import normalize_phone  # noqa: PLC0415

    raw = (phone or "").strip()
    if not raw:
        return None
    digits = normalize_phone(raw)
    return f"+{digits}" if digits else raw


def _phone_suppressed(session: Session, phone: str) -> bool:
    """Is this number suppressed, in WHATEVER format either side is written?

    NEW-04: this was an exact string comparison, so a STOP recorded as
    '+923001112233' did not block a lead stored as '+92 300-111 2233'.

    Rows written since then are canonical (suppression_phone), so the indexed
    lookup below finds them. Rows written before may be in any format, and
    there is no normalised column to index, so a miss falls back to
    normalising every remaining stored phone. That is a table scan per
    not-suppressed number; it goes away with a normalised column.
    """
    from app.integrations.whatsapp import normalize_phone  # noqa: PLC0415

    raw = phone.strip()
    digits = normalize_phone(raw)
    known_forms = {raw, digits, f"+{digits}"} if digits else {raw}
    if session.execute(
        select(SuppressionEntry.id)
        .where(SuppressionEntry.phone.in_(known_forms)).limit(1)
    ).scalar_one_or_none() is not None:
        return True
    if not digits:
        return False
    stored_phones = session.execute(
        select(SuppressionEntry.phone)
        .where(SuppressionEntry.phone.isnot(None),
               SuppressionEntry.phone.notin_(known_forms))
    ).scalars()
    return any(normalize_phone(stored) == digits for stored in stored_phones)


def is_suppressed(session: Session, email: str | None = None, phone: str | None = None,
                  linkedin: str | None = None) -> bool:
    """True if ANY of the contact's identifiers is suppressed.

    Feature Group 5 added `linkedin` (a profile URL or slug), checked against
    linkedin_suppressions. Every send path passes all three, so a person who
    opted out on one channel is never reached on another.

    Phones are compared normalised (see _phone_suppressed); emails exactly,
    lower-cased, as before.
    """
    if email:
        row = session.execute(
            select(SuppressionEntry.id)
            .where(SuppressionEntry.email == email.lower().strip()).limit(1)
        ).scalar_one_or_none()
        if row is not None:
            return True
    if phone and phone.strip() and _phone_suppressed(session, phone):
        return True
    if linkedin:
        from app.db.models import LinkedInSuppression  # noqa: PLC0415
        from app.services.linkedin_outreach import normalize_profile  # noqa: PLC0415

        profile = normalize_profile(linkedin)
        if profile and session.execute(
            select(LinkedInSuppression.id).where(LinkedInSuppression.profile == profile)
        ).scalar_one_or_none() is not None:
            return True
    return False


# --------------------------------------------------------------------------
# Stage implementations
# --------------------------------------------------------------------------


def _set_stage(session: Session, batch: LeadBatch, stage: BatchStage) -> None:
    batch.stage = stage
    session.commit()


def _lead_exists(session: Session, batch: LeadBatch, raw: RawLead) -> bool:
    conditions = []
    if raw.email:
        conditions.append(Lead.email == raw.email)
    if raw.external_id:
        conditions.append((Lead.source == raw.source) & (Lead.external_id == raw.external_id))
    if not conditions:
        return False
    row = session.execute(
        select(Lead.id)
        .where(Lead.strategy_id == batch.strategy_id, or_(*conditions))
        .limit(1)
    ).scalar_one_or_none()
    return row is not None


def _linkedin_url(payload: dict | None) -> str | None:
    """Feature Group 2/5: the profile URL Apollo reports (top level on search
    rows, person.linkedin_url on enrichment)."""
    from app.services.personalization_context import linkedin_url_from  # noqa: PLC0415

    return linkedin_url_from(payload)


def strategy_lead_count(session: Session, strategy_id: uuid.UUID) -> int:
    """Leads that count toward max_leads_per_strategy: every lead of the
    strategy except DROPPED ones (suppressed, GDPR-erased, rejected)."""
    return int(session.execute(
        select(func.count(Lead.id)).where(Lead.strategy_id == strategy_id,
                                          Lead.status != LeadStatus.DROPPED)
    ).scalar_one() or 0)


def strategy_lead_room(session: Session, strategy_id: uuid.UUID) -> int | None:
    """How many more leads the strategy's owner's plan allows, None = unlimited."""
    from app.core.plans import plan_limit_remaining  # noqa: PLC0415
    from app.db.models import Product, Strategy, User  # noqa: PLC0415

    owner = session.execute(
        select(User).join(Product, Product.user_id == User.id)
        .join(Strategy, Strategy.product_id == Product.id)
        .where(Strategy.id == strategy_id)
    ).scalar_one_or_none()
    if owner is None:
        return None
    return plan_limit_remaining(owner, "max_leads_per_strategy",
                                strategy_lead_count(session, strategy_id))


def source_leads_impl(session: Session, batch_id: uuid.UUID, source: LeadSource | None = None) -> dict:
    batch = session.get(LeadBatch, batch_id)
    _set_stage(session, batch, BatchStage.SOURCING)
    source = source or _get_source(batch)

    # A source that can continue (Apollo) starts where the last search of the
    # same criteria stopped, instead of reading its first page every day and
    # finding only duplicates (app/services/lead_search_cursor.py).
    from app.services import lead_search_cursor  # noqa: PLC0415

    cursor = None
    if lead_search_cursor.can_continue(source):
        raw_leads, cursor = lead_search_cursor.search(session, batch, source)
    else:
        raw_leads = source.search(batch.icp_criteria_json or {}, batch.requested_leads)

    # Plan limit (max_leads_per_strategy), enforced HERE as well as at the API:
    # the API caps the request, but two batches for one strategy can run, and
    # an account can be downgraded between the request and this task.
    remaining = strategy_lead_room(session, batch.strategy_id)

    # F05 Guardrails Studio: the account's own exclusion lists (customers, open
    # deals, churned, do-not-contact). None when the feature is off, and then
    # nothing below changes -- not even the shape of the result.
    from app.services import guardrails  # noqa: PLC0415

    guard_owner = guardrails.active_owner(session, batch.strategy_id)

    added = skipped_duplicate = skipped_suppressed = skipped_plan_limit = skipped_excluded = 0
    for raw in raw_leads:
        if remaining is not None and remaining <= 0:
            skipped_plan_limit += 1
            continue
        # All three identifiers, like every send path: after a GDPR erasure
        # the person's LinkedIn profile is suppressed too, and a LinkedIn-only
        # row of the same person must not be sourced again.
        if is_suppressed(session, raw.email, raw.phone, linkedin=_linkedin_url(raw.raw)):
            skipped_suppressed += 1
            continue
        if guard_owner is not None and guardrails.find_match(
                session, guard_owner, email=raw.email, phone=raw.phone,
                linkedin=_linkedin_url(raw.raw), company=raw.company,
                domains=[raw.company_domain]) is not None:
            skipped_excluded += 1
            continue
        if _lead_exists(session, batch, raw):
            skipped_duplicate += 1
            continue
        session.add(Lead(
            strategy_id=batch.strategy_id,
            batch_id=batch.id,
            source=raw.source,
            external_id=raw.external_id,
            full_name=raw.full_name,
            title=raw.title,
            company=raw.company,
            email=raw.email,
            phone=raw.phone,
            enrichment_json={"raw": raw.raw, "company_domain": raw.company_domain},
            status=LeadStatus.SOURCED,
            linkedin_url=_linkedin_url(raw.raw),
        ))
        try:
            session.commit()  # per-lead commit: crash-safe, resume-safe
            added += 1
            if remaining is not None:
                remaining -= 1
        except IntegrityError:
            session.rollback()  # racing worker inserted it — schema-level dedupe
            skipped_duplicate += 1

    counts = {"added": added, "duplicates": skipped_duplicate, "suppressed": skipped_suppressed,
              "plan_limit": skipped_plan_limit}
    if guard_owner is not None:
        counts["excluded"] = skipped_excluded
    if cursor is not None:
        # Written only now, with every lead inserted: a stage that died
        # part-way leaves none, and the next search covers the same records.
        lead_search_cursor.record(session, batch, cursor)
        counts["search_start"] = cursor["start"]
        counts["search_next"] = cursor["next"]
        counts["search_exhausted"] = cursor["exhausted"]
        if cursor["exhausted"]:
            logger.info("batch %s: the provider has no more people for these criteria "
                        "after record %d; the next search starts again at the first",
                        batch_id, cursor["next"])
    logger.info("batch %s sourced: %s", batch_id, counts)
    return counts


def _opted_out_at_provider(session: Session, lead: Lead) -> None:
    """The email provider (Hunter, HTTP 451) says this person asked it not to
    process their personal data: drop the lead and suppress the person on
    every channel, so they are never sourced or contacted (founder choice,
    2026-10-27)."""
    from app.services import consent  # noqa: PLC0415

    lead.status = LeadStatus.DROPPED
    lead.enrichment_json = {**(lead.enrichment_json or {}),
                            "dropped_reason": "opted_out_at_data_provider"}
    consent.suppress_everywhere(session, lead, source="data_provider",
                                reason="opted_out_at_data_provider",
                                detail="the email provider reported a data-processing objection (HTTP 451)")
    session.commit()


def enrich_leads_impl(session: Session, batch_id: uuid.UUID, source: LeadSource | None = None) -> int:
    batch = session.get(LeadBatch, batch_id)
    _set_stage(session, batch, BatchStage.ENRICHING)
    source = source or _get_source(batch)

    leads = session.execute(
        select(Lead).where(Lead.batch_id == batch_id, Lead.status == LeadStatus.SOURCED)
    ).scalars().all()

    from app.services import guardrails  # noqa: PLC0415

    guard_owner = guardrails.active_owner(session, batch.strategy_id)

    processed = 0
    for lead in leads:
        stored = lead.enrichment_json or {}
        raw = RawLead(
            source=lead.source,
            external_id=lead.external_id,
            full_name=lead.full_name,
            title=lead.title,
            company=lead.company,
            company_domain=stored.get("company_domain"),
            email=lead.email,
            phone=lead.phone,
            raw=stored.get("raw") or {},
        )
        enriched = source.enrich(raw)

        new_email = lead.email or enriched.email
        new_phone = lead.phone or enriched.phone
        # F05: enrichment can reveal who this really is (the company domain,
        # an email) -- an excluded identity is dropped here, before any
        # sequence can be built on it.
        excluded = None if guard_owner is None else guardrails.find_match(
            session, guard_owner, email=new_email, phone=new_phone,
            linkedin=lead.linkedin_url or _linkedin_url(enriched.enrichment),
            company=lead.company or enriched.company,
            domains=[enriched.company_domain, stored.get("company_domain")])
        if is_suppressed(session, new_email, new_phone,
                         linkedin=lead.linkedin_url or _linkedin_url(enriched.enrichment)):
            lead.status = LeadStatus.DROPPED
            lead.enrichment_json = {**stored, "dropped_reason": "suppressed"}
        elif excluded is not None:
            lead.status = LeadStatus.DROPPED
            lead.enrichment_json = {**stored, "dropped_reason": "excluded",
                                    "excluded_by": str(excluded.id)}
        else:
            lead.email = new_email
            lead.phone = new_phone
            lead.full_name = lead.full_name or enriched.full_name
            lead.title = lead.title or enriched.title
            lead.company = lead.company or enriched.company
            lead.linkedin_url = lead.linkedin_url or _linkedin_url(enriched.enrichment)
            lead.enrichment_json = {
                **stored,
                "company_domain": enriched.company_domain or stored.get("company_domain"),
                "enrichment": enriched.enrichment,
            }
            lead.status = LeadStatus.ENRICHED
            # The lead's own timezone, from its location (country / state /
            # provider time_zone), where the send window reads it. Never a
            # fallback zone: see app/services/lead_timezone.py.
            from app.services import lead_timezone as lead_tz  # noqa: PLC0415

            lead_tz.record(lead)
            # Part 1 Feature 10: tag every field this stage actually filled,
            # with the provider that filled it. Never raises -- enrichment has
            # already succeeded and losing a tag must not lose the lead.
            from app.services import provenance  # noqa: PLC0415

            provenance.record_enrichment(session, lead, lead.source or provenance.APOLLO,
                                         commit=False)
        try:
            session.commit()  # per-lead: resume continues from here
        except IntegrityError:
            # enrichment surfaced an email another lead already owns
            session.rollback()
            lead.email = None
            lead.status = LeadStatus.ENRICHED
            session.commit()
        processed += 1
    return processed


def qualify_leads_impl(session: Session, batch_id: uuid.UUID) -> dict:
    """Pre-verification ICP qualification gate.

    Scores each ENRICHED lead with the heuristic scorer (no model call).
    Leads scoring below settings.min_qualification_score are DROPPED before
    any Hunter credit is spent.

    When the gate is off (min_qualification_score == 0) the function is a
    fast no-op.  By default (system setting icp_qualify_all_sources=True)
    the gate applies to every source provider including Apollo.  When the
    setting is False only dataset batches are gated, preserving the old
    behaviour.
    """
    from app.services import lead_scoring, system_settings  # noqa: PLC0415

    batch = session.get(LeadBatch, batch_id)
    _set_stage(session, batch, BatchStage.QUALIFYING)

    threshold = settings.min_qualification_score
    leads = session.execute(
        select(Lead).where(Lead.batch_id == batch_id,
                           Lead.status == LeadStatus.ENRICHED)
    ).scalars().all()

    qualify_all = system_settings.get(session, "icp_qualify_all_sources")
    dataset_only = not qualify_all and batch.source_provider != "dataset"
    if threshold <= 0 or dataset_only:
        return {"qualified": len(leads), "dropped": 0, "skipped": 0}

    icp = batch.icp_criteria_json or {}
    now = lead_scoring._now()
    qualified = dropped = 0
    for lead in leads:
        factors = lead_scoring.factors_for(lead, icp, None, now)
        score = lead_scoring.heuristic_score(factors)
        if score < threshold:
            lead.status = LeadStatus.DROPPED
            lead.enrichment_json = {
                **(lead.enrichment_json or {}),
                "dropped_reason": "below_qualification_score",
                "qualification_score": score,
            }
            session.commit()
            dropped += 1
        else:
            qualified += 1

    logger.info(
        "batch %s qualify: %d passed (score >= %d), %d dropped (source=%s)",
        batch_id, qualified, threshold, dropped, batch.source_provider,
    )
    return {"qualified": qualified, "dropped": dropped, "skipped": 0}


def find_missing_emails_impl(
    session: Session, batch_id: uuid.UUID, verifier: EmailVerifier | None = None
) -> dict:
    batch = session.get(LeadBatch, batch_id)
    _set_stage(session, batch, BatchStage.FINDING_EMAILS)
    verifier = verifier or _get_verifier(batch)

    # Heartbeat, as in the verify stage: recovery and resume treat a batch
    # that wrote nothing for a while as dead. Refreshed at every handover.
    batch.updated_at = datetime.now(timezone.utc)
    session.commit()

    from app.services import domain_lookup  # noqa: PLC0415

    # One chunk per run. Every lead this run touches leaves ENRICHED (found or
    # dropped), so the next run's query continues where this one stopped and
    # needs no cursor.
    leads = session.execute(
        select(Lead).where(Lead.batch_id == batch_id, Lead.status == LeadStatus.ENRICHED)
        .order_by(Lead.id).limit(FIND_CHUNK + 1)
    ).scalars().all()
    more_after_chunk = len(leads) > FIND_CHUNK
    leads = leads[:FIND_CHUNK]
    deadline = _clock() + settings.pipeline_step_timeout_seconds * FIND_TIME_SHARE

    # The counts matter: `errors` in here is the difference between a
    # provider outage and a clean run of negatives, and this return value
    # used to be thrown away (GAP-LV-01).
    # "titled" counts the leads that gained a job title from the people the
    # same (already paid for) domain search returned -- the title gate is what
    # holds a dataset lead at FLAGGED (GAP-LV-16).
    domain_counts = {"looked_up": 0, "found": 0, "rejected": 0, "errors": 0, "titled": 0}

    def _resolve_domain(lead: Lead) -> None:
        """Shared-dataset leads arrive with a business name but usually no
        domain: look it up by name (app/services/domain_lookup.py) so BOTH
        paths below can search for an email. Never sets an email itself.

        ONE lead, immediately before its own search. Looking up the whole
        batch first used the task's time limit on a large batch before any
        email was searched for, and a lookup that found nothing was repeated
        on every retry (GAP-LV-19)."""
        for key, value in domain_lookup.resolve_domains(
                session, batch, verifier, only=[lead]).items():
            domain_counts[key] += value

    def _hand_over_if_unfinished(counts: dict, last_id: uuid.UUID | None,
                                 out_of_time: bool) -> None:
        # A provider pause is not unfinished work: asking again now fails the
        # same way, so the chain goes on and the rest stay recoverable.
        if (out_of_time or more_after_chunk) and not counts.get("stopped"):
            raise StageIncomplete(last_id, counts)

    # F01: with the waterfall on, this stage walks the provider chain instead
    # (find AND verify, stop at the first verified address). Off = the code
    # below.
    from app.services import waterfall_enrichment  # noqa: PLC0415

    if waterfall_enrichment.enabled(session):
        counts, last_id, out_of_time = _find_emails_waterfall(
            session, batch, verifier, leads, deadline, _resolve_domain)
        counts.setdefault("domains", domain_counts)
        _hand_over_if_unfinished(counts, last_id, out_of_time)
        return counts

    from app.services import guardrails  # noqa: PLC0415

    guard_owner = guardrails.active_owner(session, batch.strategy_id)

    found = already_had = dropped = 0
    stopped: str | None = None
    #: Why each dropped lead was dropped. Three different events used to
    #: write the single string "no_email_found", one of them without making
    #: a provider call at all, so 83% of a batch dying was unreadable
    #: (GAP-LV-01).
    by_reason: dict[str, int] = {}

    call_only = 0

    def _drop(lead: Lead, reason: str, **extra) -> None:
        nonlocal dropped, call_only
        # A phone and no email: kept for the call sheet, never for email
        # (docs/features/call-only-leads.md). The helper returns what to drop
        # it with when a decision about the person forbids keeping it.
        kept, reason, more = _keep_for_calling(session, lead, reason)
        if kept:
            call_only += 1
            return
        extra = {**extra, **more}
        lead.status = LeadStatus.DROPPED
        lead.enrichment_json = {**(lead.enrichment_json or {}),
                                "dropped_reason": reason, **extra}
        session.commit()
        dropped += 1
        by_reason[reason] = by_reason.get(reason, 0) + 1

    out_of_time = False
    last_id: uuid.UUID | None = None
    for index, lead in enumerate(leads):
        if index and _clock() >= deadline:
            out_of_time = True
            break
        last_id = lead.id
        if lead.email:
            lead.status = LeadStatus.EMAIL_FOUND
            session.commit()
            already_had += 1
            continue

        _resolve_domain(lead)
        domain = (lead.enrichment_json or {}).get("company_domain")
        if not domain:
            # No domain, so nothing was asked of the email finder. WHY there
            # is no domain is the part that was missing: a provider fault
            # and a clean negative are not the same thing (GAP-LV-01).
            _drop(lead, _no_domain_reason(lead))
            continue
        if not (lead.full_name or "").strip():
            # A domain but nobody to look for. The provider's own guard
            # returns None without a call (app/integrations/hunter.py
            # find_email), which is why this drop was silent.
            _drop(lead, "no_person_name")
            continue
        try:
            email = verifier.find_email(lead.full_name or "", domain)
        except DataSubjectOptedOut:
            _opted_out_at_provider(session, lead)
            dropped += 1
            by_reason["opted_out"] = by_reason.get("opted_out", 0) + 1
            continue
        except (ExternalAPIError, CircuitOpenError) as exc:
            verdict = _finder_failure(exc)
            if verdict == _REJECTED_THIS_LEAD:
                _drop(lead, FINDER_REJECTED, provider_status=exc.status)
                continue
            if verdict == _PROVIDER_PAUSED:
                # This lead and every one after it stay ENRICHED.
                stopped = _stop_finding(session, batch_id, exc)
                break
            raise

        if not email or is_suppressed(session, email=email):
            # A real search. "no_email_found" now means only this.
            _drop(lead, "no_email_found" if not email else "suppressed")
            continue
        excluded = None if guard_owner is None else guardrails.find_match(
            session, guard_owner, email=email)
        if excluded is not None:
            # F05: the found address is on this account's exclusion list.
            _drop(lead, "excluded", excluded_by=str(excluded.id))
            continue

        lead.email = email
        lead.status = LeadStatus.EMAIL_FOUND
        # Part 1 Feature 10: an address BUILT from a name and a domain is not
        # the same claim as one a provider confirmed. Verification overwrites
        # this tag a stage later if the mailbox turns out to accept mail.
        from app.services import provenance  # noqa: PLC0415

        provenance.record(session, lead, "email", provenance.HUNTER_PATTERN,
                          detail=f"found from the domain {domain}", value=email,
                          commit=False)
        try:
            session.commit()
            found += 1
        except IntegrityError:  # duplicate email within the strategy
            session.rollback()
            lead.email = None
            _drop(lead, "duplicate_email")

    counts = {"found": found, "already_had": already_had, "dropped": dropped,
              "dropped_by_reason": by_reason, "domains": domain_counts}
    if call_only:
        # Present only when a lead was kept, like "stopped" below.
        counts["call_only"] = call_only
    if stopped:
        counts["stopped"] = stopped
    _log_email_stage(batch_id, len(leads), counts)
    _hand_over_if_unfinished(counts, last_id, out_of_time)
    return counts


#: domain_lookup's own verdict for a lead -> the drop reason it earns. Each
#: is a different operational problem: a dead provider key, a lead with no
#: geography on file, a domain that was found but was not this business.
#: domain_lookup's verdict for a FAILED lookup. Kept as a named constant and
#: NOT inlined as a dict key: scripts/agent/check_agent_config.py reads any
#: literal {"error": "<code>"} as an API error envelope and would demand that
#: `domain_lookup_error` be registered in ERRORS.md, which it is not -- it is
#: a lead drop reason, and putting it there would mislead the next reader.
_LOOKUP_FAILED = "error"

_DOMAIN_DROP_REASONS = {
    _LOOKUP_FAILED: "domain_lookup_error",
    "geography_unknown": "geography_unknown",
    "geography_mismatch": "geography_mismatch",
    "rejected": "domain_rejected",
}


#: Drop reason for a lead whose email search the provider REFUSED with a 4xx
#: (Hunter: 400 `invalid_domain` for a disposable-mail domain). Deterministic
#: for that lead, so a stage retry only failed every other lead again too.
FINDER_REJECTED = "email_provider_rejected"
#: counts["stopped"] when the find stage stopped asking a paused provider.
FINDER_STOPPED = "finder_errors"
_REJECTED_THIS_LEAD, _PROVIDER_PAUSED = "rejected", "paused"


def _finder_failure(exc: Exception) -> str | None:
    """Whose fault a failed email search is (GAP-LV-18).

    An open breaker or a 429 means the PROVIDER is paused, and the breaker
    stays open (300 s) longer than the task's retries last (3 x 30 s). Any
    other 4xx is about THIS lead's request. Everything else (5xx, network, an
    unfinished 202) is neither, and still fails the stage as before.
    """
    if isinstance(exc, (CircuitOpenError, RateLimitExceeded)):
        return _PROVIDER_PAUSED
    status = getattr(exc, "status", None)
    if not isinstance(exc, ExternalAPIError) or status is None:
        return None
    if status == 429:
        return _PROVIDER_PAUSED
    return _REJECTED_THIS_LEAD if 400 <= status < 500 else None


def _stop_finding(session: Session, batch_id: uuid.UUID, exc: Exception) -> str:
    """Stop the find stage cleanly, as the verify stage does for its own
    provider errors: say why on the batch and let the chain go on. Leads not
    yet searched stay ENRICHED, which lead_recovery picks up as `stranded`."""
    batch = session.get(LeadBatch, batch_id)
    batch.error = (f"email search stopped: {batch.verifier_provider} is not taking "
                   f"requests ({type(exc).__name__}, last HTTP status "
                   f"{getattr(exc, 'status', None)}). Leads not yet searched were kept "
                   "at 'enriched'; recover the strategy's leads to search them.")
    session.commit()
    logger.warning("batch %s: email search stopped (%s); remaining leads left enriched",
                   batch_id, type(exc).__name__)
    return FINDER_STOPPED


#: Why the find stage ended with no address, for the reasons that are a
#: verdict about THIS lead's data and not a provider fault. A lead with a
#: phone that ends on one of these is kept for calling. `domain_lookup_error`
#: is left out on purpose: the provider failed, so nothing was decided, and
#: the lead stays a recoverable drop that a later run can still give an
#: address to (docs/features/call-only-leads.md).
CALL_ONLY_REASONS: frozenset[str] = frozenset({
    "no_domain", "domain_rejected", "geography_unknown", "geography_mismatch",
    "no_person_name", "no_email_found", FINDER_REJECTED,
})


def _keep_for_calling(session: Session, lead: Lead, reason: str) -> tuple[bool, str, dict]:
    """Keep a lead that has a phone and no email, for the daily call sheet.

    Returns (kept, the reason to drop it with when not kept, extra keys for
    that drop). Kept means: status FLAGGED with `status_hold = call_only`,
    committed. FLAGGED is not in `sequence_engine.ENROLLABLE_STATUSES`, and
    `lead_status` refuses to move such a lead to VERIFIED, so it can be
    called and never enrolled. It has left ENRICHED and is not DROPPED, so
    neither a later run of this stage nor `lead_recovery` reads it again:
    the paid lookups are made once.

    A decision about the person still wins, and is final: a suppressed phone
    or LinkedIn profile is dropped as `suppressed`, a match on the account's
    exclusion list as `excluded`. Both are terminal for lead_recovery, so
    neither is looked up again.
    """
    from app.services import do_not_call, guardrails, lead_status  # noqa: PLC0415

    phone = (lead.phone or "").strip()
    if not phone or (lead.email or "").strip() or reason not in CALL_ONLY_REASONS:
        return False, reason, {}
    stored = dict(lead.enrichment_json or {})
    if not stored.get("company_domain") and _no_domain_reason(lead) == "domain_lookup_error":
        # The waterfall path reports a failed lookup as "no_email_found".
        return False, reason, {}
    forms = do_not_call.phone_forms(phone)
    listed = bool(forms) and session.execute(
        select(SuppressionEntry.id).where(SuppressionEntry.phone.in_(forms)).limit(1)
    ).scalar_one_or_none() is not None
    if listed or is_suppressed(session, phone=phone, linkedin=lead.linkedin_url):
        return False, "suppressed", {}
    owner = guardrails.active_owner(session, lead.strategy_id)
    excluded = None if owner is None else guardrails.find_match(
        session, owner, phone=phone, linkedin=lead.linkedin_url, company=lead.company)
    if excluded is not None:
        return False, "excluded", {"excluded_by": str(excluded.id)}

    stored.pop("dropped_reason", None)
    stored[lead_status.STATUS_HOLD] = lead_status.CALL_ONLY
    stored["call_only_reason"] = reason
    lead.enrichment_json = stored
    lead.status = LeadStatus.FLAGGED
    session.commit()
    return True, reason, {}


def _no_domain_reason(lead: Lead) -> str:
    """Why this lead has no domain to search, as specifically as we know."""
    record = (lead.enrichment_json or {}).get("domain_lookup")
    result = (record or {}).get("result") if isinstance(record, dict) else None
    return _DOMAIN_DROP_REASONS.get(result, "no_domain")


def _log_email_stage(batch_id, considered: int, counts: dict) -> None:
    """Say what the stage did, at a level that matches how bad it was.

    The point of GAP-LV-01 is that 451 of 542 leads dying produced no signal
    anyone could act on, and a provider outage read exactly like a run of
    clean negatives. So: a domain-lookup provider error is an ERROR, a batch
    that found NO email at all is a WARNING, and an ordinary run -- including
    an empty one -- is INFO (#280's lesson: nothing to do must not look like
    a fault).
    """
    domains = counts.get("domains") or {}
    summary = (f"batch {batch_id} find_emails: found={counts['found']} "
               f"already_had={counts['already_had']} dropped={counts['dropped']} "
               f"call_only={counts.get('call_only', 0)} "
               f"of {considered} considered; reasons={counts['dropped_by_reason']}; "
               f"domains={domains}")
    if domains.get("errors"):
        logger.error("%s -- the domain-lookup provider FAILED for %d lead(s); a "
                     "provider fault and a clean negative are not the same thing",
                     summary, domains["errors"])
    elif counts["found"] == 0 and counts["already_had"] == 0 and counts["dropped"]:
        logger.warning("%s -- NO lead in this batch got an email", summary)
    else:
        logger.info("%s", summary)


def _verifier_stopped(session: Session, batch_id: uuid.UUID, counts: dict,
                      exc: Exception) -> dict:
    """Record WHY the verify stage stopped asking, and hand the counts back so
    the chain goes on to finalize (docs/features/verify-circuit-recovery.md).

    Every unanswered lead stays EMAIL_FOUND: the verification gate is NOT
    relaxed here, and a lead with no verdict never becomes VERIFIED
    (`ENROLLABLE_STATUSES` is exactly {VERIFIED}). What this protects is the
    BATCH -- `auto_discover_leads_impl` skips a strategy that still holds a
    batch outside `_TERMINAL_STAGES`, so a batch stranded at VERIFYING ends
    that strategy's daily sourcing for ever, with nothing surfaced anywhere.

    The stored text carries the provider's own words on purpose:
    `doctor.classify_error` reads `batch.error`, and "circuit open" is what
    makes the owner's report say `provider_paused` ("resumes by itself after
    a short cool-down") instead of "an unexpected error".
    """
    batch = session.get(LeadBatch, batch_id)
    paused = isinstance(exc, CircuitOpenError)
    if paused:
        batch.error = (f"email verification stopped: {batch.verifier_provider} is "
                       f"paused by its circuit breaker ({exc}). Unverified leads "
                       "were kept and scored; resume the batch once the provider "
                       "answers again.")
    else:
        batch.error = (f"email verification stopped: {batch.verifier_provider} "
                       f"returned errors (last HTTP status "
                       f"{getattr(exc, 'status', None)}). Unverified leads "
                       "were kept and scored; resume the batch to verify them.")
    session.commit()
    counts["stopped"] = "verifier_circuit_open" if paused else "verifier_errors"
    return counts


class StageIncomplete(Exception):
    """A stage used its share of the task time limit with leads still to do.
    Not a failure: the task wrapper runs the stage again from `after`."""

    def __init__(self, after: uuid.UUID, counts: dict) -> None:
        super().__init__(f"more leads to process after {after}")
        self.after = after
        self.counts = counts


#: Share of the Celery soft time limit one verify run may use before it hands
#: over to a fresh task. A large import (tens of thousands of leads) cannot be
#: verified inside one task; without the handover the task was killed at the
#: limit, retried three times and the chain ended before finalize and scoring.
VERIFY_TIME_SHARE = 0.6
#: Leads read per verify run (the handover point when the clock is not hit).
VERIFY_CHUNK = 500
#: Provider errors in a row (quota used up, auth, outage) after which the
#: stage stops asking: the rest stay EMAIL_FOUND and the chain goes on to
#: finalize, so they are still scored and can be verified later.
VERIFY_PROVIDER_FAILURE_LIMIT = 3

#: The same two limits for the find-emails stage. It makes up to three
#: provider calls a lead (domain, email, verdict), so a batch of a hundred or
#: so dataset leads does not fit one task either (GAP-LV-19).
FIND_TIME_SHARE = 0.6
FIND_CHUNK = 200

_clock = time.monotonic  # tests replace this; no wall-clock waits


def verify_emails_impl(
    session: Session, batch_id: uuid.UUID, verifier: EmailVerifier | None = None,
    *, after: uuid.UUID | None = None,
) -> dict:
    batch = session.get(LeadBatch, batch_id)
    _set_stage(session, batch, BatchStage.VERIFYING)
    verifier = verifier or _get_verifier(batch)
    # Heartbeat: a resume treats a batch whose verify stage wrote nothing for
    # a while as dead (app/services/lead_batch_resume.py). Refreshed here at
    # every run and every handover.
    batch.updated_at = datetime.now(timezone.utc)
    session.commit()

    from app.services import waterfall_enrichment  # noqa: PLC0415

    # F01: with the waterfall on, a lead normally arrives carrying the verdict
    # the find stage paid for, and this stage only maps it. A lead WITHOUT one
    # (an import, a resume, a flag switched on mid-batch) is asked about here,
    # so both paths share one loop: the handover and the provider-error rules
    # below must hold whichever path makes the call. They did not -- the
    # waterfall path had its own loop with neither, so one 202 or a used-up
    # quota failed the whole stage and a large import could not finish.
    use_waterfall = waterfall_enrichment.enabled(session)

    query = (select(Lead).where(Lead.batch_id == batch_id,
                                Lead.status == LeadStatus.EMAIL_FOUND)
             .order_by(Lead.id).limit(VERIFY_CHUNK + 1))
    if after is not None:
        query = query.where(Lead.id > after)
    leads = session.execute(query).scalars().all()
    more_after_chunk = len(leads) > VERIFY_CHUNK
    leads = leads[:VERIFY_CHUNK]

    # One lead, on whichever path is on. Each maps its own verdict and calls
    # the named-role gate itself (tests/test_verified_requires_named_role.py
    # scans for exactly that), so the loop below never sees a verdict.
    verify_one = _verify_one_waterfall if use_waterfall else _verify_one_legacy

    deadline = _clock() + settings.pipeline_step_timeout_seconds * VERIFY_TIME_SHARE
    counts = {"verified": 0, "flagged": 0, "dropped": 0}
    failures_in_a_row = 0
    last_id = after
    for index, lead in enumerate(leads):
        if index and _clock() >= deadline:
            raise StageIncomplete(last_id, counts)
        last_id = lead.id
        try:
            asked = verify_one(session, batch, lead, verifier)
        except DataSubjectOptedOut:
            _opted_out_at_provider(session, lead)
            counts["dropped"] += 1
            continue
        except VerificationPending:
            # No answer yet for THIS address (HTTP 202 / 222). It stays
            # EMAIL_FOUND; one slow mail server must not end the batch.
            counts["pending"] = counts.get("pending", 0) + 1
            failures_in_a_row = 0
            continue
        except CircuitOpenError as exc:
            # The breaker is open for the whole PROVIDER, not for this one
            # address: every further call fails instantly for the cooldown
            # (300 s), so stop at the first one. CircuitOpenError is not an
            # ExternalAPIError -- without this branch the exception left the
            # stage, three 30 s retries ran into a breaker open for 300 s and
            # the chain never reached finalize
            # (docs/features/verify-circuit-recovery.md).
            counts["unverified"] = counts.get("unverified", 0) + 1
            logger.warning("batch %s: %s is paused by its circuit breaker; "
                           "unverified leads kept", batch_id, exc)
            return _verifier_stopped(session, batch_id, counts, exc)
        except ExternalAPIError as exc:
            # Quota used up, bad key, provider outage. The lead stays
            # EMAIL_FOUND. After a few in a row stop asking -- every further
            # call would fail the same way -- and let the chain finalize.
            counts["unverified"] = counts.get("unverified", 0) + 1
            failures_in_a_row += 1
            logger.warning("batch %s: verifier error (status=%s), lead left unverified",
                           batch_id, getattr(exc, "status", None))
            if failures_in_a_row >= VERIFY_PROVIDER_FAILURE_LIMIT:
                return _verifier_stopped(session, batch_id, counts, exc)
            continue
        if asked:
            # Only an ANSWER ends a run of failures. A verdict read off the
            # lead proves nothing about the provider, and letting it reset the
            # count would keep a dead provider being asked all batch long.
            failures_in_a_row = 0
        if lead.status is LeadStatus.VERIFIED:
            counts["verified"] += 1
        elif lead.status is LeadStatus.FLAGGED:
            counts["flagged"] += 1
        else:
            counts["dropped"] += 1
    if more_after_chunk:
        raise StageIncomplete(last_id, counts)
    return counts


def _verify_one_legacy(session: Session, batch: LeadBatch, lead: Lead,
                       verifier: EmailVerifier) -> bool:
    """Legacy verify stage, one lead: ask the verifier, store the answer.
    Provider exceptions propagate to verify_emails_impl before anything is
    written. Returns True: the provider was asked and answered."""
    from app.services import lead_status as _lead_status  # noqa: PLC0415
    from app.services import provenance  # noqa: PLC0415

    result = verifier.verify(lead.email)
    # An automatic VERIFIED needs a named role to address
    # (docs/features/verified-requires-named-role.md). `raw` is kept so the
    # hold reason can be recorded when the gate narrows the verdict.
    raw_status = result.lead_status
    lead.status = _lead_status.gate_automatic_verification(raw_status, lead)
    lead.enrichment_json = {
        **_lead_status.with_hold(lead.enrichment_json, raw_status, lead.status, lead),
        "verification": {"status": result.status.value, "score": result.score},
    }
    # Part 1 Feature 10: the verifier's three verdicts are three different
    # SOURCES, not one source with three scores -- deliverable is a checked
    # fact, risky is a warning, unknown was never checked at all.
    provenance.record_email_verification(session, lead, result.status.value,
                                         result.score, commit=False)
    session.commit()  # per-lead: resume-safe
    return True


def _find_emails_waterfall(session: Session, batch: LeadBatch, verifier: EmailVerifier,
                           leads: list[Lead], deadline: float,
                           resolve_domain) -> tuple[dict, uuid.UUID | None, bool]:
    """F01 find stage: run the provider chain for each of `leads`.

    Same counts and the same statuses as the legacy stage: a lead with an
    address moves to EMAIL_FOUND carrying its waterfall verdict (the verify
    stage maps that verdict and never pays for it again); no address, or a
    suppressed one, drops the lead.

    Returns (counts, the last lead reached, whether `deadline` cut it short).
    The caller owns the chunk, the clock and the handover, so both paths
    share them.
    """
    from app.services import provenance  # noqa: PLC0415
    from app.services import waterfall_enrichment as wf  # noqa: PLC0415

    steps, disabled = wf.configured_steps(session, verifier)
    if disabled:
        logger.info("batch %s: waterfall steps skipped: %s", batch.id, disabled)

    found = already_had = dropped = call_only = 0
    stopped: str | None = None
    out_of_time = False
    last_id: uuid.UUID | None = None
    for index, lead in enumerate(leads):
        if index and _clock() >= deadline:
            out_of_time = True
            break
        last_id = lead.id
        resolve_domain(lead)
        ctx = wf.context_for_lead(session, lead, batch)
        original = (lead.email or "").strip().lower()
        try:
            result = wf.run_for_lead(session, lead, verifier, ctx, steps)
        except DataSubjectOptedOut:
            _opted_out_at_provider(session, lead)
            dropped += 1
            continue
        except (ExternalAPIError, CircuitOpenError) as exc:
            # Same two cases as the legacy stage: see _finder_failure.
            verdict = _finder_failure(exc)
            if verdict == _REJECTED_THIS_LEAD:
                kept, reason, more = _keep_for_calling(session, lead, FINDER_REJECTED)
                if kept:
                    call_only += 1
                    continue
                lead.status = LeadStatus.DROPPED
                lead.enrichment_json = {**(lead.enrichment_json or {}),
                                        "dropped_reason": reason,
                                        "provider_status": exc.status, **more}
                session.commit()
                dropped += 1
                continue
            if verdict == _PROVIDER_PAUSED:
                stopped = _stop_finding(session, batch.id, exc)
                break
            raise

        if result.verdict == wf.NOT_FOUND and original:
            # The chain found no candidate at all -- but this lead ARRIVED
            # with an address (a CSV import, Apollo's own, a recovered lead),
            # so it never had a discovery problem and "no_email_found" is not
            # true of it. The legacy stage skips such a lead outright (`if
            # lead.email` above); this path dropped it and threw a mailable
            # address away, and a drop reason the verify stage never wrote
            # cannot be classified by lead_recovery either. Keeping it decides
            # nothing: the address still has to pass the verify stage before
            # anything may be sent to it. Only NOT_FOUND is treated this way;
            # SUPPRESSED below still drops the person (R-L1).
            # Spec: docs/features/find-emails-keeps-an-existing-address.md.
            lead.status = LeadStatus.EMAIL_FOUND
            session.commit()
            already_had += 1
            continue

        if result.verdict in (wf.NOT_FOUND, wf.SUPPRESSED):
            reason, more = "suppressed", {}
            if result.verdict == wf.NOT_FOUND:
                # A phone and no email: kept for the call sheet instead
                # (docs/features/call-only-leads.md).
                kept, reason, more = _keep_for_calling(session, lead, "no_email_found")
                if kept:
                    call_only += 1
                    continue
            lead.status = LeadStatus.DROPPED
            lead.enrichment_json = {**(lead.enrichment_json or {}),
                                    "dropped_reason": reason, **more}
            session.commit()
            dropped += 1
            continue

        lead.email = result.email
        wf.store_chain_result(lead, result)
        lead.status = LeadStatus.EMAIL_FOUND
        is_new = result.email.lower() != original
        if is_new:
            # Same Part 1 Feature 10 tag the legacy stage writes for a found
            # address; the verify stage overwrites it with the verdict.
            provenance.record(session, lead, "email", provenance.HUNTER_PATTERN,
                              detail=(f"found by {result.provider} from the domain "
                                      f"{(lead.enrichment_json or {}).get('company_domain')}"),
                              value=result.email, commit=False)
        try:
            session.commit()
            if is_new:
                found += 1
            else:
                already_had += 1
        except IntegrityError:  # duplicate email within the strategy
            session.rollback()
            lead.email = None
            lead.status = LeadStatus.DROPPED
            lead.enrichment_json = {**(lead.enrichment_json or {}),
                                    "dropped_reason": "duplicate_email"}
            session.commit()
            dropped += 1

    counts = {"found": found, "already_had": already_had, "dropped": dropped}
    if call_only:
        counts["call_only"] = call_only
    if stopped:
        counts["stopped"] = stopped
    return counts, last_id, out_of_time


def _verify_one_waterfall(session: Session, batch: LeadBatch, lead: Lead,
                          verifier: EmailVerifier) -> bool:
    """F01 verify stage, one lead: map the verdict the find stage stored. A
    lead with no verdict for its current address (the flag was switched on
    mid-batch, an import, or the address was edited) is verified now -- once,
    ledgered.

    Provider exceptions propagate (after wf.verify_address has ledgered the
    failed call, and before anything is written to the lead) to
    verify_emails_impl, which treats them exactly as on the legacy path.
    Returns whether the provider was asked and answered."""
    from app.services import lead_status as _lead_status  # noqa: PLC0415
    from app.services import provenance  # noqa: PLC0415
    from app.services import waterfall_enrichment as wf  # noqa: PLC0415

    record = wf.verdict_for(lead)
    asked = False
    if record is None:
        if not lead.email or is_suppressed(session, email=lead.email):
            lead.status = LeadStatus.DROPPED
            lead.enrichment_json = {**(lead.enrichment_json or {}),
                                    "dropped_reason": ("suppressed" if lead.email
                                                       else "no_email_found")}
            session.commit()
            return False
        ctx = wf.context_for_lead(session, lead, batch)
        verified = wf.verify_address(session, lead, lead.email, verifier, ctx,
                                     step="verify")
        asked = not verified.reused
        record = wf.store_verdict(
            lead, verdict=verified.verdict, email=lead.email,
            provider=lead.source, verifier=verified.verifier, score=verified.score,
            legacy_status=verified.legacy_status, checked_at=verified.checked_at)

    verdict = record["verdict"]
    # Same named-role gate as the legacy stage, so turning the waterfall
    # on cannot bypass it (docs/features/verified-requires-named-role.md).
    raw_status = wf.LEAD_STATUS_FOR[verdict]
    lead.status = _lead_status.gate_automatic_verification(raw_status, lead)
    lead.enrichment_json = {
        **_lead_status.with_hold(lead.enrichment_json, raw_status, lead.status, lead),
        # The legacy key, still read by older consumers.
        "verification": {"status": record.get("legacy_status") or verdict,
                         "score": record.get("score")},
    }
    provenance.record_email_verification(session, lead, wf.PROVENANCE_STATUS_FOR[verdict],
                                         record.get("score"), commit=False)
    session.commit()
    return asked


#: The same two bounds the find and verify stages carry: a batch of hundreds
#: of leads cannot be read inside one task, and one pass over the whole batch
#: before the next pass is what M-92 says cannot finish and cannot resume.
WEBSITE_TIME_SHARE = 0.6
WEBSITE_CHUNK = 100
WEBSITE_TASK_NAME = "leadpilot.leads.websites"

#: Why an OPTIONAL stage or step ended early (the `stopped` key of its
#: result). None of them fails the batch: the chain goes on to finalize.
STOPPED_TIME_LIMIT = "time_limit"      # the soft time limit, nothing to hand over
STOPPED_STAGE_ERROR = "stage_error"    # an unexpected error; the class is logged
STOPPED_NO_PROGRESS = "no_progress"    # a run stored nothing, so no handover


def read_lead_websites_impl(session: Session, batch_id: uuid.UUID) -> dict:
    """Open the website of every lead of this batch that has a domain, one
    lead completely before the next.

    Spec: docs/features/run-pipeline-v2-website-stage.md carries the
    reasoning. In short: this stage changes no lead status and no `BatchStage`
    (no migration), calls no model and sends nothing, and it reads no circuit
    breaker because every fetch is to a DIFFERENT host through `safe_fetch`,
    which has no breaker and no shared quota, so M-90 lands here as "store one
    site's refusal and move to the next lead".

    IT CANNOT FAIL THE BATCH, and that is enforced in two places, not stated.
    Here: one lead's exception is caught, a failure mark is stored for it, and
    a soft time limit hands over when this run stored anything. In the task:
    it runs through `_run_stage(..., optional=True)`, which answers anything
    else that escapes -- the time limit with nothing stored, an error outside
    the per-lead `try` -- with `{"stopped": ...}` instead of a retry, so the
    chain goes on to finalize. A batch FAILED here would leave its verified
    leads unfinalized and stop the strategy being sourced (GAP-LV-18).

    IT ALWAYS MAKES PROGRESS OR STOPS. A handover (`StageIncomplete`) is
    raised only when this run stored at least one record, and every stored
    record spends the batch's budget, so the handovers of one batch are
    bounded by the budget. A lead whose `settle` raises gets a failure mark
    (`lead_website.mark_unreadable`), so it is not selected again on the next
    handover; when even the mark cannot be stored the run counts it, and a
    run that stored nothing ends with `stopped: no_progress`.

    WEBSITE PROBLEMS (docs/features/run-pipeline-v2-website-problems.md):
    when `website_problems_enabled` is on, each lead is checked right after
    its record is committed, over that stored record. Off by default; while
    off the module is not imported and the result carries no key of it.
    """
    from app.services import lead_website, system_settings  # noqa: PLC0415

    batch = session.get(LeadBatch, batch_id)
    if batch is None:
        return {"skipped": "no_batch"}
    if system_settings.get(session, "website_reader_enabled") is not True:
        # Unchanged default (False): moving a paid, network-touching path into
        # the click is an operator's decision, not a deploy's (M-81). The flag
        # is settable in /admin/settings with no deploy.
        return {"skipped": "disabled"}
    defaults = system_settings.DEFAULTS
    refresh_days = lead_website.whole_number(
        system_settings.get(session, "website_reader_refresh_days"),
        defaults["website_reader_refresh_days"][0])
    budget = min(
        lead_website.whole_number(
            system_settings.get(session, lead_website.STAGE_BUDGET_SETTING),
            defaults[lead_website.STAGE_BUDGET_SETTING][0]),
        lead_website.STAGE_BUDGET_CEILING)
    now = _heartbeat_now()
    if budget <= 0:
        # 0 is off: nothing fetched and no lead changed, but the run still
        # says how many it left (the owner asked for EVERY website).
        return {"skipped": "zero_budget",
                **lead_website.batch_not_opened(session, batch_id, now=now,
                                                refresh_days=refresh_days)}

    # The budget is a bound on the BATCH, not on one run: a handover must not
    # be able to spend it again. The leads that already hold a record carry
    # the proof of what was spent, so no counter column is needed.
    remaining = budget - lead_website.batch_opened_count(session, batch_id)
    if remaining <= 0:
        return {"read": 0, "ok": 0, "copied": 0, "errors": 0,
                **lead_website.batch_not_opened(session, batch_id, now=now,
                                                refresh_days=refresh_days)}
    take = min(remaining, WEBSITE_CHUNK)
    lead_ids = lead_website.batch_due_lead_ids(
        session, batch_id, now=now, refresh_days=refresh_days, limit=take + 1)
    more_after_chunk = remaining > take and len(lead_ids) > take
    lead_ids = lead_ids[:take]

    counts = {"read": 0, "ok": 0, "copied": 0, "errors": 0}
    problems = _WebsiteProblems(session, batch, now, counts)
    deadline = _clock() + settings.pipeline_step_timeout_seconds * WEBSITE_TIME_SHARE
    stored = 0      # records committed by THIS run: what "progress" means here

    def finish(stopped: str | None = None) -> dict:
        if stopped:
            counts["stopped"] = stopped
        counts.update(lead_website.batch_not_opened(session, batch_id, now=now,
                                                   refresh_days=refresh_days))
        logger.info("website stage finished for batch %s: %s", batch_id, counts)
        return counts

    for index, lead_id in enumerate(lead_ids):
        if index and _clock() >= deadline:
            if not stored:
                # Out of its time share with nothing stored: every lead so
                # far failed and could not even be marked. A handover would
                # select the same leads again, so the stage ends instead.
                return finish(STOPPED_NO_PROGRESS)
            # `after` is not needed: the stored record IS the cursor -- a
            # settled lead no longer matches the query (M-92).
            raise StageIncomplete(lead_id, counts)
        try:
            lead = session.get(Lead, lead_id)
            if lead is None or lead.status is LeadStatus.DROPPED:
                continue
            outcome = lead_website.settle(session, lead, now=now,
                                          refresh_days=refresh_days)
            # The heartbeat, per lead: a long read must not read as stalled
            # (M-107). Written explicitly -- `onupdate` does not fire when no
            # column of the batch changed.
            batch.updated_at = now
            session.commit()
            stored += 1
        except SoftTimeLimitExceeded:
            # Out of time mid-lead: nothing of this lead is stored and the
            # leads before it are committed. With progress made the rest is
            # handed to a fresh task; with none, the exception goes up to
            # `_run_stage(optional=True)`, which ends the stage cleanly.
            session.rollback()
            if stored:
                raise StageIncomplete(lead_id, counts) from None
            raise
        except Exception as exc:  # noqa: BLE001 -- one site never stops a batch
            session.rollback()
            counts["errors"] += 1
            # The class only: the text can quote a URL or a page (ERRORS.md §5).
            logger.error("website stage: lead %s could not be settled (%s)",
                         lead_id, type(exc).__name__)
            stored += _mark_unreadable(session, batch, lead_id, now, counts)
            continue
        if outcome == "copied":
            counts["copied"] += 1
        else:
            counts["read"] += 1
            counts["ok"] += outcome == lead_website.OK
        try:
            problems.check(lead_id)
        except SoftTimeLimitExceeded:
            # This lead's record is committed, so there is progress to hand over.
            raise StageIncomplete(lead_id, counts) from None
    if more_after_chunk:
        if not stored:
            return finish(STOPPED_NO_PROGRESS)
        raise StageIncomplete(lead_ids[-1] if lead_ids else batch_id, counts)
    return finish()


def _mark_unreadable(session: Session, batch: LeadBatch, lead_id, now: datetime,
                     counts: dict) -> int:
    """Store the reader's failure mark on a lead whose settle raised, in a
    commit of its own. 1 when stored, 0 when even that failed (counted as
    `unmarked`; the caller's no-progress rule is what bounds the stage then).
    The soft time limit is not caught: it belongs to the caller's caller."""
    from app.services import lead_website  # noqa: PLC0415

    try:
        lead = session.get(Lead, lead_id)
        if lead is None or lead.status is LeadStatus.DROPPED:
            return 0
        lead_website.mark_unreadable(lead, now=now)
        batch.updated_at = now
        session.commit()
        return 1
    except SoftTimeLimitExceeded:
        session.rollback()
        raise
    except Exception as exc:  # noqa: BLE001 -- counted, never raised
        session.rollback()
        counts["unmarked"] = counts.get("unmarked", 0) + 1
        logger.error("website stage: lead %s could not be marked unreadable (%s)",
                     lead_id, type(exc).__name__)
        return 0


class _WebsiteProblems:
    """The website-problems check of the website stage, behind
    `website_problems_enabled` (default False).

    Off: no key is added to the stage's `counts`, `check` returns at once and
    the module is never imported, so the stage's result and its work are what
    they were before this existed. On: each lead is checked AFTER its website record is
    committed, in a commit of its own, so a failed check can never lose the
    record (and that lead is simply not checked this run: `problem_errors`).
    It records dated `lead_evidence` rows and changes no status and no score
    column. The owner is the batch's strategy's owner (R-C4); with no owner
    nothing is checked.
    """

    def __init__(self, session: Session, batch: LeadBatch, now: datetime,
                 counts: dict) -> None:
        self.session, self.batch, self.now = session, batch, now
        self.module = None
        self.owner_id = None
        self.counts = counts        # the stage's own dict, updated in place
        try:
            from app.services import system_settings  # noqa: PLC0415

            if system_settings.get(session, "website_problems_enabled") is not True:
                return
            from app.db.models import Strategy as _Strategy  # noqa: PLC0415
            from app.services import notifications, website_problems  # noqa: PLC0415

            self.owner_id = notifications.owner_of_strategy(
                session, session.get(_Strategy, batch.strategy_id))
            if self.owner_id is None:
                self.counts["problems_skipped"] = "no_owner"
                return
            self.module = website_problems
            self.counts.update({"problems_checked": 0, "problems_new": 0,
                                "problems_fixed": 0, "problem_errors": 0})
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 -- an optional step is off when unreadable
            session.rollback()
            self.module = None
            self.counts["problems_skipped"] = "unreadable"
            logger.error("website stage: website problems could not be switched on (%s)",
                         type(exc).__name__)

    def check(self, lead_id) -> None:
        if self.module is None:
            return
        try:
            lead = self.session.get(Lead, lead_id)
            if lead is None or lead.status is LeadStatus.DROPPED:
                return
            found = self.module.check_lead(self.session, lead, now=self.now,
                                           owner_user_id=self.owner_id, commit=False)
            self.batch.updated_at = self.now
            self.session.commit()
        except SoftTimeLimitExceeded:
            self.session.rollback()
            raise
        except Exception as exc:  # noqa: BLE001 -- one lead's check never stops a batch
            self.session.rollback()
            self.counts["problem_errors"] += 1
            logger.error("website stage: problems of lead %s could not be checked (%s)",
                         lead_id, type(exc).__name__)
            return
        self.counts["problems_checked"] += 1
        found = found if isinstance(found, dict) else {}
        for key, name in (("new", "problems_new"), ("fixed", "problems_fixed")):
            value = found.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                self.counts[name] += value


def _status_counts(session: Session, batch_id: uuid.UUID) -> tuple[dict, int]:
    rows = session.execute(select(Lead.status).where(Lead.batch_id == batch_id)).scalars().all()
    summary = {status.value: 0 for status in LeadStatus}
    for s in rows:
        summary[s.value] += 1
    return summary, len(rows)


def finalize_lead_batch_impl(session: Session, batch_id: uuid.UUID, *,
                             resume: bool = False) -> dict:
    """Close the batch and score its leads. `resume=True` (a re-run of a
    stopped batch) scores only leads that have no score yet and does NOT send
    the lead_sourced webhook again: the batch's leads were already announced.

    Run Pipeline v2 adds two optional steps, each behind a flag that defaults
    to False and each through `_v2_step`, which cannot raise: pain freshness
    BEFORE the batch is closed, the scoring gate (and its verifier) AFTER the
    existing scoring. With both off each step only reads its own switch
    (`enabled`) and answers `{"skipped": "disabled"}`: no lead is read or
    written by it and `summary_json` has the same keys as before it existed.
    """
    batch = session.get(LeadBatch, batch_id)
    pain = _v2_step(session, batch_id, "pain_freshness", record_pain_freshness_impl)
    summary, total = _status_counts(session, batch_id)
    from app.services import lead_search_cursor  # noqa: PLC0415

    # The search position the source stage stored is kept: the next search
    # of the same criteria reads it from here.
    batch.summary_json = {**lead_search_cursor.carried(batch),
                          "counts": summary, "total": total,
                          **_v2_summary(PAIN_SUMMARY_KEY, pain)}
    batch.stage = BatchStage.FINALIZED
    session.commit()
    logger.info("batch %s finalized: %s", batch_id, batch.summary_json)

    # Feature Group 1: score the leads that survived verification. After the
    # FINALIZED commit on purpose -- sourcing has succeeded whatever happens
    # next, and score_batch never raises (a model failure falls back to the
    # heuristic score).
    from app.db.models import Strategy as _Strategy  # noqa: PLC0415
    from app.services import lead_scoring, usage_meter  # noqa: PLC0415

    strategy = session.get(_Strategy, batch.strategy_id) if batch else None
    with usage_meter.owner_scope(session, strategy, "lead_scoring"):
        lead_scoring.score_batch(session, batch_id, only_unscored=resume)
    # score_batch logs its own outcome, with the eligible count and the reason
    # for a zero (app/services/lead_scoring.py score_batch).

    # The scoring gate reads what the scorers above wrote, so it runs after
    # them; and before the webhook and the standing enrolment, so a lead it
    # drops is neither announced nor enrolled.
    gate = _v2_step(session, batch_id, "scoring_gate",
                    lambda s, b: apply_scoring_gate_impl(s, b, resume=resume))
    if _v2_summary(GATE_SUMMARY_KEY, gate):
        try:
            # A NEW dict (a mutation inside a JSON column is not seen), with
            # the status counts taken again: the gate may have dropped leads.
            # `search_cursor` and every other key are carried (M-107).
            summary, total = _status_counts(session, batch_id)
            batch.summary_json = {**(batch.summary_json or {}),
                                  "counts": summary, "total": total,
                                  **_v2_summary(GATE_SUMMARY_KEY, gate)}
            session.commit()
        except Exception as exc:  # noqa: BLE001 -- the batch is already FINALIZED
            session.rollback()
            logger.error("batch %s: scoring-gate counts could not be stored (%s)",
                         batch_id, type(exc).__name__)
    if not resume:
        _emit_lead_sourced(session, batch)
    return batch.summary_json


# --------------------------------------------------------------------------
# Run Pipeline v2: the optional steps of finalize
# (docs/features/run-pipeline-v2-pain-freshness.md, -scoring-gate.md,
#  -gate-verifier.md). Every one is OFF by default.
#
# v2 adds steps INSIDE existing tasks (website problems in the website stage;
# pain freshness and the scoring gate with its verifier here), each behind a
# system setting that defaults to False and each unable to fail a batch. No
# task was added to the chain for them, so a deploy that overlaps an old and
# a new worker cannot publish a task name the old one does not know (M-35).
# (This note is here and not in the module docstring on purpose: lines added
# at the top of this file move `path:line` citations the gap register holds.)
# --------------------------------------------------------------------------

#: Keys of `LeadBatch.summary_json`, present only when the step RAN.
PAIN_SUMMARY_KEY = "pain_freshness"
GATE_SUMMARY_KEY = "scoring_gate"

#: `enrichment_json["dropped_reason"]` of a lead the scoring gate refused
#: (owner decision 2026-12-13: a lead that fails the gate is dropped).
#: Classified in lead_recovery.TERMINAL: re-running the email chain would pay
#: the verifier again for the same verdict.
GATE_DROP_REASON = "failed_scoring_gate"
#: Where the status the lead held before that drop is kept, so the drop can
#: be undone by whoever later builds a re-gate.
GATE_DROPPED_FROM = "scoring_gate_dropped_from"
#: The only statuses the gate may drop FROM: a lead whose email question is
#: settled. A lead still waiting for its verdict (EMAIL_FOUND -- the verifier
#: stopped, "resume the batch to verify them") would fail the email rule for a
#: reason that is ours, not the lead's, so it is recorded and left.
GATE_DROPPABLE = (LeadStatus.VERIFIED, LeadStatus.FLAGGED)


def _v2_step(session: Session, batch_id: uuid.UUID, name: str, impl) -> dict:
    """Run one optional v2 step of a stage. NEVER raises, the soft time limit
    included: a step that fails or runs out of time is rolled back, logged by
    its exception's class and answered as `{"stopped": ...}`, and the stage it
    sits in goes on. That is what "cannot fail the batch" means for a step.

    The spend guard's stop is not a failure and is not swallowed."""
    from app.services import spend_guard  # noqa: PLC0415

    try:
        result = impl(session, batch_id)
        return result if isinstance(result, dict) else {"result": result}
    except spend_guard.MonthlySpendCapReached:
        raise
    except SoftTimeLimitExceeded:
        session.rollback()
        logger.error("batch %s: optional step %s ran out of time; the stage continues",
                     batch_id, name)
        return {"stopped": STOPPED_TIME_LIMIT}
    except Exception as exc:  # noqa: BLE001 -- an optional step never fails a batch
        session.rollback()
        logger.error("batch %s: optional step %s failed (%s); the stage continues",
                     batch_id, name, type(exc).__name__)
        return {"stopped": STOPPED_STAGE_ERROR, "error_class": type(exc).__name__}


def _v2_summary(key: str, result: dict) -> dict:
    """What a step adds to the batch summary: nothing while it is switched
    off (so the summary is byte-for-byte what it was), its counts otherwise."""
    if not isinstance(result, dict) or result.get("skipped") == "disabled":
        return {}
    return {key: result}


def _batch_owner_id(session: Session, batch: LeadBatch):
    from app.db.models import Strategy as _Strategy  # noqa: PLC0415
    from app.services import notifications  # noqa: PLC0415

    return notifications.owner_of_strategy(session, session.get(_Strategy, batch.strategy_id))


def record_pain_freshness_impl(session: Session, batch_id: uuid.UUID) -> dict:
    """RECORD, for each lead of the batch that is not dropped, whether a
    fresh, unsolved pain is on record (`Lead.pain_freshness_json`), and
    return the batch's counts. `{"skipped": "disabled"}` and no work while
    `pain_freshness_enabled` is off, which is the default.

    IT CHANGES NO LEAD'S STATUS AND HOLDS NOTHING BACK. Owner decision
    2026-12-13: a lead with NO recorded pain moves forward, so the
    no-evidence policy passed is "advance". What a HELD-BACK lead (every pain
    on record solved, stale or undated) should then do -- wait, be dropped,
    be scored lower -- the owner has not said, so that verdict is recorded
    and nothing acts on it. It must never become a status move to `dropped`
    made here in passing: a held-back lead may have fresh evidence next run.

    Two queries for the whole batch and one commit, so there is nothing to
    hand over (M-92 is about a stage that makes a paid call per lead)."""
    from app.services import pain_freshness  # noqa: PLC0415

    if not pain_freshness.enabled(session):
        return {"skipped": "disabled"}
    batch = session.get(LeadBatch, batch_id)
    if batch is None:
        return {"skipped": "no_batch"}
    owner_id = _batch_owner_id(session, batch)
    if owner_id is None:
        return {"skipped": "no_owner"}
    leads = session.execute(
        select(Lead).where(Lead.batch_id == batch_id, Lead.status != LeadStatus.DROPPED)
        .order_by(Lead.created_at, Lead.id)
    ).scalars().all()
    now = _heartbeat_now()
    policy = pain_freshness.POLICY_ADVANCE
    selection = pain_freshness.select(session, leads, now=now, owner_user_id=owner_id,
                                      no_evidence_policy=policy)
    as_of = now.isoformat()
    verdicts = {v.lead_id: v for v in (*selection.advance, *selection.hold_back)}
    for lead in leads:
        verdict = verdicts.get(lead.id)
        if verdict is None:
            continue        # not this owner's: counted under `not_owned`
        lead.pain_freshness_json = {
            "version": 1, "decision": verdict.decision, "reason": verdict.reason,
            "no_evidence_policy": verdict.no_evidence_policy, "as_of": as_of,
            "counts": dict(verdict.counts)}
    batch.updated_at = now          # the heartbeat (M-107)
    session.commit()
    return {"as_of": as_of, "no_evidence_policy": selection.no_evidence_policy,
            "acted_on": False, **selection.counts}


def apply_scoring_gate_impl(session: Session, batch_id: uuid.UUID, *,
                            resume: bool = False) -> dict:
    """Score each surviving lead of the batch against the scoring gate, store
    the breakdown, have the verifier check it when its own flag is on, and
    DROP a lead whose final answer is a fail. `{"skipped": "disabled"}` and
    no work while `scoring_gate_enabled` is off, which is the default.

    THE DROP (owner decision 2026-12-13). Final answer = the verifier's
    `passed` when the verifier ran for that lead, else the gate's own. A
    failing lead in GATE_DROPPABLE is moved to DROPPED with
    `dropped_reason = GATE_DROP_REASON`, its previous status kept beside it,
    and any live enrolment stopped by the one rule every status writer uses
    (`sequence_engine.stop_for_status`). Three kinds of failing lead are
    RECORDED AND LEFT, each counted in `failed_not_dropped`: one whose email
    is not settled yet; a call-only lead (it has no email by definition, so
    an email-weighted gate would empty the call sheet); an imported customer
    (a consent-only win-back list, not a cold lead).

    ORDER. Every breakdown is stored and committed first; the verifier's
    usage metering commits the session, so nothing unflushed may be pending
    when it runs. Then one `verify_many` for the batch -- it caps its own
    model calls -- with the FAILING breakdowns first, because those are the
    leads about to be dropped and the cap should be spent on them. Then the
    drops, one lead per commit. A run that stops before the drops has
    recorded and dropped nothing; `resume=True` picks up leads that have no
    breakdown, or (verifier on) no verification, yet.

    The gate's threshold is the module's own and is not changed here. The
    counts returned go into the batch summary so the number of leads PASSING
    per batch is measurable (the owner's target is stated in passing leads).
    """
    from app.services import gate_verifier, scoring_gate  # noqa: PLC0415

    if not scoring_gate.enabled(session):
        return {"skipped": "disabled"}
    from app.db.models import User  # noqa: PLC0415
    from app.services import lead_status, sequence_engine  # noqa: PLC0415
    from app.services.local_business import is_customer  # noqa: PLC0415

    batch = session.get(LeadBatch, batch_id)
    if batch is None:
        return {"skipped": "no_batch"}
    owner_id = _batch_owner_id(session, batch)
    owner = session.get(User, owner_id) if owner_id is not None else None
    if owner is None:
        return {"skipped": "no_owner"}
    verifier_on = gate_verifier.enabled(session)
    now = _heartbeat_now()

    lead_ids = session.execute(
        select(Lead.id).where(Lead.batch_id == batch_id, Lead.status != LeadStatus.DROPPED)
        .order_by(Lead.created_at, Lead.id)
    ).scalars().all()
    counts = {"evaluated": 0, "passed": 0, "failed": 0, "dropped": 0,
              "failed_not_dropped": 0, "not_owned": 0, "verifier": verifier_on,
              "drop_reason": GATE_DROP_REASON}
    payloads: dict = {}
    for lead_id in lead_ids:
        lead = session.get(Lead, lead_id)
        if lead is None:
            continue
        if resume and lead.scoring_gate_json is not None and (
                not verifier_on or lead.gate_verification_json is not None):
            continue        # already decided by an earlier run
        result = scoring_gate.score_lead(session, lead_id, owner, now)
        if result is None:
            counts["not_owned"] += 1
            continue
        payload = result.to_json()
        lead.scoring_gate_json = payload
        payloads[lead_id] = payload
    batch.updated_at = now
    session.commit()
    counts["evaluated"] = len(payloads)
    if payloads:
        counts["threshold"] = next(iter(payloads.values())).get("threshold")

    final = {lead_id: payload.get("passed") is True for lead_id, payload in payloads.items()}
    if verifier_on and payloads:
        # Failing first (False sorts before True); the sort is stable, so the
        # batch's own order is kept inside each half.
        order = sorted(payloads, key=lambda lead_id: final[lead_id])
        outcome = gate_verifier.verify_many(session, [payloads[i] for i in order],
                                           user_id=owner.id)
        for lead_id, verification in zip(order, outcome.results):
            lead = session.get(Lead, lead_id)
            if lead is None:
                continue
            lead.gate_verification_json = verification.to_json()
            final[lead_id] = verification.passed is True
        batch.updated_at = _heartbeat_now()
        session.commit()
        counts["verifier_counts"] = dict(outcome.counts)

    for lead_id, passed in final.items():
        if passed:
            counts["passed"] += 1
            continue
        counts["failed"] += 1
        lead = session.get(Lead, lead_id)
        if (lead is None or lead.status not in GATE_DROPPABLE
                or lead_status.is_call_only(lead) or is_customer(lead)):
            counts["failed_not_dropped"] += 1
            continue
        previous = lead.status
        lead.status = LeadStatus.DROPPED
        lead.enrichment_json = {**(lead.enrichment_json or {}),
                                "dropped_reason": GATE_DROP_REASON,
                                GATE_DROPPED_FROM: previous.value}
        sequence_engine.stop_for_status(session, lead, commit=False)
        batch.updated_at = _heartbeat_now()
        session.commit()
        counts["dropped"] += 1
    logger.info("batch %s scoring gate: %s", batch_id, counts)
    return counts


def _emit_lead_sourced(session: Session, batch: LeadBatch) -> None:
    """Feature Group 4: `lead_sourced` to outbound webhooks (Zapier / Make),
    carrying the batch's verified leads (first 200). Webhook-only -- a push
    per sourcing batch would be noise. Never raises: sourcing has succeeded."""
    from app.db.models import Strategy as _Strategy  # noqa: PLC0415
    from app.services import event_bus, notifications  # noqa: PLC0415
    from app.workers import notification_tasks  # noqa: PLC0415

    try:
        strategy = session.get(_Strategy, batch.strategy_id)
        owner = notifications.owner_of_strategy(session, strategy) if strategy else None
        if owner is None:
            return
        leads = session.execute(
            select(Lead).where(Lead.batch_id == batch.id, Lead.status == LeadStatus.VERIFIED)
            .limit(200)
        ).scalars().all()
        if not leads:
            return
        notification_tasks.enqueue_event(
            owner, "lead_sourced", push=False, slack=False,
            title=f"{len(leads)} leads sourced", body="A sourcing batch finished.",
            deep_link="/pipeline",
            data={"batchId": str(batch.id), "strategyId": str(batch.strategy_id)},
            webhook_payload={"batch_id": str(batch.id), "strategy_id": str(batch.strategy_id),
                             "counts": (batch.summary_json or {}).get("counts", {}),
                             "leads": [event_bus.lead_payload(lead) for lead in leads]},
        )
    except Exception:
        logger.exception("batch %s: lead_sourced event failed", batch.id)


# --------------------------------------------------------------------------
# Celery task wrappers + the chain
# --------------------------------------------------------------------------


def _retries_exhausted(task) -> bool:
    """Is this the task's last attempt? Celery's Task.retry re-raises the
    original exception instead of scheduling once request.retries has reached
    max_retries, so that is the run after which nothing follows."""
    retries = getattr(getattr(task, "request", None), "retries", None)
    max_retries = getattr(task, "max_retries", None)
    return isinstance(retries, int) and isinstance(max_retries, int) and retries >= max_retries


#: Seconds between a failed stage attempt and its retry (docs/features/
#: stuck-lead-search.md derives the stalled window's headroom from it).
STAGE_RETRY_COUNTDOWN_SECONDS = 30

#: What a stage task returns for a batch a person cleared (see _stage_may_run).
SKIPPED_CLEARED = "cleared"


def _heartbeat_now() -> datetime:
    """The wall clock of a batch heartbeat (tests pin this)."""
    return datetime.now(timezone.utc)


def _stage_may_run(session: Session, batch_id: uuid.UUID) -> bool:
    """The first thing every stage task does, in ONE statement: write the
    batch's heartbeat -- unless a person cleared the batch
    (lead_search_recovery.clear_stalled), and then write nothing and answer
    False.

    WHY THE REFUSAL. Every stage impl begins with an unconditional
    `_set_stage`, so a stage task still waiting in the queue when its batch
    was cleared would put the batch back in flight and pay providers beside
    the new search the clear allowed. A DELIBERATE revival is unaffected:
    lead_batch_resume and lead_recovery both rewrite the stage and clear the
    error before they publish a chain, so their batch is no longer "cleared".

    WHY THE HEARTBEAT. Only find-emails and verify wrote one as they worked.
    Source, enrich and qualify wrote the row once, so across their retries a
    LIVE batch went silent and read as stalled (pipeline_run.stalled_after).
    A stage that has STARTED now always shows it; the arithmetic is in
    docs/features/stuck-lead-search.md.

    One conditional UPDATE, so a clear and a stage start cannot both win: the
    clear's own UPDATE requires `updated_at` older than its cutoff."""
    from sqlalchemy import and_, not_, update  # noqa: PLC0415

    from app.services import lead_search_recovery  # noqa: PLC0415

    cleared = and_(
        LeadBatch.stage == BatchStage.FAILED,
        func.coalesce(LeadBatch.error, "").like(lead_search_recovery.CLEARED_PREFIX + "%"))
    written = session.execute(
        update(LeadBatch).where(LeadBatch.id == batch_id, not_(cleared))
        .values(updated_at=_heartbeat_now())
        .execution_options(synchronize_session=False)
    ).rowcount
    session.commit()
    session.expire_all()        # the UPDATE went round any row already loaded
    if written:
        return True
    # No row written: the batch is gone (the impl reports that as it always
    # did) or it was cleared.
    batch = session.get(LeadBatch, batch_id)
    return batch is None or not lead_search_recovery.was_cleared(batch)


def _run_stage(impl, batch_id: str, task, *, optional: bool = False) -> dict | int:
    """Run one stage of the chain for a batch.

    `optional=True` is for a stage whose failure must never cost the batch
    (the website stage, and any v2 stage): an exception -- the soft time
    limit included -- is rolled back, logged by its class and answered as
    `{"stopped": ...}`. No retry is scheduled, `batch.error` is not written
    and the batch is never set FAILED by it, so the chain goes on to finalize
    with whatever the stage had already committed. `StageIncomplete` and the
    spend guard's stop behave as for every stage."""
    from app.services import spend_guard  # noqa: PLC0415  (F07)

    session = SessionLocal()
    try:
        if not _stage_may_run(session, uuid.UUID(batch_id)):
            logger.info("lead stage skipped for batch %s: the search was cleared", batch_id)
            return {"skipped": SKIPPED_CLEARED}
        # F07 Spend Guard: every paid provider call in a stage is checked and
        # metered; a batch the monthly cap stopped runs no further stage.
        with spend_guard.batch_scope(session, uuid.UUID(batch_id)) as guard:
            if guard is not None and guard.stopped:
                return {"skipped": spend_guard.STOP_PREFIX}
            return impl(session, uuid.UUID(batch_id))
    except spend_guard.MonthlySpendCapReached as exc:
        # A clean stop, not a failure: no retry (nothing was spent on the
        # refused call), and the later stages skip.
        spend_guard.stop_batch(session, uuid.UUID(batch_id), exc)
        return {"stopped": spend_guard.STOP_PREFIX}
    except StageIncomplete:
        raise  # not a failure: the task wrapper continues the stage
    except Exception as exc:
        session.rollback()
        if optional:
            stopped = (STOPPED_TIME_LIMIT if isinstance(exc, SoftTimeLimitExceeded)
                       else STOPPED_STAGE_ERROR)
            # The class only: the text can quote a URL or a page (ERRORS.md §5).
            logger.error("optional lead stage stopped for batch %s (%s: %s); the chain "
                         "continues", batch_id, stopped, type(exc).__name__)
            return {"stopped": stopped, "error_class": type(exc).__name__}
        batch = session.get(LeadBatch, uuid.UUID(batch_id))
        exhausted = _retries_exhausted(task)
        if batch is not None:
            batch.error = f"{type(exc).__name__}: {exc}"
            # Heartbeat, written explicitly: the same error twice changes no
            # column, so `onupdate` alone would leave a retrying batch silent.
            batch.updated_at = _heartbeat_now()
            if exhausted:
                # Nothing will run this chain again. A non-terminal stage
                # would make auto_discover_leads_impl skip the strategy for
                # ever (GAP-LV-18); recovery and resume both accept FAILED.
                batch.stage = BatchStage.FAILED
            session.commit()
        logger.exception("lead stage failed for batch %s — %s", batch_id,
                         "retries exhausted, batch FAILED" if exhausted
                         else "will retry/resume")
        raise task.retry(exc=exc, countdown=STAGE_RETRY_COUNTDOWN_SECONDS)
    finally:
        session.close()


@celery_app.task(name="leadpilot.leads.source", bind=True, max_retries=3)
def source_leads(self, batch_id: str):
    return _run_stage(source_leads_impl, batch_id, self)


@celery_app.task(name="leadpilot.leads.enrich", bind=True, max_retries=3)
def enrich_leads(self, _prev=None, *, batch_id: str):
    return _run_stage(enrich_leads_impl, batch_id, self)


@celery_app.task(name="leadpilot.leads.qualify", bind=True, max_retries=3)
def qualify_leads(self, _prev=None, *, batch_id: str):
    return _run_stage(qualify_leads_impl, batch_id, self)


@celery_app.task(name="leadpilot.leads.find_emails", bind=True, max_retries=3)
def find_missing_emails(self, _prev=None, *, batch_id: str):
    try:
        return _run_stage(find_missing_emails_impl, batch_id, self)
    except StageIncomplete:
        # Hand the rest to a fresh task (fresh time limit, fresh retries).
        # No cursor: every lead already handled has left ENRICHED. replace()
        # keeps the rest of the chain, so verify and finalize still follow.
        raise self.replace(find_missing_emails.s(batch_id=batch_id))


@celery_app.task(name="leadpilot.leads.verify", bind=True, max_retries=3)
def verify_emails(self, _prev=None, *, batch_id: str, after: str | None = None):
    def impl(session: Session, bid: uuid.UUID) -> dict:
        return verify_emails_impl(session, bid,
                                  after=uuid.UUID(after) if after else None)

    try:
        return _run_stage(impl, batch_id, self)
    except StageIncomplete as more:
        # Hand the rest to a fresh task (fresh time limit, fresh retries).
        # replace() keeps the rest of the chain, so finalize still follows.
        raise self.replace(verify_emails.s(batch_id=batch_id, after=str(more.after)))


@celery_app.task(name=WEBSITE_TASK_NAME, bind=True, max_retries=3)
def read_lead_websites(self, _prev=None, *, batch_id: str):
    """Open every lead's own website, one lead at a time. Handed over as
    find_emails is: no cursor, because the stored record is the cursor -- a
    lead already read no longer matches the query (M-92). `replace()` keeps
    the rest of the chain, so finalize still follows."""
    try:
        # optional: this stage can never fail the batch (see the impl).
        return _run_stage(read_lead_websites_impl, batch_id, self, optional=True)
    except StageIncomplete:
        raise self.replace(read_lead_websites.s(batch_id=batch_id))


@celery_app.task(name="leadpilot.leads.finalize", bind=True, max_retries=3)
def finalize_lead_batch(self, _prev=None, *, batch_id: str, resume: bool = False):
    def impl(session: Session, bid: uuid.UUID) -> dict:
        return finalize_lead_batch_impl(session, bid, resume=resume)

    result = _run_stage(impl, batch_id, self)
    _enroll_standing(batch_id)   # after the stage returned; never raises (end of file)
    return result


#: LeadBatch.source_provider of a batch made for a CSV import. Never a real
#: lead source: the import's leads arrive with their emails, so the batch runs
#: only the verify and finalize stages (no Apollo search, no enrichment).
IMPORT_SOURCE = "bulk_import"


def prepare_import_verification(session: Session, strategy_id: uuid.UUID,
                                lead_ids: list[uuid.UUID]) -> LeadBatch | None:
    """Put a CSV import's new leads through the same email check as sourced
    leads: one LeadBatch, VERIFYING, holding them.

    Before anything is paid for, each lead is checked like a sourced one: a
    suppressed identity (email, phone or LinkedIn) or one on the account's F05
    exclusion lists is DROPPED with its reason. The rest move to EMAIL_FOUND,
    which is what verify_emails_impl reads. Flushed, not committed; returns
    None when no lead is left to check. Publish with
    start_import_verification_chain once committed."""
    if not lead_ids:
        return None
    from app.services import guardrails  # noqa: PLC0415

    leads = session.execute(
        select(Lead).where(Lead.id.in_(lead_ids), Lead.strategy_id == strategy_id,
                           Lead.status == LeadStatus.SOURCED)
    ).scalars().all()
    if not leads:
        return None
    guard_owner = guardrails.active_owner(session, strategy_id)
    batch = LeadBatch(strategy_id=strategy_id, requested_leads=len(leads),
                      stage=BatchStage.VERIFYING, source_provider=IMPORT_SOURCE,
                      verifier_provider=settings.email_verifier_provider)
    session.add(batch)
    session.flush()
    to_check = 0
    for lead in leads:
        linkedin = lead.linkedin_url
        reason = None
        excluded = None
        if not lead.email:
            reason = "no_email_found"
        elif is_suppressed(session, lead.email, lead.phone, linkedin=linkedin):
            reason = "suppressed"
        elif guard_owner is not None:
            excluded = guardrails.find_match(
                session, guard_owner, email=lead.email, phone=lead.phone,
                linkedin=linkedin, company=lead.company,
                domains=[lead.email.rsplit("@", 1)[-1]])
            if excluded is not None:
                reason = "excluded"
        lead.batch_id = batch.id
        if reason:
            lead.status = LeadStatus.DROPPED
            extra = {"excluded_by": str(excluded.id)} if excluded is not None else {}
            lead.enrichment_json = {**(lead.enrichment_json or {}),
                                    "dropped_reason": reason, **extra}
        else:
            lead.status = LeadStatus.EMAIL_FOUND
            to_check += 1
    session.flush()
    return batch if to_check else _finalize_without_checks(session, batch)


def _finalize_without_checks(session: Session, batch: LeadBatch) -> None:
    """Every lead of the import was dropped before any check: the batch is
    finished as it is (counts recorded), and nothing is published."""
    rows = session.execute(select(Lead.status).where(Lead.batch_id == batch.id)).scalars().all()
    summary = {status.value: 0 for status in LeadStatus}
    for s in rows:
        summary[s.value] += 1
    batch.summary_json = {"counts": summary, "total": len(rows)}
    batch.stage = BatchStage.FINALIZED
    session.flush()
    return None


def start_import_verification_chain(batch_id: str):
    """Enqueue verify -> finalize for an import batch (the paid stages, on the
    same queue and with the same Spend Guard as the Find-leads chain). Tests
    monkeypatch this."""
    return chain(
        verify_emails.s(batch_id=batch_id),
        finalize_lead_batch.s(batch_id=batch_id),
    ).apply_async()


def start_resume_chain(batch_id: str):
    """Enqueue verify -> finalize for a batch being resumed. Finalize scores
    only unscored leads and skips the lead_sourced webhook (see
    finalize_lead_batch_impl)."""
    return chain(
        verify_emails.s(batch_id=batch_id),
        finalize_lead_batch.s(batch_id=batch_id, resume=True),
    ).apply_async()


def start_recovery_chain(batch_id: str):
    """Enqueue find_emails -> verify -> finalize for a batch whose dropped
    leads were returned to ENRICHED (app/services/lead_recovery.py).

    It starts at find_emails, not at sourcing: the leads are already bought,
    and re-sourcing would pay a provider again for them (GAP-LV-01).
    Finalize runs in resume mode so it scores only unscored leads and does
    not re-fire the lead_sourced webhook."""
    return chain(
        find_missing_emails.s(batch_id=batch_id),
        verify_emails.s(batch_id=batch_id),
        finalize_lead_batch.s(batch_id=batch_id, resume=True),
    ).apply_async()


def start_lead_chain(batch_id: str):
    """Enqueue the full sourcing chain for a batch.

    The website stage sits AFTER verify and BEFORE finalize: the company
    domain it needs is put on the lead by the find-emails stage, and finalize
    is the stage that closes the batch and scores it, so reading the sites
    before it keeps the batch open while the reading happens. It is a no-op
    while `website_reader_enabled` is off, which is the default, so this
    changes nothing about an existing deployment's run
    (docs/features/run-pipeline-v2-website-stage.md).

    The import, resume and recovery chains above are deliberately NOT changed
    (R-C1): each finishes one stalled thing cheaply, and adding a network
    stage to them is a separate decision."""
    return chain(
        source_leads.s(batch_id),
        enrich_leads.s(batch_id=batch_id),
        qualify_leads.s(batch_id=batch_id),
        find_missing_emails.s(batch_id=batch_id),
        verify_emails.s(batch_id=batch_id),
        read_lead_websites.s(batch_id=batch_id),
        finalize_lead_batch.s(batch_id=batch_id),
    ).apply_async()


# --------------------------------------------------------------------------
# Daily auto-discovery: AUTO_DISCOVERY_LEADS_PER_RUN leads per active strategy
# per day. The number is below, not repeated here (M-64).
# --------------------------------------------------------------------------

# Set to 500: conservative batch that respects free tier 512 MiB worker memory
# limit (test requirement from GAP-LV-07). For 90k leads/month: schedule runs
# 6x/day (e.g., every 4h). M-37 moved beat to API, M-38 optimized worker memory
# to baseline 227-235 MiB (44-46% of 512 MiB), leaving headroom. Each run is
# one Celery process under CELERY_CONCURRENCY=1.
AUTO_DISCOVERY_LEADS_PER_RUN = 500


#: The stages a batch never leaves. Anything else is in flight, however long
#: ago it was touched -- see auto_discover_leads_impl.
_TERMINAL_STAGES = ("FINALIZED", "FAILED")


def auto_discover_leads_impl(session: Session, now=None) -> dict:
    """Launch a sourcing batch for every active strategy that is not already
    running one, targeting AUTO_DISCOVERY_LEADS_PER_RUN leads.

    Safe to run daily: each strategy gets at most one new batch per call.
    A strategy with a batch in flight is skipped so we never double-source.
    A strategy with no lead-search criteria on record is skipped too and
    counted as `no_icp` (a key present only when it happened): a batch without
    criteria is an unfiltered provider search (see _discover_for).

    GAP-LV-12: this used to ask `stage != FINALIZED`, which counts the
    TERMINAL `FAILED` stage as still running. No AUTOMATIC path ever resets a
    batch's stage (the user-triggered `lead_batch_resume.resume_strategy`
    does, but only for batches that still hold `email_found` leads), so a
    batch that failed at sourcing made this job skip its strategy on every
    future run -- measured in production as `{'started': 0, 'skipped': 2}`
    while no lead had been sourced for a week.

    "In flight" here means "not in a terminal stage", and deliberately NOT
    `autopilot._batch_done`. That predicate also retires a batch that has
    carried an error untouched for two hours, which answers a different
    question -- "can Autopilot proceed with the leads it has?" -- and is
    unsafe here: `batch.error` is set by any transient stage error
    (`_run_stage`) and is never cleared on a successful retry, only the
    verify stage refreshes `updated_at`, and `pipeline_task_timeout_seconds`
    is itself 7200 s. A batch that errored once, recovered, and then spent
    over two hours in sourcing would read as finished and we would pay a
    second provider run on the same ICP.
    """
    from app.db.models import Product, Strategy  # noqa: PLC0415
    from app.services import sequence_engine  # noqa: PLC0415

    # Ids only: a skipped strategy ends in a rollback (to release its row
    # lock), which would expire loaded Strategy objects.
    strategy_ids = session.execute(
        select(Strategy.id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Strategy.campaign_state == sequence_engine.CAMPAIGN_ACTIVE)
    ).scalars().all()

    counts = dict.fromkeys(DISCOVERY_OUTCOMES, 0)
    for strategy_id in strategy_ids:
        # Shared with the Run Pipeline button (app/services/pipeline_run.py):
        # one in-flight rule, one source of criteria and one way to start a
        # batch, all defined at the end of this file.
        counts[_discover_for(session, strategy_id, now=now)] += 1

    # _discovery_result (end of this file) builds the return: "started" and
    # "skipped" always; "no_icp" and "target_met" present only when they
    # happened, so the two-key return every earlier reader of this job
    # matches on is unchanged for a healthy run. Kept to the same number of
    # lines as the code it replaced: docs cite this file by line (M-77).
    return _discovery_result(counts)


@celery_app.task(name="leadpilot.leads.auto_discover", bind=True, max_retries=1)
def auto_discover_leads(self):
    """Daily task: source AUTO_DISCOVERY_LEADS_PER_RUN new leads for every
    active strategy."""
    session = SessionLocal()
    try:
        return auto_discover_leads_impl(session)
    except Exception as exc:
        session.rollback()
        logger.exception("auto_discover_leads failed")
        raise self.retry(exc=exc, countdown=300)
    finally:
        session.close()


# --------------------------------------------------------------------------
# Standing sequence. At the END of the file on purpose: docs cite this module
# by line number (M-77), and code inserted above them drifts every citation.
# --------------------------------------------------------------------------


def _enroll_standing(batch_id: str) -> None:
    """Called by finalize_lead_batch once the stage has returned, outside its
    retry handling: the batch is finalized whatever enrolment does next.

    Standing sequence (docs/features/standing-sequence.md): enrol the
    strategy's newly verified leads into its auto_enroll sequence, if it has
    one. Never raises -- sourcing has succeeded, and a failure here must not
    fail or retry the finalize stage. Its own session, so a broken enrolment
    cannot leave the stage's session dirty. Logs ids and counts only."""
    session = SessionLocal()
    try:
        from app.db.models import Strategy as _Strategy  # noqa: PLC0415
        from app.services import standing_enrollment  # noqa: PLC0415

        batch = session.get(LeadBatch, uuid.UUID(batch_id))
        if batch is None or batch.stage is not BatchStage.FINALIZED:
            return                    # skipped or stopped (spend cap): not finalized
        strategy = session.get(_Strategy, batch.strategy_id)
        if strategy is None or not standing_enrollment.has_standing_sequence(
                session, strategy.id):
            return
        outcome = standing_enrollment.enroll_new_leads(session, strategy)
        logger.info("standing_enrollment batch=%s strategy=%s sequence=%s enrolled=%s "
                    "held_back=%s reason=%s", batch_id, strategy.id, outcome["sequence_id"],
                    outcome["enrolled"], outcome["held_back"],
                    (outcome["reason"] or "").split(":")[0] or None)
    except Exception:
        session.rollback()
        logger.exception("standing_enrollment_failed batch=%s", batch_id)
    finally:
        session.close()


# --------------------------------------------------------------------------
# Starting a discovery batch. Shared by the daily job above
# (auto_discover_leads_impl) and the Run Pipeline button
# (app/services/pipeline_run.py), so there is ONE in-flight rule and ONE way a
# discovery batch is created. At the end of the file for the same reason as
# the standing-sequence block (M-77).
# --------------------------------------------------------------------------


def batch_in_flight(session: Session, strategy_id: uuid.UUID) -> uuid.UUID | None:
    """The id of a batch of this strategy that is still running, or None.

    "In flight" is "not in a terminal stage" (FINALIZED, FAILED) and nothing
    else -- see auto_discover_leads_impl for why this is deliberately not
    `autopilot._batch_done`. Both terminal stages are excluded in SQL, so this
    stays a bounded existence check: every FAILED batch a strategy ever had
    would otherwise be loaded in full on every call."""
    terminal = [getattr(BatchStage, name) for name in _TERMINAL_STAGES]
    return session.execute(
        select(LeadBatch.id)
        .where(LeadBatch.strategy_id == strategy_id,
               LeadBatch.stage.not_in(terminal))
        .limit(1)
    ).scalar_one_or_none()


#: Why a discovery batch could not be published, as stored on the batch. A
#: fixed sentence: exception text never reaches a row a person reads.
PUBLISH_FAILED_ERROR = ("sourcing chain could not be published: the batch was created but "
                        "no worker was given it, so no provider was called")


class DiscoveryRefused(Exception):
    """`start_discovery_batch` created nothing."""


class NoSearchCriteria(DiscoveryRefused):
    """No usable lead-search criteria: the batch would be an UNFILTERED
    provider search (source_leads_impl searches with `{}`), and a standing
    sequence would enrol and email whoever it returned."""


class DiscoveryInFlight(DiscoveryRefused):
    """The strategy already has a batch running; `batch_id` is that batch."""

    def __init__(self, batch_id: uuid.UUID) -> None:
        self.batch_id = batch_id
        super().__init__(f"batch {batch_id} is already in flight")


class DiscoveryPublishFailed(Exception):
    """The batch row was committed but its chain could not be published. The
    batch has been marked FAILED, so it blocks nothing; `batch_id` names it."""

    def __init__(self, batch_id: uuid.UUID) -> None:
        self.batch_id = batch_id
        super().__init__(f"the chain of batch {batch_id} could not be published")


def has_search_criteria(criteria) -> bool:
    """Would these criteria FILTER a lead search at all?

    True only when at least one of the keys a source reads
    (icp_extraction.CRITERIA_KEYS: titles, industries, locations,
    company_size_ranges, keywords) holds a value. `{}`, `{"titles": []}` and a
    dict of other keys all build an empty provider query
    (apollo.icp_to_apollo_params) -- fifty arbitrary people."""
    from app.services.icp_extraction import CRITERIA_KEYS  # noqa: PLC0415

    return isinstance(criteria, dict) and any(criteria.get(key) for key in CRITERIA_KEYS)


def start_discovery_batch(session: Session, strategy_id: uuid.UUID, *,
                          icp_criteria: dict | None = None,
                          source_provider: str | None = None,
                          email_finder_provider: str | None = None,
                          requested_leads: int | None = None) -> LeadBatch:
    """Create one AUTO_DISCOVERY_LEADS_PER_RUN-lead sourcing batch for the
    strategy, commit it and publish its chain. Returns the batch.

    requested_leads: the batch's size when the caller paces it (the monthly
    lead target, app/services/lead_target.py). None, the default and what
    every other caller passes, is AUTO_DISCOVERY_LEADS_PER_RUN. A size below
    1 is a ValueError: a caller with nothing to ask for starts no batch.

    Refuses, having created nothing:
      * NoSearchCriteria -- `icp_criteria` would not filter the search. There
        is no default: a caller cannot start an unfiltered search by omission.
      * DiscoveryInFlight -- the strategy has a batch running. The strategy
        row is locked (SELECT ... FOR UPDATE) from this check to the commit
        of the new row, so two callers cannot both read "none" and both pay
        the providers (M-46). Callers still ask `batch_in_flight` first, to
        refuse cheaply; this is the check that cannot be raced.

    Raises DiscoveryPublishFailed when the row was committed and the publish
    then raised: the batch is marked FAILED with PUBLISH_FAILED_ERROR first,
    so it is no longer in flight and the next run can start one. Before this
    it stayed at SOURCING with no chain behind it, for ever.

    The plan's lead room and the monthly spend cap are enforced by the chain
    itself, per lead and per provider call (source_leads_impl, _run_stage's
    spend_guard.batch_scope).

    email_finder_provider: optional email finder to use (e.g., "hunter") for
    email finding. When set, emails found by this provider are marked as verified."""
    from app.services import standing_enrollment  # noqa: PLC0415

    if requested_leads is None:
        requested_leads = AUTO_DISCOVERY_LEADS_PER_RUN
    elif isinstance(requested_leads, bool) or not isinstance(requested_leads, int) \
            or requested_leads < 1:
        raise ValueError("requested_leads must be a whole number of at least 1")
    if not has_search_criteria(icp_criteria):
        raise NoSearchCriteria(f"no lead-search criteria for strategy {strategy_id}")
    standing_enrollment.lock_strategy(session, strategy_id)
    running = batch_in_flight(session, strategy_id)
    if running is not None:
        raise DiscoveryInFlight(running)
    summary = {}
    if email_finder_provider:
        summary["email_finder_provider"] = email_finder_provider
    batch = LeadBatch(
        strategy_id=strategy_id,
        requested_leads=requested_leads,
        stage=BatchStage.SOURCING,
        icp_criteria_json=dict(icp_criteria),
        source_provider=source_provider or settings.lead_source_provider,
        verifier_provider=settings.email_verifier_provider,
        summary_json=summary if summary else None,
    )
    session.add(batch)
    session.commit()                    # releases the strategy row lock
    batch_id = batch.id
    try:
        start_lead_chain(str(batch_id))
    except Exception as exc:
        session.rollback()
        logger.exception("discovery_publish_failed batch=%s strategy=%s",
                         batch_id, strategy_id)
        failed = session.get(LeadBatch, batch_id)
        failed.stage = BatchStage.FAILED
        failed.error = PUBLISH_FAILED_ERROR
        session.commit()
        raise DiscoveryPublishFailed(batch_id) from exc
    return batch


DISCOVERY_STARTED = "started"
DISCOVERY_SKIPPED = "skipped"
DISCOVERY_NO_ICP = "no_icp"
#: A strategy with a monthly lead target whose paced size came to 0: the
#: month's target or the day's quota is met, or a ceiling leaves no room
#: (app/services/lead_target.py). Nothing started.
DISCOVERY_TARGET_MET = "target_met"
DISCOVERY_OUTCOMES = (DISCOVERY_STARTED, DISCOVERY_SKIPPED, DISCOVERY_NO_ICP,
                      DISCOVERY_TARGET_MET)


def _discovery_result(counts: dict) -> dict:
    """A discovery job's return. "started" and "skipped" always; every other
    count only when it is not zero (M-103)."""
    result = {"started": counts[DISCOVERY_STARTED], "skipped": counts[DISCOVERY_SKIPPED]}
    result.update({key: value for key, value in counts.items()
                   if value and key not in result})
    return result


def _discover_for(session: Session, strategy_id: uuid.UUID, *, now=None) -> str:
    """The daily job's step for ONE strategy: DISCOVERY_STARTED, _SKIPPED (a
    batch is in flight), _NO_ICP (no criteria on record; nothing started) or
    _TARGET_MET (a monthly lead target is paced and asks for nothing now).

    Monthly lead target (docs/features/monthly-lead-target.md): when the
    deployment switch is on and the strategy has a target, the batch's size
    is lead_target.paced_size at `now` (the real clock when None) instead of
    AUTO_DISCOVERY_LEADS_PER_RUN. Otherwise nothing here changes.

    The criteria and the source are the Run Pipeline button's
    (pipeline_run.known_icp, business_dataset.choose_source): this job used
    to start its batch with none, which is an unfiltered provider search
    whose results a standing sequence then emails.

    The strategy row is locked before the in-flight check and stays locked
    until the batch row is committed or, when nothing is started, until the
    rollback below. A DiscoveryPublishFailed propagates: the batch is already
    FAILED, and the task's retry starts a fresh one."""
    from app.db.models import Strategy  # noqa: PLC0415
    from app.services import (  # noqa: PLC0415
        business_dataset,
        lead_target,
        pipeline_run,
        standing_enrollment,
    )

    standing_enrollment.lock_strategy(session, strategy_id)
    outcome = DISCOVERY_SKIPPED
    try:
        if batch_in_flight(session, strategy_id) is not None:
            return outcome
        criteria = pipeline_run.known_icp(session, strategy_id)
        if not has_search_criteria(criteria):
            outcome = DISCOVERY_NO_ICP
            logger.warning(
                "auto_discover_leads no_icp strategy=%s action=skipped detail=no lead-search "
                "criteria on record; run Find leads once to record them", strategy_id)
            return outcome
        # None = not paced (no target, or the switch is off): the fixed size.
        paced = lead_target.paced_size(session, session.get(Strategy, strategy_id),
                                       now or datetime.now(timezone.utc))
        if paced is not None:
            # Run Pipeline v2, "find 3x the lead target": only for a strategy
            # the monthly target ALREADY paces (so both switches agree), and
            # only while lead_target_multiplier_enabled is on. Off -- the
            # default -- returns `paced` untouched without reading anything.
            paced = _multiplied_size(session, strategy_id, criteria, paced,
                                     now or datetime.now(timezone.utc))
        if paced is not None and paced <= 0:
            outcome = DISCOVERY_TARGET_MET
            return outcome
        try:
            batch = start_discovery_batch(
                session, strategy_id, icp_criteria=criteria,
                source_provider=business_dataset.choose_source(session, criteria),
                requested_leads=paced)
        except DiscoveryInFlight:
            return outcome
        except ValueError as e:
            # choose_source raises ValueError when criteria cannot be filtered by dataset
            # (e.g., titles or company sizes alone without industries/keywords/locations)
            outcome = DISCOVERY_NO_ICP
            logger.warning(
                "auto_discover_leads no_icp strategy=%s action=skipped detail=criteria not "
                "filterable by dataset; set industries, keywords or locations", strategy_id)
            return outcome
        outcome = DISCOVERY_STARTED
        logger.info("auto_discover_leads: started batch %s for strategy %s",
                    batch.id, strategy_id)
        return outcome
    finally:
        if outcome != DISCOVERY_STARTED:
            session.rollback()          # nothing was written; release the lock


def _multiplied_size(session: Session, strategy_id: uuid.UUID, criteria, paced: int,
                     now: datetime) -> int:
    """`paced`, or -- when `lead_target_multiplier_enabled` is on -- what
    `lead_target_multiplier.plan_for_run` asks for this run (three times the
    monthly target from the free dataset, bounded by its own named ceilings).

    The existing number is kept whenever the plan has nothing to say about
    this strategy: the flag off, no target stored, no owner found, or the
    criteria cannot name a source. A plan that answers 0 for a strategy WITH
    a target (goal met, day's share met, no plan room, nothing in the
    dataset) is returned as 0, which the caller reports as target met.
    Reads only. Never raises: any failure keeps the existing number."""
    from app.services import lead_target_multiplier  # noqa: PLC0415

    try:
        if not lead_target_multiplier.enabled(session):
            return paced
        from app.db.models import Strategy  # noqa: PLC0415
        from app.services import business_dataset, notifications  # noqa: PLC0415

        strategy = session.get(Strategy, strategy_id)
        owner_id = notifications.owner_of_strategy(session, strategy)
        if owner_id is None:
            return paced
        try:
            source = business_dataset.choose_source(session, criteria)
        except ValueError:
            return paced        # the caller refuses these criteria itself
        plan = lead_target_multiplier.plan_for_run(
            session, strategy, now=now, owner_user_id=owner_id, source=source,
            criteria=criteria)
        if plan.reason in (lead_target_multiplier.FLAG_OFF, lead_target_multiplier.NO_TARGET,
                           lead_target_multiplier.NOT_OWNER):
            return paced
        logger.info("lead target x%s for strategy %s: this_run=%s limited_by=%s reason=%s",
                    plan.multiplier, strategy_id, plan.this_run, plan.limited_by, plan.reason)
        return int(plan.this_run)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:  # noqa: BLE001 -- the multiplier never stops sourcing
        logger.error("lead target multiplier failed for strategy %s (%s); the paced size "
                     "is used", strategy_id, type(exc).__name__)
        return paced


# --------------------------------------------------------------------------
# Monthly lead target: the hourly top-up
# (docs/features/monthly-lead-target.md). At the end of the file (M-77).
# --------------------------------------------------------------------------

DISCOVERY_PUBLISH_FAILED = "publish_failed"


def lead_target_top_up_impl(session: Session, now=None) -> dict:
    """Run the discovery step for every ACTIVE strategy that has a monthly
    lead target, and for no other strategy. `{"enabled": False}` and nothing
    else while the deployment switch is off.

    The step is `_discover_for`, the daily job's own, so every refusal is the
    same one: a batch in flight, no criteria on record, the strategy row lock,
    and inside the chain the plan's lead room and the spend guard. A strategy
    with no target is left to the daily job.

    A batch whose chain could not be published is already FAILED
    (start_discovery_batch); it is counted as `publish_failed` and the sweep
    goes on to the next strategy. The next hour is the retry, and
    lead_target.EXTRA_BATCHES_PER_DAY bounds how many such batches a day sees."""
    from app.db.models import Product, Strategy  # noqa: PLC0415
    from app.services import lead_target, sequence_engine  # noqa: PLC0415

    if not lead_target.enabled(session):
        return {"enabled": False}
    now = now or datetime.now(timezone.utc)
    strategy_ids = session.execute(
        select(Strategy.id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Strategy.campaign_state == sequence_engine.CAMPAIGN_ACTIVE,
               Strategy.monthly_lead_target.is_not(None))
        .order_by(Strategy.created_at.asc())
    ).scalars().all()

    counts = dict.fromkeys((*DISCOVERY_OUTCOMES, DISCOVERY_PUBLISH_FAILED), 0)
    for strategy_id in strategy_ids:
        try:
            counts[_discover_for(session, strategy_id, now=now)] += 1
        except DiscoveryPublishFailed:
            counts[DISCOVERY_PUBLISH_FAILED] += 1
    return _discovery_result(counts)


@celery_app.task(name="leadpilot.leads.lead_target_top_up", bind=True, max_retries=0)
def lead_target_top_up(self):
    """Hourly: top up every active strategy that has a monthly lead target.
    Never retried: the next hour's run is the retry."""
    session = SessionLocal()
    try:
        result = lead_target_top_up_impl(session)
        logger.info("lead_target_top_up: %s", result)
        return result
    except Exception:
        session.rollback()
        logger.exception("lead_target_top_up failed")
        raise
    finally:
        session.close()
