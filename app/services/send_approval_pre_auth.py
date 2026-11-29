"""Monthly send-approval pre-authorization (Option C).

One row per account owner pre-authorizes daily automatic sends (email only,
NEVER LinkedIn) for up to `authorized_until`. The Celery Beat task at 07:30
UTC calls this module's `run_scheduled_approvals()`, which calls
daily_send_approval.approve() for every active pre-auth -- fully logged in
compliance_audit_log via the existing approve() path.

GATE: system setting `send_approval_pre_auth_enabled` must be True.
Default OFF. An admin enables it ONLY after the Terms of Service (§3) and
Privacy Policy (§3) are updated to reflect that an account owner may
pre-authorize automated sends for up to 30 days.

LinkedIn is NEVER pre-authorized: approve() refuses linkedin in channels
without linkedin_risk_acknowledged; that acknowledgement must come from a
person, so the beat task never passes it.

REVOKING IT (GAP-LV-09, docs/features/send-stop-revocation.md). Deleting the
pre-auth row is not a stop on its own: the beat has already MINTED
DailySendApproval rows, whose `valid_until` can be 30 days ahead under
monthly approval mode, and daily_send_approval.effective_decision keeps
returning the most recently decided row that is still in force. So `cancel()`
also revokes those approvals (`revoke_standing_approvals`), and the beat
refuses to approve again for an account whose latest decision since it
pre-authorized is a DECLINE. A stop here therefore survives the day boundary.
"""

from __future__ import annotations

import logging
import uuid as uuid_module
from datetime import datetime, timezone

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.db.models import ComplianceAuditLog, DailySendApproval, SendApprovalPreAuth

logger = logging.getLogger(__name__)

SETTING_KEY = "send_approval_pre_auth_enabled"
EMAIL_CHANNELS = ["email"]
MAX_DAYS = 30

#: compliance_audit_log decision written when standing daily approvals are
#: revoked (ERRORS.md has no code for this: nothing is refused to a caller).
AUDIT_REVOKED = "send_approval_revoked"
#: Why a revocation happened -- recorded in the audit row.
REASON_CANCELLED = "pre_auth_cancelled"
REASON_DECLINED = "declined_by_owner"

# Sentinel actor UUID used when the beat task fires the approval; the
# compliance_audit_log will show this id so it is auditable as automated.
_BEAT_ACTOR_SENTINEL = uuid_module.UUID("00000000-0000-0000-0000-000000000001")


class PreAuthError(Exception):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    """A UTC-aware datetime (stored instants are compared in UTC)."""
    value = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _uuid(value) -> uuid_module.UUID:
    return value if isinstance(value, uuid_module.UUID) else uuid_module.UUID(str(value))


def _feature_enabled(db: Session) -> bool:
    from app.services import system_settings  # noqa: PLC0415

    return bool(system_settings.get(db, SETTING_KEY))


def create_or_replace(
    db: Session,
    user_id,
    *,
    actor_id,
    days: int,
    now: datetime | None = None,
) -> SendApprovalPreAuth:
    """Create (or replace) a pre-auth for `user_id`, valid for `days` days.

    Raises PreAuthError (422) if:
    - feature gate is off
    - days < 1 or days > MAX_DAYS (30)

    Commits nothing: the caller commits.
    """
    if not _feature_enabled(db):
        raise PreAuthError(
            "Monthly send pre-authorization is not enabled on this deployment. "
            "An admin must enable it after updating the Terms of Service (§3) "
            "and Privacy Policy (§3) to reflect automated daily approval."
        )
    if days < 1 or days > MAX_DAYS:
        raise PreAuthError(f"days must be between 1 and {MAX_DAYS}")

    uid = _uuid(user_id)
    actor = _uuid(actor_id)
    now = (now or _now()).replace(tzinfo=timezone.utc) if (now or _now()).tzinfo is None else (now or _now())
    authorized_until = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now
    # Compute expiry: days * 24 hours from now (UTC)
    from datetime import timedelta  # noqa: PLC0415
    authorized_until = (now if now.tzinfo else now.replace(tzinfo=timezone.utc)) + timedelta(days=days)

    # Replace any existing row for this user (upsert via delete + insert)
    existing = db.execute(
        select(SendApprovalPreAuth).where(SendApprovalPreAuth.user_id == uid)
    ).scalars().first()
    if existing is not None:
        db.delete(existing)
        db.flush()

    row = SendApprovalPreAuth(
        user_id=uid,
        channels_json=list(EMAIL_CHANNELS),
        authorized_until=authorized_until,
        authorized_by_actor_id=actor,
        # The instant this authorization was given, written here rather than
        # left to the database default: `run_scheduled_approvals` compares a
        # decline's `decided_at` against it, so it must be the same clock the
        # caller passed (MEMORY.md M-69).
        created_at=now,
    )
    db.add(row)
    db.flush()
    logger.info("send_approval_pre_auth: account %s pre-authorized email for %d days until %s",
                uid, days, authorized_until.isoformat())
    return row


def get_active(db: Session, user_id, now: datetime | None = None) -> SendApprovalPreAuth | None:
    """Return the active pre-auth for this user, or None."""
    uid = _uuid(user_id)
    cutoff = now or _now()
    if cutoff.tzinfo is None:
        cutoff = cutoff.replace(tzinfo=timezone.utc)
    return db.execute(
        select(SendApprovalPreAuth).where(
            and_(
                SendApprovalPreAuth.user_id == uid,
                SendApprovalPreAuth.authorized_until > cutoff,
            )
        )
    ).scalars().first()


def revoke_standing_approvals(db: Session, user_id, *, reason: str,
                              now: datetime | None = None) -> int:
    """Cut every still-in-force APPROVED daily decision for this account back
    to `now`, so daily_send_approval.effective_decision stops returning it.
    Returns how many were revoked. Flushes; the CALLER commits.

    GAP-LV-09: the beat mints DailySendApproval rows that can be valid for 30
    days (monthly approval mode), and nothing used to shorten them -- so after
    a cancel the revoked approval was still the decision in force, today and
    every day until it expired, and a decline (valid for today only) lost to
    it again at the next day boundary.

    The stored instant is only ever moved BACKWARDS, to the revocation instant
    itself. It is never re-derived from a timezone, so effective_decision's
    "a timezone change cannot stretch a decision" property is untouched. The
    row keeps its status and `decided_at`: what the owner decided stays on
    record, and the revocation is a compliance_audit_log row of its own.
    """
    from app.services import daily_send_approval as dsa  # noqa: PLC0415

    uid = _uuid(user_id)
    now = _aware(now or _now())
    rows = db.execute(
        select(DailySendApproval).where(
            and_(
                DailySendApproval.user_id == uid,
                DailySendApproval.status == dsa.APPROVED,
                DailySendApproval.valid_until.is_not(None),
                DailySendApproval.valid_until > now,
            )
        )
        # Row-locked in a fixed order (SQLite ignores the lock, the read is
        # still fresh): this serialises with daily_send_approval's own
        # approve / decline / confirm_hold, which lock the same rows, so a
        # send cannot be cleared by a decision this revocation is cancelling.
        .order_by(DailySendApproval.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalars().all()
    if not rows:
        return 0
    for row in rows:
        row.valid_until = now
    db.add(ComplianceAuditLog(
        user_id=uid, lead_id=None, message_id=None, channel=dsa.AUDIT_CHANNEL,
        region=None, regime=None, decision=AUDIT_REVOKED,
        checks_json={
            "reason": reason,
            "revoked_at": now.isoformat(),
            "approvals_revoked": len(rows),
            "local_dates": [r.local_date.isoformat() for r in rows],
        },
    ))
    db.flush()
    logger.info("send_approval_pre_auth: revoked %d standing approval(s) for account %s (%s)",
                len(rows), uid, reason)
    return len(rows)


def cancel(db: Session, user_id, *, now: datetime | None = None) -> bool:
    """Delete the pre-auth for this user AND revoke the daily approvals it
    minted, so no automatic send is approved on any later day until the owner
    approves again (GAP-LV-09). Returns True if a pre-auth existed.

    Revoking runs even when no pre-auth row is left: the row can expire on its
    own while a 30-day approval it minted is still in force.
    """
    uid = _uuid(user_id)
    now = _aware(now or _now())
    revoke_standing_approvals(db, uid, reason=REASON_CANCELLED, now=now)
    existing = db.execute(
        select(SendApprovalPreAuth).where(SendApprovalPreAuth.user_id == uid)
    ).scalars().first()
    if existing is None:
        return False
    db.delete(existing)
    db.flush()
    logger.info("send_approval_pre_auth: account %s pre-auth cancelled", uid)
    return True


def latest_decision(db: Session, user_id, *, since: datetime | None = None):
    """The account's most recent DECIDED daily approval (approved/declined),
    expired or not -- the owner's latest word. `since` restricts it to
    decisions made at or after that instant. Not a send gate: the send gate is
    daily_send_approval.effective_decision, which only counts a decision that
    is still in force."""
    from app.services import daily_send_approval as dsa  # noqa: PLC0415

    stmt = select(DailySendApproval).where(
        DailySendApproval.user_id == _uuid(user_id),
        DailySendApproval.status.in_([dsa.APPROVED, dsa.DECLINED]),
        DailySendApproval.decided_at.is_not(None),
    )
    if since is not None:
        stmt = stmt.where(DailySendApproval.decided_at >= _aware(since))
    return db.execute(
        stmt.order_by(DailySendApproval.decided_at.desc(), DailySendApproval.id.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    ).scalars().first()


def _declined_since_authorizing(db: Session, row: SendApprovalPreAuth) -> bool:
    """True when the owner's latest decision since they pre-authorized is a
    DECLINE. The beat must not overrule it: a decline covers today only, so
    re-approving the next morning would silently undo the owner's stop and
    nothing would ever tell them (GAP-LV-09).

    `created_at` is the instant the pre-auth was given, so a DELIBERATE new
    pre-auth after a decline is honoured. A row with no `created_at` at all
    fails closed: every decline counts."""
    from app.services import daily_send_approval as dsa  # noqa: PLC0415

    anchor = _aware(row.created_at) if row.created_at is not None else None
    decision = latest_decision(db, row.user_id, since=anchor)
    return decision is not None and decision.status == dsa.DECLINED


def run_scheduled_approvals(db: Session, now: datetime | None = None) -> dict:
    """Called by the 07:30 UTC beat task.

    For every active pre-auth, call daily_send_approval.approve() with the
    email channel. LinkedIn is never included. All decisions land in
    compliance_audit_log via approve().

    An account whose owner has DECLINED since pre-authorizing is left alone
    (counted in "declined"): the pre-auth is dormant until the owner approves
    or pre-authorizes again. Nothing automatic can send meanwhile.

    Returns {"approved": int, "skipped": int, "declined": int,
             "errors": list[str]}.
    """
    from app.services import daily_send_approval as dsa  # noqa: PLC0415

    now = now or _now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    rows = db.execute(
        select(SendApprovalPreAuth).where(
            SendApprovalPreAuth.authorized_until > now
        )
    ).scalars().all()

    approved = 0
    skipped = 0
    declined = 0
    errors: list[str] = []

    for row in rows:
        if _declined_since_authorizing(db, row):
            declined += 1
            logger.info("send_approval_pre_auth: account %s declined since pre-authorizing "
                        "-- not approving automatically", row.user_id)
            continue
        try:
            dsa.approve(
                db,
                row.user_id,
                actor_id=_BEAT_ACTOR_SENTINEL,
                channels=list(row.channels_json),
                linkedin_risk_acknowledged=False,
                linkedin_warning_version=None,
                now=now,
            )
            approved += 1
        except dsa.ApprovalError as exc:
            # Already-approved-today is fine; any other error is logged.
            msg = str(exc)
            if "already" in msg.lower():
                skipped += 1
            else:
                errors.append(f"user {row.user_id}: {msg}")
                logger.error("send_approval_pre_auth: beat approve failed for %s: %s",
                             row.user_id, msg)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"user {row.user_id}: {exc}")
            logger.exception("send_approval_pre_auth: unexpected error for %s", row.user_id)

    logger.info("send_approval_pre_auth: beat run complete — approved=%d skipped=%d "
                "declined=%d errors=%d", approved, skipped, declined, len(errors))
    return {"approved": approved, "skipped": skipped, "declined": declined,
            "errors": errors}
