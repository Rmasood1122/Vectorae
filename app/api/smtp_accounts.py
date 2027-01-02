"""Custom SMTP accounts API — connect up to 12 email accounts per user.

POST   /smtp-accounts           add an account (encrypts password at rest)
GET    /smtp-accounts           list ACTIVE accounts; ?include_inactive=true adds
                                the switched-off ones (no passwords returned);
                                a REMOVED mailbox is in neither
DELETE /smtp-accounts/{id}      remove an account: its stored password is ERASED
                                and it cannot be switched back on; the row is
                                kept for history (admin view: GET
                                /admin/users/{user_id}/smtp-accounts)
PATCH  /smtp-accounts/{id}      update display_name, daily_limit, is_active, smtp_username,
                                signature, imap_host, imap_port, smtp_password
                                (re-encrypted, never returned)
POST   /smtp-accounts/{id}/test verify SMTP credentials by opening a connection
POST   /smtp-accounts/{id}/round-trip            start the full test: email the
                                connected Gmail, read its reply, answer it
POST   /smtp-accounts/{id}/round-trip/{run_id}   one step of it; call until the
                                status is passed or failed
                                (docs/features/mailbox-round-trip-test.md)

`imap_host` / `imap_port` are the optional IMAP endpoint the reply poll reads
from (docs/features/smtp-inbox-reading.md); left unset, the host is derived
from `smtp_host`. IMAP logs in with the SMTP credentials, so there is no
second password to send.

Spec for the inactive-mailbox handling: docs/features/inactive-mailboxes.md.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.rate_limiting import enforce_rate_limit
from app.db.base import get_db
from app.db.models import CustomSmtpAccount, User
from app.services.smtp_channel import SmtpChannel
from app.services import custom_smtp_service as svc
from app.services import mailbox_round_trip, mailbox_signature
from app.services.custom_smtp_service import SmtpAccountRemoved, SmtpServiceError

router = APIRouter(tags=["smtp-accounts"])

#: The login test opens an outbound connection (up to 10 s) to a host the
#: caller chose. Sized so one pass over a full set of mailboxes (50, each
#: tested and then tested again by "Switch back on") fits inside the window.
TEST_LIMIT_SETTING = "RATE_LIMIT_CRM_WRITE"

#: Checked in the handler, not as a Field constraint: FastAPI's 422 body
#: echoes the rejected `input`, and this input is a password (R-S1).
PASSWORD_MAX_CHARS = 1024


class SmtpAccountIn(BaseModel):
    email_address: EmailStr
    display_name: str | None = Field(default=None, max_length=200)
    smtp_host: str = Field(max_length=255)
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = Field(max_length=320)
    smtp_password: str = Field(min_length=1)
    use_tls: bool = True
    daily_limit: int = Field(default=25, ge=1, le=50)
    imap_host: str | None = Field(default=None, max_length=255)
    imap_port: int | None = Field(default=None, ge=1, le=65535)


class SmtpAccountPatch(BaseModel):
    display_name: str | None = Field(default=None, max_length=200)
    #: Blank or null goes back to the display name over the company name.
    signature: str | None = None
    daily_limit: int | None = Field(default=None, ge=1, le=50)
    is_active: bool | None = None
    smtp_username: str | None = Field(default=None, max_length=320)
    smtp_password: str | None = None
    imap_host: str | None = Field(default=None, max_length=255)
    imap_port: int | None = Field(default=None, ge=1, le=65535)


class SmtpAccountOut(BaseModel):
    id: uuid.UUID
    email_address: str
    display_name: str | None
    signature: str | None = None
    smtp_host: str
    smtp_port: int
    smtp_username: str
    use_tls: bool
    daily_limit: int
    is_active: bool
    imap_host: str | None = None
    imap_port: int | None = None

    model_config = {"from_attributes": True}


def _actor_id(request: Request, current_user: User) -> uuid.UUID:
    """The person signed in: in a workspace `current_user` is the OWNER and
    `request.state.actor` the member acting (app/api/deps.py)."""
    actor = getattr(request.state, "actor", None)
    return (actor or current_user).id


def _usable_account_or_error(
    account_id: uuid.UUID, user_id: uuid.UUID, db: Session
) -> CustomSmtpAccount:
    """The caller's own mailbox, for testing or editing. Another account's id
    is 404 (R-C4) whether or not that mailbox was removed; the caller's own
    REMOVED mailbox is 409 `smtp_account_removed`."""
    try:
        return svc.ensure_usable(svc.get_account_or_404(db, account_id, user_id))
    except SmtpAccountRemoved:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail=svc.removed_detail()) from None
    except SmtpServiceError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=str(exc)) from None


@router.post("/smtp-accounts", response_model=SmtpAccountOut, status_code=status.HTTP_201_CREATED)
def create_smtp_account(
    body: SmtpAccountIn,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> SmtpAccountOut:
    try:
        account = svc.add_account(
            session=db,
            user_id=current_user.id,
            email_address=body.email_address,
            smtp_host=body.smtp_host,
            smtp_port=body.smtp_port,
            smtp_username=body.smtp_username,
            smtp_password=body.smtp_password,
            display_name=body.display_name,
            use_tls=body.use_tls,
            daily_limit=body.daily_limit,
            imap_host=body.imap_host,
            imap_port=body.imap_port,
            actor_id=_actor_id(request, current_user),
            request=request,
        )
        db.commit()
        db.refresh(account)
        return SmtpAccountOut.model_validate(account)
    except SmtpServiceError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/smtp-accounts", response_model=list[SmtpAccountOut])
def list_smtp_accounts(
    include_inactive: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[SmtpAccountOut]:
    """The caller's mailboxes. Active only by default (unchanged for existing
    callers); `include_inactive=true` adds the ones that are switched off, so
    a mailbox retired by a rejected login can be found and re-enabled. A
    mailbox the caller REMOVED is never listed, with either value."""
    accounts = svc.list_accounts(db, current_user.id, include_inactive=include_inactive)
    return [SmtpAccountOut.model_validate(a) for a in accounts]


@router.delete("/smtp-accounts/{account_id}", status_code=status.HTTP_204_NO_CONTENT,
               response_model=None)
def delete_smtp_account(
    account_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    """Remove the mailbox: its stored password is erased, it stops sending and
    it cannot be switched back on (add it again as a new mailbox). The row is
    kept so past sends still resolve. Removing it twice is a quiet 204."""
    try:
        svc.remove_account(db, account_id, current_user.id,
                           removed_by=_actor_id(request, current_user), request=request)
        db.commit()
    except SmtpServiceError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.patch("/smtp-accounts/{account_id}", response_model=SmtpAccountOut)
def update_smtp_account(
    account_id: uuid.UUID,
    body: SmtpAccountPatch,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> SmtpAccountOut:
    """Partial update: only the fields the caller sent are touched (M-75), so
    a new password does not switch the mailbox on and switching it on does not
    need the password. Nothing here tests the login -- POST .../test does.
    A removed mailbox takes no update at all (409 `smtp_account_removed`)."""
    account = _usable_account_or_error(account_id, current_user.id, db)
    sent = body.model_dump(exclude_unset=True)
    password = sent.get("smtp_password")
    if password is not None and not 1 <= len(password) <= PASSWORD_MAX_CHARS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"smtp_password must be 1 to {PASSWORD_MAX_CHARS} characters",
        )
    if sent.get("display_name") is not None:
        account.display_name = sent["display_name"]
    if "signature" in sent:
        signature = (sent["signature"] or "").strip() or None
        problem = mailbox_signature.problem(signature) if signature else None
        if problem:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=problem)
        account.signature = signature
    if sent.get("smtp_username") is not None:
        username = sent["smtp_username"].strip()
        if not username:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                                detail="smtp_username cannot be blank")
        account.smtp_username = username
    if sent.get("daily_limit") is not None:
        account.daily_limit = sent["daily_limit"]
    if sent.get("is_active") is not None:
        account.is_active = sent["is_active"]
    # Sent explicitly as null clears the override, so the endpoint goes back
    # to being derived from smtp_host -- hence `in sent`, not `is not None`.
    if "imap_host" in sent:
        account.imap_host = (sent["imap_host"] or None)
    if "imap_port" in sent:
        account.imap_port = sent["imap_port"]
    if password is not None:
        svc.set_password(db, account, password)
    db.commit()
    db.refresh(account)
    return SmtpAccountOut.model_validate(account)


@router.post("/smtp-accounts/{account_id}/test")
def test_smtp_account(
    account_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Log in to the mailbox with its stored credentials. Sends no mail and
    changes nothing on the row. The failure says why in our own words
    (`smtp_channel.explain_login_failure`): no provider text can reach the response."""
    enforce_rate_limit(str(current_user.id), "smtp_account_test", TEST_LIMIT_SETTING)
    account = _usable_account_or_error(account_id, current_user.id, db)
    channel = SmtpChannel(account)
    ok = channel.health_check()
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="SMTP connection failed — " + (
                channel.login_problem or "check host, port, credentials and TLS setting"),
        )
    return {"ok": True}


class RoundTripOut(BaseModel):
    #: Null when the test ended before an email was sent.
    run_id: str | None
    #: running | passed | failed
    status: str
    message: str
    warning: str | None = None


def _unavailable() -> HTTPException:
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail={
        "error": "mailbox_test_unavailable",
        "message": "The mailbox test cannot run just now. Try again in a minute."})


@router.post("/smtp-accounts/{account_id}/round-trip", response_model=RoundTripOut)
def start_round_trip(
    account_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Start the full test. SENDS one real email, from the mailbox to the Gmail
    connected in this workspace. A mailbox that fails is a 200 with
    `status: failed` and the reason in `message`."""
    enforce_rate_limit(str(current_user.id), "smtp_account_test", TEST_LIMIT_SETTING)
    account = _usable_account_or_error(account_id, current_user.id, db)
    try:
        return mailbox_round_trip.start(db, account)
    except mailbox_round_trip.RoundTripUnavailable:
        raise _unavailable() from None


@router.post("/smtp-accounts/{account_id}/round-trip/{run_id}", response_model=RoundTripOut)
def advance_round_trip(
    account_id: uuid.UUID,
    run_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """One step of a running test: look whether the last email arrived and, if
    it did, send the next one."""
    enforce_rate_limit(str(current_user.id), "smtp_account_round_trip", TEST_LIMIT_SETTING)
    account = _usable_account_or_error(account_id, current_user.id, db)
    try:
        return mailbox_round_trip.advance(db, account, run_id)
    except mailbox_round_trip.RoundTripUnavailable:
        raise _unavailable() from None
    except mailbox_round_trip.RoundTripNotFound:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={
            "error": "mailbox_test_not_found",
            "message": "This test has ended or was replaced by a newer one. Start it again.",
        }) from None
