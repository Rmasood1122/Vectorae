"""Account security view (docs/features/account-security-view.md).

GET    /auth/sessions                 where this account is signed in
DELETE /auth/sessions/{family_id}     end one sign-in
POST   /auth/sessions/revoke-others   end every sign-in but this one
GET    /auth/activity                 this person's security events

WHO. Always the PERSON who signed in (request.state.actor), never a workspace
owner: /auth is a personal prefix (app/services/rbac.py), so X-Workspace-Id
does not change whose sign-ins these are. A personal API key reaches none of
these routes -- where an account is signed in is the person's business, and a
key pasted into a Zap must not be able to read it or sign anyone out.

"THIS SESSION". An access token names no session (app/services/auth.py
issue_access_token carries sub/typ/iat/exp only), so the current sign-in is
read from the REFRESH token: the HttpOnly cookie, which the browser sends to
/auth/* and the API reads only beside X-Auth-Transport (the CSRF guard in
app/api/auth.py), or -- for the native app, SDK and CLI, on the POST only --
the request body, as /auth/logout takes it. With neither, no item is marked.

ACCESS-TOKEN LAG. Ending a sign-in refuses its next refresh. The access token
that device already holds is stateless and keeps working until it expires
(JWT_ACCESS_TTL_SECONDS); every answer here says so with the real value. A
connector's access token is checked against its session on every call
(auth_sessions.connector_session_live) and stops at once.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from app.api.auth import (
    RefreshIn,
    _clear_refresh_cookie,
    _presented_refresh_token,
    _wants_cookie,
)
from app.api.deps import get_current_user
from app.config import settings
from app.core.rate_limiting import enforce_rate_limit
from app.db.base import get_db
from app.db.models import User
from app.services import account_security
from app.services import auth as auth_svc

router = APIRouter(tags=["account-security"])

MAX_PAGE = 100
DEFAULT_PAGE = 20
# RATE_LIMIT_GET is a per-minute limit (app/config.py).
READ_WINDOW_SECONDS = 60

API_KEY_REFUSED = ("Account security is for the signed-in person: sign in to "
                   "Vectorae to use it. API keys are not accepted here.")
SESSION_NOT_FOUND = "That sign-in was not found on your account."
CURRENT_SESSION_UNKNOWN = ("We could not tell which sign-in this request came from, so "
                           "nothing was signed out. Sign out the others one at a time, or "
                           "sign in again and retry.")


def _person(request: Request, user: User) -> User:
    """The signed-in person -- never a workspace owner, never an API key."""
    if getattr(request.state, "auth_via", None) == "api_key":
        raise HTTPException(status_code=403, detail={
            "error": "security_api_key_refused", "message": API_KEY_REFUSED})
    return getattr(request.state, "actor", None) or user


def _family_of_token(token: str | None, person: User) -> uuid.UUID | None:
    """The session family a refresh token names, when it is this person's.
    Signature-checked; an expired token still names its session."""
    if not token:
        return None
    try:
        claims = auth_svc.decode_token_payload(token, "refresh", verify_exp=False)
        if str(claims.get("sub")) != str(person.id):
            return None
        return uuid.UUID(str(claims.get("fam")))
    except (HTTPException, ValueError):
        return None


def _cookie_family(request: Request, person: User) -> uuid.UUID | None:
    if not _wants_cookie(request):
        return None
    return _family_of_token(request.cookies.get(settings.auth_refresh_cookie_name), person)


def current_family(db: Session, request: Request, person: User,
                   body_token: str | None = None) -> uuid.UUID | None:
    """The sign-in this request came from -- named by the refresh token in the
    body, else by the refresh cookie -- when it is this person's own and still
    exists. None when it cannot be told: callers that would end the OTHER
    sign-ins refuse then, rather than guess. Shared with the 2-step enrolment
    routes (app/api/two_step.py)."""
    body = RefreshIn(refresh_token=body_token) if body_token else None
    family = _family_of_token(_presented_refresh_token(request, body), person)
    if family is None or account_security.sign_in_state(db, person.id, family) is None:
        return None
    return family


def _lag_note() -> str:
    return ("A device that was signed out can keep working for up to "
            f"{account_security.lifetime_words()}, until its current access expires. "
            "It cannot renew it.")


@router.get("/auth/sessions")
def list_sessions(request: Request,
                  limit: int = Query(default=DEFAULT_PAGE, ge=1, le=MAX_PAGE),
                  offset: int = Query(default=0, ge=0),
                  active_only: bool = Query(default=False),
                  db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_user)) -> dict:
    """Where this account is signed in: one item per sign-in, newest first."""
    person = _person(request, current_user)
    enforce_rate_limit(f"user:{person.id}", "account_security_read",
                       "RATE_LIMIT_GET", READ_WINDOW_SECONDS)
    current = _cookie_family(request, person)
    items, total = account_security.list_sign_ins(
        db, person.id, limit=limit, offset=offset, active_only=active_only,
        current_family=current)
    if current is not None and account_security.sign_in_state(db, person.id, current) is None:
        current = None
    return {
        "items": items, "total": total, "limit": limit, "offset": offset,
        # False = the request carried no refresh cookie, so no item can be
        # marked "this device" (the native app, an SDK).
        "current_known": current is not None,
        "access_token_lifetime_seconds": account_security.access_token_lifetime_seconds(),
    }


@router.delete("/auth/sessions/{family_id}")
def revoke_session(family_id: uuid.UUID, request: Request, response: Response,
                   db: Session = Depends(get_db),
                   current_user: User = Depends(get_current_user)) -> dict:
    """End one sign-in. Another account's id, or an unknown one, is the same
    404. Ending the sign-in this request came from behaves like signing out."""
    person = _person(request, current_user)
    enforce_rate_limit(f"user:{person.id}", "account_security_revoke", "RATE_LIMIT_AI_ACTION")
    is_current = _cookie_family(request, person) == family_id
    result = account_security.end_sign_in(db, person, family_id, is_current=is_current,
                                          request=request)
    if result is None:
        raise HTTPException(status_code=404, detail={
            "error": "session_not_found", "message": SESSION_NOT_FOUND})
    if is_current:
        _clear_refresh_cookie(response)
    if result["status"] == "already_ended":
        message = "That sign-in had already ended."
    elif result["kind"] == "connector":
        message = "The connected assistant was disconnected and can no longer use your account."
    else:
        message = "Signed out. " + _lag_note()
    return {
        "status": result["status"], "current": is_current, "message": message,
        "access_token_lifetime_seconds": account_security.access_token_lifetime_seconds(),
    }


@router.post("/auth/sessions/revoke-others")
def revoke_other_sessions(request: Request, body: RefreshIn | None = Body(default=None),
                          db: Session = Depends(get_db),
                          current_user: User = Depends(get_current_user)) -> dict:
    """Sign out everywhere else: end every sign-in except the one this
    request came from. Refused (409) when that one cannot be identified,
    rather than guessing and signing this device out too."""
    person = _person(request, current_user)
    enforce_rate_limit(f"user:{person.id}", "account_security_revoke", "RATE_LIMIT_AI_ACTION")
    keep = current_family(db, request, person, body.refresh_token if body else None)
    if keep is None:
        raise HTTPException(status_code=409, detail={
            "error": "current_session_unknown", "message": CURRENT_SESSION_UNKNOWN})
    ended = account_security.end_other_sign_ins(db, person, keep, request=request)
    if ended == 0:
        message = "There was nowhere else to sign out."
    else:
        noun = "sign-in" if ended == 1 else "sign-ins"
        message = (f"Ended {ended} other {noun}, connected assistants included. "
                   + _lag_note())
    return {
        "status": "revoked", "signed_out": ended, "message": message,
        "access_token_lifetime_seconds": account_security.access_token_lifetime_seconds(),
    }


@router.get("/auth/activity")
def list_activity(request: Request,
                  limit: int = Query(default=DEFAULT_PAGE, ge=1, le=MAX_PAGE),
                  offset: int = Query(default=0, ge=0),
                  db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_user)) -> dict:
    """This person's security events, newest first."""
    person = _person(request, current_user)
    enforce_rate_limit(f"user:{person.id}", "account_security_read",
                       "RATE_LIMIT_GET", READ_WINDOW_SECONDS)
    items, total = account_security.list_activity(db, person.id, limit=limit, offset=offset)
    return {"items": items, "total": total, "limit": limit, "offset": offset}
