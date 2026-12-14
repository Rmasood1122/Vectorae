"""Cold-calling access: which accounts may use the AI phone channel
(docs/features/cold-calling-access.md).

The founder's rule of 2026-12-14: Scale accounts have the phone channel by
plan, and an administrator may allow it for NAMED Growth accounts. Nobody
else gets it. The rule itself is `app.core.plans.check_channel`; this module
is the administrator's switch (`users.cold_calling_allowed`) and its audit
trail.

AN ENTITLEMENT ONLY. Allowing an account places no call and loosens no check:
calling stays off for the whole deployment until `phone_calling_enabled` is
switched on, every call still needs the lead's recorded consent while
`phone_require_consent` is on, and the daily limit, the send window and the
suppression list apply unchanged (app/services/phone_calls.py).
"""
from __future__ import annotations

import uuid

from fastapi import Request
from sqlalchemy.orm import Session

from app.core import plans
from app.core.logging import get_logger
from app.db.models import User
from app.services import security_audit

logger = get_logger("services.cold_calling_access")

AUDIT_ALLOWED = "admin.cold_calling_allowed"
AUDIT_REVOKED = "admin.cold_calling_revoked"

# The one plan an administrator's grant applies to (plans.check_channel reads
# the flag for this plan only).
GRANT_PLAN = plans.COLD_CALLING_GRANT_PLAN


class UnknownAccount(Exception):
    """No account has this id (or the id is not a UUID)."""


class PlanNotEligible(Exception):
    """Allow was asked for an account that is not on the Growth plan."""

    def __init__(self, plan: str):
        self.plan = plan
        self.already_included = plans.COLD_CALLING_CHANNEL in (
            plans.get_plan(plan).get("channels") or [])
        display = plans.get_plan(plan).get("display_name", plan)
        if self.already_included:
            self.message = (f"Not changed: the {display} plan already includes calling, "
                            "so there is nothing to allow. Only a Growth account needs "
                            "an administrator's permission.")
        else:
            self.message = (f"Not allowed: this account is on the {display} plan. Calling "
                            "can be allowed for a Growth account only; Scale accounts "
                            "have it already.")
        super().__init__(self.message)


def plan_name(user) -> str:
    plan = getattr(user, "plan", None) or "free"
    return str(getattr(plan, "value", plan))


def _account(db: Session, user_id) -> User:
    # A UUID, not the path string: a malformed id is "no such account".
    try:
        key = user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))
    except ValueError:
        raise UnknownAccount(str(user_id)) from None
    user = db.get(User, key)
    if user is None:
        raise UnknownAccount(str(user_id))
    return user


def _set(db: Session, user: User, admin: User, *, allowed: bool,
         request: Request | None) -> dict:
    """Write the flag and ONE audit row per press, in one commit. Idempotent:
    a press that changes nothing still answers, and its row says so."""
    changed = bool(user.cold_calling_allowed) is not allowed
    user.cold_calling_allowed = allowed
    # ids, the plan and a true/false only: never an address or a name. The
    # action is written inline so tests/test_security_audit_labels.py can read it.
    event = security_audit.record(
        db, action=AUDIT_ALLOWED if allowed else AUDIT_REVOKED, request=request,
        user_id=admin.id, owner_user_id=user.id, target_type="user", target_id=user.id,
        details={"changed": changed, "plan": plan_name(user)})
    db.commit()
    logger.info(event.action, user_id=str(user.id), by=str(admin.id), changed=changed,
                plan=plan_name(user))
    return {"status": "allowed" if allowed else "revoked", "user_id": str(user.id),
            "cold_calling_allowed": allowed, "changed": changed}


def allow(db: Session, user_id, admin: User, *, request: Request | None = None) -> dict:
    """Allow calling for one Growth account. Raises UnknownAccount, or
    PlanNotEligible for any other plan (nothing is written then)."""
    user = _account(db, user_id)
    if plan_name(user) != GRANT_PLAN:
        raise PlanNotEligible(plan_name(user))
    return _set(db, user, admin, allowed=True, request=request)


def revoke(db: Session, user_id, admin: User, *, request: Request | None = None) -> dict:
    """Take the grant away. Never refused by plan: it only removes access, so
    a flag left on an account that has since moved off Growth can be cleared.
    A Scale account keeps calling -- that comes from its plan."""
    return _set(db, _account(db, user_id), admin, allowed=False, request=request)
