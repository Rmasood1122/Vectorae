"""The weekly update the kickoff mail promises for a run.

    week_due(started_at, now, last_week_sent=..., ends_at=...) -> week | None
    send_weekly(db, strategy, run_id=..., started_at=..., now=..., enabled=<flag>, ...)

run_notice_template.WEEKLY_PROMISE tells both readers that a weekly update
will follow. A sentence is not a mechanism, so this module is the mechanism,
and tests/test_run_weekly_digest.py fails if the sentence exists without it.

OFF BY DEFAULT, like the kickoff: `enabled` defaults to False.

WHEN. Week N of a run ends N x 7 days after it started. `week_due` answers the
LATEST finished week that has not been sent, so a sweep that missed three
weeks sends one update, not three. Nothing is due before the first full week,
and no week that ends after `ends_at` is ever due. What `ends_at` is -- the
run record's own finish, a campaign's end date, or nothing -- is the caller's
to decide; it is not decided here.

WHO. The same readers as the kickoff -- the owner and every manager --
through the same code (run_notice.deliver), so they cannot drift apart.

WHAT. Counts for ONE strategy, never a name or an address: what was added and
sent inside the week, and where things stand now. `counts_for` filters by the
strategy AND by its owner inside each query (R-C4): a strategy that is not
the stated owner's counts zero. Counts handed in by the caller are read
through the same whitelist (`COUNT_KEYS`), so nothing else in that dict can
reach the mail.

ONCE PER WEEK, PER RECIPIENT. The claim key is `weekly:<week>:owner` for the
owner and `weekly:<week>:manager:<user id>` for each manager
(run_notice.claim_key); see run_notice for the `claim` / `release` contract
(recorded before the send, M-110).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import (
    Lead,
    LeadStatus,
    Message,
    MessageStatus,
    Product,
    Sequence,
    Strategy,
    User,
)
from app.services import run_notice
from app.services import run_notice_template as template
from app.services import run_recipients

__all__ = ["WEEK", "NOT_DUE", "COUNT_KEYS", "week_due", "period", "counts_for", "render",
           "send_weekly"]

WEEK = timedelta(days=7)
NOT_DUE = "not_due"

#: key -> the line it prints. The order here is the order in the mail.
COUNT_KEYS: dict[str, str] = {
    "leads_added": "New leads this week",
    "messages_sent": "Messages sent this week",
    "leads_total": "Leads in this strategy now",
    "leads_verified": "Leads verified and waiting now",
    "leads_contacted": "Leads contacted and awaiting a reply now",
    "leads_replied": "Leads that have replied",
    "meetings_booked": "Meetings booked so far",
    "messages_awaiting_review": "Messages waiting for approval now",
}
_THIS_WEEK = ("leads_added", "messages_sent")


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def week_due(started_at: datetime, now: datetime, *, last_week_sent: int = 0,
             ends_at: datetime | None = None) -> int | None:
    """The latest finished week not yet sent, or None."""
    start = _aware(started_at)
    until = _aware(now)
    if ends_at is not None:
        until = min(until, _aware(ends_at))
    finished = (until - start) // WEEK
    return int(finished) if finished >= 1 and finished > int(last_week_sent or 0) else None


def period(started_at: datetime, week: int) -> tuple[datetime, datetime]:
    """[since, until) of week `week` (1-based) of a run."""
    start = _aware(started_at)
    return start + WEEK * (week - 1), start + WEEK * week


def counts_for(db: Session, strategy: Strategy, *, since: datetime, until: datetime,
               owner_user_id: uuid.UUID | None = None) -> dict[str, int]:
    """The update's numbers for one strategy, owner-filtered in every query.

    `owner_user_id` defaults to the strategy's own owner
    (run_recipients.recipients_for). Passing any other user counts nothing.
    """
    if owner_user_id is None:
        owner_user_id = run_recipients.recipients_for(db, strategy).owner.id

    def leads(*where) -> int:
        return int(db.execute(
            select(func.count(Lead.id))
            .join(Strategy, Strategy.id == Lead.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .where(Lead.strategy_id == strategy.id, Product.user_id == owner_user_id,
                   *where)).scalar() or 0)

    def messages(*where) -> int:
        return int(db.execute(
            select(func.count(Message.id))
            .join(Sequence, Sequence.id == Message.sequence_id)
            .join(Strategy, Strategy.id == Sequence.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .where(Sequence.strategy_id == strategy.id, Product.user_id == owner_user_id,
                   *where)).scalar() or 0)

    return {
        "leads_added": leads(Lead.created_at >= since, Lead.created_at < until),
        "messages_sent": messages(Message.sent_at >= since, Message.sent_at < until),
        "leads_total": leads(),
        "leads_verified": leads(Lead.status == LeadStatus.VERIFIED),
        "leads_contacted": leads(Lead.status == LeadStatus.CONTACTED),
        "leads_replied": leads(Lead.status == LeadStatus.REPLIED),
        "meetings_booked": leads(Lead.status == LeadStatus.MEETING_BOOKED),
        "messages_awaiting_review": messages(
            Message.status == MessageStatus.AWAITING_REVIEW),
    }


def _whitelisted(counts: dict | None) -> dict[str, int]:
    out = {}
    for key in COUNT_KEYS:
        value = (counts or {}).get(key)
        out[key] = max(int(value), 0) if isinstance(value, int) and not isinstance(
            value, bool) else 0
    return out


def render(role: str, *, run_id: str, strategy_name: str, week: int, since: datetime,
           until: datetime, counts: dict | None, reader_name: str | None = None,
           tz_name: str | None = None, covers_manager: bool = False) -> tuple[str, str, str]:
    """The weekly update for one reader: (subject, html, text)."""
    numbers = _whitelisted(counts)
    strategy = template.clean(strategy_name)
    return template.assemble(
        role=role, reader_name=reader_name, covers_manager=covers_manager,
        subject=f"Week {week} update: {strategy} - for you as the {role}",
        intro=[f"This is the weekly update for run {template.clean(run_id, 64)} of the "
               f"strategy for \"{strategy}\"."],
        sections=[
            (f"Week {week}", [f"From {template.when_text(since, tz_name)}",
                              f"To {template.when_text(until, tz_name)}"]),
            ("This week", [f"{COUNT_KEYS[k]}: {numbers[k]}" for k in _THIS_WEEK]),
            ("Where things stand", [f"{label}: {numbers[k]}"
                                    for k, label in COUNT_KEYS.items() if k not in _THIS_WEEK]),
            ("What happens next", ["These figures count this strategy as a whole, not "
                                   "only what one run added.",
                                   "The next update follows in a week, for as long as "
                                   "this run is being reported on."]),
        ],
        steps=template.steps_for(role, covers_manager))


def send_weekly(db: Session, strategy: Strategy, *, run_id, started_at: datetime,
                now: datetime, last_week_sent: int = 0, ends_at: datetime | None = None,
                counts: dict | None = None, enabled: bool = False,
                claim: run_notice.Claim | None = None,
                release: run_notice.Release | None = None) -> dict:
    """Send the week's update for this run if one is due. Never raises.

    Returns run_notice.deliver's report plus `week`; `status` is
    run_notice.OFF while `enabled` is False and NOT_DUE when no week is due.
    `now` is required: the caller's one clock decides the week.
    """
    blank = {"week": None, template.OWNER: None, template.MANAGER: None,
             "managers": {}, "manager_fallback": None, "failed": []}
    if not enabled:
        return {"status": run_notice.OFF, **blank}
    week = week_due(started_at, now, last_week_sent=last_week_sent, ends_at=ends_at)
    if week is None:
        return {"status": NOT_DUE, **blank}
    since, until = period(started_at, week)

    def build(role: str, reader: User, covers_manager: bool) -> run_notice.Mail:
        numbers = counts if counts is not None else counts_for(
            db, strategy, since=since, until=until)
        return render(role, run_id=str(run_id),
                      strategy_name=run_notice.strategy_name(db, strategy), week=week,
                      since=since, until=until, counts=numbers,
                      reader_name=reader.full_name, tz_name=reader.timezone,
                      covers_manager=covers_manager)

    report = run_notice.deliver(db, strategy, kind=f"weekly:{week}", run_id=str(run_id),
                                build=build, claim=claim, release=release)
    report["week"] = week
    return report
