"""Daily send approval endpoints (docs/features/daily-send-approval.md).

GET  /send-approval/today     today's state, timezone, queued counts per
                              channel, the LinkedIn warning (any member)
POST /send-approval/approve   approve today's automatic sending on channels
                              (owner / manager). LinkedIn needs
                              linkedin_risk_acknowledged: true + the warning
                              version shown, otherwise 422 (409 if stale)
POST /send-approval/decline   no automatic sending today (owner / manager);
                              approving later today is still possible

Monthly pre-authorization (Option C) -- requires system setting
`send_approval_pre_auth_enabled` = True (OFF by default; admin enables only
after updating Terms §3 and Privacy Policy §3):
POST /send-approval/pre-authorize   set a pre-auth for up to 30 days (email
                                    only; LinkedIn never). Replaces any
                                    existing pre-auth. Owner / manager only.
GET  /send-approval/pre-authorize   read the current pre-auth (or null).
DELETE /send-approval/pre-authorize cancel the pre-auth.

`current_user` is the workspace OWNER (app/services/auth.py resolves the
selected workspace), so every read and write is keyed by the account owner's
id; the person who decided is `request.state.actor`. None of these routes
sends anything: approving returns deferred messages to the queue, and the send
task re-checks every gate.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.rate_limiting import enforce_rate_limit
from app.db.base import get_db
from app.db.models import User
from app.services import daily_send_approval as approval
from app.services import rbac
from app.services import send_approval_pre_auth as pre_auth_svc

router = APIRouter(tags=["send-approval"])


class ApproveIn(BaseModel):
    channels: list[str] = Field(min_length=1, max_length=len(approval.ALL_CHANNELS))
    #: Required (true) whenever "linkedin" is in `channels`: the person read
    #: that Vectorae only queues LinkedIn tasks they send themselves.
    linkedin_risk_acknowledged: bool = False
    #: The LinkedIn warning version the person was shown.
    linkedin_warning_version: str | None = Field(default=None, max_length=40)


class DeclineIn(BaseModel):
    note: str | None = Field(default=None, max_length=500)


def _role(request: Request) -> str:
    return getattr(request.state, "workspace_role", None) or "owner"


def _require_manager(request: Request) -> None:
    if not rbac.at_least(_role(request), "manager"):
        raise HTTPException(status_code=403,
                            detail="Approving automatic sending needs an owner or manager "
                                   "in this workspace.")


#: The founder's rule is that a PERSON decides every day. A personal API key
#: (Zapier, Make, a script) is not a person, so it can read the state but can
#: never approve -- least of all acknowledge LinkedIn's restriction risk.
API_KEY_REFUSED = ("Approving or declining automatic sending needs a person signed in; "
                   "a personal API key cannot make this decision.")


def _require_person(request: Request) -> None:
    if getattr(request.state, "auth_via", None) == "api_key":
        raise HTTPException(status_code=403, detail=API_KEY_REFUSED)


def _actor_id(request: Request, current_user: User):
    actor = getattr(request.state, "actor", None)
    return getattr(actor, "id", None) or current_user.id


@router.get("/send-approval/today")
def get_today(request: Request, db: Session = Depends(get_db),
              current_user: User = Depends(get_current_user)) -> dict:
    out = approval.state(db, current_user.id)
    out["can_decide"] = (rbac.at_least(_role(request), "manager")
                         and getattr(request.state, "auth_via", None) != "api_key")
    return out


@router.post("/send-approval/approve")
def approve_today(body: ApproveIn, request: Request, db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_user)) -> dict:
    _require_person(request)
    _require_manager(request)
    enforce_rate_limit(str(current_user.id), "send_approval_decision", "RATE_LIMIT_CRM_WRITE")
    try:
        out = approval.approve(db, current_user.id, actor_id=_actor_id(request, current_user),
                               channels=body.channels,
                               linkedin_risk_acknowledged=body.linkedin_risk_acknowledged,
                               linkedin_warning_version=body.linkedin_warning_version)
    except approval.ApprovalError as exc:
        db.rollback()
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    out["can_decide"] = True
    return out


@router.post("/send-approval/decline")
def decline_today(body: DeclineIn, request: Request, db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_user)) -> dict:
    _require_person(request)
    _require_manager(request)
    enforce_rate_limit(str(current_user.id), "send_approval_decision", "RATE_LIMIT_CRM_WRITE")
    out = approval.decline(db, current_user.id, actor_id=_actor_id(request, current_user),
                           note=body.note)
    out["can_decide"] = True
    return out


# ---------------------------------------------------------------------------
# Monthly pre-authorization (Option C)
# ---------------------------------------------------------------------------


class PreAuthorizeIn(BaseModel):
    days: int = Field(ge=1, le=pre_auth_svc.MAX_DAYS,
                      description="Number of days (1–30) to pre-authorize.")


@router.post("/send-approval/pre-authorize", status_code=201)
def create_pre_authorize(body: PreAuthorizeIn, request: Request,
                         db: Session = Depends(get_db),
                         current_user: User = Depends(get_current_user)) -> dict:
    """Pre-authorize daily email sends for up to 30 days (Option C).

    Requires system setting `send_approval_pre_auth_enabled` = True.
    Email only; LinkedIn is never pre-authorized.
    """
    _require_person(request)
    _require_manager(request)
    enforce_rate_limit(str(current_user.id), "send_approval_decision", "RATE_LIMIT_CRM_WRITE")
    try:
        row = pre_auth_svc.create_or_replace(
            db, current_user.id,
            actor_id=_actor_id(request, current_user),
            days=body.days,
        )
        db.commit()
    except pre_auth_svc.PreAuthError as exc:
        db.rollback()
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return {
        "user_id": str(current_user.id),
        "channels": list(row.channels_json),
        "authorized_until": row.authorized_until.isoformat(),
        "days_requested": body.days,
    }


@router.get("/send-approval/pre-authorize")
def get_pre_authorize(db: Session = Depends(get_db),
                      current_user: User = Depends(get_current_user)) -> dict:
    """Return the current pre-auth, or null if none is active."""
    row = pre_auth_svc.get_active(db, current_user.id)
    if row is None:
        return {"active": False, "authorized_until": None, "channels": []}
    return {
        "active": True,
        "channels": list(row.channels_json),
        "authorized_until": row.authorized_until.isoformat(),
    }


from fastapi import Response as _Response

@router.delete("/send-approval/pre-authorize", status_code=204)
def delete_pre_authorize(request: Request, db: Session = Depends(get_db),
                         current_user: User = Depends(get_current_user)):
    """Cancel the active pre-auth."""
    _require_person(request)
    _require_manager(request)
    pre_auth_svc.cancel(db, current_user.id)
    db.commit()
    return _Response(status_code=204)
