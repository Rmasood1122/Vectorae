"""Emails that should have gone out and did not: the owner is told, once a day.

On 2026-12-28 about 900 emails had been due for up to five days. Sending rounds
ran, some mail went out, and nothing anywhere said that the rest was late.

"Overdue" is send_queue_state's word: due, in a running campaign, not waiting
for a person, and missed by more than two sending rounds. Mail of a paused
campaign or without today's approval is not overdue; its own notice exists.

At most one notice per owner in 24 hours, whatever the number of campaigns. The
time is kept in Redis (no column, no migration); when Redis cannot be reached,
this process remembers. Spec: docs/features/doctor-mail-health.md
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import redis_client
from app.core.logging import get_logger
from app.db.models import Lead, Message, MessageStatus, Product, Strategy
from app.services import send_queue_state, why_report
from app.services import why_reasons as why

logger = get_logger("services.queue_overdue")

KEY = "queue-overdue:told"
EVENT = "deliverability_warning"
LINK = "/analytics"
EVERY = timedelta(hours=24)

#: This process's copy, for when Redis is down: {user id: when told}.
_local: dict[uuid.UUID, datetime] = {}


def stamp(moment: datetime) -> str:
    return f"{moment:%Y-%m-%d %H:%M} UTC"


def _owners(db: Session, now: datetime) -> list[uuid.UUID]:
    """Accounts with late mail in a running campaign. A cheap first look;
    send_queue_state decides."""
    return list(db.execute(
        select(Product.user_id).distinct()
        .join(Strategy, Strategy.product_id == Product.id)
        .join(Lead, Lead.strategy_id == Strategy.id)
        .join(Message, Message.lead_id == Lead.id)
        .where(Message.status == MessageStatus.SCHEDULED,
               Message.scheduled_at < now - why_report.overdue_after(),
               Strategy.campaign_state == why.CAMPAIGN_ACTIVE)).scalars())


def _first_today(user_id: uuid.UUID, now: datetime) -> bool:
    try:
        return bool(redis_client.get_sync_redis().set(
            f"{KEY}:{user_id}", "1", nx=True, ex=int(EVERY.total_seconds())))
    except Exception:  # noqa: BLE001 -- Redis is down: what this process knows
        last = _local.get(user_id)
        if last is not None and now - last < EVERY:
            return False
        _local[user_id] = now
        return True


def tell_owners(db: Session, *, now: datetime | None = None) -> int:
    """Tell every owner whose mail is late. Returns how many were told now."""
    from app.workers import notification_tasks  # noqa: PLC0415

    now = now or datetime.now(timezone.utc)
    told = 0
    for user_id in _owners(db, now):
        queue = send_queue_state.merged({
            str(sid): send_queue_state.merged(channels)
            for sid, channels in send_queue_state.read(db, user_id, now).items()})
        if not queue.overdue or not _first_today(user_id, now):
            continue
        many = f"{queue.overdue} emails" if queue.overdue > 1 else "1 email"
        notification_tasks.enqueue_event(
            user_id, EVENT, title="Emails are late",
            body=(f"{many} should have gone out by now. The oldest has waited since "
                  f"{stamp(queue.oldest_overdue_at)}. Vectorae tries again at "
                  f"{stamp(send_queue_state.next_sweep(now))}. Open Analytics, Sending now, "
                  "to see which campaign they belong to."),
            deep_link=LINK, data={"overdue": queue.overdue}, webhook_payload=None)
        logger.warning("queue_overdue_notice", user_id=str(user_id), overdue=queue.overdue)
        told += 1
    return told
