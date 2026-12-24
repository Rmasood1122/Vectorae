"""Spam rate, automatic-reply rate and human-reply rate for the Analytics page.

Read-only. Definitions (docs/features/email-quality.md):

  emailed       distinct people sent an email in the window. The reply rates
                are shares of THESE people, so a chatty prospect counts once
                and a rate can never pass 100%.
  human reply   one of them wrote back after that email. "Stop" counts: a
                person sent it.
  auto reply    an out-of-office or another automatic message came back. A
                bounce is not a reply and is not counted.
  spam tagged   emails our own gate tagged at the first check, over emails it
                checked. A prediction from the words, made before sending.
  Gmail spam rate   the share of delivered mail that Gmail users marked as
                spam, as Google Postmaster Tools reports it. None unless the
                account's domain has a fresh reading: no mail provider tells a
                sender which emails went to the spam folder, so an unknown is
                shown as unknown, never as 0%.
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.db.models import (
    ChannelType,
    CustomSmtpAccount,
    InboundReply,
    Lead,
    Message,
    MessageStatus,
    Product,
    Strategy,
)
from app.services import (
    analytics_overview,
    copy_patterns,
    daily_send_approval,
    reply_intent,
    reply_patterns,
)
from app.services import deliverability, deliverability_autopilot, spam_gate

DISPATCHED = (*analytics_overview.DISPATCHED, MessageStatus.REJECTED_DOWNSTREAM)
_MACHINE_KINDS = ("out_of_office", "auto_responder", "bot")
_BOUNCE = "bounce"
TOP_REASONS = 5


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def _reply_counts(db: Session, scope: list, start: datetime, end: datetime) -> dict:
    """People emailed in the window, and how many of them a person or a
    machine answered for, after their first email in it."""
    emailed = (
        select(Message.lead_id, func.min(Message.sent_at).label("first_sent"))
        .join(Lead, Lead.id == Message.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(*scope, Message.channel == ChannelType.EMAIL,
               Message.status.in_(DISPATCHED), Message.sent_at >= start, Message.sent_at < end)
        .group_by(Message.lead_id).subquery())
    routing = func.coalesce(InboundReply.classification, "")
    kind = func.coalesce(InboundReply.authenticity_kind, "")
    bounce = or_(routing == _BOUNCE, kind == _BOUNCE)
    # reply_intent.machine_reply, spelled in SQL (asserted equal in the tests).
    machine = or_(routing.in_(reply_intent.MACHINE_CLASSES), kind.in_(_MACHINE_KINDS), bounce)
    human, auto = db.execute(
        select(func.count(func.distinct(case((~machine, InboundReply.lead_id)))),
               func.count(func.distinct(case((and_(machine, ~bounce), InboundReply.lead_id)))))
        .join(emailed, emailed.c.lead_id == InboundReply.lead_id)
        .where(InboundReply.channel == "email",
               func.coalesce(InboundReply.received_at, InboundReply.created_at)
               >= emailed.c.first_sent)).one()
    people = db.execute(select(func.count()).select_from(emailed)).scalar_one()
    return {"people_emailed": people,
            "human_replies": human, "human_reply_rate": _rate(human, people),
            "auto_replies": auto, "auto_reply_rate": _rate(auto, people)}


def _spam(db: Session, uid: uuid.UUID, scope: list, start: datetime, end: datetime,
          now: datetime) -> dict:
    checked, tagged, fixed, held = db.execute(
        select(func.count(Message.id),
               func.coalesce(func.sum(case((Message.spam_tagged.is_(True), 1), else_=0)), 0),
               func.coalesce(func.sum(case(
                   (Message.spam_verdict == spam_gate.FIXED, 1), else_=0)), 0),
               func.coalesce(func.sum(case(
                   (Message.spam_verdict == spam_gate.TAGGED, 1), else_=0)), 0))
        .join(Lead, Lead.id == Message.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(*scope, Message.spam_checked_at >= start, Message.spam_checked_at < end)).one()
    reasons: Counter = Counter()
    for codes in db.execute(
            select(Message.spam_reasons_json)
            .join(Lead, Lead.id == Message.lead_id)
            .join(Strategy, Strategy.id == Lead.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .where(*scope, Message.spam_tagged.is_(True),
                   Message.spam_checked_at >= start, Message.spam_checked_at < end)
            .order_by(Message.spam_checked_at.desc()).limit(2000)).scalars():
        reasons.update(codes or [])
    return {"enabled": spam_gate.enabled(db), "checked": checked, "tagged": int(tagged), "tagged_rate": _rate(int(tagged), checked),
            "fixed": int(fixed), "held": int(held),
            "top_reasons": [{"code": code, "count": count}
                            for code, count in reasons.most_common(TOP_REASONS)],
            "gmail_reported": _gmail_reported(db, uid, now)}


def _gmail_reported(db: Session, uid: uuid.UUID, now: datetime) -> dict | None:
    """The worst fresh Postmaster reading among the account's own domains."""
    domains = {domain for domain, _address in deliverability.sending_domains(db, uid)}
    domains |= {address.rsplit("@", 1)[-1].lower() for address in db.execute(
        select(CustomSmtpAccount.email_address)
        .where(CustomSmtpAccount.user_id == uid)).scalars() if address}
    readings = [{"domain": d, "rate": found["spam_rate"], "day": found["day"]}
                for d in sorted(domains)
                if (found := deliverability_autopilot.postmaster_reading(db, uid, d, now))]
    return max(readings, key=lambda r: r["rate"]) if readings else None


def _patterns(db: Session, uid: uuid.UUID, now: datetime) -> dict:
    """The learned patterns in force, and what was not strong enough to apply."""
    run = reply_patterns.latest_run(db, uid)
    base = {"needs": {"emails": 2 * reply_patterns.MIN_ARM, "replies": reply_patterns.MIN_REPLIES},
            "mature_days": reply_patterns.MATURE_DAYS,
            "enabled": reply_patterns.enabled(db)}
    if run is None:
        return {**base, "status": "not_run", "run_at": None, "emails": 0, "replies": 0,
                "items": [], "lift": None}
    in_force = reply_patterns.run_in_force(db, uid, now) is not None
    # A reading too old to follow says so: it means the weekly job stopped.
    status = "stale" if reply_patterns.stale(run, now) else run.status
    items = []
    for finding in run.findings_json or []:
        pattern = copy_patterns.BY_KEY.get(finding["key"])
        if pattern is None:
            continue
        items.append({
            "key": pattern.key, "label": pattern.label,
            "action": finding["action"],
            "applied": bool(in_force and pattern.applies
                            and finding["action"] != reply_patterns.NONE),
            "with_sent": finding["with_sent"],
            "with_rate": _rate(finding["with_replied"], finding["with_sent"]),
            "without_sent": finding["without_sent"],
            "without_rate": _rate(finding["without_replied"], finding["without_sent"]),
            "p_value": finding["p_value"]})
    return {**base, "status": status, "run_at": run.created_at.isoformat(),
            "emails": run.emails, "replies": run.replies, "items": items,
            "lift": run.lift_json}


def report(db: Session, user, *, days: int = analytics_overview.DEFAULT_DAYS,
           strategy_id: uuid.UUID | None = None, now: datetime | None = None) -> dict:
    """One account's email quality, or one of its strategies'. The learned
    patterns and Gmail's rate are always the whole account's.

    Raises analytics_overview.StrategyNotFound for a strategy that is not the
    account's own."""
    now = now or datetime.now(timezone.utc)
    uid = getattr(user, "id", user)
    scope = [Product.user_id == uid]
    if strategy_id is not None:
        scope.append(Strategy.id == strategy_id)
        if db.execute(select(Strategy.id).join(Product, Product.id == Strategy.product_id)
                      .where(*scope)).first() is None:
            raise analytics_overview.StrategyNotFound(str(strategy_id))
    limit = analytics_overview.history_limit(user)
    days = min(days, limit) if limit is not None else days
    # The overview's own calendar-day window, so the two agree on "30 days".
    tz_name, _source = daily_send_approval.account_timezone(db, uid)
    _dates, bounds = analytics_overview.day_boundaries(now, tz_name, days)
    start, end = bounds[0], max(bounds[-1], now + timedelta(seconds=1))
    return {"window": {"days": days, "start": start.isoformat(), "end": end.isoformat()},
            "replies": _reply_counts(db, scope, start, end),
            "spam": _spam(db, uid, scope, start, end, now),
            "patterns": _patterns(db, uid, now)}
