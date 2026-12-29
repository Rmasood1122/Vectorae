"""Overdue emails: which they are, and giving them a new time.

Spec: docs/features/overdue-reschedule.md.

"Overdue" is send_queue_state's word and its SQL (`overdue_select`), so this
list and the Overdue numbers on the other screens cannot differ.

Rescheduling changes when a message is tried, and nothing else. It sends
nothing, approves nothing and removes no check: at the new time the send path
runs every one again (R-L1), and may move the message once more, for example
into the person's sending hours.

Every query is for one account (R-C4). An id that is another account's, or not
overdue any more, is counted as skipped and never named.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import DateTime, case, func, insert, literal, select, update
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import ComplianceAuditLog, Lead, Message, Product, Sequence, Strategy
from app.services import send_queue_state
from app.services import why_reasons as why

logger = get_logger("services.overdue_messages")

__all__ = ["OverdueError", "list_overdue", "reschedule"]

MAX_PER_CALL = 500
MAX_AHEAD = timedelta(days=90)
PAST_GRACE = timedelta(minutes=1)       # the time a person needs to press the button

#: compliance_audit_log.decision, at most 30 characters (M-100).
AUDIT_RESCHEDULED = "overdue_rescheduled"


class OverdueError(Exception):
    """`status` and `code` are what a route should answer with."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def list_overdue(db: Session, user_id: uuid.UUID, *, strategy_id: uuid.UUID | None = None,
                 limit: int = 50, offset: int = 0, now: datetime | None = None) -> dict:
    """One page of this account's overdue messages, the longest waiting first."""
    now = now or datetime.now(timezone.utc)
    _require_strategy(db, user_id, strategy_id)
    rows = db.execute(
        send_queue_state.overdue_select(
            db, user_id, now, Message.id, Message.lead_id, Lead.full_name, Lead.email,
            Lead.company, Strategy.id, Product.name, Sequence.id, Sequence.name,
            Message.channel, Message.step_no, Message.subject, Message.scheduled_at,
            strategy_id=strategy_id)
        .order_by(Message.scheduled_at, Message.id).limit(limit).offset(offset)).all()
    items = [{
        "message_id": str(message_id), "lead_id": str(lead_id), "lead_name": lead_name,
        "lead_email": lead_email, "company": company, "strategy_id": str(strategy),
        # What people know a strategy by: its product (run_notice.strategy_name).
        "strategy_name": product_name, "sequence_id": str(sequence_id),
        "sequence_name": sequence_name, "channel": channel.value, "step_no": step_no,
        "subject": subject, "scheduled_at": _aware(scheduled_at).isoformat(),
    } for (message_id, lead_id, lead_name, lead_email, company, strategy, product_name,
           sequence_id, sequence_name, channel, step_no, subject, scheduled_at) in rows]
    return {"items": items, "total": _count(db, user_id, strategy_id, now),
            "limit": limit, "offset": offset,
            "next_sweep_at": send_queue_state.next_sweep(now).isoformat()}


def reschedule(db: Session, user_id: uuid.UUID, *, start_at: datetime,
               message_ids: list[uuid.UUID] | None = None, all_overdue: bool = False,
               strategy_id: uuid.UUID | None = None, spacing_minutes: int = 2,
               actor_id: uuid.UUID | None = None, now: datetime | None = None) -> dict:
    """Give overdue messages new times: the longest waiting at `start_at`, each
    next one `spacing_minutes` later. At most MAX_PER_CALL in one call."""
    now = now or datetime.now(timezone.utc)
    if (message_ids is not None) == all_overdue:
        raise OverdueError(422, "reschedule_selection_invalid",
                           "Send exactly one of message_ids and all_overdue.")
    start_at = _valid_start(start_at, now)
    _require_strategy(db, user_id, strategy_id)

    chosen = send_queue_state.overdue_select(
        db, user_id, now, Message.id, Message.lead_id, Message.channel, Message.scheduled_at,
        Message.error, strategy_id=strategy_id)
    wanted = None if message_ids is None else set(message_ids)
    if wanted is not None:
        chosen = chosen.where(Message.id.in_(wanted))
    rows = db.execute(chosen.order_by(Message.scheduled_at, Message.id)
                      .limit(MAX_PER_CALL)).all()

    slots = {row.id: start_at + i * timedelta(minutes=spacing_minutes)
             for i, row in enumerate(rows)}
    if slots and max(slots.values()) > now + MAX_AHEAD:
        raise _too_far()
    moved = _move(db, rows, slots, now)
    _record(db, user_id, actor_id or user_id, [row for row in rows if row.id in moved], slots)
    db.commit()

    times = [slots[message_id] for message_id in moved]
    asked = len(rows) if wanted is None else len(wanted)
    result = {"rescheduled": len(moved), "skipped": asked - len(moved),
              "remaining": _count(db, user_id, strategy_id, now),
              "first_at": min(times).isoformat() if times else None,
              "last_at": max(times).isoformat() if times else None}
    logger.info("overdue_rescheduled", user_id=str(user_id), rescheduled=result["rescheduled"],
                skipped=result["skipped"], remaining=result["remaining"])
    return result


def _move(db: Session, rows, slots: dict[uuid.UUID, datetime], now: datetime) -> set[uuid.UUID]:
    """Write the new times in one statement; the ids that moved. The WHERE
    clause decides, not the read before it: a message the worker has claimed or
    put off meanwhile is left alone. Does not commit."""
    if not rows:
        return set()
    # The reasons that mean "a person must act" are about the try that is over.
    # Left on a message with a later time they would show it as held; the next
    # try writes the reason again when it still applies. Every other text stays:
    # a mailbox's failures are counted from it (custom_smtp_service).
    over = [row.id for row in rows
            if why.message_reason(row.error, "scheduled") in send_queue_state.HELD_REASONS]
    values = {"scheduled_at": case(
        *[(Message.id == message_id, literal(slot, DateTime(timezone=True)))
          for message_id, slot in slots.items()], else_=Message.scheduled_at)}
    if over:
        values["error"] = case((Message.id.in_(over), None), else_=Message.error)
    return set(db.execute(
        update(Message)
        .where(Message.id.in_(list(slots)), send_queue_state.still_overdue(now))
        .values(**values).returning(Message.id)
        .execution_options(synchronize_session=False)).scalars())


def _record(db: Session, user_id: uuid.UUID, actor_id: uuid.UUID, rows,
            slots: dict[uuid.UUID, datetime]) -> None:
    """One audit row for each message. No user_id on the row, as in
    interrupted_sends.back_off: the audit panel counts an account's rows as
    sends refused by a rule, and this is not one."""
    if rows:
        db.execute(insert(ComplianceAuditLog), [{
            "user_id": None, "lead_id": row.lead_id, "message_id": row.id,
            "channel": row.channel.value, "decision": AUDIT_RESCHEDULED,
            "checks_json": {"account_id": str(user_id), "actor_id": str(actor_id),
                            "from": _aware(row.scheduled_at).isoformat(),
                            "to": slots[row.id].isoformat()}} for row in rows])


def _count(db: Session, user_id: uuid.UUID, strategy_id, now: datetime) -> int:
    return db.execute(send_queue_state.overdue_select(
        db, user_id, now, func.count(Message.id), strategy_id=strategy_id)).scalar_one()


def _require_strategy(db: Session, user_id: uuid.UUID, strategy_id: uuid.UUID | None) -> None:
    if strategy_id is not None and db.execute(
            select(Strategy.id).join(Product, Product.id == Strategy.product_id)
            .where(Strategy.id == strategy_id, Product.user_id == user_id)
            ).scalar_one_or_none() is None:
        raise OverdueError(404, "strategy_not_found", "Strategy not found.")


def _valid_start(start_at: datetime, now: datetime) -> datetime:
    """The start in UTC. Compared first: converting a date at the edge of the
    calendar overflows."""
    if start_at.utcoffset() is None:
        raise OverdueError(422, "reschedule_time_invalid",
                           "The start time needs a UTC offset, such as 2027-01-04T09:00:00+00:00.")
    if start_at < now - PAST_GRACE:
        raise OverdueError(422, "reschedule_time_invalid",
                           "The start time is in the past. Choose a later one.")
    if start_at > now + MAX_AHEAD:
        raise _too_far()
    return start_at.astimezone(timezone.utc)


def _too_far() -> OverdueError:
    return OverdueError(422, "reschedule_time_invalid",
                        f"Emails can be moved at most {MAX_AHEAD.days} days ahead. Choose an "
                        "earlier start or a smaller gap.")


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
