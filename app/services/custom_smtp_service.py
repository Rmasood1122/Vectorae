"""Service layer for managing and picking custom SMTP accounts.

Each user may connect up to MAX_ACCOUNTS_PER_USER (20) SMTP accounts.
The pick_account() function selects the account with the fewest sends today
that is still under its daily_limit, providing round-robin distribution.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import List

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import CustomSmtpAccount, Message
from app.services.smtp_channel import MAX_ACCOUNTS_PER_USER
from app.core.crypto import decrypt as decrypt_str, encrypt as encrypt_str

MAX_ACCOUNTS = MAX_ACCOUNTS_PER_USER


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


def list_accounts(session: Session, user_id: uuid.UUID) -> List[CustomSmtpAccount]:
    return list(
        session.execute(
            select(CustomSmtpAccount)
            .where(
                CustomSmtpAccount.user_id == user_id,
                CustomSmtpAccount.is_active == True,  # noqa: E712
            )
            .order_by(CustomSmtpAccount.created_at)
        ).scalars()
    )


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


def sends_today(session: Session, account_id: uuid.UUID) -> int:
    """Count messages sent from this account today (UTC)."""
    today = date.today().isoformat()
    return session.execute(
        select(func.count()).select_from(Message).where(
            Message.sender_ref == f"smtp:{account_id}",
            func.date(Message.created_at) == today,
        )
    ).scalar_one()


def pick_account(
    session: Session, user_id: uuid.UUID
) -> CustomSmtpAccount | None:
    """Return the active account with capacity that has sent the fewest emails today.

    Returns None if the user has no active SMTP accounts or all accounts have
    hit their daily_limit.
    """
    accounts = list_accounts(session, user_id)
    if not accounts:
        return None

    best: CustomSmtpAccount | None = None
    best_count = -1

    for account in accounts:
        count = sends_today(session, account.id)
        if count >= account.daily_limit:
            continue
        if best is None or count < best_count:
            best = account
            best_count = count

    return best
