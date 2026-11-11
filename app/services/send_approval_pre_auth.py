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
"""

from __future__ import annotations

import logging
import uuid as uuid_module
from datetime import datetime, timezone

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.db.models import SendApprovalPreAuth

logger = logging.getLogger(__name__)

SETTING_KEY = "send_approval_pre_auth_enabled"
EMAIL_CHANNELS = ["email"]
MAX_DAYS = 30

# Sentinel actor UUID used when the beat task fires the approval; the
# compliance_audit_log will show this id so it is auditable as automated.
_BEAT_ACTOR_SENTINEL = uuid_module.UUID("00000000-0000-0000-0000-000000000001")


class PreAuthError(Exception):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def _now() -> datetime:
    return datetime.now(timezone.utc)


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


def cancel(db: Session, user_id) -> bool:
    """Delete the pre-auth for this user. Returns True if one existed."""
    uid = _uuid(user_id)
    existing = db.execute(
        select(SendApprovalPreAuth).where(SendApprovalPreAuth.user_id == uid)
    ).scalars().first()
    if existing is None:
        return False
    db.delete(existing)
    db.flush()
    logger.info("send_approval_pre_auth: account %s pre-auth cancelled", uid)
    return True


def run_scheduled_approvals(db: Session, now: datetime | None = None) -> dict:
    """Called by the 07:30 UTC beat task.

    For every active pre-auth, call daily_send_approval.approve() with the
    email channel. LinkedIn is never included. All decisions land in
    compliance_audit_log via approve().

    Returns {"approved": int, "skipped": int, "errors": list[str]}.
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
    errors: list[str] = []

    for row in rows:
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

    logger.info("send_approval_pre_auth: beat run complete — approved=%d skipped=%d errors=%d",
                approved, skipped, len(errors))
    return {"approved": approved, "skipped": skipped, "errors": errors}
