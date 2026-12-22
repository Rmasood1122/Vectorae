"""Service layer for managing and picking custom SMTP accounts.

Each user may connect up to MAX_ACCOUNTS_PER_USER (50) SMTP accounts.
The pick_account() function selects the account with the fewest sends today
that is still under its effective daily limit (the lower of daily_limit and
the warmup cap computed from account age).

Warmup schedule (days since created_at):
  1–28  → WARMUP_DAILY_CAP sends/day
  29+   → account.daily_limit (fully warmed)

The ramp was 5 / 10 / 15 / 20 across four weeks until 2026-12-15, when the
founder asked for a flat 20 per mailbox through warmup. It is no longer a
ramp: a mailbox created today may send WARMUP_DAILY_CAP on its first day.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Callable, List

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.db.models import CustomSmtpAccount, Message, MessageStatus
from app.services import security_audit
from app.services.smtp_channel import MAX_ACCOUNTS_PER_USER
from app.core.crypto import decrypt as decrypt_str, encrypt as encrypt_str

MAX_ACCOUNTS = MAX_ACCOUNTS_PER_USER

#: `messages.error` prefix the send path writes when a send from an SMTP mailbox
#: failed and the message went back to SCHEDULED (see open_failures).
SEND_FAILED_PREFIX = "smtp send failed: "


#: Audit target type, the same string the connector tools use.
AUDIT_TARGET = "smtp_account"

#: Sends a day a mailbox may make while it is still warming up, capped by its
#: own `daily_limit`. 20 on the founder's instruction of 2026-12-15, replacing
#: the 5 / 10 / 15 / 20 four-week ramp -- so this is a FLAT cap, not a ramp,
#: and a mailbox connected today may send 20 on its first day. A new domain
#: with no sending history is exactly what receivers treat as suspicious, so
#: this number trades deliverability for volume; it is not a safety limit.
WARMUP_DAILY_CAP = 50  # 2026-12-21: 50/day from day one (was a flat 20, 2026-12-15)
#: Days a mailbox counts as warming up. Day 1 is the day it was added.
WARMUP_DAYS = 28

#: Machine-readable code for any attempt to use a removed mailbox (ERRORS.md).
REMOVED_CODE = "smtp_account_removed"
REMOVED_MESSAGE = (
    "This mailbox was removed and its stored password was erased, so it cannot be "
    "tested, given a password or switched back on. Add it again as a new mailbox.")


class SmtpServiceError(Exception):
    pass


class SmtpAccountRemoved(SmtpServiceError):
    """The mailbox was removed by its owner: nothing may be done with it."""

    def __init__(self) -> None:
        super().__init__(REMOVED_MESSAGE)


def is_removed(account: CustomSmtpAccount) -> bool:
    return account.removed_at is not None


def ensure_usable(account: CustomSmtpAccount) -> CustomSmtpAccount:
    """Refuse a removed mailbox. Every route and tool that tests, edits or
    re-enables a mailbox calls this, so the rule has one home (M-93)."""
    if is_removed(account):
        raise SmtpAccountRemoved()
    return account


def removed_detail() -> dict[str, str]:
    """The `detail` of the 409 a removed mailbox answers with."""
    return {"error": "smtp_account_removed", "message": REMOVED_MESSAGE}


def add_account(
    session: Session,
    user_id: uuid.UUID,
    email_address: str,
    smtp_host: str,
    smtp_port: int,
    smtp_username: str,
    smtp_password: str,  # plaintext — encrypted before storage
    display_name: str | None = None,
    use_tls: bool = True,
    daily_limit: int = 25,
    imap_host: str | None = None,
    imap_port: int | None = None,
    *,
    actor_id: uuid.UUID | None = None,
    request=None,
) -> CustomSmtpAccount:
    """Create a new SMTP account for the user (up to MAX_ACCOUNTS ACTIVE ones;
    a removed mailbox is never active, so it does not count). Adds one
    `smtp_account.added` audit row, committed by the caller with the mailbox.
    `actor_id` is the person signed in when that is not the owner."""
    existing = session.execute(
        select(func.count()).select_from(CustomSmtpAccount).where(
            CustomSmtpAccount.user_id == user_id,
            CustomSmtpAccount.is_active == True,  # noqa: E712
        )
    ).scalar_one()
    if existing >= MAX_ACCOUNTS:
        raise SmtpServiceError(
            f"maximum {MAX_ACCOUNTS} SMTP accounts per user; "
            "remove an existing one before adding more"
        )
    ciphertext = encrypt_str(smtp_password)
    account = CustomSmtpAccount(
        user_id=user_id,
        email_address=email_address,
        display_name=display_name,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        smtp_username=smtp_username,
        smtp_password_ciphertext=ciphertext,
        use_tls=use_tls,
        daily_limit=daily_limit,
        is_active=True,
        # The optional IMAP endpoint the reply poll reads from. NULL means
        # "derive it from smtp_host" (smtp_inbox.imap_endpoint); there is no
        # IMAP password -- IMAP uses the SMTP credentials.
        imap_host=(imap_host or None),
        imap_port=imap_port,
    )
    session.add(account)
    session.flush()
    security_audit.record(
        session, action=security_audit.SMTP_ACCOUNT_ADDED, request=request,
        user_id=actor_id or user_id, owner_user_id=user_id,
        target_type=AUDIT_TARGET, target_id=account.id,
        details={"smtp_host": smtp_host, "smtp_port": smtp_port})
    return account


def get_account_or_404(
    session: Session, account_id: uuid.UUID, user_id: uuid.UUID
) -> CustomSmtpAccount:
    """Retrieve an account by id and owner, or raise SmtpServiceError if not found."""
    account = session.execute(
        select(CustomSmtpAccount).where(
            CustomSmtpAccount.id == account_id,
            CustomSmtpAccount.user_id == user_id,
        )
    ).scalar_one_or_none()
    if account is None:
        raise SmtpServiceError("SMTP account not found")
    return account


def set_password(session: Session, account: CustomSmtpAccount, smtp_password: str) -> None:
    """Replace the stored password (plaintext in, encrypted exactly as
    add_account does). Changes nothing else: `is_active` is the caller's call.
    Refused for a removed mailbox, which must never hold a credential again."""
    ensure_usable(account)
    account.smtp_password_ciphertext = encrypt_str(smtp_password)
    session.flush()


def list_accounts(session: Session, user_id: uuid.UUID, *,
                  include_inactive: bool = False,
                  include_removed: bool = False) -> List[CustomSmtpAccount]:
    """The user's ACTIVE mailboxes -- the send path picks from this list, so
    that stays the default. `include_inactive=True` is for management views:
    a paused or failure-deactivated mailbox must be findable to re-enable.

    A REMOVED mailbox is in neither: it is filtered out here whatever its
    `is_active` says, so it can never be picked for a send or shown to its
    owner. `include_removed=True` is for the admin view ONLY."""
    stmt = select(CustomSmtpAccount).where(CustomSmtpAccount.user_id == user_id)
    if not include_removed:
        stmt = stmt.where(CustomSmtpAccount.removed_at.is_(None))
    if not include_inactive:
        stmt = stmt.where(CustomSmtpAccount.is_active == True)  # noqa: E712
    return list(session.execute(stmt.order_by(CustomSmtpAccount.created_at)).scalars())


def admin_view(account: CustomSmtpAccount) -> dict:
    """One mailbox as an ADMIN sees it (GET /admin/users/{id}/smtp-accounts):
    what identifies it and when it was removed. Built field by field so that a
    credential column added to the model later is not returned by default."""
    def _iso(value: datetime | None) -> str | None:
        return value.isoformat() if value else None

    return {
        "id": str(account.id),
        "user_id": str(account.user_id),
        "email_address": account.email_address,
        "display_name": account.display_name,
        "smtp_host": account.smtp_host,
        "smtp_port": account.smtp_port,
        "use_tls": account.use_tls,
        "imap_host": account.imap_host,
        "imap_port": account.imap_port,
        "daily_limit": account.daily_limit,
        "is_active": account.is_active,
        "created_at": _iso(account.created_at),
        "removed_at": _iso(account.removed_at),
        "removed_by_user_id": (str(account.removed_by_user_id)
                               if account.removed_by_user_id else None),
    }


def remove_account(
    session: Session, account_id: uuid.UUID, user_id: uuid.UUID, *,
    removed_by: uuid.UUID | None = None, now: datetime | None = None, request=None,
) -> CustomSmtpAccount:
    """REMOVE a mailbox: erase every stored credential and mark the row.

    The row stays -- history names a mailbox by `messages.sender_ref =
    "smtp:<id>"` (sends_today, mailbox health, send diagnostics), and no
    analytics may be lost -- with its address, host and id. What goes is the
    password ciphertext, the only credential the row holds (the IMAP columns
    of migration 0117 are an endpoint, counters and a coarse error; none is a
    credential). A removed mailbox is never picked for a send, never listed to
    its owner and cannot be switched back on; the owner adds it again as a NEW
    mailbox. Adds one `smtp_account.removed` audit row; the caller commits.

    Raises if not found or not owned. Removing a removed mailbox changes
    nothing and writes no second audit row."""
    account = session.execute(
        select(CustomSmtpAccount).where(
            CustomSmtpAccount.id == account_id,
            CustomSmtpAccount.user_id == user_id,
        )
    ).scalar_one_or_none()
    if account is None:
        raise SmtpServiceError("SMTP account not found")
    if is_removed(account):
        return account
    account.is_active = False
    account.smtp_password_ciphertext = None
    account.removed_at = now or datetime.now(timezone.utc)
    account.removed_by_user_id = removed_by or user_id
    session.flush()
    security_audit.record(
        session, action=security_audit.SMTP_ACCOUNT_REMOVED, request=request,
        user_id=removed_by or user_id, owner_user_id=user_id,
        target_type=AUDIT_TARGET, target_id=account.id,
        details={"credentials_erased": True})
    return account


def warmup_limit(account: CustomSmtpAccount) -> int:
    """Return the warmup-capped send limit for this account based on its age.

    Days since created_at → cap: 1-28 → WARMUP_DAILY_CAP, 29+ →
    account.daily_limit (fully warmed, no cap). Always the LOWER of the two,
    so a mailbox whose owner set a smaller daily_limit keeps it.
    """
    created = account.created_at
    if created is None:
        return account.daily_limit
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    age_days = (datetime.now(timezone.utc) - created).days + 1
    if age_days > WARMUP_DAYS:
        return account.daily_limit
    return min(WARMUP_DAILY_CAP, account.daily_limit)


def sends_today(session: Session, account_id: uuid.UUID, now: datetime | None = None) -> int:
    """Messages this mailbox sent today (UTC), plus any it has claimed (SENDING).

    By `sent_at`, never `created_at`: a step-1 row is created at enrolment, so
    a created-today count read 0 and the warm-up cap was never enforced. A send
    that failed back to SCHEDULED keeps its `sender_ref` and must not count.
    """
    now = now or datetime.now(timezone.utc)
    day_start = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return session.execute(
        select(func.count()).select_from(Message).where(
            Message.sender_ref == f"smtp:{account_id}",
            or_(Message.status == MessageStatus.SENDING,
                and_(Message.sent_at.is_not(None), Message.sent_at >= day_start)),
        )
    ).scalar_one()


def open_failures(session: Session, account_id: uuid.UUID) -> int:
    """Messages whose last send from this mailbox failed and that no mailbox
    has taken since: still SCHEDULED, still tagged `smtp:<id>`, error still the
    send failure. Only that prefix counts -- a deferral or a render error also
    leaves an error on a row carrying an old `sender_ref`, and is not the
    mailbox's fault. The send path clears it when a mailbox next claims the row.
    """
    return session.execute(
        select(func.count()).select_from(Message).where(
            Message.sender_ref == f"smtp:{account_id}",
            Message.status == MessageStatus.SCHEDULED,
            Message.error.startswith(SEND_FAILED_PREFIX, autoescape=True),
        )
    ).scalar_one()


def awaiting_review(session: Session, account_id: uuid.UUID) -> int:
    """Emails already written and signed as this mailbox, waiting for a person."""
    return session.execute(
        select(func.count()).select_from(Message).where(
            Message.sender_ref == f"smtp:{account_id}",
            Message.status == MessageStatus.AWAITING_REVIEW,
        )
    ).scalar_one()


def pick_account(
    session: Session, user_id: uuid.UUID, *, now: datetime | None = None,
    allowed: Callable[[CustomSmtpAccount], bool] | None = None,
) -> CustomSmtpAccount | None:
    """Return the active account with capacity that has sent the fewest emails today.

    A mailbox with open send failures sorts AFTER every one without (then by
    sends today): otherwise a mailbox that is down, never accumulating sends,
    stays the first pick and blocks the queue. It is not excluded -- when every
    mailbox is failing, one must still be tried.

    Emails held for review count toward the RANK (never the cap): they are not
    sends, so without this one mailbox stayed at zero and wrote every held
    email of the day, all of which it must later send itself.

    Capacity is the lower of warmup_limit(account) and account.daily_limit.
    Returns None if the user has no active SMTP accounts or all accounts are
    at their effective daily limit. `allowed` narrows the candidates.
    """
    best: CustomSmtpAccount | None = None
    best_rank: tuple[int, int] = (-1, -1)

    accounts = list_accounts(session, user_id)
    if not accounts:
        return None

    for account in accounts:
        if allowed is not None and not allowed(account):
            continue
        count = (sends_today(session, account.id) if now is None
                 else sends_today(session, account.id, now))
        if count >= warmup_limit(account):
            continue
        rank = (open_failures(session, account.id),
                count + awaiting_review(session, account.id))
        if best is None or rank < best_rank:
            best = account
            best_rank = rank

    return best
