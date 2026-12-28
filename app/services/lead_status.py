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
    LeadStatus.SOURCED: {LeadStatus.DROPPED, LeadStatus.UNSUBSCRIBED},
    LeadStatus.ENRICHED: {LeadStatus.DROPPED, LeadStatus.UNSUBSCRIBED},
    LeadStatus.EMAIL_FOUND: {LeadStatus.DROPPED, LeadStatus.UNSUBSCRIBED},
    LeadStatus.VERIFIED: {LeadStatus.FLAGGED, LeadStatus.DROPPED, LeadStatus.UNSUBSCRIBED},
    LeadStatus.FLAGGED: {LeadStatus.VERIFIED, LeadStatus.DROPPED, LeadStatus.UNSUBSCRIBED},
    LeadStatus.DROPPED: set(),
    LeadStatus.CONTACTED: {LeadStatus.REPLIED, LeadStatus.UNSUBSCRIBED},
    LeadStatus.REPLIED: {LeadStatus.MEETING_BOOKED, LeadStatus.UNSUBSCRIBED},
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
    # Unsubscribed is final: a recipient's opt-out is not reversed by a move.
    LeadStatus.UNSUBSCRIBED: set(),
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
#: The email address, or the company's domain, is on another country's suffix
#: than the lead (or than the strategy's locations, when the lead has none).
OTHER_COUNTRY = "other_country"
#: The lead has a phone number and no email address, and the find-emails
#: stage kept it for the daily call sheet instead of dropping it
#: (docs/features/call-only-leads.md). Written by
#: app/workers/lead_tasks.py (_keep_for_calling) and nowhere else.
CALL_ONLY = "call_only"


def is_call_only(lead: Lead) -> bool:
    """Whether `lead` is kept for calling only: flagged with the CALL_ONLY
    hold and still without an email address.

    All three parts are read every time. A lead a person later gives an
    address to is an ordinary flagged lead again, and one that has left
    FLAGGED (dropped by a "do not call" press) is no longer on the sheet.
    """
    return (lead.status is LeadStatus.FLAGGED
            and not (lead.email or "").strip()
            and (lead.enrichment_json or {}).get(STATUS_HOLD) == CALL_ONLY)


def hold_reason(raw: LeadStatus, gated: LeadStatus, lead: Lead | None = None) -> str | None:
    """Why `gated` differs from the verifier's `raw` verdict, or None."""
    if gated is raw:
        return None
    return OTHER_COUNTRY if lead is not None and has_named_role(lead) else NO_NAMED_ROLE


def in_another_country(lead: Lead) -> bool:
    """Whether the lead's address is on another country's suffix
    (domain_lookup.other_country). The strategy's locations are read through
    the lead's own session; a lead outside one is judged on its own country."""
    from sqlalchemy.orm import object_session  # noqa: PLC0415

    from app.services import domain_lookup  # noqa: PLC0415

    session = object_session(lead) if isinstance(lead, Lead) else None
    if session is None:
        return isinstance(lead, Lead) and domain_lookup.other_country(lead, None) is not None
    with session.no_autoflush:
        return domain_lookup.other_country(
            lead, domain_lookup.countries_for_lead(session, lead)) is not None


def with_hold(enrichment: dict | None, raw: LeadStatus,
              gated: LeadStatus, lead: Lead | None = None) -> dict:
    """`enrichment` with STATUS_HOLD set when the gate held this lead.

    Cleared when it did not, so a lead that later gains a title and
    re-verifies does not keep a stale hold.
    """
    data = {**(enrichment or {})}
    reason = hold_reason(raw, gated, lead)
    if reason is None:
        data.pop(STATUS_HOLD, None)
    else:
        data[STATUS_HOLD] = reason
    return data


#: `Lead.source` stamped by `app/workers/bulk_import_worker.py`
#: (`process_bulk_import`) on every lead created from a CSV upload. Distinct
#: from `app/workers/lead_tasks.IMPORT_SOURCE`, which is the SAME string on a
#: different column (`LeadBatch.source_provider`) -- never interchange them
#: (M-54's shape: two things happening to share a value).
BULK_IMPORT_SOURCE = "bulk_import"

#: Pre-VERIFIED statuses a bulk import's own email-check chain can leave a
#: lead stuck in: FLAGGED already had the manual escape hatch below
#: documents (`gate_automatic_verification`'s docstring); EMAIL_FOUND is
#: what a lead sits at while the chain is queued or has not reached a
#: verdict at all (a Hunter quota or a provider fault, GAP-LV-01/LV-18's
#: shape); SOURCED/ENRICHED cover the moment right after creation, before
#: `prepare_import_verification` has run.
BULK_IMPORT_MANUAL_VERIFY_FROM: frozenset[LeadStatus] = frozenset({
    LeadStatus.SOURCED, LeadStatus.ENRICHED, LeadStatus.EMAIL_FOUND, LeadStatus.FLAGGED,
})


def bulk_import_manual_verify_allowed(lead: Lead, target: LeadStatus) -> bool:
    """Whether a person may declare `lead` VERIFIED by hand outside
    ALLOWED_TRANSITIONS (docs/features/bulk-import-manual-verify.md).

    Restricted to `lead.source == BULK_IMPORT_SOURCE`: the account owner
    supplied this contact themselves by uploading it, which is the one case
    where a missing title or an unfinished email check is not evidence of a
    stranger's inbox the way GAP-LV-16/17 found it to be for a sourced or
    dataset lead -- those keep needing the automatic gate or the existing
    flagged escape hatch and are NOT affected by this function. `getattr` for
    `source` because callers across the test suite build bare status-only
    lead doubles that never meant to opt into this check.
    """
    return (target is LeadStatus.VERIFIED
            and getattr(lead, "source", None) == BULK_IMPORT_SOURCE
            and lead.status in BULK_IMPORT_MANUAL_VERIFY_FROM)


def gate_automatic_verification(status: LeadStatus, lead: Lead) -> LeadStatus:
    """Hold an automatic VERIFIED at FLAGGED when the lead has no named role,
    or when its address belongs to another country than the lead.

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
    if status is LeadStatus.VERIFIED and (not has_named_role(lead)
                                          or in_another_country(lead)):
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


class CallOnlyLead(InvalidTransition):
    """A call-only lead was asked to become VERIFIED.

    VERIFIED is the send gate, and the manual flagged -> verified move is
    deliberately open for a person who accepts a risky ADDRESS. This lead has
    no address at all, so there is nothing to accept: verified, it could be
    enrolled in a sequence that opens on WhatsApp or a call. An
    InvalidTransition so every caller that already answers a refused move
    answers this one the same way.
    """

    def __init__(self, current: LeadStatus, target: LeadStatus) -> None:
        super().__init__(current, target)
        self.args = (CALL_ONLY_REFUSAL,)


CALL_ONLY_REFUSAL = ("this lead has a phone number and no email address, so it is kept "
                     "for calling only and cannot be moved to verified")


def promotion_refused(lead: Lead, target: LeadStatus) -> bool:
    """True when `target` is VERIFIED and `lead` is call-only. For the two CRM
    routes that write a status without `set_status`."""
    return target is LeadStatus.VERIFIED and is_call_only(lead)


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

    `target is VERIFIED` has one extra way in, beside ALLOWED_TRANSITIONS:
    bulk_import_manual_verify_allowed, checked here so every caller (the
    kanban/CRM PATCH route, the connector's set_lead_status, and
    lead_approval.approve_lead) gets it from the one place -- never from an
    automatic promotion, which writes gate_automatic_verification's result
    directly and does not call this function.
    """
    if not can_move(lead.status, target) and not bulk_import_manual_verify_allowed(lead, target):
        raise InvalidTransition(lead.status, target)
    if target is lead.status:
        return False
    if promotion_refused(lead, target):
        raise CallOnlyLead(lead.status, target)

    from app.services import sequence_engine  # noqa: PLC0415 - cycle at import time

    lead.status = target
    sequence_engine.stop_for_status(db, lead, reason=reason, commit=False)
    if commit:
        db.commit()
    return True
