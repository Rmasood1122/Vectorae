"""Delivery notices: the owner's own explanation for emails that did not arrive.

Exchange can accept an email and refuse it later, so a blocked mailbox leaves
dozens of emails marked `sent` and a handful marked `bounced`. The owner knows
what happened; this lets them say it once, for all of those emails together.

REPORTING ONLY. A notice writes to delivery_notices and delivery_notice_messages
and nothing else: message status, the bounce-rate safety pause, leads, outcomes
and the suppression list are never read from it or changed by it.

One email belongs to at most one notice (a unique constraint), so it is counted
once. Every query is filtered by the owner (R-C4); no address is logged.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import Select, and_, delete, false, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import (
    ChannelType,
    CustomSmtpAccount,
    DeliveryNotice,
    DeliveryNoticeMessage,
    GmailAccount,
    Lead,
    Message,
    MessageStatus,
    Microsoft365Account,
    Product,
    Strategy,
)

logger = get_logger("services.delivery_notices")

TITLE_MAX, NOTE_MAX = 120, 2000
CAUSES = ("sender_blocked", "wrong_address", "provider_limit", "content_blocked", "other")
STATUSES = ("sent", "bounced", "rejected_downstream", "failed")
MAX_MESSAGE_IDS = 500
#: One notice explains one event; more than this is a mistake in the filter.
MAX_SELECTED = 10_000
MAX_NOTICES = 200
SAMPLE = 10
MAX_PAGE = 100
_CHUNK = 500

SMTP_PREFIX, MS365_PREFIX = "smtp:", "ms365:"
_MICROSOFT = ("microsoft 365 microsoft365 office365 outlook smtp.office365.com "
              "outlook.office365.com graph.microsoft.com")
_GOOGLE = "gmail google smtp.gmail.com gmail.googleapis.com"


class NoticeError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _not_found() -> NoticeError:
    return NoticeError(404, "delivery_notice_not_found", "No such notice.")


# --------------------------------------------------------------------------
# Which mailbox an email left from
# --------------------------------------------------------------------------


class Mailboxes:
    """This owner's mailboxes, past and present, by `messages.sender_ref`.

    `smtp:<id>`: the row outlives a removal, so its address and host are known
    for ever. `ms365:<id>` and a bare id (Gmail): the row is deleted when the
    owner disconnects, so an old email can only be labelled with its kind.
    """

    def __init__(self, db: Session, user_id: uuid.UUID) -> None:
        self._known: dict[str, dict] = {}
        for row in db.execute(select(
                CustomSmtpAccount.id, CustomSmtpAccount.email_address,
                CustomSmtpAccount.smtp_host, CustomSmtpAccount.removed_at)
                .where(CustomSmtpAccount.user_id == user_id)):
            self._add(f"{SMTP_PREFIX}{row.id}", "smtp", row.email_address, row.smtp_host,
                      "removed" if row.removed_at else "connected")
        for row in db.execute(select(
                Microsoft365Account.id, Microsoft365Account.email_address)
                .where(Microsoft365Account.user_id == user_id)):
            self._add(f"{MS365_PREFIX}{row.id}", "microsoft365", row.email_address,
                      "graph.microsoft.com", "connected")
        for row in db.execute(select(GmailAccount.id, GmailAccount.email_address)
                              .where(GmailAccount.user_id == user_id)):
            self._add(str(row.id), "gmail", row.email_address, "gmail.googleapis.com",
                      "connected")

    def _add(self, ref: str, kind: str, address: str | None, host: str | None,
             state: str) -> None:
        name = address or {"microsoft365": "Microsoft 365 mailbox",
                           "gmail": "Gmail mailbox"}.get(kind, "Mailbox")
        self._known[ref] = {
            "label": f"{name} (removed)" if state == "removed" else name,
            "kind": kind, "address": address, "host": host, "state": state}

    def describe(self, ref: str | None) -> dict:
        if ref in self._known:
            return dict(self._known[ref])
        kind, label, host = "unknown", "Mailbox not recorded", None
        if ref and ref.startswith(MS365_PREFIX):
            kind, host = "microsoft365", "graph.microsoft.com"
            label = "Microsoft 365 mailbox (disconnected, address not kept)"
        elif ref and ref.startswith(SMTP_PREFIX):
            kind, label = "smtp", "Deleted mailbox (address not kept)"
        elif ref:
            kind, host = "gmail", "gmail.googleapis.com"
            label = "Gmail mailbox (disconnected, address not kept)"
        return {"label": label, "kind": kind, "address": None, "host": host,
                "state": "disconnected" if ref else "unknown"}

    def _haystack(self, box: dict) -> str:
        host = (box["host"] or "").lower()
        if box["kind"] == "microsoft365" or "office365" in host or "outlook" in host:
            return f"{host} {_MICROSOFT}"
        if box["kind"] == "gmail" or "gmail" in host or "google" in host:
            return f"{host} {_GOOGLE}"
        return host

    def matching(self, *, host: str | None, domain: str | None):
        """A condition on Message.sender_ref for the mailboxes that fit both."""
        host, domain = (host or "").strip().lower(), (domain or "").strip().lower().lstrip("@")
        refs = [ref for ref, box in self._known.items()
                if (not host or host in self._haystack(box))
                and (not domain or (box["address"] or "").lower().rpartition("@")[2] == domain)]
        tests = [Message.sender_ref.in_(refs)] if refs else []
        if host and not domain:
            # A disconnected mailbox left no address or host, only its kind.
            if host in _MICROSOFT:
                tests.append(Message.sender_ref.startswith(MS365_PREFIX, autoescape=True))
            if host in _GOOGLE:
                tests.append(and_(Message.sender_ref.isnot(None),
                                  ~Message.sender_ref.contains(":", autoescape=True)))
        return or_(*tests) if tests else false()


# --------------------------------------------------------------------------
# Selecting emails
# --------------------------------------------------------------------------


def _sent_at():
    return func.coalesce(Message.sent_at, Message.updated_at)


def _emails(user_id: uuid.UUID, *columns) -> Select:
    """This owner's emails, whatever their state."""
    return (select(*columns).select_from(Message)
            .join(Lead, Lead.id == Message.lead_id)
            .join(Strategy, Strategy.id == Lead.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .where(Product.user_id == user_id, Message.channel == ChannelType.EMAIL))


def _moment(value: str, zone: ZoneInfo, *, end: bool) -> tuple[datetime, bool]:
    """(instant in UTC, whether it is exclusive). A bare date is the account's
    own whole day, so `sent_to` includes that day."""
    text = value.strip()
    if len(text) == 10:
        day = date.fromisoformat(text) + timedelta(days=1 if end else 0)
        return datetime.combine(day, time.min, zone).astimezone(timezone.utc), end
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone)
    return moment.astimezone(timezone.utc), False


def _conditions(db: Session, user_id: uuid.UUID, boxes: Mailboxes, *,
                host: str | None = None, domain: str | None = None,
                sent_from: str | None = None, sent_to: str | None = None,
                statuses: list[str] | None = None) -> list:
    from app.services import daily_send_approval  # noqa: PLC0415

    found = [Message.status.in_([MessageStatus(s) for s in statuses or STATUSES])]
    if (host or "").strip() or (domain or "").strip():
        found.append(boxes.matching(host=host, domain=domain))
    if sent_from or sent_to:
        zone = ZoneInfo(daily_send_approval.account_timezone(db, user_id)[0])
        try:
            start = _moment(sent_from, zone, end=False)[0] if sent_from else None
            stop, exclusive = _moment(sent_to, zone, end=True) if sent_to else (None, False)
        except (ValueError, OverflowError):
            raise NoticeError(422, "delivery_notice_selection_invalid",
                              "Dates must look like 2026-12-01 or 2026-12-01T09:00:00Z."
                              ) from None
        if start and stop and start > stop:
            raise NoticeError(422, "delivery_notice_selection_invalid",
                              "The start date is after the end date.")
        if start:
            found.append(_sent_at() >= start)
        if stop:
            found.append(_sent_at() < stop if exclusive else _sent_at() <= stop)
    return found


_ROW = (Message.id, Message.lead_id, Message.subject, Message.status, Message.sender_ref,
        _sent_at().label("happened"), Lead.full_name, Lead.company, Lead.email,
        DeliveryNoticeMessage.notice_id)


def _page(db: Session, user_id: uuid.UUID, boxes: Mailboxes, conditions: list,
          limit: int, offset: int = 0) -> list[dict]:
    rows = db.execute(
        _emails(user_id, *_ROW)
        .outerjoin(DeliveryNoticeMessage, DeliveryNoticeMessage.message_id == Message.id)
        .where(*conditions).order_by(_sent_at().desc(), Message.id)
        .limit(limit).offset(offset)).all()
    out = []
    for row in rows:
        when = row.happened
        if when is not None and when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        out.append({"message_id": str(row.id), "lead_id": str(row.lead_id),
                    "name": row.full_name, "company": row.company, "email": row.email,
                    "subject": row.subject, "status": row.status.value,
                    "when": when.isoformat() if when else None,
                    "mailbox": boxes.describe(row.sender_ref),
                    "notice_id": str(row.notice_id) if row.notice_id else None})
    return out


def candidates(db: Session, user_id: uuid.UUID, *, limit: int, offset: int, **filters) -> dict:
    boxes = Mailboxes(db, user_id)
    conditions = _conditions(db, user_id, boxes, **filters)
    total = db.execute(_emails(user_id, func.count(Message.id)).where(*conditions)).scalar_one()
    return {"total": total, "limit": limit, "offset": offset,
            "items": _page(db, user_id, boxes, conditions, limit, offset)}


def _chosen(db: Session, user_id: uuid.UUID, ids: list[uuid.UUID]) -> list:
    """The condition for a hand-picked list, or a refusal naming no id."""
    found = dict(db.execute(_emails(user_id, Message.id, Message.status)
                            .where(Message.id.in_(ids))).all())
    if len(found) != len(set(ids)):
        raise NoticeError(404, "delivery_notice_message_not_found",
                          "One or more of these emails do not exist.")
    if any(status.value not in STATUSES for status in found.values()):
        raise NoticeError(422, "delivery_notice_selection_invalid",
                          "Only emails that were sent, came back, were refused or failed can "
                          "be explained. One of these is still waiting or was cancelled.")
    return [Message.id.in_(ids)]


_UNCOVERED = DeliveryNoticeMessage.message_id.is_(None)


def _new_ids(db: Session, user_id: uuid.UUID, conditions: list) -> list[uuid.UUID]:
    return list(db.execute(
        _emails(user_id, Message.id)
        .outerjoin(DeliveryNoticeMessage, DeliveryNoticeMessage.message_id == Message.id)
        .where(*conditions, _UNCOVERED).order_by(Message.id)).scalars())


# --------------------------------------------------------------------------
# Creating, reading, changing
# --------------------------------------------------------------------------


def _out(notice: DeliveryNotice, count: int) -> dict:
    def iso(value: datetime) -> str:
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()

    return {"id": str(notice.id), "title": notice.title, "note": notice.note,
            "cause": notice.cause, "count": count, "created_at": iso(notice.created_at),
            "updated_at": iso(notice.updated_at)}


def _summary(new: int, covered: int, dry_run: bool) -> str:
    def emails(n: int) -> str:
        return f"{n} email" if n == 1 else f"{n} emails"

    if not new and not covered:
        return "No emails match, so nothing was added."
    already = ""
    if covered:
        already = f" {emails(covered)} {'is' if covered == 1 else 'are'} already in a notice."
    if not new:
        return f"Nothing was added.{already}"
    return (f"{emails(new)} would be added.{already}" if dry_run
            else f"{emails(new)} added.{already}")


def create(db: Session, user_id: uuid.UUID, *, title: str, note: str, cause: str,
           message_ids: list[uuid.UUID] | None, filters: dict | None, dry_run: bool) -> dict:
    boxes = Mailboxes(db, user_id)
    conditions = (_chosen(db, user_id, message_ids) if message_ids
                  else _conditions(db, user_id, boxes, **(filters or {})))
    matched = db.execute(
        _emails(user_id, func.count(Message.id)).where(*conditions)).scalar_one()
    if matched > MAX_SELECTED:
        raise NoticeError(422, "delivery_notice_selection_invalid",
                          f"This selects {matched:,} emails; one notice covers at most "
                          f"{MAX_SELECTED:,}. Use a shorter date range.")
    sample = _page(db, user_id, boxes, [*conditions, _UNCOVERED], SAMPLE)
    notice, new = None, 0
    if dry_run:
        new = len(_new_ids(db, user_id, conditions))
    else:
        notice, new = _save(db, user_id, conditions, title=title, note=note, cause=cause)
    return {"dry_run": dry_run, "count": new, "matched": matched,
            "already_covered": matched - new, "message": _summary(new, matched - new, dry_run),
            "sample": sample, "notice": _out(notice, new) if notice is not None else None}


def _save(db: Session, user_id: uuid.UUID, conditions: list,
          **fields) -> tuple[DeliveryNotice | None, int]:
    held = db.execute(select(func.count(DeliveryNotice.id)).where(
        DeliveryNotice.user_id == user_id)).scalar_one()
    if held >= MAX_NOTICES:
        raise NoticeError(409, "delivery_notice_limit",
                          f"An account can keep {MAX_NOTICES} notices. Delete an old one first.")
    for _attempt in range(3):
        ids = _new_ids(db, user_id, conditions)
        if not ids:
            return None, 0
        try:
            with db.begin_nested():
                notice = DeliveryNotice(user_id=user_id, **fields)
                db.add(notice)
                db.flush()
                for start in range(0, len(ids), _CHUNK):
                    db.execute(DeliveryNoticeMessage.__table__.insert(), [
                        {"id": uuid.uuid4(), "notice_id": notice.id, "message_id": message_id}
                        for message_id in ids[start:start + _CHUNK]])
        except IntegrityError:
            # Another notice took one of these emails first. Look again.
            continue
        db.commit()
        db.refresh(notice)
        logger.info("delivery_notice_created", notice_id=str(notice.id), count=len(ids),
                    cause=notice.cause)
        return notice, len(ids)
    raise NoticeError(409, "delivery_notice_conflict",
                      "Another notice is being saved for the same emails. Try again.")


def _owned(db: Session, user_id: uuid.UUID, notice_id: uuid.UUID) -> DeliveryNotice:
    notice = db.execute(select(DeliveryNotice).where(
        DeliveryNotice.id == notice_id, DeliveryNotice.user_id == user_id)).scalar_one_or_none()
    if notice is None:
        raise _not_found()
    return notice


def require(db: Session, user_id: uuid.UUID, notice_id: uuid.UUID) -> None:
    """Raise the 404 unless this notice is the owner's."""
    _owned(db, user_id, notice_id)


def _count(db: Session, notice_id: uuid.UUID) -> int:
    return db.execute(select(func.count(DeliveryNoticeMessage.id)).where(
        DeliveryNoticeMessage.notice_id == notice_id)).scalar_one()


def listing(db: Session, user_id: uuid.UUID, *, limit: int, offset: int) -> dict:
    total = db.execute(select(func.count(DeliveryNotice.id)).where(
        DeliveryNotice.user_id == user_id)).scalar_one()
    counts = (select(DeliveryNoticeMessage.notice_id, func.count().label("n"))
              .group_by(DeliveryNoticeMessage.notice_id).subquery())
    rows = db.execute(
        select(DeliveryNotice, func.coalesce(counts.c.n, 0))
        .outerjoin(counts, counts.c.notice_id == DeliveryNotice.id)
        .where(DeliveryNotice.user_id == user_id)
        .order_by(DeliveryNotice.created_at.desc(), DeliveryNotice.id)
        .limit(limit).offset(offset)).all()
    return {"total": total, "limit": limit, "offset": offset,
            "items": [_out(notice, count) for notice, count in rows]}


def update(db: Session, user_id: uuid.UUID, notice_id: uuid.UUID, changes: dict) -> dict:
    notice = _owned(db, user_id, notice_id)
    for name, value in changes.items():
        setattr(notice, name, value)
    db.commit()
    db.refresh(notice)
    return _out(notice, _count(db, notice.id))


def remove(db: Session, user_id: uuid.UUID, notice_id: uuid.UUID) -> dict:
    """Delete the explanation. Its emails go back to being counted as they are."""
    notice = _owned(db, user_id, notice_id)
    released = db.execute(delete(DeliveryNoticeMessage).where(
        DeliveryNoticeMessage.notice_id == notice.id)).rowcount
    db.delete(notice)
    db.commit()
    return {"deleted": True, "released": released}


def release(db: Session, user_id: uuid.UUID, notice_id: uuid.UUID,
            message_id: uuid.UUID) -> dict:
    """Take one email out of a notice."""
    notice = _owned(db, user_id, notice_id)
    gone = db.execute(delete(DeliveryNoticeMessage).where(
        DeliveryNoticeMessage.notice_id == notice.id,
        DeliveryNoticeMessage.message_id == message_id)).rowcount
    if not gone:
        raise NoticeError(404, "delivery_notice_message_not_found",
                          "That email is not in this notice.")
    db.commit()
    return {"removed": True, "count": _count(db, notice.id)}
