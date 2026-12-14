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
so two sweeps at once cannot both take a lead. A definite failure releases
the claim (retried up to `MAX_ATTEMPTS` dials in all); an outcome nobody can
know -- the request went out, no answer came back -- keeps it for good
(MEMORY M-71's rule: never resend what may have arrived).

MONEY. Voice-provider minutes are not in `usage_meter`, so the budget is
estimated here from the account's own call rows: every AI call of the
calendar month (UTC), by "Call now", by a sequence and by the dialler, at its
stored duration x `voice_cost_per_minute`, never less than
`ASSUMED_CALL_MINUTES` for a call that was placed. The month's remaining
money is spread over the days left, and the day's share over the sweeps left.
It is an estimate, not a cap at the provider: a call in progress can run
longer than the assumed minute (the provider's own limit is
`voice_providers.MAX_CALL_SECONDS`).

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

#: Minutes a placed call is counted at when it has no stored duration yet (it
#: is ringing or in progress, or its webhook never came), and the least any
#: placed call counts for however short it was. Also what the NEXT call is
#: assumed to cost before it is dialled. The builder's number: one minute.
ASSUMED_CALL_MINUTES = 1.0
#: Hard ceiling on dials per account per sweep, whatever the allowance says.
#: Sized so the daily limit of 273 is reachable inside a US calling day
#: (about 22 half-hour sweeps between 9:00 Eastern and 17:00 Pacific).
MAX_DIALS_PER_SWEEP = 15
#: Dials one lead may get in all: the first, and one more after a definite
#: failure. An unknown outcome is never retried, whatever this says.
MAX_ATTEMPTS = 2
#: Leads read per account per sweep, oldest first.
SCAN_CAP = 2000
#: No new dial is started after this many seconds of a sweep (the task's soft
#: limit is `pipeline_step_timeout_seconds`, 300 by default).
SWEEP_SECONDS = 150
#: What the assistant is asked to do. The same sentence "Call now" uses when
#: the person gives none; the dialler has no step brief of its own.
DIAL_BRIEF = "Introduce the offer and ask for a short meeting."

#: auto_dial_claims.status
CLAIMED, DIALLED, RELEASED, UNKNOWN = "claimed", "dialled", "released", "unknown"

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

    budget: float               # the setting; <= 0 means none was set
    rate: float                 # USD per call minute
    month_spent: float          # estimated, every AI call of the account
    today_spent: float
    calls_this_month: int       # calls counted (a never-placed call is not)
    calls_today: int
    days_left: int              # of the month, today included

    @property
    def call_cost(self) -> float:
        """What the next call is assumed to cost."""
        return ASSUMED_CALL_MINUTES * self.rate

    @property
    def day_share(self) -> float:
        """Today's share: what was left when today began, over the days left."""
        left_at_start_of_day = self.budget - (self.month_spent - self.today_spent)
        return max(0.0, left_at_start_of_day) / max(1, self.days_left)

    def _buys(self, money: float) -> int:
        if self.call_cost <= 0 or money <= 0:
            return 0
        return int(math.floor(money / self.call_cost + 1e-9))

    @property
    def calls_month_allowed(self) -> int:
        """Calls the rest of the month's budget buys. Dialling stops when
        this is 0: spend + the next call would pass the budget."""
        return self._buys(self.budget - self.month_spent)

    @property
    def calls_today_allowed(self) -> int:
        """Calls the rest of TODAY's share buys, never more than the month's."""
        return min(self.calls_month_allowed, self._buys(self.day_share - self.today_spent))


def _minutes(call_status: str | None, duration_seconds: int | None) -> float:
    """Billable minutes one call row is counted at. A call that was never
    placed (`failed`: the provider refused, or the script could not be
    written) costs nothing."""
    if call_status == "failed":
        return 0.0
    if duration_seconds is None:
        return ASSUMED_CALL_MINUTES
    return max(ASSUMED_CALL_MINUTES, duration_seconds / 60.0)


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
    rate = float(system_settings.get(db, "voice_cost_per_minute") or 0.0)
    month = today = 0.0
    month_calls = today_calls = 0
    for status, duration, created_at in rows:
        minutes = _minutes(status, duration)
        if minutes <= 0:
            continue
        month += minutes * rate
        month_calls += 1
        if _utc(created_at) >= day_start:
            today += minutes * rate
            today_calls += 1
    return Budget(budget=float(system_settings.get(db, BUDGET_SETTING) or 0.0), rate=rate,
                  month_spent=month, today_spent=today, calls_this_month=month_calls,
                  calls_today=today_calls,
                  days_left=(next_month - day_start).days)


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
    if vapi is None and not (eleven is not None and eleven.can_call):
        return "no_provider"
    return None


def _gate_budget_set(db: Session, account: Account, now: datetime) -> str | None:
    # FAILS CLOSED: no budget on record is not "unlimited".
    return "no_budget" if account.budget.budget <= 0 else None


def _gate_rate(db: Session, account: Account, now: datetime) -> str | None:
    # A rate of 0 would make every call free and the budget endless.
    return "no_call_rate" if account.budget.rate <= 0 else None


def _money_known(account: Account) -> bool:
    return account.budget.budget > 0 and account.budget.rate > 0


def _gate_month_money(db: Session, account: Account, now: datetime) -> str | None:
    """Spend so far + the assumed cost of the next call would pass the
    month's budget: stopped for the rest of the month."""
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


def _window(db: Session, owner: User, lead: Lead, strategy: Strategy | None,
            now: datetime) -> str | None:
    """The lead's LOCAL send window under the resolved compliance rules for
    the phone channel (weekdays 9-17 by default), then the account's own
    sending window if it set one. "Call now" skips both; the dialler never
    does."""
    from app.services import compliance_rules, send_time  # noqa: PLC0415
    from app.services import sequence_engine as engine  # noqa: PLC0415

    rules = compliance_rules.resolve(db, lead, ChannelType.PHONE.value, strategy)
    if rules.window_empty:
        return "no_send_window"
    tz_name = engine.lead_timezone(lead)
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


def candidates(owner_id: uuid.UUID):
    """Leads of one account a sweep reads: a phone on record, a status the
    dialler calls, an active campaign, and no claim that is final. A
    pre-filter only -- every lead it returns still passes `lead_refusal`."""
    from app.services import sequence_engine as engine  # noqa: PLC0415

    call_only = and_(
        Lead.status == LeadStatus.FLAGGED,
        or_(Lead.email.is_(None), Lead.email == ""),
        Lead.enrichment_json[lead_status.STATUS_HOLD].as_string() == lead_status.CALL_ONLY)
    final_claim = select(AutoDialClaim.lead_id).where(
        or_(AutoDialClaim.status != RELEASED, AutoDialClaim.attempts >= MAX_ATTEMPTS))
    return (_owned_leads(owner_id)
            .where(Lead.phone.isnot(None), Lead.phone != "",
                   or_(Lead.status.in_(DIALLABLE_STATUSES), call_only),
                   Strategy.campaign_state == engine.CAMPAIGN_ACTIVE,
                   Lead.id.notin_(final_claim))
            .order_by(Lead.created_at, Lead.id)
            .limit(SCAN_CAP))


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
            give_back_attempt: bool = False) -> None:
    values: dict = {"status": status, "settled_at": now, "reason": (reason or None)}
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


def _dial_account(db: Session, owner: User, now: datetime, started: float,
                  clock: Callable[[], float]) -> dict:
    out: dict = {"blocked": None, "quota": 0, "dialled": 0, "failed": 0, "unknown": 0,
                 "refused": {}, "stopped_early": False}
    account = account_state(db, owner, now)
    blockers = account_blockers(db, account, now)
    if blockers:
        out["blocked"] = blockers[0]
        return out
    quota = out["quota"] = per_sweep_quota(account.day_remaining, now)
    owner_id = owner.id
    refused: Counter[str] = Counter()
    leads = ranked(db, owner_id, list(db.execute(candidates(owner_id)).scalars()))
    for lead in leads:
        if out["dialled"] + out["unknown"] >= quota:
            break
        if clock() - started > SWEEP_SECONDS:
            out["stopped_early"] = True
            break
        lead_id = lead.id
        reason = lead_refusal(db, owner, lead, now)
        if reason is not None:
            refused[reason] += 1
            continue
        claim_id = _claim(db, owner_id, lead_id, now)
        if claim_id is None:
            refused["already_claimed"] += 1
            continue
        try:
            call = call_gate.place(db, owner, lead, DIAL_BRIEF, now=now, automatic=True)
        except call_gate.CallRefused as exc:
            # A gate refused at the dial (the state moved since the read
            # above). Nothing was dialled: the claim goes back whole.
            _settle(db, claim_id, RELEASED, now, reason=exc.code, give_back_attempt=True)
            refused[exc.code] += 1
            if exc.code in _ACCOUNT_STOPS:
                out["blocked"] = exc.code
                break
            continue
        except call_gate.CallNotPlaced as exc:
            if exc.outcome_unknown:
                # The call may be ringing. Kept for good; never dialled again.
                _settle(db, claim_id, UNKNOWN, now, reason=exc.code, call_id=exc.call_id)
                out["unknown"] += 1
                logger.warning("auto_dialler_outcome_unknown", owner_id=str(owner_id),
                               lead_id=str(lead_id), claim_id=str(claim_id))
            else:
                _settle(db, claim_id, RELEASED, now, reason=exc.code, call_id=exc.call_id)
                out["failed"] += 1
                logger.warning("auto_dialler_dial_failed", owner_id=str(owner_id),
                               lead_id=str(lead_id), claim_id=str(claim_id), reason=exc.code)
            continue
        _settle(db, claim_id, DIALLED, now, call_id=call.id)
        out["dialled"] += 1
        logger.info("auto_dialler_dialled", owner_id=str(owner_id), lead_id=str(lead_id),
                    call_id=str(call.id))
    out["refused"] = dict(refused)
    return out


#: Refusals at the dial that are true for every further lead of the account
#: this sweep: stop instead of claiming and releasing each one.
_ACCOUNT_STOPS = frozenset({"daily_limit_reached"} | {
    check.code for check in call_gate.CHECKS if check.scope == call_gate.ACCOUNT})


def sweep(db: Session, now: datetime | None = None, *,
          clock: Callable[[], float] = time.monotonic) -> dict:
    """One pass over every account. The beat task and
    `scripts/auto_dialler.py --run-once --apply` both call exactly this.

    While `auto_dialler_enabled` is off it returns `{"skipped": "disabled"}`
    after that one settings read. Otherwise `{"accounts", "dialled",
    "results": {owner id: {blocked, quota, dialled, failed, unknown, refused,
    stopped_early}}}` -- ids and counts only.
    """
    if not system_settings.get(db, FLAG):
        return {"skipped": "disabled"}
    now = _utc(now or _now())
    started = clock()
    results: dict[str, dict] = {}
    for owner in accounts(db):
        owner_id = str(owner.id)
        try:
            results[owner_id] = _dial_account(db, owner, now, started, clock)
        except Exception as exc:  # noqa: BLE001 -- one account must not stop the rest
            db.rollback()
            logger.error("auto_dialler_account_failed", owner_id=owner_id,
                         error=type(exc).__name__)
            results[owner_id] = {"blocked": "error", "quota": 0, "dialled": 0, "failed": 0,
                                 "unknown": 0, "refused": {}, "stopped_early": False}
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
            "budget_usd": round(budget.budget, 2),
            "month_spent_usd": round(budget.month_spent, 2),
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
