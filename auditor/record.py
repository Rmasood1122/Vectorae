"""The auditor's finding record, and the one place a severity is decided.

Split, deliberately:

* an ``Observation`` is what a CHECK produces. It may say what it saw and
  what a person could do about it, and nothing more.
* the fields that decide whether anyone ever sees it -- severity, status,
  fingerprint, the timestamps -- belong to the sweep.

A check author, or a model writing a check, must not be able to promote its
own finding. ``app/services/doctor.py`` takes a severity argument and then
recomputes it from a frozen set; this keeps the recomputation and drops the
argument.

Nothing here reaches the network or a model, and a test reads this file with
``tokenize`` to keep it that way.
"""
from __future__ import annotations

from dataclasses import dataclass, field

DOMAINS = (
    "sending",     # what left, from which mailbox, under whose approval
    "leads",       # supply and qualification, up to a mailable lead
    "cadence",     # sequences, enrolments and the controls that stop them
    "copy",        # the words a prospect read
    "limits",      # spend, caps and what actually binds
    "platform",    # scheduled jobs that stopped running
    "identity",    # who acted, as whom, on whose data
)

#: Declared per check at authorship, never inferred per finding. This is the
#: one input a model may not touch: it is a constant in the check's own
#: definition, reviewed by a person once.
LEGAL_EXPOSURES = (
    "none",
    "can_spam_postal",
    "can_spam_unsubscribe",   # R-L2, RFC 8058 one-click
    "consent_basis",          # GDPR / CASL / PDPA
    "data_handling",
)

#: ``recipients_affected`` when the defect reaches every message the scope
#: will send -- a footer address, a blank display name. Ranks above any
#: finite count, and is a label rather than a number on purpose.
ALL_FUTURE = "all_future"

SEVERITIES = ("critical", "major", "minor", "record_only")
RANK = {name: len(SEVERITIES) - i for i, name in enumerate(SEVERITIES)}

#: The boundary is arbitrary and belongs to the owner. It lives in one
#: constant, and every finding publishes which side of it it fell on, so a
#: wrong boundary is visible rather than mysterious.
MONEY_BOUNDARY_CENTS = 50_00


def severity(money_at_risk_cents: int | None,
             recipients_affected: int | str,
             legal_exposure: str) -> str:
    """Three measured values in, one label out. No opinion anywhere.

    ``money_at_risk_cents`` is ``None`` when it could not be measured --
    which is NOT zero, and may only ever leave the label to the other two
    inputs, never lift it. "Could not determine" is a value this carries.
    """
    if legal_exposure not in LEGAL_EXPOSURES:
        raise ValueError(f"legal_exposure must be declared, got {legal_exposure!r}")
    if recipients_affected != ALL_FUTURE and (
            not isinstance(recipients_affected, int) or recipients_affected < 0):
        raise ValueError("recipients_affected must be a count or ALL_FUTURE")

    anyone = recipients_affected == ALL_FUTURE or recipients_affected > 0
    costly = money_at_risk_cents is not None and money_at_risk_cents >= MONEY_BOUNDARY_CENTS

    if legal_exposure != "none":
        return "critical" if anyone else "major"
    if recipients_affected == ALL_FUTURE:
        return "major"
    if anyone:
        return "major" if costly else "minor"
    return "major" if costly else "record_only"


@dataclass(frozen=True)
class Subject:
    """What the finding is ABOUT -- and therefore what gives it identity.

    ``subject_key`` is the thing inside the scope: a mailbox id, a strategy
    id, ``(sequence_id, step_no)``, or the literal ``deployment``. Never a
    statement, a count or a timestamp: all three change while the defect
    stays the same.
    """

    scope: str
    scope_id: str
    subject_key: str


@dataclass(frozen=True)
class Evidence:
    """A handle an operator can resolve in a browser, with no repo access.

    ``kind`` is ``api`` (a GET path and the field read), ``screen`` (a page
    path), ``count`` (a registered query label and its answer) or ``code``
    (``path:line (symbol)``, shown to engineers only).

    It must carry no recipient address, lead name, phone number or message
    body (R-S5). ARCHITECTURE §8 records that log redaction covers addresses
    but NOT names, phones or bodies, so this refuses them itself rather than
    leaning on redaction.
    """

    kind: str
    ref: str
    observed_value: str | None = None
    observed_at: str | None = None


@dataclass(frozen=True)
class Option:
    id: str
    label: str
    who: str
    where: str
    effect: str
    reversible: bool = True


@dataclass(frozen=True)
class Escalation:
    """A question a person can answer without opening a repository.

    Always at least two options, always including an explicit "change
    nothing" with its REAL effect -- an escalation that hides the cost of
    inaction is not a decision, it is a nag.
    """

    question: str
    options: list[Option]
    needs_human: bool = True

    def __post_init__(self) -> None:
        if not self.question.strip():
            raise ValueError("an escalation needs a question")
        if len(self.options) < 2:
            raise ValueError("an escalation needs at least two options")
        for opt in self.options:
            if not opt.effect.strip():
                raise ValueError(f"option {opt.id!r} states no effect")
        if not any("nothing" in o.id or "nothing" in o.label.lower()
                   for o in self.options):
            raise ValueError("every option set must include changing nothing")


@dataclass(frozen=True)
class Observation:
    """What a check saw. It carries no decided field -- see the module text."""

    check_id: str
    domain: str
    subject: Subject
    statement: str
    evidence: list[Evidence] = field(default_factory=list)
    suggested_fix: str = ""
    escalation: Escalation | None = None
    money_at_risk_cents: int | None = None
    recipients_affected: int | str = 0
    legal_exposure: str = "none"

    def __post_init__(self) -> None:
        if self.domain not in DOMAINS:
            raise ValueError(f"unknown domain {self.domain!r}")
        if self.legal_exposure not in LEGAL_EXPOSURES:
            raise ValueError(f"undeclared legal_exposure {self.legal_exposure!r}")
        if not self.statement.strip():
            raise ValueError("a finding with no statement says nothing")
