"""Analytics overview and "which campaign is sending now" (read-only).

Two reports behind GET /analytics/overview and GET /analytics/sending-now.
Every number is an aggregate query over the account's own rows; the meaning
of each one is written in docs/features/analytics-overview.md and repeated
beside the query that produces it.

Definitions shared with screens that already exist, so two screens never show
"the same" number two ways (MEMORY M-97):

  sent      messages whose status is SENT or BOUNCED, dated by `messages.sent_at`
            -- the campaign overview's "sent" (app/api/strategies.py,
            app/services/crm_service.py): a bounced message was dispatched.
  replied   `outcomes` rows with event = replied, dated by `outcomes.ts`.
  booked    `outcomes` rows with event = booked, dated by `outcomes.ts`.
  leads     `leads` rows, the count GET /leads reports as `total`.
  reply outcomes   reply_intent.strategy_metrics' breakdown over human replies.
  hold labels      send_holds.hold_of.

Ownership: every query joins messages/leads/outcomes -> strategies ->
products and filters `products.user_id` (R-C4). The caller passes the
principal `get_current_user` resolved, which in a workspace is the workspace
owner, exactly as the neighbouring strategy and lead routes do.

Nothing here writes, and nothing here calls the send path.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.plans import get_plan
from app.db.models import (
    ChannelType,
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
)
from app.services import daily_send_approval, reply_copilot, reply_intent, send_holds
from app.services import sequence_engine as engine

#: Bounds on `days`, enforced by the route. The plan may narrow it further.
MIN_DAYS = 1
MAX_DAYS = 365
DEFAULT_DAYS = 30

#: Campaigns listed by either report. Totals are never computed from the list.
CAMPAIGN_LIMIT = 50
#: Strategies read to build a list. An account past this still gets correct
#: totals and a correct `total`; only the list is cut.
STRATEGY_SCAN_LIMIT = 500

#: `last_sent_at` and the two sent counts of sending-now read this far back,
#: so a poll never scans an account's whole sending history.
LAST_SENT_LOOKBACK_DAYS = 30

#: Regression ceilings asserted by the tests (a fixed number of statements,
#: whatever the amount of data).
OVERVIEW_STATEMENT_CEILING = 12
SENDING_NOW_STATEMENT_CEILING = 8

#: "sent" everywhere in this module (see the module docstring).
DISPATCHED = (MessageStatus.SENT, MessageStatus.BOUNCED)

# Sending-now states.
#: `campaigns[].blocked`: the campaign's queued mail is email and the account
#: has NO usable email sender (no active SMTP mailbox and no working Gmail),
#: so the next sending round can only hold it again. The state stays what the
#: facts say (`queued`: the round WILL pick the messages up); this says why
#: nothing will leave. The send path's own answer to the same situation is
#: the deferral `deferred_no_sender`.
BLOCKED_NO_SENDER = "no_sender"
#: send_diagnostics' codes that mean "no email sender at all".
_NO_SENDER_CODES = frozenset({"gmail_not_connected", "smtp_mailboxes_inactive",
                              "gmail_token_invalid"})

PAUSED = "paused"
SENDING = "sending"
WAITING = "waiting_for_approval"
QUEUED = "queued"
SCHEDULED = "scheduled"
IDLE = "idle"
_STATE_RANK = {SENDING: 0, QUEUED: 1, WAITING: 2, SCHEDULED: 3, PAUSED: 4, IDLE: 5}

_STATUS_LABELS = {
    MessageStatus.SCHEDULED: "Scheduled",
    MessageStatus.SENDING: "Sending",
    MessageStatus.SENT: "Sent",
    MessageStatus.FAILED: "Failed",
    MessageStatus.CANCELLED: "Cancelled",
    MessageStatus.BOUNCED: "Bounced",
    # GAP-OUT-25: sent, refused downstream for OUR reputation/policy standing
    # -- distinct from Bounced, which means the recipient's address was bad.
    MessageStatus.REJECTED_DOWNSTREAM: "Rejected (sender reputation)",
    MessageStatus.SKIPPED: "Skipped",
    MessageStatus.NEEDS_TEMPLATE: "Needs template",
    MessageStatus.AWAITING_REVIEW: "Awaiting review",
}
_DEFERRALS = {
    send_holds.NO_SENDER_PREFIX: ("deferred:no_sender", "Deferred: no sending account"),
    send_holds.DAILY_CAP_PREFIX: ("deferred:daily_cap", "Deferred: daily sending limit"),
}
#: Every `messages.error` prefix that changes what a status means.
_STATE_PREFIXES: tuple[str, ...] = (
    *send_holds.HOLD_PREFIXES, send_holds.DAILY_APPROVAL_PREFIX,
    *send_holds.SENDER_DEFERRAL_PREFIXES)
_STATE_ORDER = (
    "scheduled", "held:daily_send_approval", "held:send_review", "deferred:no_sender",
    "deferred:daily_cap", "sending", "sent", "bounced", "held:bounce_shield",
    "held:champion_tracker", "held:plan_limit", "failed", "needs_template", "skipped",
    "cancelled")


class StrategyNotFound(LookupError):
    """No such strategy on this account. Another account's id reads the same."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; everything stored is UTC."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _iso(value: datetime | None) -> str | None:
    value = _aware(value)
    return value.astimezone(timezone.utc).isoformat() if value else None


def _uid(user) -> uuid.UUID:
    return getattr(user, "id", user)


def _owned(uid: uuid.UUID, strategy_id: uuid.UUID | None) -> list:
    """WHERE clauses that keep a query inside the account (and one strategy).
    The query must already join Strategy and Product."""
    clauses = [Product.user_id == uid]
    if strategy_id is not None:
        clauses.append(Strategy.id == strategy_id)
    return clauses


def _strategies(db: Session, uid: uuid.UUID, strategy_id: uuid.UUID | None = None):
    """(rows, total): the account's strategies newest first, at most
    STRATEGY_SCAN_LIMIT of them, and how many there are in all."""
    where = _owned(uid, strategy_id)
    rows = db.execute(
        select(Strategy.id, Product.name, Strategy.campaign_state, Strategy.created_at)
        .join(Product, Product.id == Strategy.product_id)
        .where(*where)
        .order_by(Strategy.created_at.desc(), Strategy.id)
        .limit(STRATEGY_SCAN_LIMIT)
    ).all()
    if len(rows) < STRATEGY_SCAN_LIMIT:
        return rows, len(rows)
    total = db.execute(
        select(func.count(Strategy.id))
        .join(Product, Product.id == Strategy.product_id).where(*where)
    ).scalar_one()
    return rows, int(total)


# --------------------------------------------------------------------------
# The window
# --------------------------------------------------------------------------


def history_limit(user) -> int | None:
    """Days of analytics history the account's plan sells, None = all of it.
    The same read as GET /strategies/{id}/analytics (app/api/analytics.py)."""
    plan = getattr(user, "plan", None)
    plan_name = getattr(plan, "value", plan) or "free"
    limit = get_plan(plan_name).get("analytics_history_days", -1)
    return None if limit == -1 else int(limit)


def day_boundaries(now: datetime, tz_name: str, days: int) -> tuple[list[date], list[datetime]]:
    """The last `days` local calendar days ending today, and the `days + 1`
    UTC instants that bound them (local midnights, resolved in the zone so a
    23- or 25-hour day keeps its own rows)."""
    zone = ZoneInfo(tz_name)
    today = _aware(now).astimezone(zone).date()
    first = today - timedelta(days=days - 1)
    dates = [first + timedelta(days=i) for i in range(days)]
    bounds = [datetime.combine(first + timedelta(days=i), time(0, 0), tzinfo=zone)
              .astimezone(timezone.utc) for i in range(days + 1)]
    return dates, bounds


def _bucket(column, bounds: list[datetime]):
    """SQL: the index of the local day `column` falls in. One CASE over the
    day boundaries, so SQLite (tests) and PostgreSQL run the same statement
    and no database time-zone function is involved."""
    days = len(bounds) - 1
    return case(*[(column < bounds[i + 1], i) for i in range(days)], else_=days)


# --------------------------------------------------------------------------
# Overview
# --------------------------------------------------------------------------


def message_state(status, prefix: str | None) -> tuple[str, str]:
    """(key, label) of one message state. `prefix` is the `messages.error`
    prefix the row carries, if it is one that changes the meaning of the
    status. Hold kinds and labels are send_holds.hold_of's."""
    status = status if isinstance(status, MessageStatus) else MessageStatus(status)
    hold = send_holds.hold_of(status, prefix)
    if hold is not None:
        return f"held:{hold['kind']}", f"Held: {hold['label']}"
    if status is MessageStatus.SCHEDULED and prefix in _DEFERRALS:
        return _DEFERRALS[prefix]
    return status.value, _STATUS_LABELS[status]


def _message_states(db: Session, uid, strategy_id) -> dict:
    """Messages by CURRENT state (a stock, not windowed)."""
    prefix = case(*[(Message.error.like(f"{p}%"), p) for p in _STATE_PREFIXES], else_="")
    rows = db.execute(
        select(Message.status, prefix.label("prefix"), func.count(Message.id))
        .join(Lead, Lead.id == Message.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(*_owned(uid, strategy_id))
        .group_by(Message.status, "prefix")
    ).all()
    merged: dict[str, dict] = {}
    for status, found, count in rows:
        key, label = message_state(status, found or None)
        entry = merged.setdefault(key, {"key": key, "label": label, "count": 0,
                                        "held": key.startswith("held:")})
        entry["count"] += int(count)
    order = {key: i for i, key in enumerate(_STATE_ORDER)}
    items = sorted(merged.values(), key=lambda e: (order.get(e["key"], len(order)), e["key"]))
    return {"total": sum(e["count"] for e in items), "items": items}


def _reply_outcomes(db: Session, uid, strategy_id, start: datetime, end: datetime) -> dict:
    """reply_intent.strategy_metrics' breakdown, over the replies received in
    the window. Grouped in SQL by the three columns `machine_reply` reads, so
    the human/machine rule is that function's and not a copy of it."""
    received = func.coalesce(InboundReply.received_at, InboundReply.created_at)
    rows = db.execute(
        select(InboundReply.intent_label, InboundReply.classification,
               InboundReply.authenticity_kind, func.count(InboundReply.id))
        .join(Lead, Lead.id == InboundReply.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(*_owned(uid, strategy_id), received >= start, received < end)
        .group_by(InboundReply.intent_label, InboundReply.classification,
                  InboundReply.authenticity_kind)
    ).all()
    breakdown = {label: 0 for label in reply_intent.LABELS}
    human = machine = 0
    for intent_label, classification, authenticity_kind, count in rows:
        group = SimpleNamespace(classification=classification,
                                authenticity_kind=authenticity_kind)
        if reply_intent.machine_reply(group):
            machine += int(count)
            continue
        human += int(count)
        if intent_label in breakdown:
            breakdown[intent_label] += int(count)
    classified = sum(breakdown.values())
    return {
        "human_replies": human,
        "machine_replies": machine,
        "classified": classified,
        "unclassified": human - classified,
        "items": [{"label": label, "count": breakdown[label]} for label in reply_intent.LABELS],
    }


def _rate(part: int, whole: int) -> float | None:
    """part / whole, or None when there is nothing sent to divide by."""
    return round(part / whole, 4) if whole else None


def _metrics(db: Session, uid: uuid.UUID, strategy_id: uuid.UUID | None, *,
             start: datetime, end: datetime, now: datetime, sent: int,
             dropped: int) -> tuple[int, dict]:
    """Unsubscribes and the nine delivery and engagement metrics beside them.

    Every count is owner-scoped through the same joins as the rest of this
    module (R-C4). Window counts use the row's own timestamp (`outcomes.ts`,
    `messages.sent_at`); the three stock counts (`overdue_scheduled`,
    `awaiting_review`, `dropped_leads`) are the state right now, as the
    lead-status counts are. Rates are over `sent` in the window and are None
    when nothing was sent, never zero.
    """
    scope = _owned(uid, strategy_id)
    # Two statements, whatever the data: one over outcomes and one over
    # messages, each a set of conditional sums. The statement-count ceiling
    # (OVERVIEW_STATEMENT_CEILING) is shared with the rest of this report.
    outcome_counts = db.execute(
        select(
            # People, not clicks: rows from before 2026-12-28 hold one per click.
            func.count(func.distinct(case((Outcome.event == OutcomeEvent.UNSUBSCRIBED,
                                           Outcome.lead_id)))),
            func.coalesce(func.sum(case((Outcome.event == OutcomeEvent.CLICKED, 1),
                                        else_=0)), 0),
        )
        .join(Lead, Lead.id == Outcome.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(*scope, Outcome.event.in_((OutcomeEvent.UNSUBSCRIBED, OutcomeEvent.CLICKED)),
               Outcome.ts >= start, Outcome.ts < end)
    ).one()
    in_window = and_(Message.sent_at >= start, Message.sent_at < end)
    message_counts = db.execute(
        select(
            func.coalesce(func.sum(case((and_(Message.status == MessageStatus.BOUNCED,
                                              in_window), 1), else_=0)), 0),
            func.coalesce(func.sum(case((and_(
                Message.status == MessageStatus.REJECTED_DOWNSTREAM, in_window), 1),
                else_=0)), 0),
            func.coalesce(func.sum(case((and_(Message.status == MessageStatus.SCHEDULED,
                                              Message.scheduled_at < now), 1),
                                        else_=0)), 0),
            func.coalesce(func.sum(case((Message.status == MessageStatus.AWAITING_REVIEW,
                                         1), else_=0)), 0),
        )
        .join(Lead, Lead.id == Message.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(*scope)
    ).one()
    unsubscribed, clicked = int(outcome_counts[0]), int(outcome_counts[1])
    bounced, rejected, overdue, awaiting = (int(value) for value in message_counts)
    metrics = {
        "unsubscribe_rate": _rate(unsubscribed, sent),
        "bounced": bounced,
        "bounce_rate": _rate(bounced, sent),
        "delivery_rejected": rejected,
        "clicked": clicked,
        "click_rate": _rate(clicked, sent),
        "overdue_scheduled": overdue,
        "awaiting_review": awaiting,
        "dropped_leads": dropped,
    }
    return unsubscribed, metrics


def overview(db: Session, user, *, days: int = DEFAULT_DAYS,
             strategy_id: uuid.UUID | None = None, now: datetime | None = None) -> dict:
    """The Analytics page's numbers for one account, or one of its strategies.

    Raises StrategyNotFound when `strategy_id` is not one of the account's.
    """
    now = _aware(now or _now())
    uid = _uid(user)
    strategies, strategies_total = _strategies(db, uid, strategy_id)
    if strategy_id is not None and not strategies:
        raise StrategyNotFound(str(strategy_id))

    requested = int(days)
    limit = history_limit(user)
    days = min(requested, limit) if limit is not None else requested
    tz_name, tz_source = daily_send_approval.account_timezone(db, uid)
    dates, bounds = day_boundaries(now, tz_name, days)
    start, end = bounds[0], bounds[-1]
    scope = _owned(uid, strategy_id)

    # ---- daily: sent (messages.sent_at) ----------------------------------
    daily = [{"date": d.isoformat(), "sent": 0, "emails_sent": 0, "replied": 0, "booked": 0}
             for d in dates]
    sent_window = (Message.status.in_(DISPATCHED), Message.sent_at >= start,
                   Message.sent_at < end)
    is_email = case((Message.channel == ChannelType.EMAIL, 1), else_=0)
    for bucket, sent, emails in db.execute(
        select(_bucket(Message.sent_at, bounds).label("bucket"), func.count(Message.id),
               func.sum(is_email))
        .join(Lead, Lead.id == Message.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(*scope, *sent_window)
        .group_by("bucket")
    ).all():
        if 0 <= bucket < days:
            daily[bucket]["sent"] = int(sent)
            daily[bucket]["emails_sent"] = int(emails or 0)

    # ---- daily: replied / booked (outcomes.ts) ---------------------------
    events = (OutcomeEvent.REPLIED, OutcomeEvent.BOOKED)
    outcome_window = (Outcome.event.in_(events), Outcome.ts >= start, Outcome.ts < end)
    for bucket, event, count in db.execute(
        select(_bucket(Outcome.ts, bounds).label("bucket"), Outcome.event,
               func.count(Outcome.id))
        .join(Lead, Lead.id == Outcome.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(*scope, *outcome_window)
        .group_by("bucket", Outcome.event)
    ).all():
        if 0 <= bucket < days:
            daily[bucket]["replied" if event is OutcomeEvent.REPLIED else "booked"] = int(count)

    # ---- per campaign ----------------------------------------------------
    per: dict[uuid.UUID, dict] = {}

    def _campaign(sid) -> dict:
        return per.setdefault(sid, {"leads_total": 0, "leads_added": 0, "enrolled": 0,
                                    "sent": 0, "replied": 0, "booked": 0})

    for sid, sent in db.execute(
        select(Lead.strategy_id, func.count(Message.id))
        .join(Lead, Lead.id == Message.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(*scope, *sent_window)
        .group_by(Lead.strategy_id)
    ).all():
        _campaign(sid)["sent"] = int(sent)

    for sid, event, count in db.execute(
        select(Lead.strategy_id, Outcome.event, func.count(Outcome.id))
        .join(Lead, Lead.id == Outcome.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(*scope, *outcome_window)
        .group_by(Lead.strategy_id, Outcome.event)
    ).all():
        _campaign(sid)["replied" if event is OutcomeEvent.REPLIED else "booked"] = int(count)

    # Leads: one grouped query gives the status breakdown (a stock, all time),
    # each campaign's lead total and the leads added in the window.
    added = case((and_(Lead.created_at >= start, Lead.created_at < end), 1), else_=0)
    status_counts = {status: 0 for status in LeadStatus}
    for sid, status, count, new in db.execute(
        select(Lead.strategy_id, Lead.status, func.count(Lead.id), func.sum(added))
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(*scope)
        .group_by(Lead.strategy_id, Lead.status)
    ).all():
        status_counts[status] = status_counts.get(status, 0) + int(count)
        row = _campaign(sid)
        row["leads_total"] += int(count)
        row["leads_added"] += int(new or 0)

    # Enrolled: sequence_enrollments rows created in the window.
    for sid, count in db.execute(
        select(Sequence.strategy_id, func.count(SequenceEnrollment.id))
        .join(Sequence, Sequence.id == SequenceEnrollment.sequence_id)
        .join(Strategy, Strategy.id == Sequence.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(*scope, SequenceEnrollment.created_at >= start,
               SequenceEnrollment.created_at < end)
        .group_by(Sequence.strategy_id)
    ).all():
        _campaign(sid)["enrolled"] = int(count)

    totals = {
        "sent": sum(row["sent"] for row in daily),
        "emails_sent": sum(row["emails_sent"] for row in daily),
        "replied": sum(row["replied"] for row in daily),
        "booked": sum(row["booked"] for row in daily),
        "leads_added": sum(row["leads_added"] for row in per.values()),
        "enrolled": sum(row["enrolled"] for row in per.values()),
    }
    unsubscribed, metrics = _metrics(
        db, uid, strategy_id, start=start, end=end, now=now, sent=totals["sent"],
        dropped=status_counts.get(LeadStatus.DROPPED, 0))
    totals["unsubscribed"] = unsubscribed

    blank = {"leads_total": 0, "leads_added": 0, "enrolled": 0, "sent": 0, "replied": 0,
             "booked": 0}
    listed = sorted(strategies,
                    key=lambda s: -per.get(s.id, blank)["sent"])[:CAMPAIGN_LIMIT]
    campaigns = [{"strategy_id": str(s.id), "name": s.name,
                  "campaign_state": s.campaign_state, **per.get(s.id, blank)}
                 for s in listed]

    return {
        "strategy_id": str(strategy_id) if strategy_id is not None else None,
        "window": {
            "days": days,
            "requested_days": requested,
            "history_days_limit": limit,
            "timezone": tz_name,
            "timezone_source": tz_source,
            "first_day": dates[0].isoformat(),
            "last_day": dates[-1].isoformat(),
            "start": _iso(start),
            "end": _iso(end),
            "as_of": _iso(now),
        },
        "totals": totals,
        "daily": daily,
        "lead_statuses": {
            "total": sum(status_counts.values()),
            "items": [{"status": status.value, "count": status_counts[status]}
                      for status in LeadStatus],
        },
        "message_states": _message_states(db, uid, strategy_id),
        "campaigns": {"total": strategies_total, "limit": CAMPAIGN_LIMIT, "items": campaigns},
        "reply_outcomes": _reply_outcomes(db, uid, strategy_id, start, end),
        "metrics": metrics,
    }


# --------------------------------------------------------------------------
# Sending now
# --------------------------------------------------------------------------


def next_sweep(now: datetime) -> datetime:
    """When beat next runs the dispatch sweep. Beat fires it on `_sweep(4)`
    (app/workers/celery_app.py): minutes range(4, 60, beat_sweep_minutes) --
    the same marks outreach_tasks._stagger_window_seconds counts to."""
    now = _aware(now)
    marks = list(range(4, 60, settings.beat_sweep_minutes)) or [4]
    base = now.replace(second=0, microsecond=0)
    ahead = next((m - now.minute for m in marks if m > now.minute),
                 60 - now.minute + marks[0])
    return base + timedelta(minutes=ahead)


def _approval(db: Session, uid, now: datetime) -> tuple[dict, frozenset[str]]:
    """(what to show, the channels whose automatic sends are held right now).
    Reads what daily_send_approval._channel_hold reads; creates no row."""
    if not daily_send_approval.enabled(db):
        return {"required": False, "status": "not_required", "approved_channels": []}, frozenset()
    decision = daily_send_approval.effective_decision(db, uid, now)
    approved = daily_send_approval.approved_channels(decision)
    gated = daily_send_approval.gated_channels(db)
    status = decision.status if decision is not None else daily_send_approval.PENDING
    return ({"required": True, "status": status, "approved_channels": approved},
            frozenset(c for c in gated if c not in approved))


def sending_now(db: Session, user, *, now: datetime | None = None) -> dict:
    """Per campaign of the account: is mail going out, and what is waiting.

    States, first match wins (docs/features/analytics-overview.md section 3):
      paused                 strategies.campaign_state is not "active"
      sending                a message was sent within one sweep interval
      queued                 a message the next dispatch sweep will pick up
      waiting_for_approval   messages are due and the daily approval holds them
      scheduled              messages are scheduled, none before the next sweep
      idle                   nothing scheduled
    """
    now = _aware(now or _now())
    uid = _uid(user)
    strategies, total = _strategies(db, uid)
    tz_name, tz_source = daily_send_approval.account_timezone(db, uid)
    _today, day_start, _day_end = daily_send_approval.local_day(now, tz_name)
    sweep_minutes = int(settings.beat_sweep_minutes)
    sweep_at = next_sweep(now)
    recent_from = now - timedelta(minutes=sweep_minutes)
    approval, held_channels = _approval(db, uid, now)

    def _sum(*conditions):
        return func.sum(case((and_(*conditions), 1), else_=0))

    # ---- what is scheduled, and whether the send path would take it ------
    # The eligibility filter is daily_send_approval.queued_counts': an
    # enrollment that is not paused or stopped (a Reply Copilot answer may
    # answer the stop), plus the sequence-status gate (GAP-LV-08).
    tagged = Message.error.like(f"{daily_send_approval.ERROR_PREFIX}%")
    untagged = or_(Message.error.is_(None), ~tagged)
    # The gate's own SQL rule for "automatic" (private there; reused so the two
    # cannot drift -- a copy here would be a second definition).
    automatic = daily_send_approval._automatic_clause(uid)
    waiting: dict[uuid.UUID, dict] = {}
    for sid, channel, due, soon, soon_auto, parked, first in db.execute(
        select(Lead.strategy_id, Message.channel,
               _sum(untagged, Message.scheduled_at <= now),
               _sum(untagged, Message.scheduled_at <= sweep_at),
               _sum(untagged, Message.scheduled_at <= sweep_at, automatic),
               _sum(tagged),
               func.min(Message.scheduled_at))
        .join(Lead, Lead.id == Message.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .join(Sequence, Sequence.id == Message.sequence_id)
        .join(SequenceEnrollment, and_(SequenceEnrollment.sequence_id == Message.sequence_id,
                                       SequenceEnrollment.lead_id == Message.lead_id))
        .where(Product.user_id == uid,
               Message.status == MessageStatus.SCHEDULED,
               Sequence.status.not_in(tuple(engine.STOPPED_SEQUENCE_STATUSES)),
               SequenceEnrollment.status != EnrollmentStatus.PAUSED,
               or_(SequenceEnrollment.status != EnrollmentStatus.STOPPED,
                   Message.origin == reply_copilot.ORIGIN))
        .group_by(Lead.strategy_id, Message.channel)
    ).all():
        row = waiting.setdefault(sid, {"due": 0, "queued": 0, "waiting": 0, "next": None,
                                       "queued_email": 0})
        channel = getattr(channel, "value", channel)
        soon, soon_auto, parked = int(soon or 0), int(soon_auto or 0), int(parked or 0)
        row["due"] += int(due or 0)
        row["waiting"] += parked
        queued_here = soon - soon_auto if channel in held_channels else soon
        if channel in held_channels:
            row["waiting"] += soon_auto
        row["queued"] += queued_here
        if channel == "email":
            row["queued_email"] += queued_here
        first = _aware(first)
        if first is not None and (row["next"] is None or first < row["next"]):
            row["next"] = first

    # ---- what was sent ---------------------------------------------------
    sent: dict[uuid.UUID, tuple] = {}
    lookback = now - timedelta(days=LAST_SENT_LOOKBACK_DAYS)
    for sid, last, today_count, recent in db.execute(
        select(Lead.strategy_id, func.max(Message.sent_at),
               _sum(Message.sent_at >= day_start), _sum(Message.sent_at >= recent_from))
        .join(Lead, Lead.id == Message.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == uid, Message.status.in_(DISPATCHED),
               Message.sent_at >= lookback)
        .group_by(Lead.strategy_id)
    ).all():
        sent[sid] = (_aware(last), int(today_count or 0), int(recent or 0))

    # ---- can the account send email at all? -------------------------------
    # Asked only when some campaign has email queued (most polls skip it), and
    # once for the account, never per campaign: send_diagnostics' own answer,
    # the one the Sending diagnosis panel and Autopilot's launch read.
    sender_missing = None
    if any(row["queued_email"] > 0 for row in waiting.values()):
        from app.services import send_diagnostics  # noqa: PLC0415

        sender_missing = next(
            (reason for reason in send_diagnostics.channel_readiness(db, uid, "email")
             if reason.get("code") in _NO_SENDER_CODES), None)

    campaigns = []
    for strategy in strategies:
        queue = waiting.get(strategy.id, {"due": 0, "queued": 0, "waiting": 0, "next": None,
                                          "queued_email": 0})
        last, today_count, recent = sent.get(strategy.id, (None, 0, 0))
        if strategy.campaign_state != engine.CAMPAIGN_ACTIVE:
            state = PAUSED
        elif recent > 0:
            state = SENDING
        elif queue["queued"] > 0:
            state = QUEUED
        elif queue["waiting"] > 0:
            state = WAITING
        elif queue["next"] is not None:
            state = SCHEDULED
        else:
            state = IDLE
        # Every queued message of the campaign is an email and nothing can
        # send email: the round will try them and hold every one.
        blocked = (BLOCKED_NO_SENDER
                   if (sender_missing is not None and state == QUEUED
                       and queue["queued_email"] == queue["queued"]) else None)
        campaigns.append({
            "strategy_id": str(strategy.id),
            "name": strategy.name,
            "state": state,
            "blocked": blocked,
            "campaign_state": strategy.campaign_state,
            "last_sent_at": _iso(last),
            "sent_today": today_count,
            "sent_recently": recent,
            "due_now": queue["due"],
            "queued_next_sweep": queue["queued"],
            "waiting_for_approval": queue["waiting"],
            "next_send_at": _iso(queue["next"]),
        })
    campaigns.sort(key=lambda c: (_STATE_RANK[c["state"]], c["name"].lower()))

    return {
        "as_of": _iso(now),
        "timezone": tz_name,
        "timezone_source": tz_source,
        "sweep_minutes": sweep_minutes,
        "next_sweep_at": _iso(sweep_at),
        "last_sent_lookback_days": LAST_SENT_LOOKBACK_DAYS,
        "approval": approval,
        # Why no email can leave, in send_diagnostics' own words
        # ({code, title, fix, link, ...}); None when a sender exists or no
        # email is queued (then it was not asked).
        "sender_missing": sender_missing,
        "total": total,
        "limit": CAMPAIGN_LIMIT,
        "campaigns": campaigns[:CAMPAIGN_LIMIT],
    }
