"""How long the account takes to get from one Run Pipeline click to a booked
meeting, measured per stage.

Spec: docs/features/time-to-first-meeting.md.

WHY THIS EXISTS
"First meeting booked in ten days" is a claim about a DURATION, and nothing
in the product measured one. `analytics_overview` counts events per day
(how many sent, replied, booked); `attribution` reports the hours from a
message to an outcome. Neither answers how long a prospect spends waiting
between the click and the meeting, so neither can say whether ten days is
the truth, an aspiration, or a number nobody has ever observed.

WHAT IS MEASURED
One row per lead, from rows that already exist, plus the one timestamp
that did not (`leads.first_verified_at`, migration 0131):

    sourcing      the click  ->  the lead row        batch.created_at -> lead.created_at
    verification  the lead   ->  a verified address  lead.created_at  -> first_verified_at
    first_send    verified   ->  the first email     first_verified_at -> min(messages.sent_at)
    reply         first send ->  their reply         -> first outcome `replied`
    booking       their reply->  the meeting         -> first outcome `booked`
    total         the click  ->  the meeting         batch.created_at -> first `booked`

The click is `lead_batches.created_at`: Run Pipeline starts exactly one
batch (pipeline_run.run), so the batch row IS the click. A lead with no
batch (imported, added by hand) falls back to its own `created_at`, which
makes its `sourcing` stage zero rather than unknown -- recorded as such in
`anchor` so a reader can tell the two apart.

A stage is counted only when BOTH of its ends are on record. A lead that
has not got there yet is not a zero and not an outlier; it is absent, and
`n` says how many leads each stage actually rests on. Nothing here
estimates, interpolates or back-fills a missing timestamp.

WHAT THIS DOES NOT DO
It emits no claim text. `claim` reports a sample, a share and a verdict of
`supported`, `not_supported` or `insufficient_evidence` against a window
the caller names; writing a marketing sentence from it is a decision for a
person, and an unsupported duration claim is an FTC substantiation problem
(DECISIONS D1/D4: copy must describe what the code does).

Read-only. Every query joins leads -> strategies -> products and filters
`products.user_id` (R-C4); a strategy id that is not the account's raises
StrategyNotFound, which the route answers as 404.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Lead, LeadBatch, Message, MessageStatus, Outcome, OutcomeEvent, Product, Strategy

DEFAULT_DAYS = 90
MIN_DAYS = 7
MAX_DAYS = 365

#: Leads scanned at most, newest first. A cycle-time report is a judgement
#: about recent behaviour; scanning the whole history would make the page
#: slower every month and tell the reader less.
SCAN_LIMIT = 5_000

#: Booked meetings needed before `claim` answers anything but
#: `insufficient_evidence`. Below this a median is a coincidence: at n = 10
#: a single fast meeting moves it by days. 30 is the usual floor for a
#: quantile anyone intends to publish, and publishing is what this is for.
MIN_CLAIM_SAMPLE = 30

#: The quantiles reported for every stage. p50 is the median.
QUANTILES = (50, 75, 90)

#: Messages that left the building. A bounce was dispatched (the definition
#: `analytics_overview` already uses, so two screens cannot disagree).
DISPATCHED = (MessageStatus.SENT, MessageStatus.BOUNCED)

STAGES = ("sourcing", "verification", "first_send", "reply", "booking")

STAGE_LABELS = {
    "sourcing": "Click to lead sourced",
    "verification": "Lead sourced to verified address",
    "first_send": "Verified to first email sent",
    "reply": "First email sent to their reply",
    "booking": "Their reply to the meeting booked",
    "total": "Click to meeting booked",
}


class StrategyNotFound(Exception):
    """`strategy_id` is not one of this account's."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; everything stored is UTC."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _uid(user) -> uuid.UUID:
    return getattr(user, "id", user)


def _owned(uid: uuid.UUID, strategy_id: uuid.UUID | None) -> list:
    """WHERE clauses that keep a query inside the account (and one strategy).
    The query must already join Strategy and Product."""
    clauses = [Product.user_id == uid]
    if strategy_id is not None:
        clauses.append(Strategy.id == strategy_id)
    return clauses


def quantile(sorted_values: list[float], q: int) -> float | None:
    """The nearest-rank `q`th percentile of an ascending sample.

    Nearest rank, not interpolation: every value returned is a duration some
    real lead actually took, which is what a reader checking the number
    against a lead's timeline expects to find.
    """
    if not sorted_values:
        return None
    rank = max(1, -(-q * len(sorted_values) // 100))  # ceil, integer only
    return sorted_values[min(rank, len(sorted_values)) - 1]


def _summary(hours: list[float]) -> dict:
    """n plus the quantiles of one stage, rounded to a tenth of an hour."""
    sample = sorted(hours)
    out: dict = {"n": len(sample)}
    for q in QUANTILES:
        value = quantile(sample, q)
        out[f"p{q}_hours"] = None if value is None else round(value, 1)
        out[f"p{q}_days"] = None if value is None else round(value / 24, 2)
    out["min_hours"] = round(sample[0], 1) if sample else None
    out["max_hours"] = round(sample[-1], 1) if sample else None
    return out


def _hours(start: datetime | None, end: datetime | None) -> float | None:
    """Hours from `start` to `end`, or None when either end is missing.

    A negative span is returned as None rather than as a negative number: it
    means the two timestamps were written out of order (a lead verified
    before its batch row, a backdated import), and a negative duration in a
    median would be read as speed.
    """
    start, end = _aware(start), _aware(end)
    if start is None or end is None:
        return None
    delta = (end - start).total_seconds() / 3600
    return None if delta < 0 else delta


def _lead_rows(db: Session, uid: uuid.UUID, strategy_id: uuid.UUID | None,
               since: datetime):
    """One row per lead: its anchors, with the first send, reply and booking.

    The three aggregates are correlated scalar subqueries rather than joins:
    a lead has many messages and many outcomes, and joining them would
    multiply the lead rows before the MIN could be taken.
    """
    first_sent = (
        select(func.min(Message.sent_at))
        .where(Message.lead_id == Lead.id, Message.status.in_(DISPATCHED))
        .correlate(Lead).scalar_subquery()
    )

    def first_outcome(event: OutcomeEvent):
        return (
            select(func.min(Outcome.ts))
            .where(Outcome.lead_id == Lead.id, Outcome.event == event)
            .correlate(Lead).scalar_subquery()
        )

    return db.execute(
        select(
            Lead.id,
            Lead.created_at,
            Lead.first_verified_at,
            LeadBatch.created_at.label("batch_created_at"),
            first_sent.label("first_sent_at"),
            first_outcome(OutcomeEvent.REPLIED).label("replied_at"),
            first_outcome(OutcomeEvent.BOOKED).label("booked_at"),
        )
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .outerjoin(LeadBatch, LeadBatch.id == Lead.batch_id)
        .where(*_owned(uid, strategy_id), Lead.created_at >= since)
        .order_by(Lead.created_at.desc())
        .limit(SCAN_LIMIT)
    ).all()


def _stage_hours(row) -> tuple[dict[str, float | None], datetime]:
    """Each stage's duration for one lead, and the click it was measured from."""
    click = _aware(row.batch_created_at) or _aware(row.created_at)
    return {
        "sourcing": _hours(click, row.created_at),
        "verification": _hours(row.created_at, row.first_verified_at),
        "first_send": _hours(row.first_verified_at, row.first_sent_at),
        "reply": _hours(row.first_sent_at, row.replied_at),
        "booking": _hours(row.replied_at, row.booked_at),
    }, click


def _claim(total_hours: list[float], window_days: int, booked: int) -> dict:
    """Does the measured sample substantiate "a meeting within N days"?

    Three outcomes, and the first is the common one:
      insufficient_evidence  fewer than MIN_CLAIM_SAMPLE booked meetings are
                             on record, so there is no honest median to quote
      supported              the median is inside the window
      not_supported          it is not

    `share_within_window` is reported whatever the verdict, because a reader
    deciding what to publish needs the proportion as well as the middle.
    """
    sample = sorted(total_hours)
    limit = window_days * 24
    within = sum(1 for h in sample if h <= limit)
    median = quantile(sample, 50)
    if len(sample) < MIN_CLAIM_SAMPLE:
        verdict = "insufficient_evidence"
    elif median is not None and median <= limit:
        verdict = "supported"
    else:
        verdict = "not_supported"
    return {
        "window_days": window_days,
        "verdict": verdict,
        "minimum_sample": MIN_CLAIM_SAMPLE,
        "meetings_booked": booked,
        "measured": len(sample),
        "within_window": within,
        "share_within_window": round(within / len(sample), 3) if sample else None,
        "median_days": None if median is None else round(median / 24, 2),
    }


def report(db: Session, user, *, days: int = DEFAULT_DAYS,
           strategy_id: uuid.UUID | None = None, window_days: int = 10,
           now: datetime | None = None) -> dict:
    """Stage-by-stage cycle time for the account, or one of its strategies.

    Raises StrategyNotFound when `strategy_id` is not one of the account's.
    """
    now = _aware(now or _now())
    uid = _uid(user)
    if strategy_id is not None:
        owns = db.execute(
            select(Strategy.id).join(Product, Product.id == Strategy.product_id)
            .where(*_owned(uid, strategy_id))
        ).first()
        if owns is None:
            raise StrategyNotFound(str(strategy_id))

    since = now - timedelta(days=int(days))
    rows = _lead_rows(db, uid, strategy_id, since)

    buckets: dict[str, list[float]] = {stage: [] for stage in STAGES}
    totals: list[float] = []
    booked = 0
    no_batch = 0
    for row in rows:
        stages, click = _stage_hours(row)
        if row.batch_created_at is None:
            no_batch += 1
        for stage, value in stages.items():
            if value is not None:
                buckets[stage].append(value)
        if row.booked_at is not None:
            booked += 1
            total = _hours(click, row.booked_at)
            if total is not None:
                totals.append(total)

    stages_out = [
        {"stage": stage, "label": STAGE_LABELS[stage], **_summary(buckets[stage])}
        for stage in STAGES
    ]
    return {
        "days": int(days),
        "generated_at": now.isoformat(),
        "leads_scanned": len(rows),
        "scan_limit": SCAN_LIMIT,
        "truncated": len(rows) >= SCAN_LIMIT,
        "leads_without_a_batch": no_batch,
        "stages": stages_out,
        "total": {"stage": "total", "label": STAGE_LABELS["total"], **_summary(totals)},
        "claim": _claim(totals, int(window_days), booked),
        "slowest_stage": _slowest(stages_out),
    }


def _slowest(stages_out: list[dict]) -> str | None:
    """The stage with the largest median, among those that have one.

    Reported so the reader does not have to compare six rows by eye -- and so
    that a stage with a big median but n = 1 is visibly one lead, because its
    `n` travels with it in `stages`.
    """
    measured = [s for s in stages_out if s["p50_hours"] is not None]
    if not measured:
        return None
    return max(measured, key=lambda s: s["p50_hours"])["stage"]
