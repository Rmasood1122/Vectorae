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


# ---------------------------------------------------------------------------
# Automatic promotion to VERIFIED (docs/features/verified-requires-named-role.md)
# ---------------------------------------------------------------------------

#: VERIFIED is the send gate, not a label: `ENROLLABLE_STATUSES` in
#: app/services/sequence_engine.py is exactly {VERIFIED}, so promoting a row
#: to it is the decision to allow outreach. The email verifier's verdict alone
#: used to decide, which made a generic company inbox with no human attached
#: fully mailable (McCarthy Building Companies: title null, deliverable, 100).
#: A title is the cheapest evidence that there is a person to address, and
#: without one no personalisation is possible and the ICP cannot be applied.


def has_named_role(lead: Lead) -> bool:
    """Whether `lead` records a role to address. Whitespace is not a title."""
    return bool((lead.title or "").strip())


#: Why the gate held a lead, recorded on the lead so the person it is routed
#: to can tell "no named role" apart from a risky or unknown verdict. It is a
#: SEPARATE key from "verification": that dict records what the provider
#: actually said (deliverable, score 100 -- which stays true), while this
#: records our own decision not to act on it.
STATUS_HOLD = "status_hold"
NO_NAMED_ROLE = "no_named_role"


def hold_reason(raw: LeadStatus, gated: LeadStatus) -> str | None:
    """Why `gated` differs from the verifier's `raw` verdict, or None."""
    return NO_NAMED_ROLE if gated is not raw else None


def with_hold(enrichment: dict | None, raw: LeadStatus,
              gated: LeadStatus) -> dict:
    """`enrichment` with STATUS_HOLD set when the gate held this lead.

    Cleared when it did not, so a lead that later gains a title and
    re-verifies does not keep a stale hold.
    """
    data = {**(enrichment or {})}
    reason = hold_reason(raw, gated)
    if reason is None:
        data.pop(STATUS_HOLD, None)
    else:
        data[STATUS_HOLD] = reason
    return data


def gate_automatic_verification(status: LeadStatus, lead: Lead) -> LeadStatus:
    """Hold an automatic VERIFIED at FLAGGED when the lead has no named role.

    Applied by EVERY path that promotes a lead without a person looking --
    the legacy verify stage, the F01 waterfall verify stage and the champion
    tracker -- so that turning `waterfall_enrichment_enabled` on cannot
    bypass it.

    Only ever narrows: VERIFIED may become FLAGGED, and every other status is
    returned unchanged. It never rescues a DROPPED lead and never promotes
    anything. The MANUAL flagged -> verified move in ALLOWED_TRANSITIONS is
    deliberately NOT gated: a person deciding to contact a lead is the
    intended escape hatch.
    """
    if status is LeadStatus.VERIFIED and not has_named_role(lead):
        return LeadStatus.FLAGGED
    return status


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
