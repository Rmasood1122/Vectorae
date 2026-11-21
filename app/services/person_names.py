"""Telling a person's name from a company's, and what may be greeted.

Spec: docs/features/person-names.md.

WHY THIS IS ITS OWN MODULE. Two different layers need the same judgement and
neither should depend on the other: the dataset lead source (which builds
`Lead.full_name` from a registry row) and message personalization (which
renders the `lead.first_name` merge token). `app/services/domain_lookup.py`
re-exports `person_name` so its existing callers are unchanged.

WHAT IT IS NOT. None of this guesses. A name a registry wrote as a company
stays a company; it is simply not used as a greeting.
"""

from __future__ import annotations

import re

#: Legal forms, as a set of bare word tokens ("L.L.C." -> {l, l, c} is
#: handled by _tokens collapsing single letters, so spell those out too).
_LEGAL_FORMS = frozenset({
    "llc", "lc", "inc", "incorporated", "co", "corp", "corporation", "company",
    "ltd", "limited", "lp", "llp", "pllc", "pc", "pa", "dba", "plc",
})

#: Words that only ever appear in an organisation's name. Used ONLY to decide
#: whether a stored name may be greeted -- a false positive costs a greeting
#: (the merge slot degrades to a model brief), a false negative mails
#: "Hi Mccarthy" to a building contractor, so this errs wide on purpose.
_COMPANY_WORDS = frozenset({
    "technologies", "technology", "services", "service", "solutions", "systems",
    "enterprises", "enterprise", "holdings", "holding", "group", "industries",
    "companies", "contractors", "contracting", "construction", "building",
    "buildings", "supply", "associates", "partners", "ventures", "brands",
    "logistics", "properties", "realty", "mechanical", "electrical", "plumbing",
    "roofing", "hvac", "heating", "cooling", "air", "sons", "bros", "brothers",
    "electric", "motors", "foods", "media", "capital", "consulting",
})


def _words(text: str | None) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower().replace("&", " and "))


def _is_legal_form(part: str) -> bool:
    """Is this comma-separated part made of nothing but legal forms?

    'LLC', 'L.L.C.' and 'CO LTD' yes; 'JOHN A' and 'J. C.' no.

    Punctuation is dropped and the words joined before the lookup, so
    'L.L.C.' reads as 'llc'. An earlier version ignored single letters
    instead, which made the initials-only part of 'SMITH, J. C.' collapse to
    {c} and read as a legal form -- so a real person with two initials was
    not reordered. A part is also a legal form when EVERY word in it is one
    ('CO LTD'), which is why the single-letter count is compared: it stops
    'JOHN A' being judged on 'john' alone.
    """
    words = _words(part)
    if not words:
        return False
    if "".join(words) in _LEGAL_FORMS:
        return True
    multi = [w for w in words if len(w) > 1]
    return (bool(multi) and len(multi) == len(words)
            and all(w in _LEGAL_FORMS for w in multi))


def looks_like_company(name: str | None) -> bool:
    """Whether `name` reads as an organisation rather than a person.

    True when any word is a legal form or an organisation-only word. Used to
    decide whether a name may be greeted, never to drop or reject a lead.
    """
    words = _words(name)
    return any(w in _LEGAL_FORMS or w in _COMPANY_WORDS for w in words)


def _capitalise(word: str) -> str:
    # A legal form stays upper ("LLC", not "Llc"): it is an abbreviation, and
    # keeping it is what lets looks_like_company recognise the name later.
    if word.isupper() or word.islower():
        if re.sub(r"[^a-z0-9]", "", word.lower()) in _LEGAL_FORMS:
            return word.upper()
        return "-".join(p[:1].upper() + p[1:].lower() for p in word.split("-"))
    return word  # already mixed case ("McDonald", "Inc."): keep it


def person_name(raw: str | None) -> str | None:
    """'SMITH, JOHN A' -> 'John A Smith'; 'jane doe' -> 'Jane Doe'.

    Registry names are 'LAST, FIRST' in capitals, and a message says
    'Hi John'. But a registry also writes COMPANIES with a trailing legal
    form -- 'TEXADIA HOME TECHNOLOGIES, LLC' -- and reading that comma as
    'LAST, FIRST' produced 'Llc Texadia Home Technologies' and the greeting
    "Hi Llc" (GAP-LV-03). A trailing part that is nothing but legal forms is
    therefore stripped, not swapped.

    The legal form is KEPT, not dropped: 'Texadia Home Technologies LLC' is
    the faithful name, and the surviving "LLC" is what lets
    looks_like_company recognise it later. Dropping it left names like
    'SOLAR2SK, LLC' -> 'Solar2sk' with no evidence of being a company at
    all, which greeted them "Hi Solar2sk".

    With three or more parts and no rule for which is the surname, the parts
    are joined in the order given rather than guessed at.
    """
    if not raw or not raw.strip():
        return None
    parts = [p.strip() for p in re.sub(r"\s+", " ", raw).strip().split(",")]
    parts = [p for p in parts if p]
    if not parts:
        return None
    swap = len(parts) == 2 and not _is_legal_form(parts[-1])
    text = f"{parts[1]} {parts[0]}" if swap else " ".join(parts)
    return " ".join(_capitalise(w) for w in text.split(" ") if w) or None


def greeting_name(full_name: str | None) -> str:
    """The first name to greet, or "" when there is no person to greet.

    "" is the safe answer, not a degraded one: message_personalization
    degrades an empty lead field to a model brief rather than rendering an
    empty variable, and a variable it cannot fill raises -- so a company
    never becomes "Hi <company word>" and never becomes "Hi ,".
    """
    name = (full_name or "").strip()
    if not name or looks_like_company(name):
        return ""
    return name.split(" ")[0]
