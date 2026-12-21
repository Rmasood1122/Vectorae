"""A person approves a FLAGGED lead, which makes it mailable.

VERIFIED is the send gate (`sequence_engine.ENROLLABLE_STATUSES` is exactly
{VERIFIED}), so this is the decision to allow outreach to that lead. It is the
manual escape hatch `lead_status.gate_automatic_verification` documents: the
automatic gate is deliberately NOT applied here, because a person deciding to
contact a lead is the intended way out of FLAGGED.

Also reachable for one of the account's OWN bulk-imported leads still stuck
at SOURCED, ENRICHED or EMAIL_FOUND -- never for anyone else's sourced or
dataset lead in those statuses (docs/features/bulk-import-manual-verify.md,
`lead_status.bulk_import_manual_verify_allowed`). The distinction is
`Lead.source`, not status alone: the account owner supplied that contact by
uploading it, so a missing title or an unfinished email check is not the same
evidence gap GAP-LV-16/17 found for a stranger's row.

The move itself goes through `lead_status.set_status`, so the transition table
stays the one authority. Every approval writes one `compliance_audit_log` row
carrying the reason, because it is what allowed a send.

TENANCY (R-C4): the lead is looked up by id AND strategy, and anything else
answers the same 404 as a missing id. This function trusts that the CALLER has
already established that the user owns `strategy_id`; it does not take a user.
"""

from __future__ import annotations

import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ResourceNotFoundError
from app.core.logging import get_logger
from app.db.models import ComplianceAuditLog, Lead, LeadStatus, Product, Strategy
from app.services import lead_status

logger = get_logger("services.lead_approval")

#: compliance_audit_log.decision is String(30) (M-100).
AUDIT_DECISION = "lead_manually_approved"
AUDIT_CHANNEL = "lead_review"


def approve_lead(db: Session, lead_id: uuid.UUID, strategy_id: uuid.UUID,
                 reason: str) -> Lead:
    """Move a FLAGGED lead -- or one of the account's own bulk-imported
    leads still awaiting verification -- of `strategy_id` to VERIFIED and
    return it.

    Raises ResourceNotFoundError (404) when no such lead exists under this
    strategy, HTTPException 409 `lead_not_flagged` when it is in any other
    status and not an eligible bulk-imported lead, and 422
    `approval_reason_required` for a blank reason. Commits the status change
    and the audit row together.
    """
    reason = (reason or "").strip()
    if not reason:
        raise HTTPException(status_code=422, detail={
            "error": "approval_reason_required",
            "message": "say why this lead is being approved"})

    lead = db.execute(
        select(Lead).where(Lead.id == lead_id, Lead.strategy_id == strategy_id)
    ).scalar_one_or_none()
    if lead is None:
        raise ResourceNotFoundError("lead not found", resource="lead")

    previous_status = lead.status
    if (previous_status is not LeadStatus.FLAGGED
            and not lead_status.bulk_import_manual_verify_allowed(lead, LeadStatus.VERIFIED)):
        raise HTTPException(status_code=409, detail={
            "error": "lead_not_flagged",
            "message": ("only a flagged lead, or one of your own bulk-imported leads "
                        f"still awaiting verification, can be approved; this one is "
                        f"{previous_status.value}")})

    if lead_status.is_call_only(lead):
        # docs/features/call-only-leads.md: no address to approve.
        raise HTTPException(status_code=409, detail={
            "error": "lead_is_call_only",
            "message": lead_status.CALL_ONLY_REFUSAL})

    owner_id = db.execute(
        select(Product.user_id).join(Strategy, Strategy.product_id == Product.id)
        .where(Strategy.id == strategy_id)
    ).scalar_one_or_none()

    lead_status.set_status(db, lead, LeadStatus.VERIFIED, reason=reason, commit=False)
    db.add(ComplianceAuditLog(
        user_id=owner_id, lead_id=lead.id, message_id=None,
        channel=AUDIT_CHANNEL, decision=AUDIT_DECISION,
        checks_json={"reason": reason, "from_status": previous_status.value,
                     "to_status": LeadStatus.VERIFIED.value},
    ))
    db.commit()
    # Ids and status only: the reason is free text and may name a person.
    logger.info("lead_approved", lead_id=str(lead.id), strategy_id=str(strategy_id))
    return lead
