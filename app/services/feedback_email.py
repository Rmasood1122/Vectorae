"""The feedback request sent once to every account one month after its address
was verified (docs/features/product-updates.md).

Once per account, by the same claim onboarding_email uses: one conditional
UPDATE of users.feedback_email_sent_at before the send, released if it fails.
The window has an upper end on purpose: without it, the first run would email
every account that is older than a month.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import User
from app.services import account_mail, system_settings
from app.services.email_sender import EmailSendError, send_email

logger = get_logger("services.feedback_email")

AFTER = timedelta(days=30)
NOT_AFTER = timedelta(days=45)
LIMIT = 50
#: Accounts read per run, so addresses that always fail cannot fill it.
SCAN = LIMIT * 4


def render(user: User) -> tuple[str, str, str]:
    return account_mail.compose(
        subject="One month with Vectorae: how is it going?", name=user.full_name,
        intro=["You have had your Vectorae account for a month. We would like to know what "
               "works and what does not. It takes about a minute."],
        sections=[("We read every answer. Most useful to us", [
            "What you expected that did not happen",
            "What took longer than it should",
            "What you would miss if it were gone"])],
        button=("Give feedback", "/feedback"),
        footer="You are receiving this once, because you have had a Vectorae account for a month.",
        opt_out_url=account_mail.opt_out_link(user.id))


def _set(db: Session, user_id, before, value) -> bool:
    changed = db.execute(update(User).where(User.id == user_id, before)
                         .values(feedback_email_sent_at=value)
                         .execution_options(synchronize_session=False)).rowcount == 1
    db.commit()
    return changed


def send_due(db: Session, *, now: datetime | None = None, limit: int = LIMIT) -> dict:
    now = now or datetime.now(timezone.utc)
    counts = {"sent": 0, "failed": 0}
    if not system_settings.get(db, "feedback_email_enabled"):
        return counts
    ids = db.execute(
        select(User.id)
        .where(*account_mail.eligible_clauses(), User.product_mail_opt_out_at.is_(None),
               User.feedback_email_sent_at.is_(None),
               User.email_verified_at <= now - AFTER, User.email_verified_at > now - NOT_AFTER)
        .order_by(User.email_verified_at.asc(), User.id.asc()).limit(SCAN)).scalars().all()
    for user_id in ids:
        if counts["sent"] >= limit:
            break
        if not _set(db, user_id, User.feedback_email_sent_at.is_(None), now):
            continue
        try:
            user = db.get(User, user_id)
            subject, html, text = render(user)
            send_email(to=user.email, subject=subject, html=html, text=text)
            counts["sent"] += 1
        except EmailSendError:
            _set(db, user_id, User.feedback_email_sent_at.is_not(None), None)
            counts["failed"] += 1
    logger.info("feedback_email_run", **counts)
    return counts
