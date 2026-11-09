"""Email lookup for shared-dataset leads: find the company's web domain.

Spec: docs/features/business-dataset.md ("Email lookup").

WHY. Registry records (Texas TDLR and the like) carry a business name, a
licence holder's name, a phone and an address, but almost never an email or
website. The lead chain finds an email only from a company domain, so without
this step every such lead is dropped as `no_email_found`.

WHAT IT DOES. In the email-finding stage, before an email is looked for, each
"dataset" lead with no email and no domain gets ONE domain lookup by company
name (Hunter Domain Search, `company=`; one Hunter credit, cached). The domain
is used only when the organisation Hunter matched really is this business
(names_match below): a common name ("Cool Air Services") could otherwise send
mail to a different company. An accepted domain is written to
enrichment_json["company_domain"], tagged INFERRED in provenance.

WHAT IT DOES NOT DO. It never sets an email. The existing stage then runs
unchanged on the domain -- email finder, suppression, Guardrails exclusions,
duplicate check -- and verification after it. Nothing here can make a lead
contactable that those checks would refuse.

Switched by settings.dataset_domain_lookup (default on); off = the stage
behaves exactly as before.
"""

from __future__ import annotations

import logging
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Lead, LeadBatch, LeadStatus

logger = logging.getLogger(__name__)

SOURCE = "dataset"

#: Legal-form and filler words that say nothing about WHICH business it is.
_NOISE = frozenset({
    "llc", "l", "inc", "incorporated", "co", "corp", "corporation", "company", "ltd",
    "limited", "lp", "llp", "pllc", "pc", "pa", "the", "and", "of", "dba", "group",
    "services", "service", "enterprises", "enterprise", "solutions", "holdings",
})


def _tokens(name: str | None) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (name or "").lower().replace("&", " and "))
    return {w for w in words if w not in _NOISE and len(w) > 1}


def names_match(business: str | None, organization: str | None,
                domain: str | None) -> bool:
    """Is the organisation (or domain) Hunter matched the same business?

    Accepted when the distinctive words of both names are the SAME set
    ("Cool Air Services LLC" and "Cool Air Inc." -> {cool, air}), or when the
    domain's first label spells the business name (coolair.com,
    coolairservices.com). Exact on purpose: "Texas Electric" must not match
    "Bright Electric". A missed match costs one lead; a wrong match emails a
    stranger."""
    wanted = _tokens(business)
    if not wanted:
        return False
    if wanted == _tokens(organization):
        return True
    label = re.sub(r"[^a-z0-9]", "", (domain or "").lower().split(".")[0])
    if not label:
        return False
    words = re.findall(r"[a-z0-9]+", (business or "").lower().replace("&", " and "))
    distinctive = [w for w in words if w in wanted]
    spellings = {"".join(distinctive), "".join(w for w in words if w not in {"llc", "inc",
                 "co", "corp", "ltd", "the", "dba", "lp", "llp", "pllc"})}
    return label in spellings


def person_name(raw: str | None) -> str | None:
    """'SMITH, JOHN A' -> 'John A Smith'; 'jane doe' -> 'Jane Doe'. Registry
    names are 'LAST, FIRST' in capitals; a message says 'Hi John'."""
    if not raw or not raw.strip():
        return None
    text = re.sub(r"\s+", " ", raw).strip()
    if "," in text:
        last, first = (part.strip() for part in text.split(",", 1))
        text = f"{first} {last}".strip()

    def cap(word: str) -> str:
        if word.isupper() or word.islower():
            return "-".join(p[:1].upper() + p[1:].lower() for p in word.split("-"))
        return word  # already mixed case ("McDonald"): keep it

    return " ".join(cap(w) for w in text.split(" ") if w) or None


def resolve_domains(session: Session, batch: LeadBatch, verifier) -> dict:
    """Give this batch's dataset leads a company domain where one can be found.

    Runs before the email search. Touches only leads that are ENRICHED, from
    the dataset, with no email and no domain. Never raises for one lead: a
    provider error leaves that lead as it was (it is then dropped as
    `no_email_found`, exactly as before this step existed)."""
    from app.config import settings  # noqa: PLC0415

    counts = {"looked_up": 0, "found": 0, "rejected": 0, "errors": 0}
    find_domain = getattr(verifier, "find_domain", None)
    if not getattr(settings, "dataset_domain_lookup", True) or find_domain is None:
        return counts
    from app.services import provenance  # noqa: PLC0415

    leads = session.execute(
        select(Lead).where(Lead.batch_id == batch.id, Lead.source == SOURCE,
                           Lead.status == LeadStatus.ENRICHED, Lead.email.is_(None))
    ).scalars().all()
    for lead in leads:
        stored = dict(lead.enrichment_json or {})
        if stored.get("company_domain") or not lead.company:
            continue
        counts["looked_up"] += 1
        try:
            domain, organization = find_domain(lead.company)
        except Exception:  # noqa: BLE001 -- see the docstring
            logger.warning("domain lookup failed for lead %s", lead.id, exc_info=True)
            counts["errors"] += 1
            stored["domain_lookup"] = {"result": "error"}
            lead.enrichment_json = stored
            session.commit()
            continue
        accepted = bool(domain) and names_match(lead.company, organization, domain)
        stored["domain_lookup"] = {"result": "accepted" if accepted else
                                   ("rejected" if domain else "not_found"),
                                   "domain": domain, "organization": organization}
        if accepted:
            stored["company_domain"] = domain
            counts["found"] += 1
            provenance.record(session, lead, "company_domain", provenance.INFERRED,
                              detail=f"matched by company name ({organization or domain})",
                              value=domain, commit=False)
        elif domain:
            counts["rejected"] += 1
        lead.enrichment_json = stored
        session.commit()
    if counts["looked_up"]:
        logger.info("batch %s domain lookup: %s", batch.id, counts)
    return counts
