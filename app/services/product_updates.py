"""Product updates: what changed in Vectorae, emailed once to every user and
administrator (docs/features/product-updates.md).

An administrator writes it and presses Publish; nothing is announced
automatically. "What got weaker" is required, and a comparison with competitors
is refused without the page that proves it (DECISIONS D1, D4).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, exists, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import ProductUpdate, ProductUpdateDelivery, User
from app.services import account_mail
from app.services.email_sender import EmailSendError, send_email

logger = get_logger("services.product_updates")

BATCH = 50
MAX_ATTEMPTS = 3
RETRY_AFTER = timedelta(minutes=30)
#: An update older than this is no longer delivered to anyone.
DELIVERY_WINDOW = timedelta(days=14)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _lines(value: str) -> list[str]:
    return [line.strip(" -\t") for line in value.splitlines() if line.strip(" -\t")]


def render(item: ProductUpdate, user: User | None) -> tuple[str, str, str]:
    """(subject, html, text) for one reader; `user=None` is the admin preview."""
    sections = [("What changed", _lines(item.what_changed)),
                ("What it affects", _lines(item.affects)),
                ("Better than the last version", _lines(item.better)),
                ("Weaker than the last version", _lines(item.weaker))]
    if item.vs_competitors:
        sections.append(("Compared with other tools", [
            *_lines(item.vs_competitors), f"Source: {item.competitor_source_url}"]))
    return account_mail.compose(
        subject=f"Vectorae update: {item.title}", name=user.full_name if user else None,
        intro=[f"{item.title}. Changed on {item.changed_on:%d %B %Y}."],
        sections=sections, button=("Open Vectorae", "/pipeline"),
        footer="You are receiving this because you have a Vectorae account.",
        opt_out_url=account_mail.opt_out_link(user.id) if user else "(personal link)")


def list_all(db: Session) -> list[dict]:
    sent = dict(db.execute(
        select(ProductUpdateDelivery.update_id, func.count())
        .where(ProductUpdateDelivery.sent_at.is_not(None))
        .group_by(ProductUpdateDelivery.update_id)).all())
    rows = db.execute(select(ProductUpdate).order_by(
        ProductUpdate.created_at.desc()).limit(100)).scalars()
    return [out(row, sent.get(row.id, 0)) for row in rows]


def out(row: ProductUpdate, sent: int = 0) -> dict:
    return {"id": str(row.id), "title": row.title, "changed_on": row.changed_on.isoformat(),
            "published_at": row.published_at.isoformat() if row.published_at else None,
            "sent": sent, "preview": render(row, None)[2]}


def publish(db: Session, update_id: uuid.UUID) -> bool | None:
    """True = published now, False = it already was, None = no such update."""
    changed = db.execute(update(ProductUpdate)
                         .where(ProductUpdate.id == update_id,
                                ProductUpdate.published_at.is_(None))
                         .values(published_at=_now())
                         .execution_options(synchronize_session=False)).rowcount == 1
    db.commit()
    if changed:
        return True
    return False if db.get(ProductUpdate, update_id) is not None else None


def delete_draft(db: Session, update_id: uuid.UUID) -> bool:
    row = db.execute(select(ProductUpdate).where(
        ProductUpdate.id == update_id, ProductUpdate.published_at.is_(None))).scalar_one_or_none()
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True


def audience_size(db: Session) -> int:
    return db.execute(select(func.count()).select_from(User)
                      .where(*account_mail.eligible_clauses())).scalar_one()


def _take(db: Session, item: ProductUpdate, user_id: uuid.UUID, now: datetime) -> bool:
    """Claim one recipient: a new row, or a failed one whose wait is over."""
    db.add(ProductUpdateDelivery(update_id=item.id, user_id=user_id, attempts=1,
                                 attempted_at=now))
    try:
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
    D = ProductUpdateDelivery
    taken = db.execute(
        update(D).where(D.update_id == item.id, D.user_id == user_id, D.sent_at.is_(None),
                        D.attempts < MAX_ATTEMPTS, D.attempted_at <= now - RETRY_AFTER)
        .values(attempts=D.attempts + 1, attempted_at=now)
        .execution_options(synchronize_session=False)).rowcount == 1
    db.commit()
    return taken


def deliver(db: Session, *, now: datetime | None = None, limit: int = BATCH) -> dict:
    """Send up to `limit` pending emails. Accounts created after an update was
    published are not told about it. An address that fails is tried
    MAX_ATTEMPTS times and never holds up the others. `more` = run again."""
    now, D = now or _now(), ProductUpdateDelivery
    counts = {"sent": 0, "failed": 0, "more": False}
    items = db.execute(select(ProductUpdate).where(
        ProductUpdate.published_at >= now - DELIVERY_WINDOW)
        .order_by(ProductUpdate.published_at.asc())).scalars().all()
    for item in items:
        done = exists().where(D.update_id == item.id, D.user_id == User.id, and_(
            D.sent_at.is_not(None) | (D.attempts >= MAX_ATTEMPTS)
            | (D.attempted_at > now - RETRY_AFTER)))
        room = limit - counts["sent"] - counts["failed"]
        ids = db.execute(
            select(User.id).where(*account_mail.eligible_clauses(),
                                  User.created_at <= item.published_at, ~done)
            .order_by(User.created_at.asc(), User.id.asc()).limit(room + 1)).scalars().all()
        if len(ids) > room:
            counts["more"], ids = True, ids[:room]
        for user_id in ids:
            if not _take(db, item, user_id, now):
                continue
            user = db.get(User, user_id)
            try:
                subject, html, text = render(item, user)
                send_email(to=user.email, subject=subject, html=html, text=text)
            except EmailSendError:
                counts["failed"] += 1
                continue
            db.execute(update(D).where(D.update_id == item.id, D.user_id == user_id)
                       .values(sent_at=now).execution_options(synchronize_session=False))
            db.commit()
            counts["sent"] += 1
        if counts["more"]:
            break
    logger.info("product_updates_delivered", **counts)
    return counts
