"""Personal API keys (Feature Group 4).

GET    /me/api-keys          the user's keys (never the key itself)
POST   /me/api-keys          {"name": "Zapier"} -> 201, the key is returned ONCE
DELETE /me/api-keys/{id}     revoke -> 204

Creating a key needs a current 2-step verification code (`two_step_code`,
optionally `two_step_method`) when the account has 2-step on: 403
`two_step_required` without one. Existing keys keep working.

Creating and revoking a key are written to the security audit log
(docs/features/account-security-view.md): the key's id and name, never the
key, its hash or its prefix.
"""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.rate_limiting import enforce_rate_limit
from app.db.base import get_db
from app.db.models import ApiKey, User
from app.services import api_keys, security_audit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/me/api-keys", tags=["api-keys"])


def _note(db: Session, request: Request, user: User, action: str, row: ApiKey) -> None:
    """Write the audit record for a key that was just created or revoked.
    Never raises: the change is already committed, and a new key is shown
    exactly once -- losing it to an audit error would strand it."""
    try:
        security_audit.record(db, action=action, request=request, user_id=user.id,
                              target_type="api_key", target_id=row.id,
                              details={"name": row.name})
        db.commit()
    except Exception as exc:  # the change is committed; only the record is lost
        db.rollback()
        # The type only: a database error's text carries the row's parameters.
        logger.warning("security audit: could not record %s (%s)", action, type(exc).__name__)


class KeyIn(BaseModel):
    name: str = Field(default="API key", min_length=1, max_length=100)
    # 2-step verification step-up (docs/features/two-step-verification.md):
    # required when the account has 2-step on, ignored otherwise. No length
    # constraint here on purpose -- a 422 would echo the code back (M-101).
    two_step_code: str | None = None
    two_step_method: str | None = None


@router.get("")
def list_keys(db: Session = Depends(get_db),
              current_user: User = Depends(get_current_user)) -> list[dict]:
    rows = db.execute(select(ApiKey).where(ApiKey.user_id == current_user.id)
                      .order_by(ApiKey.created_at.desc())).scalars().all()
    return [api_keys.out(r) for r in rows]


@router.post("", status_code=201)
def create_key(request: Request, body: KeyIn, db: Session = Depends(get_db),
               current_user: User = Depends(get_current_user)) -> dict:
    enforce_rate_limit(str(current_user.id), "api_key_create", "RATE_LIMIT_AI_ACTION")
    # A key is a standing credential that skips the second step by design,
    # so making one needs a fresh second factor when 2-step is on.
    from app.api.two_step import to_http  # noqa: PLC0415
    from app.services import two_step  # noqa: PLC0415

    person = getattr(request.state, "actor", None) or current_user
    # A KEY MUST NOT MINT KEYS once 2-step is on, and must not even get to
    # guess a code: refused before step_up, so wrong codes sent with a stolen
    # key are never counted against the owner.
    if (getattr(request.state, "auth_via", None) == "api_key"
            and two_step.is_enabled(db, person.id)):
        raise HTTPException(status_code=403, detail={
            "error": two_step.API_KEY_REFUSED,
            "message": "Sign in to Vectorae to create an API key: an API key cannot "
                       "pass 2-step verification."})
    try:
        two_step.step_up(db, person,
                         body.two_step_method, body.two_step_code,
                         action="api_key_create", request=request)
    except two_step.TwoStepError as exc:
        raise to_http(exc) from None
    try:
        row, plaintext = api_keys.create(db, current_user.id, body.name)
    except api_keys.ApiKeyLimit as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    out = {**api_keys.out(row), "key": plaintext}
    _note(db, request, current_user, security_audit.API_KEY_CREATED, row)
    return out


@router.delete("/{key_id}", status_code=204)
def revoke_key(key_id: uuid.UUID, request: Request, db: Session = Depends(get_db),
               current_user: User = Depends(get_current_user)) -> Response:
    # Read first, owner-filtered, only to know whether this call is the one
    # that revokes it: a repeat DELETE is still 204 and is not recorded twice.
    row = db.execute(select(ApiKey).where(ApiKey.id == key_id,
                                          ApiKey.user_id == current_user.id)).scalar_one_or_none()
    was_live = row is not None and row.revoked_at is None
    if not api_keys.revoke(db, current_user.id, key_id):
        raise HTTPException(status_code=404, detail="API key not found")
    if was_live:
        _note(db, request, current_user, security_audit.API_KEY_REVOKED, row)
    return Response(status_code=204)
