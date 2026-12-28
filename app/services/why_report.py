"""GET /why: why emails came back or never left, and why leads are gone.

Five groups. In each, every item has exactly one reason, chosen by the rules in
app/services/why_reasons.py running as one SQL CASE. The counts and the item
list select from the SAME query, so a number always matches the list behind it.

What each group counts:

  bounced       emails that came back, except those a delivery notice explains.
                A bounce notice that could not be tied to one email still counts,
                once for its lead, with no message id.
  unsent        messages that ended without being sent (failed, cancelled,
                skipped, needs a template, refused by the receiving side), and
                messages stuck now: in the review queue, put off with a recorded
                reason, or more than OVERDUE_AFTER past their time. A message
                with a future time and no recorded problem is NOT unsent, even
                in a paused campaign: nothing has gone wrong with it yet.
  dropped       leads in the status `dropped`.
  unsubscribed  one item per lead that opted out, with how sure we are that a
                person asked.
  unsubscribe_attempts
                leads a program tried to unsubscribe and nobody else did.

The window is about when it happened: sent (or last changed) for a message, the
opt-out for an unsubscribe, the last change for a dropped lead, because no drop
time is stored. Messages stuck NOW are shown whatever the window.

Read-only and owner-filtered in every query (R-C4).
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import (
    ColumnElement,
    Select,
    Text,
    and_,
    case,
    cast,
    exists,
    extract,
    func,
    literal,
    null,
    or_,
    select,
    union_all,
)
from sqlalchemy.orm import Session, aliased

from app.config import settings
from app.core.logging import redact
from app.db.models import (
    ChannelType,
    DeliveryNotice,
    DeliveryNoticeMessage,
    EnrollmentStatus,
    InboundReply,
    Lead,
    LeadStatus,
    Message,
    MessageStatus,
    Outcome,
    OutcomeEvent,
    Product,
    Sequence,
    SequenceEnrollment,
    Strategy,
    UnsubscribeEvent,
)
from app.services import unsubscribe_events as events
from app.services import why_reasons as why

ALL = "all"
DEFAULT_DAYS = 30
MAX_DAYS = 365
MAX_PAGE = 100

#: A stuck `sending` row, and the least time a scheduled message may be late.
STUCK_AFTER = timedelta(hours=1)
#: An opt-out this soon after a send is probably a scanner opening every link.
SCANNER_SECONDS = 120
DETAIL_MAX = 300

#: States a delivery notice can explain. A message that is waiting again (it was
#: resent) counts as unsent, not as explained.
NOTICE_STATUSES = (MessageStatus.SENT, MessageStatus.BOUNCED,
                   MessageStatus.REJECTED_DOWNSTREAM, MessageStatus.FAILED)
_ENDED = (MessageStatus.FAILED, MessageStatus.CANCELLED, MessageStatus.SKIPPED,
          MessageStatus.NEEDS_TEMPLATE, MessageStatus.REJECTED_DOWNSTREAM)
_OPT_OUTS = (OutcomeEvent.UNSUBSCRIBED, OutcomeEvent.OPTED_OUT)
_HONOURED = (events.HUMAN, events.MAIL_APP, events.AUTOMATION_SUSPECTED, events.UNVERIFIED)

NO_REASON = "No reason was recorded."
NO_DROP_REASON = ("No reason was recorded. This is usually a lead that someone removed "
                  "by hand.")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\s]+")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def overdue_after() -> timedelta:
    """Two dispatch sweeps: one missed sweep is normal, two are not."""
    return max(STUCK_AFTER, timedelta(minutes=2 * settings.beat_sweep_minutes))


def clean(text: str | None) -> str | None:
    """Stored text made safe to show: one line, short, no email address."""
    line = _CONTROL.sub(" ", redact(text or "")).strip()
    if not line:
        return None
    return line if len(line) <= DETAIL_MAX else line[:DETAIL_MAX - 3].rstrip() + "..."


# --------------------------------------------------------------------------
# Rules -> SQL
# --------------------------------------------------------------------------


def _condition(rule: why.Rule, text: ColumnElement, status: ColumnElement | None):
    tests = [text.startswith(p, autoescape=True) for p in rule.prefixes]
    tests += [text == value for value in rule.exact]
    tests += [func.lower(text).contains(part.lower(), autoescape=True)
              for part in rule.contains]
    matched = or_(*tests)
    if rule.statuses:
        matched = and_(status.in_([MessageStatus(s) for s in rule.statuses]), matched)
    return matched


def _whens(rules, text, status=None) -> list:
    return [(_condition(rule, text, status), literal(rule.code)) for rule in rules]


def _message_time():
    return func.coalesce(Message.sent_at, Message.updated_at)


def _since(column, since: datetime | None) -> list:
    return [] if since is None else [column >= since]


def _covered():
    """This message is explained by a notice (needs no join)."""
    return and_(Message.status.in_(NOTICE_STATUSES), exists().where(
        DeliveryNoticeMessage.message_id == Message.id).correlate(Message))


def _no_message_id():
    return cast(null(), Message.id.type).label("message_id")


# --------------------------------------------------------------------------
# One query per group: message_id, lead_id, subject, happened, code, detail
# --------------------------------------------------------------------------


def _owned(query: Select, user_id: uuid.UUID) -> Select:
    """`query` selects from messages or leads; keep only this owner's rows."""
    return (query.join(Strategy, Strategy.id == Lead.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .where(Product.user_id == user_id))


def _unsent(user_id: uuid.UUID, since: datetime | None, now: datetime):
    stopped = literal(why.STOP_PREFIXES[0]).concat(
        func.coalesce(SequenceEnrollment.stop_reason, ""))
    text = case((Message.error == why.STOPPED_TEXT, stopped),
                else_=func.coalesce(Message.error, ""))
    scheduled = Message.status == MessageStatus.SCHEDULED
    due = func.coalesce(Message.scheduled_at, Message.created_at)
    waiting = or_(
        Message.status == MessageStatus.AWAITING_REVIEW,
        and_(scheduled, or_(func.coalesce(Message.error, "") != "",
                            due < now - overdue_after())),
        and_(Message.status == MessageStatus.SENDING, Message.updated_at < now - STUCK_AFTER))
    ended = and_(Message.status.in_(_ENDED), *_since(_message_time(), since))
    campaign_off = and_(scheduled, Strategy.campaign_state != why.CAMPAIGN_ACTIVE)
    code = case(
        (Message.status == MessageStatus.REJECTED_DOWNSTREAM, "receiver_refused_sender"),
        (Message.status == MessageStatus.AWAITING_REVIEW, "awaiting_review"),
        (Message.status == MessageStatus.SENDING, "send_interrupted"),
        # A pause is what holds a waiting message, whatever an earlier try left.
        (and_(campaign_off, Strategy.campaign_pause_reason == why.AUDIT_PAUSE_REASON),
         "campaign_paused_audit"),
        *[(and_(scheduled, Strategy.campaign_state == state), literal(value))
          for state, value in why.CAMPAIGN_STATES.items()],
        (campaign_off, "campaign_paused_other"),
        *[(and_(scheduled, Sequence.status == state), literal(value))
          for state, value in why.SEQUENCE_STATES.items()],
        (and_(scheduled, SequenceEnrollment.status == EnrollmentStatus.PAUSED), "lead_paused"),
        *_whens(why.MESSAGE_RULES, text, Message.status),
        (and_(scheduled, text == ""), "overdue"),
        else_=why.OTHER)
    query = (
        select(Message.id.label("message_id"), Message.lead_id.label("lead_id"),
               Message.subject.label("subject"),
               case((Message.status.in_(_ENDED), _message_time()), else_=due).label("happened"),
               code.label("code"),
               case((campaign_off, func.coalesce(Strategy.campaign_pause_reason, "")),
                    else_=text).label("detail"))
        .select_from(Message)
        .join(Lead, Lead.id == Message.lead_id)
        .join(Sequence, Sequence.id == Message.sequence_id)
        .outerjoin(SequenceEnrollment, and_(
            SequenceEnrollment.sequence_id == Message.sequence_id,
            SequenceEnrollment.lead_id == Message.lead_id))
        .where(or_(waiting, ended), ~_covered()))
    return _owned(query, user_id)


def _notice_text(lead_id, message_id=None):
    """The newest bounce notice we received about this lead (and email)."""
    query = select(InboundReply.body).where(InboundReply.lead_id == lead_id,
                                            InboundReply.classification == "bounce")
    exact_first = []
    if message_id is not None:
        query = query.where(or_(InboundReply.message_id == message_id,
                                InboundReply.message_id.is_(None)))
        exact_first = [case((InboundReply.message_id.is_(None), 1), else_=0)]
    return (query.order_by(*exact_first, InboundReply.received_at.desc(), InboundReply.id)
            .limit(1))


def _bounced(user_id: uuid.UUID, since: datetime | None, now: datetime):
    def code(text, whatsapp):
        return case((whatsapp, "bounce_whatsapp"), *_whens(why.BOUNCE_RULES, text),
                    else_="bounce_unspecified")

    text = func.coalesce(
        _notice_text(Message.lead_id, Message.id).correlate(Message).scalar_subquery(),
        Message.error, "")
    emails = _owned(
        select(Message.id.label("message_id"), Message.lead_id.label("lead_id"),
               Message.subject.label("subject"), _message_time().label("happened"),
               code(text, Message.channel == ChannelType.WHATSAPP).label("code"),
               text.label("detail"))
        .select_from(Message).join(Lead, Lead.id == Message.lead_id)
        .where(Message.status == MessageStatus.BOUNCED, ~_covered(),
               *_since(_message_time(), since)), user_id)

    # A notice that named the person and not the email: the email still says
    # `sent`, and only the lead's outcome knows it came back. It is about the last
    # email that went out before it, so it is left out only when THAT one is
    # already counted or explained; an older one says nothing about it.
    later = aliased(Message)

    def went_out(row):
        return and_(row.lead_id == Outcome.lead_id, row.status.in_(NOTICE_STATUSES),
                    func.coalesce(row.sent_at, row.created_at) <= Outcome.ts)

    known = exists().where(
        went_out(Message), or_(Message.status == MessageStatus.BOUNCED, _covered()),
        ~exists().where(
            went_out(later),
            func.coalesce(later.sent_at, later.created_at)
            > func.coalesce(Message.sent_at, Message.created_at)
        ).correlate(Outcome, Message)).correlate(Outcome)
    loose = (
        select(Outcome.lead_id.label("lead_id"), func.min(Outcome.ts).label("ts"),
               func.max(case((Outcome.channel == "whatsapp", 1), else_=0)).label("whatsapp"))
        .where(Outcome.event == OutcomeEvent.BOUNCED, Outcome.message_id.is_(None),
               Outcome.lead_id.in_(_owned(select(Lead.id), user_id)), ~known,
               *_since(Outcome.ts, since))
        .group_by(Outcome.lead_id).subquery())
    lead_text = func.coalesce(
        _notice_text(loose.c.lead_id).correlate(loose).scalar_subquery(), "")
    leads = select(_no_message_id(), loose.c.lead_id, cast(null(), Message.subject.type),
                   loose.c.ts, code(lead_text, loose.c.whatsapp == 1), lead_text)
    return union_all(emails, leads)


def _dropped(user_id: uuid.UUID, since: datetime | None, now: datetime):
    stored = func.coalesce(Lead.enrichment_json["dropped_reason"].as_string(), "")
    check = Lead.enrichment_json[("verification", "status")].as_string()

    def stop(prefix: str):
        return exists().where(
            SequenceEnrollment.lead_id == Lead.id,
            SequenceEnrollment.stop_reason.startswith(prefix, autoescape=True)).correlate(Lead)

    code = case(
        (Lead.enrichment_json["gdpr_deleted"].as_boolean().is_(True), "dropped_erased"),
        *[(stored == reason, literal(value)) for reason, value in why.DROP_REASONS.items()],
        (stored != "", why.OTHER),
        (exists().where(Outcome.lead_id == Lead.id,
                        Outcome.event == OutcomeEvent.BOUNCED).correlate(Lead),
         "dropped_bounced"),
        (stop("lead_removed_do_not_call"), "dropped_do_not_call"),
        (stop("lead_removed"), "dropped_by_you"),
        (check.in_(("undeliverable", "invalid")), "dropped_undeliverable"),
        else_=why.OTHER)
    return _owned(
        select(_no_message_id(), Lead.id.label("lead_id"),
               cast(null(), Message.subject.type).label("subject"),
               Lead.updated_at.label("happened"), code.label("code"), stored.label("detail"))
        .where(Lead.status == LeadStatus.DROPPED, *_since(Lead.updated_at, since)), user_id)


def _flag(condition):
    return func.max(case((condition, 1), else_=0))


def _opt_outs(user_id: uuid.UUID):
    """One row per owned lead with an opt-out on record."""
    source = func.coalesce(Outcome.meta_json["source"].as_string(), "")
    soon = exists().where(
        Message.lead_id == Outcome.lead_id, Message.channel == ChannelType.EMAIL,
        Message.sent_at.isnot(None), Message.sent_at <= Outcome.ts,
        extract("epoch", Outcome.ts) - extract("epoch", Message.sent_at)
        <= SCANNER_SECONDS).correlate(Outcome)
    rows = (select(Outcome.lead_id.label("lead_id"), Outcome.ts.label("ts"),
                   source.label("source"), case((soon, 1), else_=0).label("soon"))
            .where(Outcome.event.in_(_OPT_OUTS),
                   Outcome.lead_id.in_(_owned(select(Lead.id), user_id))).subquery())
    link = rows.c.source.in_((why.LINK_SOURCE, ""))
    return (select(rows.c.lead_id, func.min(rows.c.ts).label("ts"),
                   func.max(rows.c.source).label("source"),
                   _flag(rows.c.source.in_(why.REPLY_SOURCES)).label("reply"),
                   _flag(rows.c.source.in_(why.CALL_SOURCES)).label("call"),
                   _flag(rows.c.source.in_(why.MANUAL_SOURCES)).label("manual"),
                   _flag(link).label("link"),
                   _flag(and_(link, rows.c.soon == 0)).label("later"))
            .group_by(rows.c.lead_id).subquery())


def _event_verdicts(user_id: uuid.UUID):
    """One row per lead with an honoured opt-out event."""
    e = UnsubscribeEvent
    page = and_(e.verdict == events.HUMAN, e.method == events.PAGE)
    # A JSON list of short codes: matched with its quotes, as text.
    listed = func.coalesce(cast(e.reasons_json, Text), "")
    clicked, no_script = (listed.contains(f'"{code}"', autoescape=True)
                          for code in ("click_confirm", "no_script"))
    return (select(e.lead_id.label("lead_id"), func.min(e.created_at).label("ts"),
                   _flag(e.method == events.REPLY).label("reply"),
                   _flag(e.method == events.MANUAL).label("manual"),
                   _flag(and_(page, ~clicked, ~no_script)).label("human"),
                   _flag(and_(page, clicked)).label("clicked"),
                   # `human` on rows from before the form was recorded as unverified.
                   _flag(and_(e.method == events.PAGE, no_script,
                              e.verdict.in_((events.UNVERIFIED, events.HUMAN)))).label("no_script"),
                   _flag(e.verdict == events.MAIL_APP).label("mail_app"),
                   _flag(e.verdict == events.AUTOMATION_SUSPECTED).label("suspected"),
                   _flag(e.verdict == events.UNVERIFIED).label("unverified"))
            .where(e.user_id == user_id, e.lead_id.isnot(None), e.verdict.in_(_HONOURED))
            .group_by(e.lead_id).subquery())


def _unsubscribed(user_id: uuid.UUID, since: datetime | None, now: datetime):
    out, seen = _opt_outs(user_id), _event_verdicts(user_id)
    happened = func.coalesce(out.c.ts, seen.c.ts, Lead.updated_at)
    code = case(
        (out.c.call == 1, "call"),
        (or_(out.c.reply == 1, seen.c.reply == 1), "reply"),
        (seen.c.human == 1, "human"),
        (seen.c.clicked == 1, "click_confirm"),
        (seen.c.mail_app == 1, "mail_app"),
        (or_(out.c.manual == 1, seen.c.manual == 1), "manual"),
        (seen.c.no_script == 1, "no_script"),
        (seen.c.suspected == 1, "automation_suspected"),
        (and_(out.c.link == 1, out.c.later == 0), "unverified_scanner"),
        (or_(out.c.link == 1, seen.c.unverified == 1), "unverified"),
        # The status alone: somebody moved the lead by hand.
        (and_(out.c.lead_id.is_(None), seen.c.lead_id.is_(None)), "manual"),
        else_=why.OTHER)
    return _owned(
        select(_no_message_id(), Lead.id.label("lead_id"),
               cast(null(), Message.subject.type).label("subject"),
               happened.label("happened"), code.label("code"),
               func.coalesce(out.c.source, "").label("detail"))
        .select_from(Lead)
        .outerjoin(out, out.c.lead_id == Lead.id)
        .outerjoin(seen, seen.c.lead_id == Lead.id)
        .where(or_(out.c.lead_id.isnot(None), seen.c.lead_id.isnot(None),
                   Lead.status == LeadStatus.UNSUBSCRIBED), *_since(happened, since)), user_id)


def _attempts(user_id: uuid.UUID, since: datetime | None, now: datetime):
    e = UnsubscribeEvent
    blocked = (select(e.lead_id.label("lead_id"), func.max(e.created_at).label("ts"))
               .where(e.user_id == user_id, e.lead_id.isnot(None),
                      e.verdict == events.AUTOMATION_BLOCKED)
               .group_by(e.lead_id).subquery())
    return _owned(
        select(_no_message_id(), Lead.id.label("lead_id"),
               cast(null(), Message.subject.type).label("subject"),
               blocked.c.ts.label("happened"), literal("automation_blocked").label("code"),
               literal("").label("detail"))
        .select_from(Lead).join(blocked, blocked.c.lead_id == Lead.id)
        .where(Lead.status != LeadStatus.UNSUBSCRIBED,
               ~exists().where(Outcome.lead_id == Lead.id,
                               Outcome.event.in_(_OPT_OUTS)).correlate(Lead),
               ~exists().where(e.lead_id == Lead.id,
                               e.verdict.in_(_HONOURED)).correlate(Lead),
               *_since(blocked.c.ts, since)), user_id)


_GROUP_QUERIES = {why.BOUNCED: _bounced, why.UNSENT: _unsent, why.DROPPED: _dropped,
                  why.UNSUBSCRIBED: _unsubscribed, why.UNSUBSCRIBE_ATTEMPTS: _attempts}


def _explained(user_id: uuid.UUID, notice_id: uuid.UUID, since: datetime | None):
    return (
        select(Message.id.label("message_id"), Message.lead_id.label("lead_id"),
               Message.subject.label("subject"), _message_time().label("happened"),
               DeliveryNotice.cause.label("code"),
               func.coalesce(Message.error, "").label("detail"))
        .select_from(DeliveryNoticeMessage)
        .join(DeliveryNotice, DeliveryNotice.id == DeliveryNoticeMessage.notice_id)
        .join(Message, Message.id == DeliveryNoticeMessage.message_id)
        .where(DeliveryNotice.user_id == user_id, DeliveryNotice.id == notice_id,
               Message.status.in_(NOTICE_STATUSES), *_since(_message_time(), since)))


# --------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------


def window(days: int | str, now: datetime) -> tuple[datetime | None, dict]:
    since = None if days == ALL else now - timedelta(days=int(days))
    return since, {"days": days, "from": since.isoformat() if since else None,
                   "to": now.isoformat()}


def _notices(db: Session, user_id: uuid.UUID, since: datetime | None) -> list[dict]:
    count = func.count(Message.id)
    rows = db.execute(
        select(DeliveryNotice.id, DeliveryNotice.title, DeliveryNotice.note,
               DeliveryNotice.cause, count)
        .join(DeliveryNoticeMessage, DeliveryNoticeMessage.notice_id == DeliveryNotice.id)
        .join(Message, Message.id == DeliveryNoticeMessage.message_id)
        .where(DeliveryNotice.user_id == user_id, Message.status.in_(NOTICE_STATUSES),
               *_since(_message_time(), since))
        .group_by(DeliveryNotice.id, DeliveryNotice.title, DeliveryNotice.note,
                  DeliveryNotice.cause, DeliveryNotice.created_at)
        .order_by(DeliveryNotice.created_at.desc(), DeliveryNotice.id)).all()
    return [{"id": str(row[0]), "title": row[1], "note": row[2], "cause": row[3],
             "count": row[4]} for row in rows]


def report(db: Session, user_id: uuid.UUID, days: int | str = DEFAULT_DAYS) -> dict:
    now = _now()
    since, shown = window(days, now)
    groups, unexplained = [], 0
    for key in why.GROUPS:
        base = _GROUP_QUERIES[key](user_id, since, now).subquery()
        counts = db.execute(select(base.c.code, func.count()).group_by(base.c.code)).all()
        reasons = []
        for code, count in sorted(counts, key=lambda row: (row[0] == why.OTHER, -row[1], row[0])):
            entry = why.REASONS[code]
            reasons.append({"code": code, "title": entry.title,
                            "explanation": entry.explanation, "fix": entry.fix,
                            "count": count})
            if code == why.OTHER:
                unexplained += count
        groups.append({"key": key, "total": sum(r["count"] for r in reasons),
                       "reasons": reasons})
    return {"window": shown, "groups": groups, "notices": _notices(db, user_id, since),
            "unexplained_total": unexplained}


def _attempt_details(db: Session, user_id: uuid.UUID, lead_ids: list) -> dict:
    """What was seen, for the leads on one page: {lead_id: text}."""
    if not lead_ids:
        return {}
    e = UnsubscribeEvent
    rows = db.execute(
        select(e.lead_id, e.agent_family, e.reasons_json)
        .where(e.user_id == user_id, e.lead_id.in_(lead_ids),
               e.verdict == events.AUTOMATION_BLOCKED)
        .order_by(e.created_at.desc()).limit(MAX_PAGE * 20)).all()
    seen: dict = {}
    for lead_id, family, reasons in rows:
        seen.setdefault(lead_id, []).append((family, reasons or []))
    out = {}
    for lead_id, tries in seen.items():
        family, reasons = tries[0]
        signs = ", ".join(str(r).replace("_", " ") for r in reasons)
        text = f"{len(tries)} blocked {'attempt' if len(tries) == 1 else 'attempts'}"
        out[lead_id] = "; ".join(part for part in (text, family, signs) if part)
    return out


def _detail(group: str | None, code: str, stored: str | None, attempt: str | None) -> str | None:
    if group == why.UNSUBSCRIBE_ATTEMPTS:
        return attempt
    if group in (why.DROPPED, why.UNSUBSCRIBED) and code != why.OTHER:
        return None         # the stored value is a code the title already explains
    text = clean(stored)
    if text is None and code == why.OTHER:
        return NO_DROP_REASON if group == why.DROPPED else NO_REASON
    return text


def items(db: Session, user_id: uuid.UUID, *, group: str | None = None,
          reason: str | None = None, notice_id: uuid.UUID | None = None,
          days: int | str = DEFAULT_DAYS, limit: int = 50, offset: int = 0) -> dict:
    """One page of what a count is made of. Exactly one of group / notice_id."""
    now = _now()
    since, _shown = window(days, now)
    if notice_id is not None:
        base = _explained(user_id, notice_id, since).subquery()
    else:
        base = _GROUP_QUERIES[group](user_id, since, now).subquery()
    chosen = [base.c.code == reason] if reason else []
    total = db.execute(select(func.count()).select_from(base).where(*chosen)).scalar_one()
    rows = db.execute(
        select(base, Lead.full_name, Lead.company, Lead.email, Message.status)
        .join(Lead, Lead.id == base.c.lead_id)
        .outerjoin(Message, Message.id == base.c.message_id).where(*chosen)
        .order_by(base.c.happened.desc(), base.c.lead_id, base.c.message_id)
        .limit(limit).offset(offset)).all()
    attempts = (_attempt_details(db, user_id, [row.lead_id for row in rows])
                if group == why.UNSUBSCRIBE_ATTEMPTS else {})
    listed = []
    for row in rows:
        happened = _utc(row.happened)
        listed.append({
            "message_id": str(row.message_id) if row.message_id else None,
            "lead_id": str(row.lead_id), "name": row.full_name, "company": row.company,
            "email": row.email, "subject": row.subject,
            # The email's own state: a notice can explain NOTICE_STATUSES only.
            "status": row.status.value if row.status else None,
            "when": happened.isoformat() if happened else None, "reason": row.code,
            "reason_title": (why.NOTICE_CAUSES.get(row.code, row.code) if notice_id
                             else why.REASONS[row.code].title),
            "detail": _detail(group, row.code, row.detail, attempts.get(row.lead_id)),
            "notice_id": str(notice_id) if notice_id else None})
    return {"total": total, "limit": limit, "offset": offset, "items": listed}


# --------------------------------------------------------------------------
# Honouring a blocked attempt by hand
# --------------------------------------------------------------------------


def honour(db: Session, user_id: uuid.UUID, lead_id: uuid.UUID) -> dict | None:
    """The owner decides that the person meant it. None when the lead is not
    this owner's. Pressing it twice opts the person out once."""
    from app.services import sequence_engine  # noqa: PLC0415
    from app.workers.lead_tasks import is_suppressed  # noqa: PLC0415

    lead = db.execute(
        _owned(select(Lead).where(Lead.id == lead_id), user_id)
        .with_for_update(of=Lead)).scalar_one_or_none()
    if lead is None:
        return None
    recorded = db.execute(select(Outcome.id).where(
        Outcome.lead_id == lead.id, Outcome.event.in_(_OPT_OUTS)).limit(1)).first()
    reachable = lead.email or lead.phone or lead.linkedin_url
    already = recorded is not None and (not reachable or is_suppressed(
        db, email=lead.email, phone=lead.phone, linkedin=lead.linkedin_url))
    if not already:
        # Records the `manual` unsubscribe event itself, after its own commit.
        sequence_engine.unsubscribe_lead(db, lead, source=why.MANUAL_SOURCE)
    return {"lead_id": str(lead_id), "unsubscribed": True, "already_unsubscribed": already}
