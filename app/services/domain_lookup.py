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

import functools
import logging
import re
import unicodedata
from dataclasses import dataclass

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

#: Every member of the EU and the EEA uses `.eu` as its own suffix.
_EU_SUFFIX = "eu"

#: Country names people and registries write that ISO's English list spells
#: differently. Read after dots are removed ("U.S.A." -> "usa").
_COUNTRY_ALIASES = {
    "us": "us", "usa": "us", "united states of america": "us", "america": "us",
    "uk": "gb", "great britain": "gb", "britain": "gb", "england": "gb",
    "scotland": "gb", "wales": "gb", "northern ireland": "gb",
    "uae": "ae", "czech republic": "cz", "holland": "nl", "the netherlands": "nl",
    "republic of ireland": "ie", "deutschland": "de", "espana": "es", "brasil": "br",
    "ivory coast": "ci",
}

#: State codes that are also words ("Cities in Ohio"): a state only at the end of a place.
_WORD_CODES = frozenset({"al", "de", "hi", "id", "in", "la", "ma", "me", "oh", "ok", "or", "pa"})


def _fold(text: object) -> str:
    """Lower case, no accents, no dots, single spaces: "U.S.A." -> "usa",
    "Montréal" -> "montreal"."""
    plain = unicodedata.normalize("NFKD", str(text or ""))
    plain = "".join(ch for ch in plain if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", plain.lower().replace(".", "")).strip()


@functools.lru_cache(maxsize=1)
def _countries_by_name() -> dict[str, str]:
    from app.services import countries  # noqa: PLC0415

    return {**{_fold(name): code.lower() for code, name in countries.COUNTRIES.items()},
            **_COUNTRY_ALIASES}


@functools.lru_cache(maxsize=1)
def _regions_outside_us() -> dict[str, str]:
    """Canadian provinces and Australian states, name and code -> country. A
    code both countries use ("nt") names neither, and "Victoria" is as often
    a city."""
    from app.services import lead_timezone  # noqa: PLC0415

    found: dict[str, str] = {}
    for table, country in ((lead_timezone._CA_PROVINCES, "ca"),
                           (lead_timezone._AU_STATES, "au")):
        for names in table:
            for name in names:
                found[_fold(name)] = "" if _fold(name) in found else country
    return {name: country for name, country in found.items() if country and name != "victoria"}


def _region_country(text: str) -> str | None:
    """The country a state or province belongs to, by its code or full name."""
    from app.services import business_dataset  # noqa: PLC0415

    if text in business_dataset._STATE_CODES or text in business_dataset._US_STATES:
        return "us"
    return _regions_outside_us().get(text)


def lead_country(lead: Lead) -> str | None:
    """The lead's country as a lower-case two-letter code, or None.

    Read from the record's own stored source row: an explicit country first
    (a code or a name), then a state or province, which is the only place most
    registry rows carry geography at all. None means UNPLACEABLE, not
    "probably local".
    """
    raw = (lead.enrichment_json or {}).get("raw")
    raw = raw if isinstance(raw, dict) else {}
    country = _fold(raw.get("country"))
    if country:
        # An unlisted two-letter code is kept as it is, as before.
        return _countries_by_name().get(country) or (country if len(country) == 2 else None)
    state = _fold(raw.get("state"))
    return _region_country(state) if state else None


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


def _code_countries(code: str) -> set[str]:
    """What a short code at the end of a place can mean. "TX" is the US and
    "QC" is Canada. A US state code means the state even where a country has
    the same one ("Chicago, IL"), because that is how US places are written;
    "DE" is the exception, as German cities are written "Hamburg, DE". "NL"
    and "SK" are a Canadian province or a European country."""
    from app.services import countries  # noqa: PLC0415

    region = _region_country(code)
    if region == "us" and code != "de":
        return {"us"}
    return {c for c in (region, (countries.normalize_country(code) or "").lower()) if c}


#: "United States / Canada", "US and Canada". Not the state in "Portland OR 97201",
#: and not the hyphen in "Winston-Salem".
_BETWEEN_PLACES = re.compile(r"\s*[/&;+]\s*|\s+[-\u2013\u2014]\s+|\s+(?:and|or)\s+(?!\d)")
#: A part of the world, not the country "America".
_WIDER_THAN_A_COUNTRY = re.compile(r"\b(?:north|south|latin|central) america\b")


def _places(entry: object) -> list[str]:
    """The places one entry names. A country with an "and" in its own name
    stays whole ("Trinidad and Tobago"), and a comma or a hyphen separates only
    when a country stands on each side of it: "US, Canada" and "US-Canada", not
    "Paris, Texas". Several codes that are all US states are US states: "DE and
    MD" is not Germany and Moldova."""
    from app.services import business_dataset  # noqa: PLC0415

    by_name = _countries_by_name()
    text = _fold(entry).replace(" & ", " and ")
    for name in (*by_name, *_regions_outside_us()):
        if " and " in name:
            text = text.replace(name, name.replace(" and ", "\0"))
    places = []
    for piece in _BETWEEN_PLACES.split(text):
        piece = piece.replace("\0", " and ")
        for between in (",", "-"):
            parts = [part.strip() for part in piece.split(between) if part.strip()]
            if piece not in by_name and all(
                    part in by_name and part not in business_dataset._US_STATES for part in parts):
                places += parts
                break
        else:
            places.append(piece)
    codes = [part.strip() for place in places for part in place.split(",")]
    if len(codes) > 1 and set(codes) <= business_dataset._STATE_CODES:
        return ["usa"]
    return places


def _place_countries(entry: object) -> set[str]:
    """The countries one place a person typed can be in; empty when it names
    none ("Houston").

    Read from the end, because that is where a country or a state stands:
    "Paris, Texas" is in the US and "Hamburg, Germany" is not. More than one
    answer means the text does not say which; `strategy_countries` settles
    those from the rest of the list.
    """
    from app.services import business_dataset, countries  # noqa: PLC0415

    if _WIDER_THAN_A_COUNTRY.search(_fold(entry)):
        return set()
    by_name, states = _countries_by_name(), business_dataset._US_STATES
    parts = [p for p in (re.sub(r"[\d\s-]+$", "", _fold(part))
                         for part in str(entry).split(",")) if p]
    for part in reversed(parts):
        if part in states and len(parts) > 1:                   # "Atlanta, Georgia"
            return {"us"}
        if part in by_name:                                     # "Georgia" alone is both
            return {by_name[part], "us"} if part in states else {by_name[part]}
        words = re.findall(r"[a-z]+", part)
        if len(parts) == 1 and len(words) == 1 and countries.normalize_country(part):
            return {part}                                       # the whole entry is a code
        if words and len(words[-1]) <= 3 and _code_countries(words[-1]):
            return _code_countries(words[-1])
        spans = [" ".join(words[i:j]) for i in range(len(words))
                 for j in range(i + 1, len(words) + 1)]
        if any(span in states for span in spans):               # "New York City"
            return {"us"}
        for span in spans:                                      # "Paris France"
            if span in by_name and (part.endswith(span) or " " in span):
                return {by_name[span]}
            if len(span) > 3 and span in _regions_outside_us():  # "Greater Ontario"
                return {_regions_outside_us()[span]}
        if any(w in business_dataset._STATE_CODES - _WORD_CODES for w in words):
            return {"us"}                                       # "TX metro area"
    return set()


def strategy_countries(icp: dict | None) -> set[str]:
    """The countries a strategy's ICP declares, as lower-case codes.

    Read from `locations`, which is free text a person typed ("Dallas TX",
    "Montréal, QC", "U.S."). A strategy that spans countries yields all of
    them: inheriting only the first would refuse the others' own domains. A
    list of cities alone declares no country, so nothing is refused for it
    (M-57).
    """
    places = [_place_countries(place) for entry in (icp or {}).get("locations") or []
              for place in _places(entry)]
    certain = {code for place in places if len(place) == 1 for code in place}
    found = set(certain)
    for place in places:
        if len(place) > 1:
            found |= (place & certain) or place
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
    known = {country} if country is not None else set(allowed or ())
    if known and suffix not in _own_suffixes(known):
        return False, "geography_mismatch"
    return True, None


def _own_suffixes(known: set[str]) -> set[str]:
    """The domain suffixes of these countries. `.eu` belongs to every EU and
    EEA country, so it is foreign to none of them."""
    from app.services import compliance_region  # noqa: PLC0415

    suffixes = {_CCTLD_FOR.get(code, code) for code in known}
    if any(compliance_region.region_for_country(code) == "eu" for code in known):
        suffixes.add(_EU_SUFFIX)
    return suffixes


@dataclass(frozen=True)
class OtherCountry:
    """An address that belongs to another country than its lead."""

    domain: str
    known: tuple[str, ...]      # the lead's country, or the strategy's
    from_strategy: bool

    def text(self) -> str:
        """What is wrong, and what a person can really do about it: a
        strategy's locations can be edited, a lead's country cannot."""
        from app.services import countries  # noqa: PLC0415

        names = " or ".join(countries.COUNTRIES.get(code.upper(), code.upper())
                            for code in self.known)
        if self.from_strategy:
            return (f"{self.domain} is an address in another country and this strategy is for "
                    f"{names}. Add that country to the strategy's locations if you do want to "
                    "write to it, or remove the lead")
        return (f"{self.domain} is an address in another country and this contact is in {names}, "
                "so it is probably another company. Remove the lead if it is")


def other_country(lead: Lead, allowed: set[str] | None, *,
                  email_only: bool = False) -> OtherCountry | None:
    """The lead's email domain, or the company domain on file, when it is on
    another country's suffix; None when there is nothing against it. A send
    asks about the email only: that is the address that is written to.

    The same rule that decides which domain a lead may be GIVEN
    (geography_allows), read for the address it already has: an address found
    before that rule, imported or typed in never went through it.
    """
    country = lead_country(lead)
    company = "" if email_only else (lead.enrichment_json or {}).get("company_domain")
    for domain in ((lead.email or "").rpartition("@")[2], str(company or "")):
        if domain and not geography_allows(lead, domain, allowed)[0]:
            return OtherCountry(
                domain.strip().lower(), from_strategy=country is None,
                known=(country,) if country is not None else tuple(sorted(allowed or ())))
    return None


def countries_for_lead(session: Session, lead: Lead) -> set[str]:
    """The countries an address of this lead may be in: the ones its batch was
    sourced against, and any a person has since added to the strategy."""
    from app.db.models import Strategy  # noqa: PLC0415
    from app.services.icp_extraction import icp_override  # noqa: PLC0415

    strategy = session.get(Strategy, lead.strategy_id)
    batch = session.get(LeadBatch, lead.batch_id) if lead.batch_id else None
    if batch is None:
        return _declared_countries(strategy)
    declared = _allowed_countries(session, batch)
    return declared | strategy_countries(icp_override(strategy)) if declared else declared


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
    return _declared_countries(
        session.get(Strategy, batch.strategy_id) if batch.strategy_id else None)


def _declared_countries(strategy) -> set[str]:
    """The countries in the locations a person set by hand, else in the ones
    the strategy was written with."""
    from app.services.icp_extraction import icp_override, stored_icp  # noqa: PLC0415

    if strategy is None:
        return set()
    return strategy_countries(icp_override(strategy)) or strategy_countries(stored_icp(strategy))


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
