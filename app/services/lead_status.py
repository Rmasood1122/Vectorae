"""Lead status transitions: the one table, and the one way to apply a move.

WHY THIS IS A SERVICE (CONN-SERVICES, MEMORY M-5)
    The transition table used to live in `app/api/ui_support.py` as a private
    `_ALLOWED_TRANSITIONS`, and `app/api/crm.py` imported that private name
    out of another ROUTER so its two endpoints could not diverge from it.
    Three callers already shared router-private state, and the MCP connector
    would have been a fourth. M-5 requires router-only logic to move into a
    service before the connector exposes it, so the table and the move itself
    live here and the routers call in.

    `ui_support` keeps a module-level alias so `app/api/crm.py`'s existing
    import keeps resolving; nothing about the rules changed in the move.

WHAT A MOVE DOES BESIDES SETTING A COLUMN
    `sequence_engine.stop_for_status` is "the ONE rule every lead-status
    writer applies after setting a status": a status in STOPPING_STATUSES
    stops every live enrollment and so cancels that lead's pending messages.
    Callers must not re-implement it, and must not skip it -- a lead moved to
    `dropped` with its enrollments left live would keep sending.

NOT HANDLED HERE, ON PURPOSE
    Mirroring a move to a connected CRM. Both routers enqueue that themselves
    after committing, and the 15-minute sweep catches anything missed. Pulling
    it in here would make this service depend on the worker layer (R-C1).
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.db.models import Lead, LeadStatus

# BACKEND IS AUTHORITATIVE: a drag the UI should not have offered still gets
# refused here. Moved verbatim from app/api/ui_support.py -- do not "tidy" an
# entry without a requirement, the kanban and the CRM grid both read it.
ALLOWED_TRANSITIONS: dict[LeadStatus, set[LeadStatus]] = {
    LeadStatus.SOURCED: {LeadStatus.DROPPED},
    LeadStatus.ENRICHED: {LeadStatus.DROPPED},
    LeadStatus.EMAIL_FOUND: {LeadStatus.DROPPED},
    LeadStatus.VERIFIED: {LeadStatus.FLAGGED, LeadStatus.DROPPED},
    LeadStatus.FLAGGED: {LeadStatus.VERIFIED, LeadStatus.DROPPED},
    LeadStatus.DROPPED: set(),
    LeadStatus.CONTACTED: {LeadStatus.REPLIED},
    LeadStatus.REPLIED: {LeadStatus.MEETING_BOOKED},
    # Feature Group 7. The post-meeting stages are normally written by "Log
    # Meeting Outcome", which also drafts the follow-up and creates the deal;
    # dragging a card only moves the status, so the kanban offers the moves
    # that do not need either (an opportunity that went quiet, a reopened one).
    LeadStatus.MEETING_BOOKED: {LeadStatus.OPPORTUNITY, LeadStatus.DISQUALIFIED},
    LeadStatus.OPPORTUNITY: {LeadStatus.CLOSED_WON, LeadStatus.CLOSED_LOST,
                             LeadStatus.DISQUALIFIED},
    LeadStatus.CLOSED_WON: set(),
    LeadStatus.CLOSED_LOST: {LeadStatus.OPPORTUNITY},
    LeadStatus.DISQUALIFIED: set(),
}


class InvalidTransition(ValueError):
    """`target` is not reachable from the lead's current status.

    A ValueError subclass so a caller that does not care about the detail can
    catch ValueError; the routers catch this to raise their own 422 with the
    wording their clients already parse.
    """

    def __init__(self, current: LeadStatus, target: LeadStatus) -> None:
        self.current = current
        self.target = target
        super().__init__(f"cannot move a lead from {current.value} to {target.value}")


def can_move(current: LeadStatus, target: LeadStatus) -> bool:
    """True if `target` is the current status (a no-op) or an allowed move."""
    return target is current or target in ALLOWED_TRANSITIONS.get(current, set())


def set_status(db: Session, lead: Lead, target: LeadStatus, *,
               reason: str | None = None, commit: bool = True) -> bool:
    """Move `lead` to `target`. Returns whether the status actually changed.

    Setting the status a lead already has is a no-op that returns False
    WITHOUT raising: callers retry, and a repeated "drop this lead" must not
    become an error. Any other disallowed pair raises InvalidTransition.

    On a real move this also runs stop_for_status in the SAME transaction, so
    a lead that has just become `dropped` cannot have a pending message left
    behind it.
    """
    if not can_move(lead.status, target):
        raise InvalidTransition(lead.status, target)
    if target is lead.status:
        return False

    from app.services import sequence_engine  # noqa: PLC0415 - cycle at import time

    lead.status = target
    sequence_engine.stop_for_status(db, lead, reason=reason, commit=False)
    if commit:
        db.commit()
    return True
