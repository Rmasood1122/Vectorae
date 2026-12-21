"""A person declares a strategy's bulk-imported leads VERIFIED, in one action.

docs/features/bulk-import-manual-verify.md covers the per-lead rule. This is
the same rule applied to every eligible lead of one strategy at once, from the
Strategy page and from the connector (the connector also reaches a workspace
the owner acts in).

WHAT MAKES A LEAD ELIGIBLE
    Exactly `lead_status.bulk_import_manual_verify_allowed` -- source is
    `bulk_import`, status is one of SOURCED / ENRICHED / EMAIL_FOUND / FLAGGED,
    target VERIFIED -- plus two exclusions that the per-lead path already
    enforces: a call-only lead (no address) and anything not in those statuses.
    A dataset or sourced lead is never selected, whatever its status (GAP-LV-16
    and GAP-LV-17 stay in force for them).

WHAT IT DOES NOT CLAIM
    A verified lead is a person's declaration, not a deliverability result.
    `preview` reports how many eligible leads carry no clean verifier verdict
    (catch_all, invalid, unknown or none), so the person confirms that count
    knowingly. The audit row records the verdict each lead had at the time.

SAFETY
    * Preview first, then apply. `apply` takes the count the person saw and
      refuses (409) when the eligible set has changed since, so the action
      never verifies leads they did not review.
    * A reason is required (the same rule as the per-lead approval).
    * One compliance_audit_log row per lead, written in the same transaction
      as the status changes, so an audit row exists for every lead that moved.
    * Every move goes through `lead_status.set_status`, which keeps the
      transition table and `stop_for_status` in force.

TENANCY (R-C4)
    The caller establishes that the user may act on `strategy`. This module
    reads only leads of that strategy, by strategy id.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import ComplianceAuditLog, Lead, LeadStatus, Product, Strategy
from app.services import lead_status

logger = get_logger("services.bulk_verify_imported")

#: compliance_audit_log.decision is String(30) (M-100). This is 20 characters.
AUDIT_DECISION = "lead_bulk_verified"
AUDIT_CHANNEL = "lead_review"

#: Verifier verdicts that mean "the mailbox accepted the address". Anything
#: else is shown to the person before they confirm (see `preview`).
CLEAN_VERDICTS = frozenset({"valid", "deliverable"})


@dataclass
class Preview:
    """What `apply` would move, reported before anything changes."""

    eligible: int = 0
    by_status: dict[str, int] = field(default_factory=dict)
    without_clean_verdict: int = 0
    lead_ids: list[uuid.UUID] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "eligible": self.eligible,
            "by_status": dict(sorted(self.by_status.items())),
            "without_clean_verdict": self.without_clean_verdict,
        }


def _verdict(lead: Lead) -> str | None:
    """The verifier's verdict on this lead's address, or None when it has none."""
    verdict = ((lead.enrichment_json or {}).get("email_verdict") or {}).get("verdict")
    return verdict if isinstance(verdict, str) and verdict else None


def _eligible_query(strategy_id: uuid.UUID):
    return (select(Lead)
            .where(Lead.strategy_id == strategy_id,
                   Lead.source == lead_status.BULK_IMPORT_SOURCE,
                   Lead.status.in_(lead_status.BULK_IMPORT_MANUAL_VERIFY_FROM))
            .order_by(Lead.created_at, Lead.id))


def preview(db: Session, strategy_id: uuid.UUID) -> Preview:
    """Count the leads `apply` would verify, without changing any of them."""
    report = Preview()
    for lead in db.execute(_eligible_query(strategy_id)).scalars():
        if not lead_status.bulk_import_manual_verify_allowed(lead, LeadStatus.VERIFIED):
            continue
        if lead_status.is_call_only(lead):
            continue
        report.eligible += 1
        report.lead_ids.append(lead.id)
        key = lead.status.value
        report.by_status[key] = report.by_status.get(key, 0) + 1
        if _verdict(lead) not in CLEAN_VERDICTS:
            report.without_clean_verdict += 1
    return report


def apply(db: Session, strategy: Strategy, *, reason: str, expected_count: int,
          owner_id: uuid.UUID) -> dict:
    """Verify every eligible lead of `strategy`, after checking the count.

    Raises 422 `bulk_verify_reason_required` for a blank reason and 409
    `bulk_verify_count_changed` when the eligible count is not `expected_count`
    (nothing is changed). Commits the status moves and their audit rows
    together, and returns the counts.
    """
    reason = (reason or "").strip()
    if not reason:
        raise HTTPException(status_code=422, detail={
            "error": "bulk_verify_reason_required",
            "message": "say why these leads are being verified"})

    report = preview(db, strategy.id)
    if report.eligible != expected_count:
        raise HTTPException(status_code=409, detail={
            "error": "bulk_verify_count_changed",
            "message": (f"{report.eligible} leads are now eligible, not the "
                        f"{expected_count} you confirmed. Nothing was changed; "
                        "preview again and confirm the new count.")})

    run_id = str(uuid.uuid4())
    leads = db.execute(select(Lead).where(Lead.id.in_(report.lead_ids))).scalars().all()
    moved = 0
    for lead in leads:
        previous = lead.status
        verdict = _verdict(lead)
        if not lead_status.set_status(db, lead, LeadStatus.VERIFIED, reason=reason,
                                      commit=False):
            continue
        moved += 1
        db.add(ComplianceAuditLog(
            user_id=owner_id, lead_id=lead.id, message_id=None,
            channel=AUDIT_CHANNEL, decision=AUDIT_DECISION,
            checks_json={"reason": reason, "from_status": previous.value,
                         "to_status": LeadStatus.VERIFIED.value,
                         "verifier_verdict": verdict or "none",
                         "bulk_run_id": run_id},
        ))
    db.commit()
    # Ids and counts only: the reason is free text and may name a person.
    logger.info("bulk_verify_imported", strategy_id=str(strategy.id),
                run_id=run_id, verified=moved)
    return {"verified": moved, "run_id": run_id,
            "without_clean_verdict": report.without_clean_verdict}


def owner_of(db: Session, strategy: Strategy) -> uuid.UUID | None:
    """The user who owns the product holding `strategy` (for the audit row)."""
    return db.execute(
        select(Product.user_id).where(Product.id == strategy.product_id)
    ).scalar_one_or_none()
