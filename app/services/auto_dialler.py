"""The automatic dialler: each sweep, dial the best callable leads of each
account allowed calling. Spec: docs/features/auto-dialler.md.

OFF BY DEFAULT. A dial needs ALL of:
  * `auto_dialler_enabled` on (this module's own switch);
  * `phone_calling_enabled` on (the channel's switch);
  * the account's plan carrying the phone channel (Scale, or Growth with an
    administrator's grant: `plans.check_send_channel`);
  * a MONTHLY BUDGET, `auto_dialler_monthly_budget_usd`, above 0 and not yet
    used. 0 is "no budget set": nothing is dialled, and the result says so.

NO SEND PATH OF ITS OWN (R-L1). The dial itself is `call_gate.place`, the one
function "Call now" also dials through, and it goes out through
`PhoneChannel.send`. What that function does not ask -- because a person
pressing a button does not need to be asked -- the dialler asks first:
the lead's local send window, daily send approval for the phone channel, the
campaign and sequence stop states, do-not-call, and "has this lead been
called before". `ACCOUNT_GATES` and `LEAD_GATES` are those lists; the spec
has the table of every gate, where it is enforced and the test that proves
the dialler refuses on it.

CONSENT is `phone_calls.consent_ok` and nothing else. There is no way round
it here.

ONE LEAD, ONE DIAL. A row in `auto_dial_claims` is committed BEFORE the dial
(a worker killed mid-sweep must not redial, MEMORY M-110); `lead_id` is unique
so two sweeps at once cannot both take a lead. Only a failure from BEFORE any
request left this process releases the claim. Once a request left, the claim
is final: `refused` when the provider answered no, `unknown` when nobody can
say whether a call was placed (MEMORY M-71's rule: never resend what may have
arrived). `_settle_not_placed` has the table.

A FAILING PROVIDER stops the account, not the leads: every attempt counts
toward the sweep's quota, `BREAKER_FAILURES` not-placed results in a row open
a circuit (`circuit_open`) for `BREAKER_COOLDOWN`, and after it one probe is
allowed.

CALLING HOURS ARE THE LEAD'S. A lead whose time zone is not on its own record
or derivable from its own location is refused (`timezone_unknown`); the
strategy's region, the account's zone and the deployment default (UTC) are
never used to decide when a phone rings.

MONEY. Voice-provider minutes are not in `usage_meter`, so the budget is
estimated here from the account's own call rows: every AI call of the
calendar month (UTC), by "Call now", by a sequence and by the dialler, at its
stored duration x `voice_cost_per_minute`, never less than
`ASSUMED_CALL_MINUTES`. A call with NO stored duration -- in flight, or its
webhook never came -- is held at the provider's limit (`MAX_CALL_MINUTES`),
and the next call is dialled only when the month has room for one that runs
to that limit, so calls in flight cannot take the month past the budget. The
month's remaining money is spread over the days left, and the day's share
over the sweeps left. It is still an estimate, not a cap at the provider.

Logs and results carry ids and counts only: never a name, address or number.
"""

from __future__ import annotations

import math
import time
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.integrations.voice_providers import MAX_CALL_SECONDS
from app.db.models import (
    AutoDialClaim,
    Call,
    ChannelType,
    EnrollmentStatus,
    Lead,
    LeadStatus,
    Message,
    Product,
    Sequence,
    SequenceEnrollment,
    Strategy,
    SuppressionEntry,
    User,
)
from app.services import call_gate, lead_status, system_settings

logger = get_logger("services.auto_dialler")

FLAG = "auto_dialler_enabled"
BUDGET_SETTING = "auto_dialler_monthly_budget_usd"

#: The least any placed call counts for, however short it was, and what a
#: call is expected to cost when the DAY's share is asked whether it has room
#: for one more. The builder's number: one minute.
ASSUMED_CALL_MINUTES = 1.0
#: What a call with NO stored duration is held at, and what the next call
#: must fit in the MONTH's budget: the provider's own limit on a call.
MAX_CALL_MINUTES = MAX_CALL_SECONDS / 60.0
#: A call with no duration this long after it was created is no longer "in
#: flight": it is reported as unsettled and stays charged at the maximum.
UNSETTLED_AFTER = timedelta(seconds=2 * MAX_CALL_SECONDS)
#: Not-placed results in a row (across sweeps) that stop an account, and for
#: how long. After the cool-down ONE probe is dialled; a call that connects
#: closes the circuit.
BREAKER_FAILURES = 3
BREAKER_COOLDOWN = timedelta(hours=2)
#: Refusals of a request (400, 404, 422) in a row, with NO call placed in
#: between, that are read as the provider refusing US (a wrong phone-number
#: id, a request shape it rejects) and not as that many bad numbers. One
#: refusal among calls that connect stays final for its lead.
REFUSAL_STREAK = 5
#: Hard ceiling on dials per account per sweep, whatever the allowance says.
#: Sized so the daily limit of 273 is reachable inside a US calling day
#: (about 22 half-hour sweeps between 9:00 Eastern and 17:00 Pacific).
MAX_DIALS_PER_SWEEP = 15
#: Attempts one lead may get that were refused before the dial for a reason
#: about THAT lead's call (a forbidden phrase in its script). An outage does
#: not count against the lead; a request that left is never retried at all.
MAX_ATTEMPTS = 2
#: Leads read per PAGE, oldest first, AFTER the permanent exclusions
#: (`candidates`); and how many pages one account's sweep reads at most. A
#: sweep pages on while its quota is unfilled, so a block of leads that are
#: refused (no time zone, do-not-call, a stopped enrollment) cannot hide the
#: leads behind it.
SCAN_CAP = 2000
MAX_SCAN_PAGES = 5
#: No new dial is started after this many seconds of a sweep (the task's soft
#: limit is `pipeline_step_timeout_seconds`, 300 by default).
SWEEP_SECONDS = 150
#: What the assistant is asked to do. The same sentence "Call now" uses when
#: the person gives none; the dialler has no step brief of its own.
DIAL_BRIEF = "Introduce the offer and ask for a short meeting."

#: auto_dial_claims.status
CLAIMED, DIALLED, RELEASED, UNKNOWN = "claimed", "dialled", "released", "unknown"
REFUSED = "refused"         # the provider answered no: final, never dialled again
#: The provider refused the ACCOUNT (401, 402, 403, 429): opens the circuit
#: at once, whatever came before.
ACCOUNT_REJECTED = "provider_rejected_account"
#: One refusal of a request (400, 404, 422): final for that lead.
NUMBER_REFUSED = "provider_refused"
#: `REFUSAL_STREAK` such refusals in a row with nothing connecting: the
#: claims of that run are given back under this reason and the circuit
#: opens, as for a refusal of the account.
PROVIDER_REFUSING = "provider_refusing_requests"
#: Reasons that open the circuit by themselves, whatever came before.
_OPENS_AT_ONCE = frozenset({ACCOUNT_REJECTED, PROVIDER_REFUSING})
#: `auto_dial_claims.reason` of a claim whose dial was attempted and not
#: placed by an outage, ours or the provider's. What the circuit counts. A
#: single refusal about one number (`provider_refused`) is NOT here: a list
#: with bad numbers must not pause a provider that is working. A RUN of them
#: is (`PROVIDER_REFUSING`, `refusal_run`).
NOT_PLACED_REASONS = frozenset({"not_placed", "outcome_unknown", ACCOUNT_REJECTED,
                                PROVIDER_REFUSING})
#: `calls.status` values the provider has reported as over.
ENDED_STATUSES = frozenset({"ended"})

#: Lead statuses the dialler calls: sourced-and-verified leads and leads
#: already emailed. A call-only lead (flagged, no email, the `call_only`
#: hold) is called too -- see `_diallable`. Anyone who replied, booked,
#: closed or was dropped is not.
DIALLABLE_STATUSES = frozenset({LeadStatus.VERIFIED, LeadStatus.CONTACTED})


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: datetime) -> datetime:
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(
        timezone.utc)


# ---------------------------------------------------------------------------
# Money
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Budget:
    """One account's calling money for the calendar month of `now` (UTC)."""

    budget: float               # the setting; <= 0 or not a number means none
    rate: float                 # USD per call minute
    month_spent: float          # estimated, every AI call of the account
    today_spent: float
    calls_this_month: int       # calls counted (a never-placed call is not)
    calls_today: int
    days_left: int              # of the month, today included
    held: float = 0.0           # of month_spent: calls not ended, at the limit
    calls_in_flight: int = 0    # held, and young enough to be in progress
    calls_unsettled: int = 0    # held, and too old to be: outcome never reported

    @property
    def settled(self) -> float:
        """Of month_spent: calls the provider ended (their duration, or the
        assumed minute when it reported none)."""
        return max(0.0, self.month_spent - self.held)

    @property
    def is_set(self) -> bool:
        return math.isfinite(self.budget) and self.budget > 0

    @property
    def rate_is_set(self) -> bool:
        return math.isfinite(self.rate) and self.rate > 0

    @property
    def call_cost(self) -> float:
        """What a call is expected to cost (the day's pacing)."""
        return ASSUMED_CALL_MINUTES * self.rate

    @property
    def worst_call_cost(self) -> float:
        """What a call can cost: one that runs to the provider's limit."""
        return MAX_CALL_MINUTES * self.rate

    @property
    def day_share(self) -> float:
        """Today's share: what was left when today began, over the days left."""
        left_at_start_of_day = self.budget - (self.month_spent - self.today_spent)
        return max(0.0, left_at_start_of_day) / max(1, self.days_left)

    @staticmethod
    def _buys(money: float, cost: float) -> int:
        if not (cost > 0 and money > 0 and math.isfinite(money)):
            return 0
        return int(math.floor(money / cost + 1e-9))

    @property
    def calls_month_allowed(self) -> int:
        """Calls the rest of the month's budget holds AT THE LIMIT. Dialling
        stops when this is 0: spend so far, calls in flight held at the
        limit, plus one more call at the limit would pass the budget."""
        return self._buys(self.budget - self.month_spent, self.worst_call_cost)

    @property
    def calls_today_allowed(self) -> int:
        """Calls that may be placed now out of TODAY's share, never more than
        the month's. The share is counted in calls at the limit, with one
        exception: while it has room for an expected (one-minute) call, ONE
        call is allowed -- otherwise a share smaller than a call at the limit
        ($1.67 a day on $50 a month, against $2.25) could never dial. That
        call is then held at the limit until its duration arrives, which is
        what makes a small budget dial one call at a time."""
        room = self.day_share - self.today_spent
        if self._buys(room, self.call_cost) <= 0:
            return 0
        return min(self.calls_month_allowed, max(1, self._buys(room, self.worst_call_cost)))


def _minutes(call_status: str | None, duration_seconds: int | None) -> float:
    """Billable minutes one call row is counted at.

    | the row                                          | counted at          |
    |--------------------------------------------------|---------------------|
    | `failed`: never placed                           | nothing             |
    | a stored duration                                | it, at least 1 min  |
    | ended by the provider, no duration (a no-answer) | ASSUMED_CALL_MINUTES|
    | not ended (queued, ringing, in progress, or an   | MAX_CALL_MINUTES,   |
    |   outcome nobody knows), no duration             |   held until it ends|
    """
    if call_status == "failed":
        return 0.0
    if duration_seconds is not None:
        return max(ASSUMED_CALL_MINUTES, duration_seconds / 60.0)
    return ASSUMED_CALL_MINUTES if call_status in ENDED_STATUSES else MAX_CALL_MINUTES


def _is_held(call_status: str | None, duration_seconds: int | None) -> bool:
    return (duration_seconds is None and call_status != "failed"
            and call_status not in ENDED_STATUSES)


def _number(value) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def budget_state(db: Session, owner_id: uuid.UUID, now: datetime | None = None) -> Budget:
    """This account's month so far. Only rows with `calls.user_id == owner_id`
    are read (R-C4): another account's calls never count."""
    now = _utc(now or _now())
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    next_month = (month_start + timedelta(days=32)).replace(day=1)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    rows = db.execute(
        select(Call.status, Call.duration_seconds, Call.created_at)
        .where(Call.user_id == owner_id,
               Call.created_at >= month_start, Call.created_at < next_month)).all()
    rate = _number(system_settings.get(db, "voice_cost_per_minute"))
    month = today = held = 0.0
    month_calls = today_calls = in_flight = unsettled = 0
    for status, duration, created_at in rows:
        minutes = _minutes(status, duration)
        if minutes <= 0:
            continue
        created = _utc(created_at)
        month += minutes * rate
        month_calls += 1
        if created >= day_start:
            today += minutes * rate
            today_calls += 1
        if _is_held(status, duration):
            held += minutes * rate
            if now - created <= UNSETTLED_AFTER:
                in_flight += 1
            else:
                unsettled += 1
    return Budget(budget=_number(system_settings.get(db, BUDGET_SETTING)), rate=rate,
                  month_spent=month, today_spent=today, calls_this_month=month_calls,
                  calls_today=today_calls, days_left=(next_month - day_start).days,
                  held=held, calls_in_flight=in_flight, calls_unsettled=unsettled)


# ---------------------------------------------------------------------------
# Pacing
# ---------------------------------------------------------------------------


def sweeps_left(now: datetime) -> int:
    """Sweeps from `now` to the end of the UTC day, this one included. The
    day is UTC because the daily call counter is (`reserve_call_slot`)."""
    from app.config import settings  # noqa: PLC0415

    now = _utc(now)
    minutes_left = 24 * 60 - (now.hour * 60 + now.minute)
    return max(1, math.ceil(minutes_left / max(1, int(settings.beat_sweep_minutes))))


def per_sweep_quota(day_remaining: int, now: datetime) -> int:
    """Dials this sweep may make: the day's remaining allowance spread evenly
    over the sweeps left, never above `MAX_DIALS_PER_SWEEP`."""
    if day_remaining <= 0:
        return 0
    return min(MAX_DIALS_PER_SWEEP, math.ceil(day_remaining / sweeps_left(now)))


# ---------------------------------------------------------------------------
# Account gates
# ---------------------------------------------------------------------------


@dataclass
class Account:
    """What a sweep knows about one account before it reads a lead."""

    owner: User
    budget: Budget
    slots_left: int = 0

    @property
    def day_remaining(self) -> int:
        """Dials left today: the smaller of the daily call limit's room and
        what today's share of the money buys."""
        return max(0, min(self.slots_left, self.budget.calls_today_allowed))


def _gate_dialler_on(db: Session, account: Account, now: datetime) -> str | None:
    return None if system_settings.get(db, FLAG) else "dialler_off"


def _gate_calling_on(db: Session, account: Account, now: datetime) -> str | None:
    return None if system_settings.get(db, "phone_calling_enabled") else "calling_off"


def _gate_suspended(db: Session, account: Account, now: datetime) -> str | None:
    return "account_suspended" if account.owner.is_suspended else None


def _gate_plan(db: Session, account: Account, now: datetime) -> str | None:
    from app.core.plans import PlanLimitExceeded, check_send_channel  # noqa: PLC0415

    try:
        check_send_channel(account.owner, "phone")
    except PlanLimitExceeded:
        return "plan_not_entitled"
    return None


def _gate_paused(db: Session, account: Account, now: datetime) -> str | None:
    from app.services import voice_twin  # noqa: PLC0415

    return "calls_paused" if voice_twin.calls_paused(db, account.owner.id) else None


def _gate_provider(db: Session, account: Account, now: datetime) -> str | None:
    from app.integrations import voice_providers  # noqa: PLC0415

    vapi, eleven = voice_providers.get_clients(db, account.owner.id)
    if vapi is not None:
        return None
    # An automatic call goes through Vapi alone (`call_gate.place`): one
    # provider, so a failover cannot ring a person twice, and the only one
    # whose request caps the call's length -- which is what the budget holds
    # a call in flight at. ElevenLabs alone is refused, by name.
    return "no_capped_provider" if (eleven is not None and eleven.can_call) else "no_provider"


def _gate_budget_set(db: Session, account: Account, now: datetime) -> str | None:
    # FAILS CLOSED: no budget on record is not "unlimited", and neither is a
    # stored value that is not a finite amount (inf, nan).
    return None if account.budget.is_set else "no_budget"


def _gate_rate(db: Session, account: Account, now: datetime) -> str | None:
    # A rate of 0 would make every call free and the budget endless.
    return None if account.budget.rate_is_set else "no_call_rate"


def _money_known(account: Account) -> bool:
    return account.budget.is_set and account.budget.rate_is_set


def _gate_month_money(db: Session, account: Account, now: datetime) -> str | None:
    """Spend so far (calls in flight held at the provider's limit) + one more
    call at that limit would pass the month's budget: stopped until a call in
    flight reports a shorter duration, or for the rest of the month."""
    if _money_known(account) and account.budget.calls_month_allowed <= 0:
        return "budget_spent"
    return None


def _gate_day_money(db: Session, account: Account, now: datetime) -> str | None:
    """Today's share of what is left is used; tomorrow has its own."""
    if (_money_known(account) and account.budget.calls_month_allowed > 0
            and account.budget.calls_today_allowed <= 0):
        return "budget_share_spent"
    return None


def _gate_daily_limit(db: Session, account: Account, now: datetime) -> str | None:
    return "daily_limit_reached" if account.slots_left <= 0 else None


def _gate_send_approval(db: Session, account: Account, now: datetime) -> str | None:
    """Daily send approval, phone channel: an automatic call goes out only on
    a day the account approved automatic calling. A lookup that fails holds
    (fails closed)."""
    from app.services import daily_send_approval  # noqa: PLC0415

    try:
        hold = daily_send_approval.channel_hold(db, account.owner.id, "phone", now)
    except Exception as exc:  # noqa: BLE001 -- the class only
        db.rollback()
        logger.error("auto_dialler_approval_check_failed", owner_id=str(account.owner.id),
                     error=type(exc).__name__)
        return "send_approval_unavailable"
    if hold is None:
        return None
    return {daily_send_approval.SEND_RESULT_AWAITING: "awaiting_send_approval",
            daily_send_approval.SEND_RESULT_DECLINED: "send_approval_declined",
            daily_send_approval.SEND_RESULT_CHANNEL: "channel_not_approved",
            }.get(hold.result, "awaiting_send_approval")


def failure_streak(db: Session, owner_id: uuid.UUID) -> tuple[int, datetime | None]:
    """(not-placed results in a row, when the newest was) over this
    account's most recent dial outcomes, newest first, up to
    `BREAKER_FAILURES`. A dial that connected ends the run. A refusal of the
    ACCOUNT counts as a full run by itself. Claims a gate refused before any
    dial, and refusals about one number, are not outcomes and are not read.

    The order is the order the dials were made in: `_settle` stamps each
    dial of a sweep one microsecond after the one before."""
    rows = db.execute(
        select(AutoDialClaim.status, AutoDialClaim.settled_at, AutoDialClaim.reason)
        .where(AutoDialClaim.owner_id == owner_id, AutoDialClaim.settled_at.isnot(None),
               or_(AutoDialClaim.status == DIALLED,
                   AutoDialClaim.reason.in_(NOT_PLACED_REASONS)))
        .order_by(AutoDialClaim.settled_at.desc(), AutoDialClaim.claimed_at.desc(),
                  AutoDialClaim.id)
        .limit(BREAKER_FAILURES)).all()
    streak, newest = 0, None
    for status, settled_at, reason in rows:
        if status == DIALLED:
            break
        newest = newest or _utc(settled_at)
        if reason in _OPENS_AT_ONCE:
            streak = BREAKER_FAILURES
            break
        streak += 1
    return streak, newest


def _refusal_rows(db: Session, owner_id: uuid.UUID) -> list[tuple]:
    """This account's newest dial outcomes that bear on the refusal run,
    newest first: calls that connected, single refusals, and claims a run
    already gave back. An unknown outcome or an outage is not read: it
    neither extends the run nor ends it (they have their own count)."""
    return list(db.execute(
        select(AutoDialClaim.id, AutoDialClaim.status, AutoDialClaim.reason)
        .where(AutoDialClaim.owner_id == owner_id, AutoDialClaim.settled_at.isnot(None),
               or_(AutoDialClaim.status == DIALLED,
                   AutoDialClaim.reason.in_((NUMBER_REFUSED, PROVIDER_REFUSING))))
        .order_by(AutoDialClaim.settled_at.desc(), AutoDialClaim.claimed_at.desc(),
                  AutoDialClaim.id)
        .limit(REFUSAL_STREAK)).all())


def refusal_run(db: Session, owner_id: uuid.UUID) -> list[uuid.UUID]:
    """The claims of this account's current run of refused requests: newest
    first, back to the last call that connected, at most `REFUSAL_STREAK`."""
    run: list[uuid.UUID] = []
    for claim_id, status, _reason in _refusal_rows(db, owner_id):
        if status == DIALLED:
            break
        run.append(claim_id)
    return run


def refusal_streak(db: Session, owner_id: uuid.UUID) -> int:
    return len(refusal_run(db, owner_id))


def circuit_cause(db: Session, owner_id: uuid.UUID) -> str | None:
    """Why this account's run of failures is long enough to open the
    circuit, whether or not the cool-down has passed: `PROVIDER_REFUSING`,
    `ACCOUNT_REJECTED`, or "dials_not_placed" (outages and unknown
    outcomes). None when it is not."""
    streak, _newest = failure_streak(db, owner_id)
    if streak < BREAKER_FAILURES:
        return None
    newest = db.execute(
        select(AutoDialClaim.reason)
        .where(AutoDialClaim.owner_id == owner_id, AutoDialClaim.settled_at.isnot(None),
               AutoDialClaim.reason.in_(NOT_PLACED_REASONS))
        .order_by(AutoDialClaim.settled_at.desc(), AutoDialClaim.claimed_at.desc(),
                  AutoDialClaim.id).limit(1)).scalar()
    return newest if newest in _OPENS_AT_ONCE else "dials_not_placed"


def _give_back_refusal_run(db: Session, owner_id: uuid.UUID) -> int:
    """If this account's refused requests now make a full run, give every
    lead of it back and return how many; else 0. Safe because a 4xx is a
    definite answer that nothing was placed: nobody was rung, the slot was
    already returned and the call row is `failed`. The claims keep their
    `settled_at`, so the cool-down runs from the newest refusal."""
    run = refusal_run(db, owner_id)
    if len(run) < REFUSAL_STREAK:
        return 0
    db.execute(update(AutoDialClaim)
               .where(AutoDialClaim.id.in_(run), AutoDialClaim.owner_id == owner_id,
                      AutoDialClaim.status == REFUSED)
               .values(status=RELEASED, reason=PROVIDER_REFUSING,
                       attempts=AutoDialClaim.attempts - 1)
               .execution_options(synchronize_session=False))
    db.commit()
    return len(run)


def _gate_circuit(db: Session, account: Account, now: datetime) -> str | None:
    """The provider (or our side of it) has not placed the last
    `BREAKER_FAILURES` dials: nothing is asked again until the cool-down has
    passed, and then one probe (`_dial_account`)."""
    streak, newest = failure_streak(db, account.owner.id)
    # `newest` carries the dial's place in its sweep as microseconds
    # (`_settle`), so the cool-down is measured from its second.
    if (streak >= BREAKER_FAILURES and newest is not None
            and now - newest.replace(microsecond=0) < BREAKER_COOLDOWN):
        return "circuit_open"
    return None


#: Every reason a whole account dials nothing this sweep, in the order they
#: are reported. Removing an entry removes that refusal (each has its test).
ACCOUNT_GATES: tuple[Callable[[Session, Account, datetime], str | None], ...] = (
    _gate_dialler_on,
    _gate_calling_on,
    _gate_suspended,
    _gate_plan,
    _gate_paused,
    _gate_provider,
    _gate_budget_set,
    _gate_rate,
    _gate_month_money,
    _gate_day_money,
    _gate_daily_limit,
    _gate_send_approval,
    _gate_circuit,
)


def account_state(db: Session, owner: User, now: datetime) -> Account:
    from app.services import phone_calls  # noqa: PLC0415

    limit = int(system_settings.get(db, "phone_daily_call_limit") or 0)
    return Account(owner=owner, budget=budget_state(db, owner.id, now),
                   slots_left=max(0, limit - phone_calls.calls_used_today(owner.id, now)))


def account_blockers(db: Session, account: Account, now: datetime) -> list[str]:
    """Every reason this account dials nothing now ([] = it may dial)."""
    return [reason for gate in ACCOUNT_GATES
            if (reason := gate(db, account, now)) is not None]


# ---------------------------------------------------------------------------
# Lead gates
# ---------------------------------------------------------------------------


def _diallable(lead: Lead) -> bool:
    return lead.status in DIALLABLE_STATUSES or lead_status.is_call_only(lead)


def _lead_state(db: Session, owner: User, lead: Lead, strategy: Strategy | None,
                now: datetime) -> str | None:
    from app.services import sequence_engine as engine  # noqa: PLC0415

    if lead.status is LeadStatus.DROPPED:
        return "lead_dropped"
    if lead.status in engine.CLOSED_STATUSES:
        return "lead_closed"
    if not _diallable(lead):
        return "lead_status_not_diallable"
    return None


def _campaign(db: Session, owner: User, lead: Lead, strategy: Strategy | None,
              now: datetime) -> str | None:
    from app.services import sequence_engine as engine  # noqa: PLC0415

    if strategy is None or strategy.campaign_state != engine.CAMPAIGN_ACTIVE:
        return "campaign_paused"
    return None


def _earlier_call(db: Session, owner: User, lead: Lead, strategy: Strategy | None,
                  now: datetime) -> str | None:
    """Any call row of this lead that was, or may have been, placed -- by
    "Call now", by a sequence or by the dialler. A row marked `failed` was
    never placed (`phone_calls.mark_send_failed`) and does not count."""
    found = db.execute(select(Call.id).where(Call.lead_id == lead.id, Call.status != "failed")
                       .limit(1)).first()
    return "already_called" if found else None


def _phone_sequence(db: Session, owner: User, lead: Lead, strategy: Strategy | None,
                    now: datetime) -> str | None:
    """A lead with a phone step of a sequence -- queued, sent or stopped -- is
    that sequence's to call, not the dialler's."""
    found = db.execute(select(Message.id).where(Message.lead_id == lead.id,
                                                Message.channel == ChannelType.PHONE)
                       .limit(1)).first()
    return "in_phone_sequence" if found else None


def _claim_of(db: Session, lead_id: uuid.UUID) -> AutoDialClaim | None:
    return db.execute(select(AutoDialClaim).where(AutoDialClaim.lead_id == lead_id)
                      ).scalar_one_or_none()


def _claimed(db: Session, owner: User, lead: Lead, strategy: Strategy | None,
             now: datetime) -> str | None:
    claim = _claim_of(db, lead.id)
    if claim is None:
        return None
    if claim.status == RELEASED and claim.attempts < MAX_ATTEMPTS:
        return None
    return "already_claimed"


def _do_not_call(db: Session, owner: User, lead: Lead, strategy: Strategy | None,
                 now: datetime) -> str | None:
    """A person said "do not call me" (`do_not_call.mark`): the number is on
    the suppression list under that reason, in every form it is written."""
    from app.services import do_not_call  # noqa: PLC0415

    forms = do_not_call.phone_forms(lead.phone)
    if not forms:
        return None
    found = db.execute(select(SuppressionEntry.id).where(
        SuppressionEntry.phone.in_(forms), SuppressionEntry.reason == do_not_call.REASON)
        .limit(1)).first()
    return "do_not_call" if found else None


def _sequence_stops(db: Session, owner: User, lead: Lead, strategy: Strategy | None,
                    now: datetime) -> str | None:
    """Outreach to this lead was stopped or put on hold somewhere: a stopped
    enrollment (a reply, a bounce, a removal, a rejected first touch), a
    paused one (out of office), or an enrollment in a sequence that is
    paused or completed. The dialler does not call past any of them."""
    from app.services import sequence_engine as engine  # noqa: PLC0415

    rows = db.execute(
        select(SequenceEnrollment.status, Sequence.status)
        .join(Sequence, Sequence.id == SequenceEnrollment.sequence_id)
        .where(SequenceEnrollment.lead_id == lead.id)).all()
    if any(status is EnrollmentStatus.STOPPED for status, _ in rows):
        return "enrollment_stopped"
    if any(status is EnrollmentStatus.PAUSED for status, _ in rows):
        return "enrollment_paused"
    if any(seq_status in engine.STOPPED_SEQUENCE_STATUSES for _, seq_status in rows):
        return "sequence_stopped"
    return None


def _stale_role(db: Session, owner: User, lead: Lead, strategy: Strategy | None,
                now: datetime) -> str | None:
    from app.services import champion_tracker  # noqa: PLC0415

    if champion_tracker.enabled(db) and champion_tracker.staleness_hold(db, lead, now):
        return "stale_role"
    return None


def _shared_gate(db: Session, owner: User, lead: Lead, strategy: Strategy | None,
                 now: datetime) -> str | None:
    """The lead-side checks of the list "Call now" uses (`call_gate.CHECKS`):
    customer, number, suppression, exclusions, departure, earlier opt-out and
    CONSENT. `call_gate.place` runs the whole list again at the dial."""
    refused = call_gate.refusal(db, owner, lead, DIAL_BRIEF, scope=call_gate.LEAD)
    return refused.code if refused is not None else None


#: Where a lead's time zone may come from for a call: its own record, or its
#: own location. Nothing borrowed.
OWN_ZONE_SOURCES = frozenset({"lead_recorded", "lead_location"})


def _window(db: Session, owner: User, lead: Lead, strategy: Strategy | None,
            now: datetime) -> str | None:
    """The lead's LOCAL send window under the resolved compliance rules for
    the phone channel (weekdays 9-17 by default), then the account's own
    sending window if it set one. "Call now" skips both; the dialler never
    does."""
    from app.services import compliance_rules, lead_timezone, send_time  # noqa: PLC0415
    from app.services import sequence_engine as engine  # noqa: PLC0415

    rules = compliance_rules.resolve(db, lead, ChannelType.PHONE.value, strategy)
    if rules.window_empty:
        return "no_send_window"
    # The hour a phone rings is decided by where THAT person is. The email
    # path falls back to the strategy's region, the account's zone and then
    # the deployment default (UTC, where 09:30 is 03:30 in Texas); a call
    # never does: without a zone of the lead's own, no call.
    tz_name, source = lead_timezone.resolve(lead, db)
    if source not in OWN_ZONE_SOURCES:
        return "timezone_unknown"
    if not engine.in_send_window(now, tz_name, rules.window):
        return "outside_window"
    override = send_time.override_windows(strategy)
    if override and send_time.enabled(db) and not send_time.Scorer(override).preferred(
            now.astimezone(ZoneInfo(tz_name))):
        return "outside_owner_window"
    return None


#: Every reason ONE lead is not dialled, in the order they are reported.
#: Removing an entry removes that refusal (each has its test).
LEAD_GATES: tuple[Callable[[Session, User, Lead, Strategy | None, datetime], str | None], ...] = (
    _lead_state,
    _campaign,
    _earlier_call,
    _phone_sequence,
    _claimed,
    _do_not_call,
    _sequence_stops,
    _stale_role,
    _shared_gate,
    _window,
)


def lead_refusal(db: Session, owner: User, lead: Lead, now: datetime,
                 strategy: Strategy | None = None) -> str | None:
    """Why this lead is not dialled now, or None. Reads only. A check that
    cannot be read REFUSES (`gate_error`): never dialled unchecked."""
    strategy = strategy or db.get(Strategy, lead.strategy_id)
    try:
        for gate in LEAD_GATES:
            reason = gate(db, owner, lead, strategy, now)
            if reason is not None:
                return reason
    except Exception as exc:  # noqa: BLE001 -- the class only: text can quote a row
        db.rollback()
        logger.error("auto_dialler_gate_failed", lead_id=str(lead.id),
                     error=type(exc).__name__)
        return "gate_error"
    return None


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


def _owned_leads(owner_id: uuid.UUID):
    """Every lead of ONE account (R-C4: the owner filter is part of the
    query, through the strategy's product, never a later check)."""
    return (select(Lead)
            .join(Strategy, Strategy.id == Lead.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .where(Product.user_id == owner_id))


def candidates(owner_id: uuid.UUID, *, require_consent: bool = True,
               after: tuple[datetime, uuid.UUID] | None = None):
    """ONE PAGE of the leads of one account a sweep reads: oldest first, at
    most `SCAN_CAP`. `after` is the `(created_at, id)` of the last lead of the
    page before; the order is total and stable, and the owner filter is in
    every page.

    Everything that can NEVER become diallable by waiting is excluded in the
    query, so the cap applies to leads that could be dialled and an old
    refused lead cannot hide a newer one: no phone on record, a status the
    dialler does not call (dropped, closed, replied ...), a paused campaign,
    a claim that is final, any earlier call that was or may have been placed,
    a phone step of a sequence, and -- while `phone_require_consent` is on --
    no recorded consent. Refusals that can lift (the window, a paused
    enrollment, an exclusion list) are left to the gates.

    A pre-filter only: every lead it returns still passes `lead_refusal`,
    and `phone_calls.consent_ok` still decides consent at the gate. The
    owner filter is part of the query (R-C4).
    """
    from app.services import sequence_engine as engine  # noqa: PLC0415

    call_only = and_(
        Lead.status == LeadStatus.FLAGGED,
        or_(Lead.email.is_(None), Lead.email == ""),
        Lead.enrichment_json[lead_status.STATUS_HOLD].as_string() == lead_status.CALL_ONLY)
    final_claim = select(AutoDialClaim.lead_id).where(
        or_(AutoDialClaim.status != RELEASED, AutoDialClaim.attempts >= MAX_ATTEMPTS))
    called = select(Call.lead_id).where(Call.lead_id.isnot(None), Call.status != "failed")
    phone_step = select(Message.lead_id).where(Message.channel == ChannelType.PHONE)
    query = (_owned_leads(owner_id)
             .where(Lead.phone.isnot(None), Lead.phone != "",
                    or_(Lead.status.in_(DIALLABLE_STATUSES), call_only),
                    Strategy.campaign_state == engine.CAMPAIGN_ACTIVE,
                    Lead.id.notin_(final_claim),
                    Lead.id.notin_(called),
                    Lead.id.notin_(phone_step)))
    if require_consent:
        query = query.where(Lead.phone_consent_at.isnot(None))
    if after is not None:
        created_at, lead_id = after
        query = query.where(or_(Lead.created_at > created_at,
                                and_(Lead.created_at == created_at, Lead.id > lead_id)))
    return query.order_by(Lead.created_at, Lead.id).limit(SCAN_CAP)


def _age(lead: Lead) -> datetime:
    when = lead.created_at
    return _utc(when) if when is not None else datetime.min.replace(tzinfo=timezone.utc)


def ranked(db: Session, owner_id: uuid.UUID, leads: list[Lead]) -> list[Lead]:
    """Best call score first (`call_sheet.score_of`, the score the call sheet
    ranks by); ties go to the older lead, then the id."""
    from app.services import call_sheet  # noqa: PLC0415

    icps = call_sheet._icps(db, owner_id)
    scored = [(-call_sheet.score_of(lead, icps.get(lead.strategy_id)).total, _age(lead),
               str(lead.id), lead) for lead in leads]
    return [row[3] for row in sorted(scored, key=lambda row: row[:3])]


def accounts(db: Session) -> list[User]:
    """Every account that owns a strategy, oldest first."""
    owners = select(Product.user_id).join(Strategy, Strategy.product_id == Product.id)
    return list(db.execute(select(User).where(User.id.in_(owners))
                           .order_by(User.created_at, User.id)).scalars())


# ---------------------------------------------------------------------------
# The claim
# ---------------------------------------------------------------------------


def _claim(db: Session, owner_id: uuid.UUID, lead_id: uuid.UUID,
           now: datetime) -> uuid.UUID | None:
    """Take this lead for one dial and COMMIT, or None when it is taken.

    A first claim is an INSERT the unique `lead_id` arbitrates; a lead whose
    earlier dial definitely failed is re-taken by a conditional UPDATE, so of
    two sweeps only the one whose statement moved the row may dial."""
    existing = _claim_of(db, lead_id)
    if existing is None:
        try:
            with db.begin_nested():
                row = AutoDialClaim(owner_id=owner_id, lead_id=lead_id, status=CLAIMED,
                                    attempts=1, claimed_at=now)
                db.add(row)
                db.flush()
        except IntegrityError:
            return None
        db.commit()
        return row.id
    taken = db.execute(
        update(AutoDialClaim)
        .where(AutoDialClaim.id == existing.id, AutoDialClaim.status == RELEASED,
               AutoDialClaim.attempts < MAX_ATTEMPTS)
        .values(status=CLAIMED, attempts=AutoDialClaim.attempts + 1, claimed_at=now,
                settled_at=None, reason=None)
        .execution_options(synchronize_session=False))
    db.commit()
    return existing.id if taken.rowcount == 1 else None


def _settle(db: Session, claim_id: uuid.UUID, status: str, now: datetime, *,
            reason: str | None = None, call_id: uuid.UUID | None = None,
            give_back_attempt: bool = False, order: int = 0) -> None:
    """`order` is the dial's place in its sweep: every claim of a sweep would
    otherwise carry the sweep's one `now`, and "the newest three" (the
    circuit) would be decided by a random id."""
    values: dict = {"status": status, "settled_at": now + timedelta(microseconds=order),
                    "reason": (reason or None)}
    if call_id is not None:
        values["call_id"] = call_id
    if give_back_attempt:
        values["attempts"] = AutoDialClaim.attempts - 1
    db.execute(update(AutoDialClaim).where(AutoDialClaim.id == claim_id).values(**values)
               .execution_options(synchronize_session=False))
    db.commit()


# ---------------------------------------------------------------------------
# The sweep
# ---------------------------------------------------------------------------


def _settle_not_placed(db: Session, claim_id: uuid.UUID, exc: call_gate.CallNotPlaced,
                       now: datetime, order: int = 0) -> str:
    """What a dial that was not placed does to the claim. Returns "unknown"
    or "failed" (the counter it goes in).

    | what happened                               | claim      | lead's attempts | circuit       |
    |---------------------------------------------|------------|-----------------|---------------|
    | UNKNOWN: a request left, no usable answer   | `unknown`  | final           | counts        |
    | REFUSED: the provider said no to THIS call  | `refused`  | final           | not counted   |
    | ... `REFUSAL_STREAK` of them, none connected| `released` | given back      | opens         |
    | REJECTED_US: it refused the ACCOUNT         | `released` | given back      | opens at once |
    | NOTHING_SENT, about this lead's own script  | `released` | counted         | not counted   |
    | NOTHING_SENT, an outage (ours or theirs)    | `released` | given back      | counts        |

    The daily slot and the call row are settled in `call_gate.place`: kept
    for UNKNOWN, given back / marked failed for the rest. A released claim
    is one where nobody can have been rung.
    """
    if exc.outcome == call_gate.UNKNOWN:
        _settle(db, claim_id, UNKNOWN, now, reason=exc.code, call_id=exc.call_id, order=order)
        return "unknown"
    if exc.outcome == call_gate.REFUSED:
        _settle(db, claim_id, REFUSED, now, reason=exc.code, call_id=exc.call_id, order=order)
        return "failed"
    _settle(db, claim_id, RELEASED, now, reason=exc.code, call_id=exc.call_id,
            give_back_attempt=not exc.lead_fault, order=order)
    return "failed"


def _dial_account(db: Session, owner: User, now: datetime, deadline: float,
                  clock: Callable[[], float]) -> dict:
    out: dict = {"blocked": None, "quota": 0, "dialled": 0, "failed": 0, "unknown": 0,
                 "refused": {}, "stopped_early": False, "scan_limit_reached": False}
    account = account_state(db, owner, now)
    blockers = account_blockers(db, account, now)
    if blockers:
        out["blocked"] = blockers[0]
        return out
    quota = out["quota"] = per_sweep_quota(account.day_remaining, now)
    owner_id = owner.id
    refused: Counter[str] = Counter()
    # The run of not-placed dials carries over from earlier sweeps, so after
    # a cool-down ONE failed probe re-opens the circuit.
    state = {"streak": min(failure_streak(db, owner_id)[0], BREAKER_FAILURES - 1), "order": 0}
    require_consent = bool(system_settings.get(db, "phone_require_consent"))
    after: tuple[datetime, uuid.UUID] | None = None
    # Page through the account's candidates, oldest first and best score
    # first inside a page, until the quota is filled, the account's time is
    # used, something stops the account, or `MAX_SCAN_PAGES` are read.
    for page_no in range(MAX_SCAN_PAGES):
        page = list(db.execute(candidates(owner_id, require_consent=require_consent,
                                          after=after)).scalars())
        if not page:
            break
        after = (page[-1].created_at, page[-1].id)
        full_page = len(page) >= SCAN_CAP
        if not _dial_page(db, owner, now, deadline, clock, ranked(db, owner_id, page), quota,
                          out, refused, state):
            break
        if not full_page:
            break
        if page_no == MAX_SCAN_PAGES - 1:
            out["scan_limit_reached"] = True
            logger.warning("auto_dialler_scan_limit_reached", owner_id=str(owner_id),
                           pages=MAX_SCAN_PAGES)
    out["refused"] = dict(refused)
    return out


def _dial_page(db: Session, owner: User, now: datetime, deadline: float,
               clock: Callable[[], float], leads: list[Lead], quota: int, out: dict,
               refused: Counter, state: dict) -> bool:
    """Dial one page of ranked leads. False = stop the account for this
    sweep (quota filled, time used, or something stopped the account)."""
    owner_id = owner.id
    for lead in leads:
        # Every ATTEMPT counts, placed or not: a failing provider is asked
        # no more often than a working one.
        if out["dialled"] + out["unknown"] + out["failed"] >= quota:
            return False
        if clock() > deadline:
            out["stopped_early"] = True
            return False
        lead_id = lead.id
        reason = lead_refusal(db, owner, lead, now)
        if reason is not None:
            refused[reason] += 1
            continue
        claim_id = _claim(db, owner_id, lead_id, now)
        if claim_id is None:
            refused["already_claimed"] += 1
            continue
        state["order"] += 1
        order = state["order"]
        try:
            call = call_gate.place(db, owner, lead, DIAL_BRIEF, now=now, automatic=True)
        except call_gate.CallRefused as exc:
            # A gate refused at the dial (the state moved since the read
            # above). Nothing was dialled: the claim goes back whole.
            _settle(db, claim_id, RELEASED, now, reason=exc.code, give_back_attempt=True,
                    order=order)
            refused[exc.code] += 1
            if exc.code in _ACCOUNT_STOPS:
                out["blocked"] = exc.code
                return False
            continue
        except call_gate.CallNotPlaced as exc:
            counter = _settle_not_placed(db, claim_id, exc, now, order)
            out[counter] += 1
            logger.warning("auto_dialler_outcome_unknown" if counter == "unknown"
                           else "auto_dialler_dial_failed", owner_id=str(owner_id),
                           lead_id=str(lead_id), claim_id=str(claim_id), reason=exc.code,
                           outcome=exc.outcome)
            if exc.outcome == call_gate.REFUSED:
                # Final for this lead -- unless it completes a run of
                # refusals with nothing connecting: then the provider is
                # refusing US, and the whole run goes back.
                given_back = _give_back_refusal_run(db, owner_id)
                if given_back:
                    out["blocked"] = "circuit_open"
                    logger.error("auto_dialler_circuit_open", owner_id=str(owner_id),
                                 failures=given_back, reason=PROVIDER_REFUSING)
                    return False
            if exc.code in NOT_PLACED_REASONS:
                state["streak"] = (BREAKER_FAILURES if exc.code == ACCOUNT_REJECTED
                                   else state["streak"] + 1)
                if state["streak"] >= BREAKER_FAILURES:
                    out["blocked"] = "circuit_open"
                    logger.error("auto_dialler_circuit_open", owner_id=str(owner_id),
                                 failures=state["streak"], reason=exc.code)
                    return False
            continue
        state["streak"] = 0
        _settle(db, claim_id, DIALLED, now, call_id=call.id, order=order)
        out["dialled"] += 1
        logger.info("auto_dialler_dialled", owner_id=str(owner_id), lead_id=str(lead_id),
                    call_id=str(call.id))
    return True


#: Refusals at the dial that are true for every further lead of the account
#: this sweep: stop instead of claiming and releasing each one.
_ACCOUNT_STOPS = frozenset({"daily_limit_reached", "no_capped_provider"} | {
    check.code for check in call_gate.CHECKS if check.scope == call_gate.ACCOUNT})


def _in_turn(owners: list[User], now: datetime) -> list[User]:
    """The accounts, starting one further along each sweep: deterministic
    from the sweep's time, so no account is always last."""
    from app.config import settings  # noqa: PLC0415

    if not owners:
        return owners
    sweep_no = int(now.timestamp() // (60 * max(1, int(settings.beat_sweep_minutes))))
    start = sweep_no % len(owners)
    return owners[start:] + owners[:start]


def sweep(db: Session, now: datetime | None = None, *,
          clock: Callable[[], float] = time.monotonic) -> dict:
    """One pass over every account. The beat task and
    `scripts/auto_dialler.py --run-once --apply` both call exactly this.

    While `auto_dialler_enabled` is off it returns `{"skipped": "disabled"}`
    after that one settings read. Otherwise `{"accounts", "dialled",
    "results": {owner id: {blocked, quota, dialled, failed, unknown, refused,
    stopped_early}}}` -- ids and counts only.

    TIME IS SHARED OUT: each account may start dials until its share of the
    sweep's remaining `SWEEP_SECONDS` is used (the time left over the
    accounts left), and the starting account moves on by one each sweep
    (`_in_turn`), so one busy account cannot leave the others undialled.
    """
    if not system_settings.get(db, FLAG):
        return {"skipped": "disabled"}
    now = _utc(now or _now())
    started = clock()
    results: dict[str, dict] = {}
    owners = _in_turn(accounts(db), now)
    for position, owner in enumerate(owners):
        owner_id = str(owner.id)
        begun = clock()
        left = max(0.0, SWEEP_SECONDS - (begun - started))
        deadline = begun + left / (len(owners) - position)
        try:
            results[owner_id] = _dial_account(db, owner, now, deadline, clock)
        except Exception as exc:  # noqa: BLE001 -- one account must not stop the rest
            db.rollback()
            logger.error("auto_dialler_account_failed", owner_id=owner_id,
                         error=type(exc).__name__)
            results[owner_id] = {"blocked": "error", "quota": 0, "dialled": 0, "failed": 0,
                                 "unknown": 0, "refused": {}, "stopped_early": False,
                                 "scan_limit_reached": False}
    summary = {"accounts": len(results),
               "dialled": sum(r["dialled"] for r in results.values()),
               "failed": sum(r["failed"] for r in results.values()),
               "unknown": sum(r["unknown"] for r in results.values()),
               "results": results}
    logger.info("auto_dialler_sweep_complete", accounts=summary["accounts"],
                dialled=summary["dialled"], failed=summary["failed"],
                unknown=summary["unknown"],
                blocked=sum(1 for r in results.values() if r["blocked"]))
    return summary


# ---------------------------------------------------------------------------
# The dry run
# ---------------------------------------------------------------------------


def report(db: Session, now: datetime | None = None) -> dict:
    """What a sweep at `now` would meet, without dialling, claiming, reserving
    or writing anything. Per account: what blocks it, the month's estimated
    spend against the budget, today's calls and how many today's share
    allows; per strategy: leads, leads with a dialable number, leads eligible
    now, and a count per refusal reason. Ids and counts only.

    At most `SCAN_CAP` leads with a phone are read per account (oldest
    first); `not_read` says how many were left.
    """
    from app.services import phone_calls  # noqa: PLC0415

    now = _utc(now or _now())
    out: dict = {
        "now": now.isoformat(),
        "switches": {"phone_calling_enabled": bool(system_settings.get(db, "phone_calling_enabled")),
                     FLAG: bool(system_settings.get(db, FLAG)),
                     "phone_require_consent": bool(system_settings.get(db, "phone_require_consent"))},
        "daily_call_limit": int(system_settings.get(db, "phone_daily_call_limit") or 0),
        "sweeps_left_today": sweeps_left(now),
        "accounts": [],
    }
    for owner in accounts(db):
        account = account_state(db, owner, now)
        blockers = account_blockers(db, account, now)
        owner_id = owner.id
        strategies: dict[uuid.UUID, dict] = {}

        def entry(strategy_id: uuid.UUID) -> dict:
            return strategies.setdefault(strategy_id, {
                "strategy_id": str(strategy_id), "leads": 0, "with_number": 0,
                "passing_lead_gates": 0, "eligible_now": 0, "refused": Counter()})

        no_phone_flag = case((or_(Lead.phone.is_(None), Lead.phone == ""), 1), else_=0)
        for strategy_id, total, no_phone in db.execute(
                _owned_leads(owner_id)
                .with_only_columns(Lead.strategy_id, func.count(Lead.id),
                                   func.sum(no_phone_flag))
                .group_by(Lead.strategy_id)):
            row = entry(strategy_id)
            row["leads"] = int(total or 0)
            if no_phone:
                row["refused"]["no_number"] += int(no_phone)
        with_phone = _owned_leads(owner_id).where(Lead.phone.isnot(None), Lead.phone != "")
        phone_total = db.execute(select(func.count()).select_from(with_phone.subquery())).scalar()
        read = 0
        for lead in db.execute(with_phone.order_by(Lead.created_at, Lead.id)
                               .limit(SCAN_CAP)).scalars():
            read += 1
            row = entry(lead.strategy_id)
            if phone_calls.e164(lead.phone):
                row["with_number"] += 1
            reason = lead_refusal(db, owner, lead, now)
            if reason is not None:
                row["refused"][reason] += 1
                continue
            row["passing_lead_gates"] += 1
            if not blockers:
                row["eligible_now"] += 1
        budget = account.budget
        out["accounts"].append({
            "owner_id": str(owner_id),
            "plan": str(getattr(owner.plan, "value", owner.plan)),
            "blocked": blockers[0] if blockers else None,
            "blockers": blockers,
            "provider_refusals_in_a_row": refusal_streak(db, owner_id),
            "provider_refusal_limit": REFUSAL_STREAK,
            "circuit_open_because": (circuit_cause(db, owner_id)
                                     if "circuit_open" in blockers else None),
            "budget_usd": round(budget.budget, 2),
            "month_spent_usd": round(budget.month_spent, 2),
            "settled_spend_usd": round(budget.settled, 2),
            "held_for_unfinished_calls_usd": round(budget.held, 2),
            "calls_in_flight": budget.calls_in_flight,
            "calls_never_reported_ended": budget.calls_unsettled,
            "calls_this_month": budget.calls_this_month,
            "calls_today": budget.calls_today,
            "call_slots_left_today": account.slots_left,
            "days_left_in_month": budget.days_left,
            "todays_share_usd": round(budget.day_share, 2),
            "calls_todays_share_allows": budget.calls_today_allowed,
            "calls_months_budget_allows": budget.calls_month_allowed,
            "would_dial_this_sweep": (0 if blockers
                                      else per_sweep_quota(account.day_remaining, now)),
            "not_read": max(0, int(phone_total or 0) - read),
            "strategies": [{**row, "refused": dict(row["refused"])}
                           for row in strategies.values()],
        })
    db.rollback()       # a report leaves nothing behind
    return out
