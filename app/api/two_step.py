"""2-step verification (docs/features/two-step-verification.md).

Signed in (the PERSON, never an API key, never a workspace owner):
  GET  /auth/two-step                              status, no secrets
  POST /auth/two-step/totp/start                   password [+ factor] -> secret + otpauth URI, ONCE
  POST /auth/two-step/totp/confirm                 code -> on (+ recovery codes, first time)
  POST /auth/two-step/{email|sms}/start            password [+ factor] -> a code is sent
  POST /auth/two-step/{email|sms}/confirm          code -> on (+ recovery codes, first time)
  POST /auth/two-step/code/send                    a code for a step-up, by email or SMS
  PUT  /auth/two-step/preferred                    password + factor -> the method offered first
  POST /auth/two-step/recovery-codes/regenerate    password + factor -> a new set, ONCE
  POST /auth/two-step/methods/{method}/disable     password + factor -> one method off
  POST /auth/two-step/disable                      password + factor -> off, everything deleted

Not signed in (the second half of POST /auth/login):
  POST /auth/login/2fa                             challenge + code -> the session
  POST /auth/login/2fa/send                        challenge -> a code by email or SMS

[+ factor]: ONLY THE VERY FIRST ENROLMENT IS PASSWORD-ONLY. Once any method
is on, starting another needs the password AND a current second factor or a
recovery code (`two_step_code`, optionally `two_step_method`), like removing
one does. Otherwise whoever knows the password and holds a live session
could add an authenticator of their own and use it to turn 2-step off.

THE FIRST ENROLMENT SIGNS OUT EVERYWHERE ELSE, so it has to know which
sign-in is making it: the refresh cookie (web) or `refresh_token` in the body
(native app, SDK), read exactly as /auth/sessions/revoke-others reads it. 409
`two_step_session_unknown` when it cannot tell -- nothing is changed.

Every rule lives in app/services/two_step.py; this module speaks HTTP. Each
handler spends a rate-limit slot first (inside the handler, M-22), but the
limits that must hold are enforced in the database by the service, because
the Redis limiter fails open.

NO PYDANTIC CONSTRAINT ON A SECRET (M-101): FastAPI echoes a rejected value
back in the 422, so passwords and codes are plain strings here and their
length is checked in the service, which answers with a fixed sentence.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.account_security import current_family
from app.api.auth import _deliver, _user_out
from app.api.deps import get_current_user
from app.core.logging import get_logger
from app.core.rate_limiting import AUTH_WINDOW_SECONDS, client_ip, enforce_rate_limit
from app.db.base import get_db
from app.db.models import User
from app.services import account_security, auth_sessions, security_audit, two_step
from app.services import auth as auth_svc
from app.services.two_step import TwoStepError

logger = get_logger("api.two_step")

router = APIRouter(tags=["two-step"])

SEND_WINDOW_SECONDS = 3600

API_KEY_REFUSED = ("2-step verification is managed by the signed-in person: sign in to "
                   "Vectorae to use it. API keys are not accepted here.")
PASSWORD_INCORRECT = "Your password is incorrect."


class EnrolStartIn(BaseModel):
    password: str
    # Required once 2-step is already on (adding a method): a current code
    # from a method that is on, or a recovery code. Ignored for the first
    # enrolment. No length constraint (M-101).
    two_step_method: str | None = None
    two_step_code: str | None = None
    # Body-transport clients (native app, SDK): which sign-in this is. The web
    # app sends its refresh cookie instead.
    refresh_token: str | None = None


class CodeIn(BaseModel):
    code: str
    refresh_token: str | None = None


class MethodIn(BaseModel):
    method: str


class PreferredIn(BaseModel):
    method: str
    password: str
    two_step_method: str | None = None
    two_step_code: str | None = None


class ProofIn(BaseModel):
    password: str
    # totp | email | sms | recovery. Omitted: the account's preferred method.
    method: str | None = None
    code: str | None = None


class LoginSecondStepIn(BaseModel):
    challenge: str
    method: str | None = None
    code: str


class LoginSendIn(BaseModel):
    challenge: str
    method: str


def to_http(exc: TwoStepError) -> HTTPException:
    """The service's refusal as `detail={"error": code, "message": ...}`."""
    if isinstance(exc, two_step.AccountSuspended):
        # The one shape every route gives a suspended account (auth.py).
        return HTTPException(status_code=403, detail="account suspended")
    detail = {"error": exc.code, "message": exc.message, **exc.extra}
    headers = None
    if exc.retry_after:
        detail["retry_after"] = exc.retry_after
        headers = {"Retry-After": str(exc.retry_after)}
    return HTTPException(status_code=exc.status_code, detail=detail, headers=headers)


def _person(request: Request, user: User) -> User:
    """The signed-in person -- never a workspace owner, never an API key."""
    if getattr(request.state, "auth_via", None) == "api_key":
        raise HTTPException(status_code=403, detail={
            "error": two_step.API_KEY_REFUSED, "message": API_KEY_REFUSED})
    return getattr(request.state, "actor", None) or user


def _limit(person: User, scope: str = "two_step_enrol") -> None:
    enforce_rate_limit(f"user:{person.id}", scope, "RATE_LIMIT_AUTH", AUTH_WINDOW_SECONDS)


def _check_password(person: User, password: str) -> None:
    """400, not 401: the web client treats a 401 as an expired session."""
    if (not password or len(password) > two_step.PASSWORD_MAX_CHARS
            or not auth_svc.verify_password(password, person.password_hash)):
        raise HTTPException(status_code=400, detail={
            "error": two_step.PASSWORD_INCORRECT, "message": PASSWORD_INCORRECT})


def _prove_to_add(db: Session, request: Request, person: User, body: EnrolStartIn,
                  action: str) -> None:
    """Password always; a current second factor too once 2-step is on."""
    _check_password(person, body.password)
    try:
        two_step.require_factor_to_change(db, person, body.two_step_method,
                                          body.two_step_code, action=action,
                                          request=request)
    except TwoStepError as exc:
        raise to_http(exc) from None


def _sent_method(method: str) -> str:
    if method not in two_step.SENT_METHODS:
        raise HTTPException(status_code=404, detail="Not Found")
    return method


# --------------------------------------------------------------------------
# Status
# --------------------------------------------------------------------------


@router.get("/auth/two-step")
def two_step_status(request: Request, db: Session = Depends(get_db),
                    current_user: User = Depends(get_current_user)) -> dict:
    person = _person(request, current_user)
    enforce_rate_limit(f"user:{person.id}", "two_step_read", "RATE_LIMIT_GET", 60)
    return two_step.status(db, person)


# --------------------------------------------------------------------------
# Enrolment
# --------------------------------------------------------------------------


@router.post("/auth/two-step/totp/start")
def start_totp(body: EnrolStartIn, request: Request, db: Session = Depends(get_db),
               current_user: User = Depends(get_current_user)) -> dict:
    """The authenticator secret and its otpauth URI, shown once. Nothing is
    switched on until /totp/confirm proves the app shows the right code."""
    person = _person(request, current_user)
    _limit(person)
    _prove_to_add(db, request, person, body, "method_add")
    try:
        return two_step.start_totp(
            db, person, keep_family_id=current_family(db, request, person, body.refresh_token))
    except TwoStepError as exc:
        raise to_http(exc) from None


@router.post("/auth/two-step/totp/confirm")
def confirm_totp(body: CodeIn, request: Request, db: Session = Depends(get_db),
                 current_user: User = Depends(get_current_user)) -> dict:
    person = _person(request, current_user)
    _limit(person)
    try:
        return two_step.confirm_totp(
            db, person, body.code, request=request,
            keep_family_id=current_family(db, request, person, body.refresh_token))
    except TwoStepError as exc:
        raise to_http(exc) from None


@router.post("/auth/two-step/{method}/start")
def start_sent_method(method: str, body: EnrolStartIn, request: Request,
                      db: Session = Depends(get_db),
                      current_user: User = Depends(get_current_user)) -> dict:
    """Send the confirming code to the account's email address or verified
    phone number. SMS is refused where no transport delivers."""
    _sent_method(method)
    person = _person(request, current_user)
    _limit(person)
    enforce_rate_limit(f"user:{person.id}", "two_step_send", "RATE_LIMIT_OTP_SEND",
                       SEND_WINDOW_SECONDS)
    _prove_to_add(db, request, person, body, "method_add")
    try:
        return two_step.start_sent_method(
            db, person, method,
            keep_family_id=current_family(db, request, person, body.refresh_token))
    except TwoStepError as exc:
        raise to_http(exc) from None


@router.post("/auth/two-step/{method}/confirm")
def confirm_sent_method(method: str, body: CodeIn, request: Request,
                        db: Session = Depends(get_db),
                        current_user: User = Depends(get_current_user)) -> dict:
    _sent_method(method)
    person = _person(request, current_user)
    _limit(person)
    try:
        return two_step.confirm_sent_method(
            db, person, method, body.code, request=request,
            keep_family_id=current_family(db, request, person, body.refresh_token))
    except TwoStepError as exc:
        raise to_http(exc) from None


# --------------------------------------------------------------------------
# While signed in: a code for a step-up, the preferred method
# --------------------------------------------------------------------------


@router.post("/auth/two-step/code/send")
def send_action_code(body: MethodIn, request: Request, db: Session = Depends(get_db),
                     current_user: User = Depends(get_current_user)) -> dict:
    """Email or text a code to prove the second factor for a sensitive action
    (an API key, a connector, these settings)."""
    person = _person(request, current_user)
    enforce_rate_limit(f"user:{person.id}", "two_step_send", "RATE_LIMIT_OTP_SEND",
                       SEND_WINDOW_SECONDS)
    try:
        return two_step.send_action_code(db, person, body.method)
    except TwoStepError as exc:
        raise to_http(exc) from None


@router.put("/auth/two-step/preferred")
def set_preferred(body: PreferredIn, request: Request, db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_user)) -> dict:
    """Which method the sign-in page offers first. Password + a current
    second factor, like every other change to 2-step once it is on."""
    person = _person(request, current_user)
    _prove(db, request, person,
           ProofIn(password=body.password, method=body.two_step_method,
                   code=body.two_step_code), "preferred_change")
    try:
        return two_step.set_preferred(db, person, body.method)
    except TwoStepError as exc:
        raise to_http(exc) from None


# --------------------------------------------------------------------------
# Password + a valid second factor (or a recovery code)
# --------------------------------------------------------------------------


def _prove(db: Session, request: Request, person: User, body: ProofIn, action: str) -> None:
    _limit(person, "two_step_change")
    _check_password(person, body.password)
    try:
        two_step.step_up(db, person, body.method, body.code, action=action,
                         request=request, must_be_enabled=True)
    except TwoStepError as exc:
        raise to_http(exc) from None


@router.post("/auth/two-step/recovery-codes/regenerate")
def regenerate_recovery_codes(body: ProofIn, request: Request,
                              db: Session = Depends(get_db),
                              current_user: User = Depends(get_current_user)) -> dict:
    """A new set of recovery codes, shown once; the old set stops working."""
    person = _person(request, current_user)
    _prove(db, request, person, body, "recovery_codes_regenerate")
    return two_step.regenerate_recovery_codes(db, person, request=request)


@router.post("/auth/two-step/methods/{method}/disable")
def disable_method(method: str, body: ProofIn, request: Request,
                   db: Session = Depends(get_db),
                   current_user: User = Depends(get_current_user)) -> dict:
    """Remove one method. Removing the last one turns 2-step off."""
    if method not in two_step.METHODS:
        raise HTTPException(status_code=404, detail="Not Found")
    person = _person(request, current_user)
    _prove(db, request, person, body, "method_remove")
    try:
        return two_step.remove_method(db, person, method, request=request)
    except TwoStepError as exc:
        raise to_http(exc) from None


@router.post("/auth/two-step/disable")
def disable(body: ProofIn, request: Request, db: Session = Depends(get_db),
            current_user: User = Depends(get_current_user)) -> dict:
    """Turn 2-step off: the secret, the codes and the recovery codes are deleted."""
    person = _person(request, current_user)
    _prove(db, request, person, body, "disable")
    return two_step.turn_off(db, person, request=request)


# --------------------------------------------------------------------------
# Sign-in: the second step
# --------------------------------------------------------------------------


@router.post("/auth/login/2fa/send")
def login_send_code(body: LoginSendIn, request: Request,
                    db: Session = Depends(get_db)) -> dict:
    """Email or text a sign-in code for a live challenge. Per challenge and per
    account the cool-down and the caps are database rows (two_step._issue_code,
    CHALLENGE_MAX_SENDS); the Redis slot below is the cheap first line."""
    enforce_rate_limit(f"ip:{client_ip(request)}", "two_step_send", "RATE_LIMIT_OTP_SEND",
                       SEND_WINDOW_SECONDS)
    try:
        return two_step.send_login_code(db, body.challenge, body.method,
                                        ip=client_ip(request))
    except TwoStepError as exc:
        raise to_http(exc) from None


@router.post("/auth/login/2fa")
def login_second_step(body: LoginSecondStepIn, request: Request, response: Response,
                      db: Session = Depends(get_db)) -> dict:
    """Challenge + code (or a recovery code) -> the session /auth/login would
    have issued, with the "keep me signed in" choice made on the password step.

    Refusals are 400 (or 429 for the lockout), never 401: the web client
    answers a 401 by trying to refresh a session that does not exist yet.
    """
    enforce_rate_limit(f"ip:{client_ip(request)}", "two_step_login", "RATE_LIMIT_AUTH",
                       AUTH_WINDOW_SECONDS)
    try:
        user, persistent, used = two_step.complete_login(
            db, body.challenge, body.method, body.code, request=request)
    except TwoStepError as exc:
        raise to_http(exc) from None
    tokens = auth_sessions.issue_session_tokens(db, user, persistent=persistent,
                                                request=request)
    # Before the tokens leave: without this row the session cannot be renewed
    # (auth_sessions.rotate), so a failure here fails closed.
    two_step.grant_family(db, user.id, tokens.family_id, two_step.GRANT_SECOND_STEP)
    db.commit()
    account_security.note_sign_in(db, user, request, tokens.family_id)
    try:
        security_audit.record(db, action=security_audit.AUTH_TWO_STEP_PASSED,
                              request=request, user_id=user.id,
                              target_type="auth_session_family", target_id=tokens.family_id,
                              details={"method": used})
        db.commit()
    except Exception as exc:  # never fail a sign-in on the audit log
        db.rollback()
        logger.warning("two_step.audit_failed", error=type(exc).__name__)
    return {"user": _user_out(user, db), **_deliver(request, response, tokens)}
