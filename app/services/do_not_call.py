"""A person on a call said "do not call me": remember it for good.

Spec: docs/features/do-not-call.md.

One press does three things in ONE transaction:

1. adds the lead's phone to `suppression_list` in every form `phone_forms`
   gives: '+digits' as written and, for a US-shaped number, the same number
   with and without the leading 1. `is_suppressed` compares digits, so both
   spellings must be on the list for a lead that stores the other one to be
   blocked. The list is deployment-wide and nothing in the product deletes a
   row, so the number is never sourced, called or messaged again by any
   account;
2. appends one `consent_events` row (kind `suppressed`, channel `phone`), the
   dated record of who pressed and when. It is kept when the account is erased;
3. stops outreach to this lead: the lead moves to DROPPED where the transition
   table allows it, otherwise its live enrollments are stopped and its status
   is left alone (a CONTACTED or later lead cannot move to DROPPED; M-45).

PHONE ONLY. `consent.suppress_everywhere` would also list the email address
and the LinkedIn profile for every account; the person asked not to be called.
In practice outreach to THIS lead stops on every channel anyway, because each
send path passes the lead's phone to `is_suppressed`.

ONE ANSWER. A new number and a number that was already listed return the same
body: the list is shared by every account on the deployment, so a different
answer would tell one account what another account recorded.

TENANCY (R-C4): the lead is found only through Strategy -> Product ->
`user_id == owner.id`. A missing id and another account's id raise the same
ResourceNotFoundError (404).
"""

from __future__ import annotations

import re
import unicodedata
import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import ResourceNotFoundError
from app.core.logging import get_logger
from app.db.models import Lead, LeadStatus, Product, Strategy, SuppressionEntry, User
from app.services import consent, lead_status

logger = get_logger("services.do_not_call")

#: suppression_list.reason
REASON = "do_not_call_request"
#: consent_events.source
SOURCE = "do_not_call_button"
#: sequence_enrollments.stop_reason (String(100)). Both prefixes are in
#: sequence_completion._PREFIXES and map to an AUTHORISED category, so a stop
#: made here is never reported as an unauthorised drop.
STOP_DROPPED = "lead_removed_do_not_call"
STOP_KEPT = "suppressed_do_not_call"

LEDGER_DETAIL = "do not call request recorded by a caller"

#: Builder's bounds, not a numbering-plan check: fewer digits than any
#: subscriber number, or more than E.164 allows, is not a phone number. A value
#: outside them ("N/A", "call office", "12345") must never reach the shared
#: list, where it would match every lead of every account carrying that text.
MIN_DIGITS, MAX_DIGITS = 7, 15
_EXTENSION = re.compile(
    r"[\s,;]*(?:extension|extn|ext|x|#|p|opt(?:ion)?)\s*[.:]?\s*\d{1,8}\s*$", re.IGNORECASE)
_BETWEEN_NUMBERS = re.compile(r"\s*(?:[/;,|]|\bor\b)\s*", re.IGNORECASE)
#: What a value holding ONE number and nothing else is made of.
_ONLY_A_NUMBER = re.compile(r"[0-9+().\-\s]+")
#: A number in the North American shape, standing alone inside other text:
#: an optional 1, then area code and exchange that never start with 0 or 1.
_US_NUMBER_IN_TEXT = re.compile(
    r"(?<![0-9])(?:\+?1[\s.\-]*)?\(?[2-9][0-9]{2}\)?[\s.\-]*[2-9][0-9]{2}[\s.\-]*[0-9]{4}"
    r"(?![0-9])")
#: The run of digits and phone punctuation a value opens with.
_LEADING_NUMBER = re.compile(r"\+[0-9().\-\s]+")
#: An international call prefix written before a US number: 00 or 011, then 1.
_DIALLED_ABROAD = re.compile(r"(?:00|011)(1[2-9][0-9]{9})")


def _digits(text: str) -> str:
    return re.sub(r"[^0-9]", "", _EXTENSION.sub("", text))


def _numbers_in(raw: str) -> list[str]:
    """The digits of each phone number in one value, [] when there is none.

    A value that is only a number (digits and phone punctuation, once an
    extension is cut off) is that number. Anything else -- words, a second
    number, a stray "or 0199", "(office 2)" -- is searched for numbers in the
    US shape, so the extra digits are never glued onto the number. A value
    that opens with another country's code is never searched that way."""
    base = _EXTENSION.sub("", raw).strip()
    digits = re.sub(r"[^0-9]", "", base)
    if _ONLY_A_NUMBER.fullmatch(base) and len(digits) <= MAX_DIGITS:
        abroad = _DIALLED_ABROAD.fullmatch(digits)
        return [abroad.group(1) if abroad else digits]
    if not (raw.startswith("+") and not raw.startswith("+1")):
        found = [re.sub(r"[^0-9]", "", match) for match in _US_NUMBER_IN_TEXT.findall(raw)]
        if found:
            return found
    else:
        # Another country's number with words after it ("+44 ... office 2"):
        # the number is what stands before the first letter. Digits after
        # the words are not part of it.
        lead_in = _LEADING_NUMBER.match(base)
        if lead_in:
            return [re.sub(r"[^0-9]", "", lead_in.group(0))]
    return [digits]


def phone_forms(phone: str | None) -> list[str]:
    """Every '+digits' form `phone` is listed under, the number as written
    first; [] when the value holds no phone number.

    * an extension ("x12", "ext 4", "Ext: 12", "p12", "opt 2") is dropped:
      the base number is the phone;
    * two numbers in one value ("A / B", "A B", "o: A c: B") are both listed;
      "512/555-0142" is one number;
    * words and loose digits beside a US number ("or 0199", "(office 2)")
      are left out, never joined to it; for a number that opens with another
      country's code, everything from the first letter on is left out;
    * "001" or "011" before a US number is the way it is dialled from abroad,
      not part of it;
    * digits in another script's forms (full-width) are read as digits;
    * ten digits, and eleven that start with 1, are the same US number, so
      each gives both spellings. A ten-digit number of another country gains
      a '+1' twin it does not need; that errs towards not calling.
    """
    raw = unicodedata.normalize("NFKC", phone or "").strip()
    if not raw:
        return []
    parts = [_digits(part) for part in _BETWEEN_NUMBERS.split(raw) if part.strip()]
    if len(parts) < 2 or not all(10 <= len(part) <= MAX_DIGITS for part in parts):
        parts = _numbers_in(raw)
    forms: list[str] = []
    for digits in parts:
        if not MIN_DIGITS <= len(digits) <= MAX_DIGITS:
            continue
        twins = [digits]
        if len(digits) == 10:
            twins.append("1" + digits)
        elif len(digits) == 11 and digits.startswith("1"):
            twins.append(digits[1:])
        forms += [f"+{twin}" for twin in twins if f"+{twin}" not in forms]
    return forms


def _recorded() -> dict:
    return {"status": "recorded"}


def _owned_lead(db: Session, owner: User, lead_id: uuid.UUID) -> Lead:
    lead = db.execute(
        select(Lead)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Lead.id == lead_id, Product.user_id == owner.id)
    ).scalar_one_or_none()
    if lead is None:
        raise ResourceNotFoundError("lead not found", resource="lead")
    return lead


def _suppress_phone(db: Session, forms: list[str]) -> bool:
    """Add a suppression row for each form that is not already listed in any
    format. Returns whether THIS call added the first one, the number as the
    lead writes it; a form added only to cover the other spelling is not a
    new request.

    Each insert sits in a savepoint: two presses racing on the unique `phone`
    column must not lose the status change that follows, so only the savepoint
    is rolled back and the loser is treated as already listed.
    """
    from app.workers.lead_tasks import is_suppressed  # noqa: PLC0415 - worker module

    added_as_written = False
    for index, form in enumerate(forms):
        if is_suppressed(db, phone=form):
            continue
        try:
            with db.begin_nested():
                db.add(SuppressionEntry(phone=form, reason=REASON))
                db.flush()
        except IntegrityError:
            continue
        added_as_written = added_as_written or index == 0
    return added_as_written


def _stop_outreach(db: Session, lead: Lead) -> str:
    """Stop every pending touch to this lead. Returns what was done."""
    from app.services import sequence_engine  # noqa: PLC0415 - cycle at import time

    if lead.status is LeadStatus.DROPPED:
        return "already_dropped"
    if lead_status.can_move(lead.status, LeadStatus.DROPPED):
        lead_status.set_status(db, lead, LeadStatus.DROPPED, reason=STOP_DROPPED,
                               commit=False)
        return "dropped"
    sequence_engine.stop_live_enrollments(db, lead.id, STOP_KEPT, commit=False)
    return "status_kept"


def mark(db: Session, *, owner: User, actor: User | None, lead_id: uuid.UUID) -> dict:
    """Record a do-not-call request for one of `owner`'s leads.

    `owner` is the account the lead must belong to (in a workspace, the
    workspace owner); `actor` is the person who pressed, written to the ledger.

    Raises ResourceNotFoundError (404) for a lead that is missing or belongs
    to another account, and HTTPException 422 `lead_has_no_phone` when there
    is no number to stop calling (none on record, or a value that is not a
    phone number); neither writes anything. Otherwise commits
    once and returns `{"status": "recorded"}`, whether or not the number was
    already listed.
    """
    lead = _owned_lead(db, owner, lead_id)
    forms = phone_forms(lead.phone)
    if not forms:
        raise HTTPException(status_code=422, detail={
            "error": "lead_has_no_phone",
            "message": "This lead has no usable phone number on record, so there is "
                       "nothing to stop calling."})

    added = _suppress_phone(db, forms)
    if added:
        consent.record(db, lead=lead, kind=consent.SUPPRESSED, channel=consent.PHONE,
                       source=SOURCE, identifier=lead.phone, actor=actor,
                       detail=LEDGER_DETAIL, commit=False)
    outreach = _stop_outreach(db, lead)
    db.commit()
    # Ids only: never the number, the name or an address (R-S5). `added` stays
    # out of the response, not out of the operator's log.
    logger.info("do_not_call_recorded", lead_id=str(lead.id), added=added, outreach=outreach)
    return _recorded()
