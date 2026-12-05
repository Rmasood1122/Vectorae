"""Hunter email finder integration for the pipeline.

When source="hunter" is selected, use Hunter's email_finder to find emails
for sourced leads, mark them as verified, and skip the verification stage.
"""

import logging
from app.db.models import Lead, LeadStatus
from app.integrations.base import get_lead_source
from app.integrations.hunter import HunterAdapter, DataSubjectOptedOut
from app.integrations.plumbing import ExternalAPIError, CircuitOpenError
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def should_use_hunter_email_finder(batch_summary: dict | None) -> bool:
    """Check if the batch should use Hunter for email finding.

    Returns True when source_requested was "hunter".
    """
    if batch_summary is None:
        return False
    return batch_summary.get("email_finder_provider") == "hunter"


def find_emails_with_hunter(session: Session, batch_id, leads: list[Lead],
                           deadline: float = None) -> dict:
    """Use Hunter's email_finder to find emails for leads.

    Returns a dict with counts:
    - found: emails found by Hunter
    - already_had: leads that already had emails
    - dropped: leads that couldn't be processed
    - dropped_by_reason: breakdown of drop reasons

    Emails found by Hunter are marked as verified_via="hunter" and status
    is set to EMAIL_FOUND, skipping the verification stage.
    """
    from app.services.domain_lookup import resolve_domain  # noqa: PLC0415

    hunter = HunterAdapter()
    counts = {
        "found": 0,
        "already_had": 0,
        "dropped": 0,
        "dropped_by_reason": {}
    }

    for lead in leads:
        # Skip leads that already have emails
        if lead.email:
            counts["already_had"] += 1
            continue

        # Need domain and name to find email
        domain = lead.company_domain
        if not domain:
            # Try to look up domain from company name
            domain, _ = resolve_domain(session, lead.company)

        if not domain or not (lead.full_name or "").strip():
            counts["dropped"] += 1
            reason = "no_domain" if not domain else "no_person_name"
            counts["dropped_by_reason"][reason] = counts["dropped_by_reason"].get(reason, 0) + 1
            continue

        try:
            email = hunter.find_email(lead.full_name or "", domain)
            if email:
                lead.email = email
                # Mark as verified since Hunter found it (Hunter also does verification internally)
                lead.status = LeadStatus.EMAIL_FOUND
                # Store in enrichment_json that this was verified by Hunter
                if lead.enrichment_json is None:
                    lead.enrichment_json = {}
                lead.enrichment_json["verified_via"] = "hunter"
                counts["found"] += 1
                session.add(lead)
            else:
                counts["dropped"] += 1
                counts["dropped_by_reason"]["no_email_found"] = counts["dropped_by_reason"].get("no_email_found", 0) + 1
        except DataSubjectOptedOut:
            counts["dropped"] += 1
            counts["dropped_by_reason"]["opted_out"] = counts["dropped_by_reason"].get("opted_out", 0) + 1
        except (ExternalAPIError, CircuitOpenError) as exc:
            # Log but don't fail - Hunter may be temporarily unavailable
            logger.warning("hunter_email_finder error batch=%s lead=%s: %s",
                         batch_id, lead.id, exc)
            counts["dropped"] += 1
            reason = "hunter_error"
            counts["dropped_by_reason"][reason] = counts["dropped_by_reason"].get(reason, 0) + 1

    session.commit()
    return counts
