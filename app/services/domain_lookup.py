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
from app.services import person_names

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


#: Two-letter suffixes that are country codes on paper but are sold and used
#: as generic ones. Refusing these would refuse ordinary US businesses, and
#: a Texas contractor on a .co is not evidence of anything.
_GENERIC_CCTLDS = frozenset({"io", "ai", "co", "me", "tv", "fm", "ly", "sh", "gg", "cc"})

#: Where a country's ISO code and its ccTLD differ. The United Kingdom is
#: GB in ISO 3166 and .uk on the wire; comparing the two raw would refuse a
#: British lead a British domain.
_CCTLD_FOR = {"gb": "uk"}

#: Country names a source may write instead of a code (business_dataset keeps
#: its own copy for normalisation; this one answers "is this the US").
_US_WORDS = frozenset({"us", "usa", "united states", "united states of america"})


def lead_country(lead: Lead) -> str | None:
    """The lead's country as a lower-case two-letter code, or None.

    Read from the record's own stored source row: an explicit country first,
    then a recognised US state code, which is the only place most registry
    rows carry geography at all. None means UNPLACEABLE, not "probably local".
    """
    from app.services import business_dataset  # noqa: PLC0415

    raw = (lead.enrichment_json or {}).get("raw")
    raw = raw if isinstance(raw, dict) else {}
    country = str(raw.get("country") or "").strip().lower()
    if country:
        if country in _US_WORDS:
            return "us"
        return country[:2] if len(country) == 2 else None
    state = str(raw.get("state") or "").strip().lower()
    if state and state in business_dataset._STATE_CODES:
        return "us"
    return None


def _suffix_country(domain: str | None) -> str | None:
    """The country a domain's suffix belongs to, or None for a generic one.

    Covers both 'example.uk' and 'example.co.uk' -- the last label is what
    names the country in either shape.
    """
    labels = [p for p in (domain or "").lower().split(".") if p]
    if len(labels) < 2:
        return None
    last = labels[-1]
    if len(last) == 2 and last not in _GENERIC_CCTLDS:
        return last
    return None


def geography_allows(lead: Lead, domain: str | None) -> tuple[bool, str | None]:
    """May this lead be given this domain? (allowed, refusal reason).

    The name matcher compares NAMES; nothing compared PLACES, so a Dallas
    contractor was matched to `jandmelectrical.co.uk` and an address was
    minted on it (GAP-LV-04). Wrong company, and outside the strategy's
    US-only scope with no GDPR basis recorded.

    A lead with no country is REFUSED rather than assumed to be local: with
    no geography on file there is no basis to record, and the cost of the
    refusal is one lead while the cost of being wrong is mail to a stranger
    in another jurisdiction.
    """
    country = lead_country(lead)
    if country is None:
        return False, "geography_unknown"
    suffix = _suffix_country(domain)
    if suffix is not None and suffix != _CCTLD_FOR.get(country, country):
        return False, "geography_mismatch"
    return True, None


#: Re-exported so this module's existing callers (dataset_lead_source,
#: scripts/tdlr_to_vectorae.py) and tests keep working. The parsing itself
#: lives in app/services/person_names.py because message personalization
#: needs the same judgement and must not import a dataset module (the M-31
#: shim pattern -- do NOT "fix" these imports to point elsewhere).
person_name = person_names.person_name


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
        geo_reason = None
        if accepted:
            # The name matched. It must also be the right COUNTRY: see
            # geography_allows (GAP-LV-04).
            accepted, geo_reason = geography_allows(lead, domain)
        result = "accepted" if accepted else ("not_found" if not domain else
                                              (geo_reason or "rejected"))
        stored["domain_lookup"] = {"result": result, "domain": domain,
                                   "organization": organization}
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
