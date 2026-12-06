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

WHAT THE SAME RESPONSE ALSO CARRIES. Hunter's domain search returns an
`emails[]` array of people at that domain, with a name, a position, a
seniority band and a decision-maker flag each. It used to be discarded. It is
free (the credit is per resolving domain, whatever `limit` is -- measured
2026-12-06), and a non-empty `Lead.title` is what a lead needs to reach an
automatic VERIFIED (GAP-LV-16), so an accepted domain now also gives the lead
a title where one can honestly be attributed. See "The people the same domain
search returned" below and docs/features/hunter-domain-people.md.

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
from app.integrations.hunter import DOMAIN_SEARCH_LIMIT as PEOPLE_LIMIT
from app.services import person_names

#: PEOPLE_LIMIT above is how many people a domain search asks for,
#: re-exported from the adapter so the spec, the request and the tests all
#: name one number.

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


# --------------------------------------------------------------------------
# The people the same domain search returned
# --------------------------------------------------------------------------
#
# WHY THIS EXISTS. A lead needs a non-empty `Lead.title` to reach an automatic
# VERIFIED (lead_status.gate_automatic_verification, GAP-LV-16), and a registry
# row almost never carries one, so the title is the pipeline's binding
# constraint. The domain search was already being paid for and its `emails[]`
# array -- a name, a position, a seniority band and a decision-maker flag per
# person -- was thrown away. Measured 2026-12-06: the credit is per RESOLVING
# DOMAIN whatever `limit` is, so the people are free (hunter.find_domain).
#
# WHY THE FILTER IS THE WHOLE JOB. M-52's rule is "supply the evidence, never
# relax the gate". A title the gate accepts but nobody can stand behind
# relaxes the gate while leaving it looking intact, which is strictly worse
# than no title: the lead then gets mailed. Measured on the same run, only
# 26% of resolving domains returned the person we already knew about, so for
# about three leads in four Hunter names SOMEBODY ELSE at that company.
# Hence: personal mailboxes only, a first name and a position required, and
# the position is attached to the lead only when the names agree, or adopted
# together with the name when the lead has no person on file at all.

#: Hunter's seniority bands, best first. An UNKNOWN band ranks last: missing
#: data must not outrank known data (the M-53 mistake, where an unknown title
#: scores above a known junior one).
_SENIORITY_RANK = {"executive": 0, "senior": 1, "junior": 2}
_SENIORITY_UNKNOWN = len(_SENIORITY_RANK)

#: Lead.title and Lead.full_name are both String(200). SQLite does not enforce
#: a length and PostgreSQL does, so a long position passes the whole offline
#: suite and fails on the first production insert (the M-100 shape).
TITLE_MAX = 200
NAME_MAX = 200

def candidate_usable(candidate) -> bool:
    """Could this candidate honestly supply a role to address?

    Three refusals, each for its own reason:

    - `type != "personal"`: a generic mailbox (info@, sales@, office@) has no
      human behind it. Hunter often gives it a high confidence and no name,
      and accepting it would write a department as a person's title.
    - no first name: the `lead.first_name` merge token is derived as
      `full_name.split(" ")[0]` (M-55, there is no column), so a nameless
      person renders "Hi ,".
    - no position: the position IS the evidence being supplied. Inventing or
      defaulting one ("Owner") is the defect this guard exists to stop.
    """
    return bool(str(getattr(candidate, "type", "") or "").lower() == "personal"
                and (getattr(candidate, "first_name", None) or "").strip()
                and (getattr(candidate, "position", None) or "").strip())


def _rank_key(candidate) -> tuple:
    return (
        0 if getattr(candidate, "decision_maker", False) else 1,
        _SENIORITY_RANK.get(str(getattr(candidate, "seniority", "") or "").lower(),
                            _SENIORITY_UNKNOWN),
        -int(getattr(candidate, "confidence", None) or 0),
    )


def rank_candidates(candidates) -> list:
    """The usable candidates, best first: decision_maker, then seniority,
    then the provider's confidence. Ties keep the provider's own order
    (`sorted` is stable), so the ranking never depends on dict iteration."""
    return sorted((c for c in candidates or () if candidate_usable(c)), key=_rank_key)


def _name_tokens(name: str | None) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (name or "").lower()))


def _has_person_name(lead: Lead) -> bool:
    """Does this lead name a PERSON? A registry row whose licence holder is
    the firm itself ("Texadia Home Technologies LLC", M-55) does not --
    person_names.greeting_name already returns "" for it -- so adopting a
    person there overwrites nobody."""
    name = (lead.full_name or "").strip()
    return bool(name) and not person_names.looks_like_company(name)


def candidate_is_this_lead(lead: Lead, candidate) -> bool:
    """Is the candidate the person this lead is already about?

    Both of the candidate's name parts must appear among the lead's own name
    words, so a middle name or initial ("John A Smith" / "John Smith") still
    matches while "John Smithson" and "Bob Smith" do not. Exact on purpose:
    a missed match costs one title, a wrong one puts somebody else's job on
    this person's name.
    """
    first = (getattr(candidate, "first_name", None) or "").strip().lower()
    last = (getattr(candidate, "last_name", None) or "").strip().lower()
    if not first or not last:
        # Nothing to compare an identity on. Usable only where the lead has
        # no person of its own (handled by the caller).
        return False
    tokens = _name_tokens(lead.full_name)
    return bool(tokens) and {first, last} <= tokens


def choose_person(lead: Lead, candidates) -> tuple[object | None, str | None, list]:
    """(the candidate to apply, the refusal reason, the ranked candidates).

    Exactly one of the first two is set. The refusal reason is written to the
    lead so "Hunter named nobody" and "Hunter named a stranger" are different
    answers on the row rather than one silent absence (the GAP-LV-01 lesson).
    """
    ranked = rank_candidates(candidates)
    if (lead.title or "").strip():
        return None, "title_on_file", ranked
    if not ranked:
        return None, "no_usable_candidate", ranked
    if not _has_person_name(lead):
        # No person on file: the name and the position are adopted together,
        # as ONE claim from ONE source. Splitting them is what produces a
        # title on the wrong person.
        return ranked[0], None, ranked
    for candidate in ranked:
        if candidate_is_this_lead(lead, candidate):
            return candidate, None, ranked
    return None, "another_person", ranked


def apply_person(session: Session, lead: Lead, candidates) -> dict:
    """Give `lead` a title from the people this domain search returned.

    Writes `Lead.title`, and `Lead.full_name` ONLY when the lead had no person
    of its own. Both are tagged INFERRED in provenance: a position Hunter
    returned for a company domain is an inference about whoever Hunter named,
    never a source fact, and the next reader must be able to tell.

    Returns the audit record written to
    enrichment_json["domain_lookup"]["people"]. It never raises, never sets an
    email, and never touches the shared `business_records` row the lead was
    sourced from -- a Hunter guess written there would be attributed to the
    registry record for every strategy that ever sources it.
    """
    from app.services import provenance  # noqa: PLC0415

    chosen, refused, ranked = choose_person(lead, candidates)
    record: dict = {
        "returned": len(list(candidates or ())),
        "usable": len(ranked),
        "limit": PEOPLE_LIMIT,
        "chosen": None,
        "refused": refused,
        # The position is an INFERENCE about the person Hunter named, not a
        # fact about this business. Stated on the row, not left to the reader.
        "provenance": provenance.INFERRED,
    }
    if chosen is None:
        return record

    title = (chosen.position or "").strip()[:TITLE_MAX]
    name = (chosen.full_name or "").strip()[:NAME_MAX]
    adopted_name = not _has_person_name(lead)
    if adopted_name:
        record["replaced_name"] = (lead.full_name or "").strip() or None
        lead.full_name = name
        provenance.record(session, lead, "full_name", provenance.INFERRED,
                          detail=f"named by the domain search for {lead.company}",
                          value=name, commit=False)
    lead.title = title
    provenance.record(session, lead, "title", provenance.INFERRED,
                      detail=f"position returned for {name} by the domain search",
                      value=title, commit=False)
    record["chosen"] = {"name": name, "title": title,
                        "seniority": chosen.seniority,
                        "decision_maker": bool(chosen.decision_maker),
                        "confidence": chosen.confidence,
                        "name_adopted": adopted_name}
    return record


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

    counts = {"looked_up": 0, "found": 0, "rejected": 0, "errors": 0, "titled": 0}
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
            from app.integrations.base import DomainMatch  # noqa: PLC0415

            match = DomainMatch.coerce(find_domain(lead.company))
            domain, organization = match.domain, match.organization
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
            # The same response's people. Only reached once names_match AND
            # geography_allows have accepted the domain (M-57): a person
            # behind a domain we refused is a person at somebody else's
            # company. A title is a bonus, never a precondition -- nothing
            # below can un-accept the domain.
            try:
                people = apply_person(session, lead, match.candidates)
            except Exception:  # noqa: BLE001 -- a title is never worth a stage
                logger.warning("people parsing failed for lead %s", lead.id, exc_info=True)
                people = {"refused": "people_error"}
            stored["domain_lookup"]["people"] = people
            if people.get("chosen"):
                counts["titled"] += 1
        elif domain:
            counts["rejected"] += 1
        lead.enrichment_json = stored
        session.commit()
    if counts["looked_up"] and only is None:   # a per-lead caller logs its own total
        logger.info("batch %s domain lookup: %s", batch.id, counts)
    return counts
