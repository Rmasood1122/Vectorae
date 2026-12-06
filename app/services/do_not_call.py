"""A person on a call said "do not call me": remember it for good.

Spec: docs/features/do-not-call.md.

One press does three things in ONE transaction:

1. adds the lead's phone to `suppression_list` in the canonical form
   (`lead_tasks.suppression_phone`). The list is deployment-wide and nothing
   in the product deletes a row, so the number is never sourced, called or
   messaged again by any account;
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


def _suppress_phone(db: Session, lead: Lead, phone: str) -> bool:
    """Add the suppression row unless the number is already listed in any
    format. Returns whether THIS call added it.

    The insert sits in a savepoint: two presses racing on the unique `phone`
    column must not lose the status change that follows, so only the savepoint
    is rolled back and the loser is treated as already listed.
    """
    from app.workers.lead_tasks import is_suppressed  # noqa: PLC0415 - worker module

    if is_suppressed(db, phone=lead.phone):
        return False
    try:
        with db.begin_nested():
            db.add(SuppressionEntry(phone=phone, reason=REASON))
            db.flush()
    except IntegrityError:
        return False
    return True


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
    is no number to stop calling; neither writes anything. Otherwise commits
    once and returns `{"status": "recorded"}`, whether or not the number was
    already listed.
    """
    from app.workers.lead_tasks import suppression_phone  # noqa: PLC0415 - worker module

    lead = _owned_lead(db, owner, lead_id)
    phone = suppression_phone(lead.phone)
    if phone is None:
        raise HTTPException(status_code=422, detail={
            "error": "lead_has_no_phone",
            "message": "This lead has no phone number on record, so there is "
                       "nothing to stop calling."})

    added = _suppress_phone(db, lead, phone)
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
