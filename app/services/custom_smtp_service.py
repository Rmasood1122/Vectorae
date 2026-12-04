"""Service layer for managing and picking custom SMTP accounts.

Each user may connect up to MAX_ACCOUNTS_PER_USER (50) SMTP accounts.
The pick_account() function selects the account with the fewest sends today
that is still under its effective daily limit (the lower of daily_limit and
the warmup cap computed from account age).

Warmup schedule (days since created_at):
  1–7   → 5 sends/day
  8–14  → 10 sends/day
  15–21 → 15 sends/day
  22–28 → 20 sends/day
  29+   → account.daily_limit (fully warmed)
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Callable, List

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.db.models import CustomSmtpAccount, Message, MessageStatus
from app.services.smtp_channel import MAX_ACCOUNTS_PER_USER
from app.core.crypto import decrypt as decrypt_str, encrypt as encrypt_str

MAX_ACCOUNTS = MAX_ACCOUNTS_PER_USER

#: `messages.error` prefix the send path writes when a send from an SMTP mailbox
#: failed and the message went back to SCHEDULED (see open_failures).
SEND_FAILED_PREFIX = "smtp send failed: "


class SmtpServiceError(Exception):
    pass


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
) -> CustomSmtpAccount:
    """Create a new SMTP account for the user (up to 12)."""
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
    )
    session.add(account)
    session.flush()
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
    add_account does). Changes nothing else: `is_active` is the caller's call."""
    account.smtp_password_ciphertext = encrypt_str(smtp_password)
    session.flush()


def list_accounts(session: Session, user_id: uuid.UUID, *,
                  include_inactive: bool = False) -> List[CustomSmtpAccount]:
    """The user's ACTIVE mailboxes -- the send path picks from this list, so
    that stays the default. `include_inactive=True` is for management views:
    a paused or failure-deactivated mailbox must be findable to re-enable."""
    stmt = select(CustomSmtpAccount).where(CustomSmtpAccount.user_id == user_id)
    if not include_inactive:
        stmt = stmt.where(CustomSmtpAccount.is_active == True)  # noqa: E712
    return list(session.execute(stmt.order_by(CustomSmtpAccount.created_at)).scalars())


def remove_account(
    session: Session, account_id: uuid.UUID, user_id: uuid.UUID
) -> None:
    """Soft-delete (deactivate) an account; raises if not found or not owned."""
    account = session.execute(
        select(CustomSmtpAccount).where(
            CustomSmtpAccount.id == account_id,
            CustomSmtpAccount.user_id == user_id,
        )
    ).scalar_one_or_none()
    if account is None:
        raise SmtpServiceError("SMTP account not found")
    account.is_active = False
    session.flush()


def warmup_limit(account: CustomSmtpAccount) -> int:
    """Return the warmup-capped send limit for this account based on its age.

    Days since created_at → cap:  1-7 → 5, 8-14 → 10, 15-21 → 15, 22-28 → 20,
    29+ → account.daily_limit (fully warmed, no cap).
    """
    created = account.created_at
    if created is None:
        return account.daily_limit
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    age_days = (datetime.now(timezone.utc) - created).days + 1
    if age_days <= 7:
        cap = 5
    elif age_days <= 14:
        cap = 10
    elif age_days <= 21:
        cap = 15
    elif age_days <= 28:
        cap = 20
    else:
        return account.daily_limit
    return min(cap, account.daily_limit)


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


def pick_account(
    session: Session, user_id: uuid.UUID, *, now: datetime | None = None,
    allowed: Callable[[CustomSmtpAccount], bool] | None = None,
) -> CustomSmtpAccount | None:
    """Return the active account with capacity that has sent the fewest emails today.

    A mailbox with open send failures sorts AFTER every one without (then by
    sends today): otherwise a mailbox that is down, never accumulating sends,
    stays the first pick and blocks the queue. It is not excluded -- when every
    mailbox is failing, one must still be tried.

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
        rank = (open_failures(session, account.id), count)
        if best is None or rank < best_rank:
            best = account
            best_rank = rank

    return best
