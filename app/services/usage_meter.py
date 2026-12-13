"""Metered model spend, attributed to the campaign that caused it.

WHY A CONTEXT SCOPE
Revenue analytics needs "what did this campaign cost to run", and most of that
is Claude tokens. The model clients are called from thirty places, none of
which know (or should know) which campaign they are working for. So the
clients only `note()` what each call used, and the few places that DO know
the campaign -- the pipeline run, one send, a scoring batch, a meeting brief
-- open a `scope()`. When the scope closes, its notes are priced and written
as api_usage rows in one commit.

    with usage_meter.scope(session, strategy_id=s.id, user_id=owner,
                           purpose="pipeline"):
        ...   # every Claude/OpenAI call in here is attributed to s

A call outside any scope is not recorded. That is deliberate: an unattributed
row is noise in a per-campaign report, and the scopes cover the paths where
the money is actually spent.

Nested scopes collapse into the OUTERMOST one (a send that scores a lead is
one send), so no call is ever counted twice.

Prices are the admin's estimates (system settings, USD per million tokens),
read when the scope closes. USD per MILLION tokens equals micro-dollars per
token, which is why cost_micros is a plain multiply.
"""

from __future__ import annotations

import logging
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from app.core.exceptions import ClientHunterError

logger = logging.getLogger(__name__)

# F-AI-01. Only these purposes count toward a strategy's BUDGET: the budget is
# "what it costs to RUN the pipeline", so outreach copy written later for the
# same strategy (purpose "send", scoring, briefs...) must not eat it.
BUDGETED_PURPOSES = ("pipeline", "verification")

# P0-5. The per-ACCOUNT daily cap (plans.PLANS[...]["max_ai_spend_usd_per_day"])
# is ENFORCED only in scopes with these purposes. Spend from every purpose
# counts toward the day's total, but a send, a meeting brief or a call
# analysis is not stopped halfway: stopping those mid-flight leaves a message
# claimed but unsent or a booked meeting without its brief, and their spend is
# small. Pipelines, verification and lead scoring are where the money goes
# (one Flow-2 strategy ~ $8.29) and they stop cleanly: the strategy becomes
# BUDGET_EXHAUSTED (resumable) and lead scoring falls back to the heuristic
# score (lead_scoring.score_leads), never to no score.
#
# P0-5b. Every model call now runs inside a scope (request handlers, webhooks
# and Celery tasks open one), so the purposes below name every kind of work.
# Capped: work a user starts on demand, or a sweep that can simply try again
# tomorrow. Counted only: sends, meeting briefs, call analysis, inbound-reply
# handling (it drives STOP / bounce / unsubscribe logic and must never be
# starved), sequence launch (enrolment is already committed when its scoring
# runs) and the in-app help chat (support must stay reachable).
#
# F06 adds "quickstart": a Quickstart run (ICP extraction + review-only
# drafts) stops cleanly between drafts, so it is capped like the others.
# F04 adds "reply_copilot": a reply draft stops cleanly (no draft; a person
# answers by hand), so it is capped like the others.
ACCOUNT_CAPPED_PURPOSES = (
    "pipeline", "verification", "lead_scoring",
    "icp",              # ICP / tactic extraction for lead sourcing
    "intake",           # past-client pattern extraction
    "review",           # on-demand adversarial sequence review
    "drafting",         # templates, network drafts, loom scripts, follow-up emails, style
    "practice",         # roleplay
    "mutation",         # strategy mutation (on demand and nightly idle sweep)
    "website",          # website-builder pages
    "meeting_summary",  # meeting summaries
    "voice_profile",    # product voice profile
    "displacement",     # competitor-displacement DMs (12-hourly sweep)
    "quickstart",       # F06 Quickstart run
    "reply_copilot",    # F04 Reply Copilot drafts
    "autopilot",        # Autopilot sequence briefs (fixed briefs on refusal)
    "send_time",        # send-time plan at pipeline end (priors on refusal)
)
#
# Help AI v2 adds "help_index": the help-center reindex (embedding the
# product's own documentation at deploy time). It belongs to no account
# (user_id NULL), so it is counted, never capped.
COUNTED_ONLY_PURPOSES = (
    "outreach", "meeting_prep", "call_analysis", "reply_handling", "launch",
    "support_chat", "help_index",
)

# A prompt's size in tokens is not known before the call. English averages
# about 4 characters per token, so dividing by 3 OVER-estimates the input and
# makes the gate stop a little early rather than a little late.
_CHARS_PER_TOKEN_CONSERVATIVE = 3


class BudgetExceededError(ClientHunterError):
    """The next model call could take a strategy past its dollar budget.

    Raised BEFORE the call is made, so nothing is spent on it. Never retried
    (anthropic_client.is_permanent_error) and never swallowed: the worker tasks
    turn it into StrategyStatus.BUDGET_EXHAUSTED, which is resumable.
    """

    def __init__(self, message: str, *, budget_micros: int, spent_micros: int) -> None:
        super().__init__(message)
        self.budget_micros = budget_micros
        self.spent_micros = spent_micros


class AccountBudgetExceededError(BudgetExceededError):
    """The next model call could take the ACCOUNT past its plan's daily cap.

    A BudgetExceededError, so every path that already stops cleanly on a
    strategy budget (no retry, strategy -> BUDGET_EXHAUSTED) does the same here.
    """


# provider -> (input price key, output price key). Voyage bills input tokens
# only, so its output key is None and prices as zero.
_PRICE_KEYS = {
    "anthropic": ("claude_input_cost_per_mtok", "claude_output_cost_per_mtok"),
    "openai": ("openai_input_cost_per_mtok", "openai_output_cost_per_mtok"),
    "voyage": ("voyage_embed_cost_per_mtok", None),
    "voyage_rerank": ("voyage_rerank_cost_per_mtok", None),
}


def _price(session: Session, key: str | None) -> float:
    from app.services import system_settings  # noqa: PLC0415

    return 0.0 if key is None else float(system_settings.get(session, key))


@dataclass
class _Scope:
    strategy_id: uuid.UUID | None
    user_id: uuid.UUID | None
    purpose: str
    notes: list[tuple[str, str, int, int]] = field(default_factory=list)
    # F-AI-01 -- all None/0 unless the scope was opened with a budget.
    budget_micros: int | None = None
    prior_micros: int = 0      # already recorded for this strategy before the scope opened
    spent_micros: int = 0      # spent inside this scope so far (flushed or not)
    prices: dict = field(default_factory=dict)   # provider -> (micros/token in, out)
    # P0-5 -- None/0 unless the scope's account has a daily cap in force.
    account_budget_micros: int | None = None
    account_prior_micros: int = 0   # the account's spend so far today, at scope open
    account_plan: str = ""
    # F07 -- the account's own monthly cap (app/services/spend_guard.py); None unless armed.
    monthly_guard: object | None = None

    # Set when check_budget refused a call on the ACCOUNT cap inside this
    # scope. Many services catch every exception around a model call and
    # degrade (heuristic score, fallback text); request handlers read this to
    # answer 429 instead of a silently degraded 200.
    account_refused: bool = False


_current: ContextVar[_Scope | None] = ContextVar("usage_scope", default=None)


def _uuid(value) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    return uuid.UUID(str(value))


def note(provider: str, model: str, input_tokens: int, output_tokens: int) -> None:
    """Record one model call against the active scope, if any. Never raises."""
    active = _current.get()
    if active is None:
        return
    try:
        tin, tout = int(input_tokens or 0), int(output_tokens or 0)
        active.notes.append((provider, model or "", tin, tout))
        if active.budget_micros is not None or active.account_budget_micros is not None:
            price_in, price_out = active.prices.get(provider, (0.0, 0.0))
            active.spent_micros += int(round(tin * price_in + tout * price_out))
    except (TypeError, ValueError):
        pass


def price_micros(session: Session, provider: str, input_tokens: int,
                 output_tokens: int) -> int:
    keys = _PRICE_KEYS.get(provider)
    if keys is None:
        return 0
    price_in, price_out = _price(session, keys[0]), _price(session, keys[1])
    return int(round(input_tokens * price_in + output_tokens * price_out))


def _flush(session: Session, active: _Scope) -> int:
    from app.db.models import ApiUsage  # noqa: PLC0415

    if not active.notes:
        return 0
    grouped: dict[tuple[str, str], list[int]] = {}
    for provider, model, tin, tout in active.notes:
        row = grouped.setdefault((provider, model), [0, 0, 0])
        row[0] += 1
        row[1] += tin
        row[2] += tout
    for (provider, model), (calls, tin, tout) in grouped.items():
        session.add(ApiUsage(
            user_id=active.user_id, strategy_id=active.strategy_id,
            provider=provider, model=model[:80], purpose=active.purpose[:40],
            calls=calls, input_tokens=tin, output_tokens=tout,
            cost_micros=price_micros(session, provider, tin, tout),
        ))
    session.commit()
    return len(grouped)


def spent_micros(session: Session, strategy_id) -> int:
    """What this strategy's pipeline + verification have cost so far, recorded.

    Counts only BUDGETED_PURPOSES, and only what has been flushed to api_usage
    (see flush_active). Filtered by the strategy's own id, which callers get
    from a strategy row they have already ownership-checked.
    """
    from sqlalchemy import func, select  # noqa: PLC0415

    from app.db.models import ApiUsage  # noqa: PLC0415

    sid = _uuid(strategy_id)
    if sid is None:
        return 0
    return int(session.execute(
        select(func.coalesce(func.sum(ApiUsage.cost_micros), 0)).where(
            ApiUsage.strategy_id == sid, ApiUsage.purpose.in_(BUDGETED_PURPOSES)
        )
    ).scalar_one() or 0)


def utc_day_start(now=None):
    """Midnight UTC of the day `now` falls in: the account cap's window."""
    from datetime import datetime, timezone  # noqa: PLC0415

    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def account_spent_today_micros(session: Session, user_id, now=None) -> int:
    """Everything recorded against this account since 00:00 UTC, all purposes.

    Filtered by the account's own id (callers pass the authenticated user or
    a strategy owner they resolved). Uses ix_api_usage_user_ts.
    """
    from sqlalchemy import func, select  # noqa: PLC0415

    from app.db.models import ApiUsage  # noqa: PLC0415

    uid = _uuid(user_id)
    if uid is None:
        return 0
    return int(session.execute(
        select(func.coalesce(func.sum(ApiUsage.cost_micros), 0)).where(
            ApiUsage.user_id == uid, ApiUsage.ts >= utc_day_start(now)
        )
    ).scalar_one() or 0)


def account_daily_cap(session: Session, user_id) -> tuple[int | None, str]:
    """(cap in micro-dollars or None for no cap, plan name) for an account.

    The cap comes from the account's plan (app/core/plans.py,
    max_ai_spend_usd_per_day). An unknown account has no cap here: the caller
    has nothing to attribute spend to. A plan value of -1 or missing means no
    cap; every shipped plan sets a finite one.
    """
    from app.core import plans  # noqa: PLC0415
    from app.db.models import User  # noqa: PLC0415

    uid = _uuid(user_id)
    if uid is None:
        return None, ""
    user = session.get(User, uid)
    if user is None:
        return None, ""
    plan_name = getattr(user.plan, "value", user.plan) or "free"
    from app.core import limit_exempt  # noqa: PLC0415

    if limit_exempt.is_exempt_user(user):
        return None, plan_name  # operator-exempted account: no daily limit
    usd = plans.get_plan(plan_name).get("max_ai_spend_usd_per_day", -1)
    if usd is None or usd < 0:
        return None, plan_name
    return int(round(float(usd) * 1_000_000)), plan_name


def _price_table(session: Session) -> dict:
    return {
        provider: (_price(session, keys[0]), _price(session, keys[1]))
        for provider, keys in _PRICE_KEYS.items()
    }


def price_table(session: Session) -> dict:
    """Public name for the admin-set model prices: {provider: (in, out)} in USD
    per Mtok == micros per token."""
    return _price_table(session)


def check_budget(*, input_chars: int, max_output_tokens: int,
                 provider: str = "anthropic") -> None:
    """Refuse a model call that could take the active scope past a budget.

    Two budgets can be in force: the strategy's (F-AI-01) and the account's
    daily cap (P0-5). A no-op outside a scope and in a scope with neither. The
    call is priced at its WORST CASE -- the whole prompt as input, and the
    model using every one of `max_output_tokens` -- so a call that passes this
    check cannot, in itself, cross either cap. The price is that the run may
    stop up to one call's worth early; it is never allowed to run past.
    """
    active = _current.get()
    if active is not None and active.monthly_guard is not None:  # F07: monthly cap
        active.monthly_guard.check_model_call(active, input_chars, max_output_tokens, provider)
    if active is None or (active.budget_micros is None
                          and active.account_budget_micros is None):
        return
    price_in, price_out = active.prices.get(provider, (0.0, 0.0))
    reserve = int(round(
        (max(int(input_chars), 0) / _CHARS_PER_TOKEN_CONSERVATIVE) * price_in
        + max(int(max_output_tokens), 0) * price_out
    ))
    if active.budget_micros is not None:
        spent = active.prior_micros + active.spent_micros
        if spent + reserve > active.budget_micros:
            raise BudgetExceededError(
                f"strategy budget of ${active.budget_micros / 1_000_000:.2f} reached "
                f"(${spent / 1_000_000:.2f} spent; the next model call could cost up to "
                f"${reserve / 1_000_000:.2f} more). Nothing was spent on that call. "
                "Raise the budget and resume to continue.",
                budget_micros=active.budget_micros, spent_micros=spent,
            )
    if active.account_budget_micros is not None:
        spent_today = active.account_prior_micros + active.spent_micros
        if spent_today + reserve > active.account_budget_micros:
            plan = active.account_plan or "current"
            active.account_refused = True
            raise AccountBudgetExceededError(
                f"daily AI limit for the {plan} plan reached "
                f"(${active.account_budget_micros / 1_000_000:.2f} per day; "
                f"${spent_today / 1_000_000:.2f} used today; the next model call "
                f"could cost up to ${reserve / 1_000_000:.2f} more). Nothing was spent "
                "on that call. The limit resets at 00:00 UTC; resume then, or "
                "upgrade the plan.",
                budget_micros=active.account_budget_micros, spent_micros=spent_today,
            )


def flush_active(session: Session) -> None:
    """Write the active scope's pending notes to api_usage NOW and clear them.

    A scope normally records its spend only when it closes. A pipeline run lasts
    many minutes, and a worker killed partway (a deploy, a free-tier spin-down)
    never reaches the close, so the spend of every completed step was lost and
    the budget would restart from zero. Callers that already commit after each
    unit of work call this at the same point. Never raises.
    """
    active = _current.get()
    if active is None or not active.notes:
        return
    try:
        _flush(session, active)
        active.notes.clear()
    except Exception:
        logger.exception("usage_meter: could not flush %d model calls", len(active.notes))
        try:
            session.rollback()
        except Exception:
            pass


@contextmanager
def scope(session: Session, *, strategy_id=None, user_id=None, purpose: str = "other",
          budget_micros: int | None = None, prior_micros: int | None = None):
    """Attribute every model call inside the block. See the module docstring.

    `budget_micros` (F-AI-01) turns on spend tracking for the scope and arms
    check_budget(). For ACCOUNT_CAPPED_PURPOSES with a known `user_id`, the
    account's daily cap (P0-5) is armed as well. Only the OUTERMOST scope
    decides; a nested scope joins it.

    `prior_micros` (F06) is what the budget has already been charged before
    this scope opened. Omitted, it is the strategy's pipeline + verification
    spend (spent_micros), which is right for the pipeline. A budget that is
    NOT the strategy's -- a Quickstart run's own cap -- passes its own figure.
    """
    if _current.get() is not None:
        yield _current.get()
        return
    active = _Scope(strategy_id=_uuid(strategy_id), user_id=_uuid(user_id), purpose=purpose)
    # A strategy's budget is what it costs to RUN its pipeline. It used to be
    # armed for every purpose owner_scope() opened -- outreach, meeting prep,
    # lead scoring -- whose prior spend was measured over pipeline and
    # verification only, so a strategy that finished near its budget had every
    # send render refused (and retried to failure). Pipeline and verification
    # only, as BUDGETED_PURPOSES always said. The one exception is a budget
    # that is NOT the strategy's: a caller that passes its own `prior_micros`
    # (F06 Quickstart's per-run cap) is metering against its own ledger, so
    # that budget is armed whatever the purpose.
    # An operator-exempted account (app/core/limit_exempt.py) runs without a
    # strategy or run budget; its spend is still noted and recorded below.
    from app.core import limit_exempt  # noqa: PLC0415

    if limit_exempt.is_exempt_user_id(session, active.user_id):
        budget_micros = None
    if budget_micros is not None and (purpose in BUDGETED_PURPOSES
                                      or prior_micros is not None):
        active.budget_micros = int(budget_micros)
        active.prices = _price_table(session)
        active.prior_micros = (int(prior_micros) if prior_micros is not None
                               else spent_micros(session, active.strategy_id))
    if active.user_id is not None and purpose in ACCOUNT_CAPPED_PURPOSES:
        cap, plan_name = account_daily_cap(session, active.user_id)
        if cap is not None:
            active.account_budget_micros = cap
            active.account_plan = plan_name
            active.account_prior_micros = account_spent_today_micros(session, active.user_id)
            if not active.prices:
                active.prices = _price_table(session)
    from app.services import spend_guard  # noqa: PLC0415  (F07: no-op unless armed)

    spend_guard.arm(session, active)
    token = _current.set(active)
    failed = False
    try:
        yield active
    except BaseException:
        failed = True
        raise
    finally:
        _current.reset(token)
        if active.notes:
            try:
                if failed:
                    # The tokens were spent whether or not the work succeeded.
                    # The caller is about to roll back anyway; do it first so
                    # the usage rows are not written into a broken transaction.
                    session.rollback()
                _flush(session, active)
            except Exception:
                logger.exception("usage_meter: could not record %d model calls",
                                 len(active.notes))
                try:
                    session.rollback()
                except Exception:
                    pass
        if active.monthly_guard is not None:  # F07: a refused call fires the 100% alert
            spend_guard.after_scope(session, active, failed)


def user_scope(session: Session, user_id, purpose: str):
    """scope() for work that belongs to an account but to no strategy run.

    No strategy budget is armed (that is for pipeline runs); the account's
    daily cap is, when `purpose` is in ACCOUNT_CAPPED_PURPOSES.
    """
    return scope(session, user_id=user_id, purpose=purpose)


def active_scope() -> _Scope | None:
    """The scope model calls are being attributed to right now, if any."""
    return _current.get()


def warn_if_unscoped(provider: str) -> None:
    """Log a model call that no scope will record (P0-5b regression guard)."""
    if _current.get() is None:
        logger.warning("usage_meter: %s model call outside any usage scope -- not "
                       "counted toward any account's daily AI limit", provider)


def _meeting_held_at(outcome):
    """The meeting's own scheduled end time (else start time), parsed from
    Outcome.meta_json, when the BOOKED writer recorded one. None when it
    didn't (GAP-PRICE-05): record_meeting_usage then falls back to booking
    time, same as before this existed."""
    from datetime import datetime, timezone  # noqa: PLC0415

    meta = outcome.meta_json or {}
    raw = meta.get("end_at") or meta.get("start_at")
    if not raw:
        return None
    try:
        held_at = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return held_at if held_at.tzinfo else held_at.replace(tzinfo=timezone.utc)


def record_meeting_usage(session: Session, outcome, *, now=None):
    """Meter one booked meeting for a pay-per-meeting account (Section E).

    Called from app/services/billing.py's before_flush listener for every new
    Outcome(event=BOOKED), inside that flush and under no_autoflush. Adds (does
    not commit) a BillableMeeting when the lead's owner currently pays per
    meeting; otherwise does nothing. Returns the row or None.

    Once per prospect: a lead already metered for this account -- in the
    database or earlier in this same flush -- is not metered again. The UNIQUE
    (user_id, dedupe_key) constraint backs that up at the schema level.

    Model spend above is metered in micro-dollars against a scope; a meeting is
    metered in whole cents against the ACCOUNT, because it is what the customer
    is invoiced for rather than what the platform spent.

    GAP-PRICE-05: `charge_after` used to be `now` (booking time) + the grace
    period, so a meeting booked for two weeks out was charged 48h after it was
    BOOKED -- days before it was ever HELD, and a cancellation on the day
    arrived too late to waive it. It is now the meeting's own scheduled end
    time (from the BOOKED outcome's meta_json, when the writer recorded one)
    plus the same grace period, never earlier than booking time itself.
    """
    from datetime import datetime, timedelta, timezone  # noqa: PLC0415

    from sqlalchemy import select  # noqa: PLC0415

    from app.core import billing_catalog  # noqa: PLC0415
    from app.db.models import (  # noqa: PLC0415
        BillableMeeting, BillingSubscription, Lead, Product, Strategy,
    )

    if outcome is None or outcome.lead_id is None:
        return None
    row = session.execute(
        select(Product.user_id, Lead.strategy_id).select_from(Lead)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Lead.id == outcome.lead_id)
    ).first()
    if row is None:
        return None
    owner_id, strategy_id = row
    sub = session.execute(
        select(BillingSubscription).where(BillingSubscription.user_id == owner_id)
    ).scalar_one_or_none()
    if (sub is None or sub.billing_model != billing_catalog.PAY_PER_MEETING
            or sub.status not in ("trialing", "active", "past_due")):
        return None

    key = str(outcome.lead_id)
    if session.execute(select(BillableMeeting.id).where(
            BillableMeeting.user_id == owner_id,
            BillableMeeting.dedupe_key == key)).first() is not None:
        return None
    if any(isinstance(obj, BillableMeeting) and obj.user_id == owner_id
           and obj.dedupe_key == key for obj in session.new):
        return None

    if outcome.id is None:
        outcome.id = uuid.uuid4()  # the column default only fires at INSERT
    now = now or datetime.now(timezone.utc)
    plan = billing_catalog.PAY_PER_MEETING_PLAN
    held_at = _meeting_held_at(outcome)
    charge_base = max(held_at, now) if held_at is not None else now
    meeting = BillableMeeting(
        user_id=owner_id, lead_id=outcome.lead_id, strategy_id=strategy_id,
        outcome_id=outcome.id, dedupe_key=key,
        source=str(outcome.channel or "booking")[:20],
        amount_cents=billing_catalog.meeting_price_cents(),
        currency=billing_catalog.CURRENCY, status="pending", occurred_at=now,
        charge_after=charge_base + timedelta(hours=int(plan["grace_hours"])),
        is_stub=bool(sub.is_stub),
    )
    session.add(meeting)
    logger.info("usage_meter: metered booked meeting for lead %s (account %s)",
                outcome.lead_id, owner_id)
    return meeting


def owner_scope(session: Session, strategy, purpose: str):
    """scope() for a Strategy object, resolving its owner."""
    from app.services import notifications  # noqa: PLC0415

    owner = None
    if strategy is not None:
        try:
            owner = notifications.owner_of_strategy(session, strategy)
        except Exception:
            owner = None
    return scope(session, strategy_id=getattr(strategy, "id", None), user_id=owner,
                 purpose=purpose, budget_micros=getattr(strategy, "budget_micros", None))
