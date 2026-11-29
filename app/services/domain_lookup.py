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


def strategy_countries(icp: dict | None) -> set[str]:
    """The countries a strategy's ICP declares, as lower-case codes.

    Read from `locations`, which is free text a person typed ("Dallas TX",
    "Houston", "United Kingdom"), so a US state name or code anywhere in an
    entry means the US. A strategy that spans countries yields all of them:
    inheriting only the first would refuse the others' own domains.
    """
    from app.services import business_dataset, countries  # noqa: PLC0415

    found: set[str] = set()
    by_name = {name.lower(): code.lower() for code, name in countries.COUNTRIES.items()}
    for entry in (icp or {}).get("locations") or []:
        text = re.sub(r"\s+", " ", str(entry)).strip().lower()
        if not text:
            continue
        if text in by_name:
            found.add(by_name[text])
            continue
        code = countries.normalize_country(text)
        if code:
            found.add(code.lower())
            continue
        words = re.findall(r"[a-z]+", text)
        if any(w in business_dataset._STATE_CODES for w in words) or \
                any(" ".join(words[i:j]) in business_dataset._US_STATES
                    for i in range(len(words)) for j in range(i + 1, len(words) + 1)):
            found.add("us")
    return found


def geography_allows(lead: Lead, domain: str | None,
                     allowed: set[str] | None = None) -> tuple[bool, str | None]:
    """May this lead be given this domain? (allowed, refusal reason).

    The name matcher compares NAMES; nothing compared PLACES, so a Dallas
    contractor was matched to `jandmelectrical.co.uk` and an address was
    minted on it (GAP-LV-04). Wrong company, and outside the strategy's
    US-only scope.

    The order of authority is the lead's own geography, then the STRATEGY's
    declared locations, then nothing:

      lead country known      -> the suffix must be that country's
      else strategy declares  -> the suffix must be one of those countries'
      else                    -> ALLOWED

    That last line is a founder decision of 2026-11-21 ("work according to
    Strategy", trust it fully): it replaces an outright refusal, so a lead
    with no geography ANYWHERE can now be given a domain. It recovers the
    leads a registry row's missing state would otherwise cost, and it is the
    weaker compliance position of the two -- which is why the basis actually
    used is recorded on the lead (see resolve_domains) rather than left
    implicit. A generic suffix (.com, .plumbing) contradicts nothing and is
    always allowed.
    """
    suffix = _suffix_country(domain)
    if suffix is None:
        return True, None
    country = lead_country(lead)
    if country is not None:
        if suffix != _CCTLD_FOR.get(country, country):
            return False, "geography_mismatch"
        return True, None
    if allowed:
        if suffix not in {_CCTLD_FOR.get(c, c) for c in allowed}:
            return False, "geography_mismatch"
        return True, None
    return True, None


def geography_basis(lead: Lead, allowed: set[str] | None) -> dict:
    """Which authority decided this lead's geography, for the audit trail.

    "none" is the case the founder decision allows through: no country on the
    lead and none declared by the strategy, so nothing was checked.
    """
    country = lead_country(lead)
    if country is not None:
        return {"basis": "lead", "country": country}
    if allowed:
        return {"basis": "strategy", "countries": sorted(allowed)}
    return {"basis": "none", "country": None}


#: Re-exported so this module's existing callers (dataset_lead_source,
#: scripts/tdlr_to_vectorae.py) and tests keep working. The parsing itself
#: lives in app/services/person_names.py because message personalization
#: needs the same judgement and must not import a dataset module (the M-31
#: shim pattern -- do NOT "fix" these imports to point elsewhere).
person_name = person_names.person_name


def _allowed_countries(session: Session, batch: LeadBatch) -> set[str]:
    """The countries this batch's strategy declares. The batch's own ICP
    snapshot wins over the strategy's current one: it is what this batch was
    sourced against."""
    from app.db.models import Strategy  # noqa: PLC0415

    countries_found = strategy_countries(batch.icp_criteria_json)
    if countries_found:
        return countries_found
    strategy = session.get(Strategy, batch.strategy_id) if batch.strategy_id else None
    if strategy is None:
        return set()
    from app.services.icp_extraction import stored_icp  # noqa: PLC0415

    return strategy_countries(stored_icp(strategy))


def resolve_domains(session: Session, batch: LeadBatch, verifier, *,
                    only: list[Lead] | None = None) -> dict:
    """Give this batch's dataset leads a company domain where one can be found.

    Runs before the email search. Touches only leads that are ENRICHED, from
    the dataset, with no email and no domain. Never raises for one lead: a
    provider error leaves that lead as it was (it is then dropped as
    `no_email_found`, exactly as before this step existed).

    `only` narrows the pass to those leads, under the same conditions. The
    find-emails stage passes one lead at a time, so a lead is looked up and
    searched together: a pass over the whole batch could use the task's time
    limit before a single email was searched for (GAP-LV-19)."""
    from app.config import settings  # noqa: PLC0415

    counts = {"looked_up": 0, "found": 0, "rejected": 0, "errors": 0}
    find_domain = getattr(verifier, "find_domain", None)
    if not getattr(settings, "dataset_domain_lookup", True) or find_domain is None:
        return counts
    from app.services import provenance  # noqa: PLC0415

    allowed = _allowed_countries(session, batch)
    if only is None:
        leads = session.execute(
            select(Lead).where(Lead.batch_id == batch.id, Lead.source == SOURCE,
                               Lead.status == LeadStatus.ENRICHED, Lead.email.is_(None))
        ).scalars().all()
    else:
        leads = [lead for lead in only
                 if lead.batch_id == batch.id and lead.source == SOURCE
                 and lead.status is LeadStatus.ENRICHED and not lead.email]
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
            accepted, geo_reason = geography_allows(lead, domain, allowed)
        result = "accepted" if accepted else ("not_found" if not domain else
                                              (geo_reason or "rejected"))
        stored["domain_lookup"] = {"result": result, "domain": domain,
                                   "organization": organization,
                                   # WHICH authority decided the geography.
                                   # Recorded because "none" means nothing was
                                   # checked, and that must be auditable
                                   # rather than inferred from an absence.
                                   "geography": geography_basis(lead, allowed)}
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
    if counts["looked_up"] and only is None:   # a per-lead caller logs its own total
        logger.info("batch %s domain lookup: %s", batch.id, counts)
    return counts
