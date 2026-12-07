"""The call score: how good a lead looks for a phone call, 0 to 100.

Read by the call sheet only (docs/features/daily-call-sheet.md, "The call
score"). It is NOT `ai_booking_likelihood`: that score gives a fifth of its
weight to a verified email address and a quarter to a title, so a lead kept
for calling, which has neither, cannot score high on it. This one needs
neither.

Pure and deterministic: no model, no network, no database, no clock. It
writes nothing -- not on the lead, not anywhere -- so no existing score, the
email send gate and enrollment cannot be changed by it.

Every part says whether its number is EVIDENCE (read from the record) or a
FLOOR (nothing on record). A floor is never higher than the lowest value
evidence can give for that part, so a lead with missing data never outranks
a lead whose data is known and bad (M-53). The existing score does the
opposite for a title (`lead_scoring.seniority`: unknown 0.4, junior 0.3) and
for an industry (nothing to compare 0.5, known mismatch 0.15); those are
left as they are.

The weights are the builder's. They are unproven: no call has been made from
this score and no result has been compared with it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.db.models import Lead
from app.services import domain_lookup, lead_scoring

#: Points each part can give. They add up to 100.
WEIGHTS: dict[str, int] = {"industry": 40, "phone": 25, "place": 15, "role": 20}

#: What `lead_scoring.industry_match` returns when there is nothing to
#: compare: the strategy names no industry, or the lead has none on record
#: and its company name matches nothing. Pinned by tests/test_call_score.py.
NOTHING_TO_COMPARE = 0.5
#: Floors. Each equals the lowest value evidence gives for its part.
INDUSTRY_FLOOR = 0.15     # = a known industry that is not the strategy's
ROLE_FLOOR = 0.3          # = a known title that names no senior role
PLACE_FLOOR = 0.0         # = a record that places the lead outside the US
#: The most a lead can score when its strategy names no industry and no
#: keyword: every other part full, industry at its floor. With the default
#: bar of 77 such a lead is never listed (call_sheet.out_of_reach says so).
BEST_WITHOUT_INDUSTRY = (sum(WEIGHTS.values()) - WEIGHTS["industry"]
                         + int(round(WEIGHTS["industry"] * INDUSTRY_FLOOR)))


@dataclass(frozen=True)
class Part:
    """One part of the score. `evidence` False means `points` is a floor."""

    name: str
    points: int
    out_of: int
    evidence: bool
    reason: str

    @property
    def label(self) -> str:
        kind = "on record" if self.evidence else "floor"
        return f"{self.name} {self.points} of {self.out_of} ({kind}: {self.reason})"


@dataclass(frozen=True)
class CallScore:
    total: int
    parts: tuple[Part, ...]

    @property
    def floors(self) -> tuple[str, ...]:
        """Names of the parts that had nothing on record."""
        return tuple(part.name for part in self.parts if not part.evidence)

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple(part.label for part in self.parts)


def _part(name: str, value: float, evidence: bool, reason: str) -> Part:
    weight = WEIGHTS[name]
    return Part(name, int(round(weight * max(0.0, min(1.0, value)))), weight, evidence, reason)


def _industry(lead: Lead, icp: dict) -> Part:
    value = lead_scoring.industry_match(lead, icp or {})
    if value == NOTHING_TO_COMPARE:
        return _part("industry", INDUSTRY_FLOOR, False, "nothing to compare")
    if value >= 1.0:
        reason = "its industry is one the strategy names"
    elif value > INDUSTRY_FLOOR:
        reason = "its company name or description uses the strategy's words"
    else:
        reason = "its industry is not one the strategy names"
    return _part("industry", value, True, reason)


def _phone(us_number: bool) -> Part:
    if us_number:
        return _part("phone", 1.0, True, "a US-shaped number")
    return _part("phone", 0.0, True, "not a US-shaped number")


def _place(lead: Lead, state: str | None) -> Part:
    if state:
        return _part("place", 1.0, True, "a US state")
    country = domain_lookup.lead_country(lead) if isinstance(lead.enrichment_json, dict) else None
    if country and country != "us":
        return _part("place", PLACE_FLOOR, True, "outside the US")
    return _part("place", PLACE_FLOOR, False, "no US state")


#: Whole words that say the person named is not, or is no longer, the one in
#: the role the title names: "Former Owner", "Assistant to the Owner",
#: "Partner Success Intern". `lead_scoring.seniority` matches a word anywhere,
#: so each of those reads as an owner or a partner. That function is left as
#: it is (it ranks every lead for email; M-53); the call score reads these
#: words first. The list is the builder's and is short on purpose: a title
#: outside it is scored as before.
_NOT_IN_THE_ROLE = re.compile(
    r"\b(?:former|formerly|previous|previously|ex|retired|deceased|not|"
    r"assistant|asst|intern|trainee|apprentice|secretary|receptionist)\b",
    re.IGNORECASE)


def role_part(title: str | None) -> Part:
    """The role part for one title. Pure."""
    title = (title or "").strip()
    if not title:
        return _part("role", ROLE_FLOOR, False, "no title")
    if _NOT_IN_THE_ROLE.search(title):
        return _part("role", ROLE_FLOOR, True,
                     "a title that says the person is not in a senior role now")
    value = lead_scoring.seniority(title)
    return _part("role", value, True,
                 "a senior title" if value > ROLE_FLOOR else "a title that names no senior role")


def _role(lead: Lead) -> Part:
    return role_part(lead.title)


def score(lead: Lead, icp: dict | None, *, state: str | None, us_number: bool) -> CallScore:
    """The call score of one lead.

    `icp` is the strategy's stored search criteria (`icp_extraction.stored_icp`).
    `state` is the US state the record itself proves, or None; `us_number`
    says whether the phone has the North American shape. Both are worked out
    by the call sheet, which already needs them to decide whether a phone may
    be shown (`call_sheet.score_of` passes them)."""
    parts = (_industry(lead, icp or {}), _phone(us_number), _place(lead, state), _role(lead))
    return CallScore(total=max(0, min(100, sum(part.points for part in parts))), parts=parts)
