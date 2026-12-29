"""One proposed send time per lead, with the reason it was chosen.

Spec: docs/features/run-pipeline-v2-lead-send-slot.md (run-pipeline-v2 P11:
"then a AI set a scheduled time for every lead").

THIS MODULE PROPOSES. IT SCHEDULES NOTHING AND SENDS NOTHING. It writes no
row, moves no `scheduled_at` and is called by nothing in the send path. The
scheduler (sequence_engine._schedule_step_message) stays the authority on
when a message is queued, and every send-time gate in send_message_impl still
runs on the message whatever time it was queued for (R-L1).

HOW A TIME IS CHOSEN
  1. BASELINE. The scheduler's own placement, obtained by CALLING it:
     send_time.place with the cold-opener horizon for step 1, then
     send_windows.next_smart_slot unless the account set its own window --
     the same two calls, in the same order, with the same arguments as the
     scheduler makes. No placement rule is restated here.
  2. MODEL (optional, off unless asked for). One call per lead asks for a
     local time between the earliest time and the latest the existing
     settings allow. The answer is USED only when every limit below holds;
     it is never adjusted to fit. "Clamped" here means refused: an answer one
     minute outside is discarded, not moved to the edge.
  3. FALLBACK. No answer, an unreadable answer, or an answer outside a limit
     -> the baseline, with the reason for the refusal recorded.

THE LIMITS (each one is the existing code's, called, not copied)
  * not before `earliest` -- the scheduler never places earlier than it;
  * not after the later of the baseline and `earliest` + the horizon:
    send_time.first_touch_horizon for step 1
    (`send_time_first_touch_max_delay_hours`), `send_time_max_delay_hours`
    for later steps;
  * inside the permitted sending hours in the LEAD'S OWN time zone:
    sequence_engine.in_send_window over send_time.resolved_window, the zone
    from lead_timezone.resolve;
  * inside the account's own sending window when one is set
    (send_time.override_windows) -- it is hard for the model too;
  * mailbox capacity: a move that stays on the baseline's UTC day adds no
    load to any day and is not checked; a move to ANOTHER day is allowed only
    when the owner's custom SMTP mailboxes are shown to have room that day
    (mailbox_room). Capacity that cannot be shown refuses the move.

Best-time scheduling off (`best_time_scheduling_enabled`) means "the previous
scheduling, exactly", so the model is not consulted at all.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import (
    ChannelType,
    Lead,
    Message,
    MessageStatus,
    Product,
    Sequence,
    Strategy,
)
from app.services import send_days

logger = logging.getLogger(__name__)

BASIS_BASELINE = "baseline"
BASIS_MODEL = "model_within_limits"
BASIS_FALLBACK = "fallback"
BASES = (BASIS_BASELINE, BASIS_MODEL, BASIS_FALLBACK)

#: The system setting that would switch the model on. It is NOT registered in
#: system_settings.DEFAULTS by this change, so model_enabled() reads False on
#: every deployment until someone registers it (default False) on purpose.
FLAG = "lead_send_slot_model_enabled"
#: Metered under the existing send-time purpose, which is already capped by
#: the account's daily model-spend limit (usage_meter.ACCOUNT_CAPPED_PURPOSES).
USAGE_PURPOSE = "send_time"
#: propose_many asks the model for at most this many leads per call; the rest
#: keep the baseline and say so. One call per lead is the cost of this feature.
MAX_MODEL_CALLS = 50
REASON_MAX_CHARS = 300
_FIELD_MAX_CHARS = 120
_LOCAL_FORMAT = "%Y-%m-%dT%H:%M"
_LOCAL_SHAPE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}\Z")

SYSTEM = (
    "You are Vectorae's per-lead send-time scheduler. For ONE business contact "
    "you pick the single local date and time, inside the allowed span you are "
    "given, at which a first outreach message is most likely to be read. Keep "
    "the current choice unless the contact's role or trade gives a reason to "
    'move it. Respond with ONLY JSON: {"local_time": "YYYY-MM-DDTHH:MM", '
    '"reason": "one sentence"}. local_time is in the contact\'s own time zone, '
    "24-hour clock, no offset, no seconds. No prose, no markdown fences."
)
SCHEMA = {
    "type": "object",
    "properties": {"local_time": {"type": "string"}, "reason": {"type": "string"}},
    "required": ["local_time", "reason"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Limits:
    """What a model suggestion must satisfy. Built from the existing code."""
    earliest: datetime
    latest: datetime
    tz_name: str
    window: tuple[int, int, bool]
    override: tuple
    first_touch: bool
    horizon: timedelta


@dataclass(frozen=True)
class Slot:
    lead_id: object
    when: datetime
    basis: str
    reason: str
    baseline: datetime
    timezone: str
    timezone_source: str
    #: The instant the model asked for, used or not; None when it gave none.
    proposed: datetime | None = None
    #: Why the model's answer was not used; None when it was, or was not asked.
    rejected: str | None = None

    def to_json(self) -> dict:
        return {"lead_id": str(self.lead_id) if self.lead_id is not None else None,
                "when": self.when.isoformat(), "basis": self.basis, "reason": self.reason,
                "baseline": self.baseline.isoformat(), "timezone": self.timezone,
                "timezone_source": self.timezone_source,
                "proposed": self.proposed.isoformat() if self.proposed else None,
                "rejected": self.rejected}


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _channel(value) -> str:
    return str(getattr(value, "value", value) or "email")


def model_enabled(session: Session) -> bool:
    """The model flag. False when the setting is not registered or unreadable."""
    from app.services import system_settings  # noqa: PLC0415

    try:
        return bool(system_settings.get(session, FLAG))
    except Exception:  # noqa: BLE001 -- unknown key (KeyError) included
        return False


# --------------------------------------------------------------------------
# Baseline: the scheduler's placement, called
# --------------------------------------------------------------------------


def _horizon(session: Session, step_no: int) -> timedelta:
    from app.services import send_time, system_settings  # noqa: PLC0415

    if step_no == 1:
        return send_time.first_touch_horizon(session)
    return timedelta(hours=int(system_settings.get(session, send_time.HORIZON_SETTING)))


def baseline(session: Session, strategy: Strategy | None, lead: Lead, channel,
             earliest: datetime, *, step_no: int, tz_name: str) -> datetime:
    """Where sequence_engine._schedule_step_message would queue this step."""
    from app.services import send_time, send_windows  # noqa: PLC0415

    horizon = send_time.first_touch_horizon(session) if step_no == 1 else None
    when = send_time.place(session, strategy, lead, channel, earliest,
                           window=send_time.resolved_window(session, lead, channel, strategy),
                           spread_key=lead.id, horizon=horizon)
    if not send_time.override_windows(strategy):
        when = send_windows.next_smart_slot(session, strategy, when, tz_name,
                                            spread_key=lead.id, max_delay=horizon)
    return _aware(when)


def _baseline_reason(session: Session, strategy: Strategy | None, channel: str) -> str:
    from app.services import send_time  # noqa: PLC0415

    try:
        _scorer, _hard, info = send_time.scorer_for(session, strategy, channel)
        windows = "; ".join(send_time.describe_window(w) for w in info["windows"])
        why = " ".join(str(info.get("reason") or "").split())[:REASON_MAX_CHARS]
        return (f"Deterministic placement ({info['basis']}; preferred {windows}, in the "
                f"lead's local time). {why}").strip()
    except Exception:  # noqa: BLE001 -- an explanation never blocks a proposal
        return "Deterministic placement by the existing scheduler."


# --------------------------------------------------------------------------
# Limits
# --------------------------------------------------------------------------


def mailbox_room(session: Session, strategy: Strategy | None, instant: datetime, *,
                 now: datetime) -> int | None:
    """Emails the owner's custom SMTP mailboxes can still take on `instant`'s
    UTC day (the day custom_smtp_service.sends_today counts by), or None when
    that cannot be shown: no owner, or no active custom SMTP mailbox.

    Capacity is custom_smtp_service.warmup_limits for THAT day (0 on a Sunday
    for a mailbox in the ramp); only days already sent on count, so a later day
    is never over-stated. Load is the owner's SCHEDULED email queued for that day,
    plus what the mailboxes already sent or claimed when the day is today.
    Owner-filtered through Product.user_id (R-C4)."""
    from app.services import custom_smtp_service, notifications  # noqa: PLC0415

    owner = notifications.owner_of_strategy(session, strategy)
    if owner is None:
        return None
    accounts = custom_smtp_service.list_accounts(session, owner)
    if not accounts:
        return None
    day = _aware(instant).astimezone(timezone.utc).replace(hour=0, minute=0, second=0,
                                                           microsecond=0)
    queued = session.execute(
        select(func.count(Message.id))
        .join(Sequence, Sequence.id == Message.sequence_id)
        .join(Strategy, Strategy.id == Sequence.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == owner,
               Message.channel == ChannelType.EMAIL,
               Message.status == MessageStatus.SCHEDULED,
               Message.scheduled_at >= day,
               Message.scheduled_at < day + timedelta(days=1))).scalar_one() or 0
    capacity = sum(custom_smtp_service.warmup_limits(session, accounts, day).values())
    sent = 0
    now = _aware(now)
    if now.astimezone(timezone.utc).date() == day.date():
        sent = sum(custom_smtp_service.sends_today(session, a.id, now) for a in accounts)
    return int(capacity) - int(queued) - int(sent)


def _limits(session: Session, strategy: Strategy | None, lead: Lead, channel: str,
            earliest: datetime, base: datetime, step_no: int, tz_name: str) -> Limits:
    from app.services import send_time  # noqa: PLC0415

    horizon = _horizon(session, step_no)
    window = (send_time.resolved_window(session, lead, channel, strategy)
              or send_time.permitted_window(channel))
    return Limits(earliest=earliest, latest=max(earliest + horizon, base), tz_name=tz_name,
                  window=window, override=tuple(send_time.override_windows(strategy)),
                  first_touch=step_no == 1, horizon=horizon)


def refusal(session: Session, strategy: Strategy | None, channel: str, proposed: datetime,
            limits: Limits, base: datetime, *, now: datetime) -> str | None:
    """Why `proposed` is outside the limits, or None when it is inside all of
    them. Every test is the existing code's own."""
    from app.services import send_time  # noqa: PLC0415
    from app.services import sequence_engine as engine  # noqa: PLC0415

    hours = int(limits.horizon.total_seconds() // 3600)
    if proposed < limits.earliest:
        return "it is earlier than the earliest time the scheduler allows"
    if proposed > limits.latest:
        if limits.first_touch:
            return (f"it is past the first-touch cap of {hours} hours "
                    f"({send_time.FIRST_TOUCH_HORIZON_SETTING})")
        return f"it is past the send-time horizon of {hours} hours ({send_time.HORIZON_SETTING})"
    if not engine.in_send_window(proposed, limits.tz_name, limits.window):
        return (f"it is outside the permitted sending hours in the lead's time zone "
                f"({limits.tz_name})")
    if limits.override and not send_time.Scorer(list(limits.override)).preferred(
            proposed.astimezone(ZoneInfo(limits.tz_name))):
        return "it is outside the account's own sending window"
    if channel == "email" and proposed.astimezone(timezone.utc).date() != base.astimezone(
            timezone.utc).date():
        room = mailbox_room(session, strategy, proposed, now=now)
        if room is None:
            return ("it moves the send to another day and mailbox capacity for that day "
                    "is not known")
        if room <= 0:
            return "it moves the send to another day and the mailboxes are already full that day"
    return None


# --------------------------------------------------------------------------
# The model suggestion
# --------------------------------------------------------------------------


def parse_local(value, tz_name: str) -> datetime | None:
    """A model's "YYYY-MM-DDTHH:MM" in the lead's zone -> a UTC instant, or
    None for anything else: another shape, an offset, a date that does not
    exist, or a local time skipped by a clock change."""
    if not isinstance(value, str) or not _LOCAL_SHAPE.match(value.strip()):
        return None
    try:
        naive = datetime.strptime(value.strip(), _LOCAL_FORMAT)
    except ValueError:
        return None
    zone = ZoneInfo(tz_name)
    instant = naive.replace(tzinfo=zone).astimezone(timezone.utc)
    if instant.astimezone(zone).replace(tzinfo=None) != naive:
        return None
    return instant


def _field(value) -> str:
    from app.services import prompt_safety  # noqa: PLC0415

    text = str(value or "").strip()[:_FIELD_MAX_CHARS]
    return prompt_safety.inline(text) if text else "(unknown)"


def build_prompt(lead: Lead, channel: str, step_no: int, limits: Limits,
                 base: datetime) -> str:
    """The prompt. Lead text is untrusted and goes through prompt_safety
    (R-L5); no name, address or phone number is included at all."""
    from app.services import prompt_safety, send_time  # noqa: PLC0415

    zone = ZoneInfo(limits.tz_name)
    enrichment = lead.enrichment_json if isinstance(lead.enrichment_json, dict) else {}
    place = ", ".join(str(enrichment.get(k)) for k in ("city", "state", "country")
                      if enrichment.get(k))
    start_h, end_h, skip_weekends = limits.window

    def local(instant: datetime) -> str:
        return instant.astimezone(zone).strftime(_LOCAL_FORMAT)

    lines = [prompt_safety.NOTICE, "",
             "CONTACT:",
             f"- Role: {_field(lead.title)}",
             f"- Company: {_field(lead.company)}",
             f"- Industry: {_field(enrichment.get('industry'))}",
             f"- Location: {_field(place)}",
             f"- Time zone: {limits.tz_name}",
             "",
             f"MESSAGE: {channel}, step {int(step_no)} of its sequence.",
             "",
             "ALLOWED SPAN (the contact's local time; an answer outside it is discarded):",
             f"- not before {local(limits.earliest)}",
             f"- not after {local(limits.latest)}",
             (f"- only between {start_h:02d}:00-{end_h:02d}:00"
              f"{', ' + send_days.label(skip_weekends) if skip_weekends else ''}")]
    if limits.override:
        lines.append("- only inside: " + "; ".join(send_time.describe_window(w)
                                                   for w in limits.override))
    lines += ["", f"CURRENT CHOICE: {local(base)}", "", "Return the JSON now."]
    return "\n".join(lines)


def _model_reason(data: dict) -> str:
    from app.services import prompt_safety  # noqa: PLC0415

    reason = " ".join(str(data.get("reason") or "").split())[:REASON_MAX_CHARS]
    if not reason:
        return "The model gave no reason."
    problem = prompt_safety.guidance_problem(reason)
    if problem:
        return f"(The model's reason was withheld: it {problem}.)"
    return reason


def _ask(session: Session, strategy: Strategy | None, prompt: str) -> dict:
    from app.services import anthropic_client, usage_meter  # noqa: PLC0415

    with usage_meter.owner_scope(session, strategy, USAGE_PURPOSE):
        return anthropic_client.get_client().complete_json(
            system=SYSTEM, prompt=prompt, schema=SCHEMA, max_tokens=200)


# --------------------------------------------------------------------------
# Proposal
# --------------------------------------------------------------------------


def propose(session: Session, strategy: Strategy | None, lead: Lead, channel,
            earliest: datetime, *, step_no: int = 1, now: datetime | None = None,
            use_model: bool | None = None) -> Slot:
    """The proposed send time for one lead's step, its basis and the reason.

    `earliest` is what the scheduler would pass to send_time.place (the step's
    due time moved into the sending hours). `use_model` None reads FLAG.
    Raises ValueError for a lead that is not this strategy's; otherwise a
    model failure of any kind is a fallback, never an exception."""
    from app.services import lead_timezone, send_time  # noqa: PLC0415

    if strategy is not None and getattr(lead, "strategy_id", None) != strategy.id:
        raise ValueError("the lead does not belong to this strategy")
    earliest = _aware(earliest)
    now = _aware(now or datetime.now(timezone.utc))
    channel = _channel(channel)
    tz_name, tz_source = lead_timezone.resolve(lead, session)
    base = baseline(session, strategy, lead, channel, earliest, step_no=step_no,
                    tz_name=tz_name)

    def _slot(when, basis, reason, proposed=None, rejected=None) -> Slot:
        return Slot(lead_id=lead.id, when=when, basis=basis, reason=reason, baseline=base,
                    timezone=tz_name, timezone_source=tz_source, proposed=proposed,
                    rejected=rejected)

    if not send_time.enabled(session):
        return _slot(base, BASIS_BASELINE,
                     "Best-time scheduling is off, so this is the earliest permitted time "
                     "and the model was not consulted.")
    why_base = _baseline_reason(session, strategy, channel)
    if use_model is None:
        use_model = model_enabled(session)
    if not use_model:
        return _slot(base, BASIS_BASELINE, why_base)

    limits = _limits(session, strategy, lead, channel, earliest, base, step_no, tz_name)
    try:
        data = _ask(session, strategy, build_prompt(lead, channel, step_no, limits, base))
    except Exception as exc:  # noqa: BLE001 -- the baseline is the fallback
        logger.warning("lead send slot: no model answer for lead %s (%s)", lead.id,
                       type(exc).__name__)
        rejected = "the model gave no answer"
        return _slot(base, BASIS_FALLBACK, f"Fallback to the baseline: {rejected}. {why_base}",
                     rejected=rejected)
    proposed = parse_local(data.get("local_time") if isinstance(data, dict) else None, tz_name)
    if proposed is None:
        rejected = "the model's answer could not be read as a local date and time"
        return _slot(base, BASIS_FALLBACK, f"Fallback to the baseline: {rejected}. {why_base}",
                     rejected=rejected)
    try:
        with session.no_autoflush:
            rejected = refusal(session, strategy, channel, proposed, limits, base, now=now)
    except Exception:  # noqa: BLE001 -- a limit that cannot be checked is not passed
        logger.exception("lead send slot: limits could not be checked for lead %s", lead.id)
        rejected = "its limits could not be checked"
    if rejected:
        zone = ZoneInfo(tz_name)
        asked = proposed.astimezone(zone).strftime(_LOCAL_FORMAT)
        return _slot(base, BASIS_FALLBACK,
                     f"Fallback to the baseline: the model asked for {asked} and {rejected}. "
                     f"{why_base}", proposed=proposed, rejected=rejected)
    return _slot(proposed, BASIS_MODEL,
                 f"Model, inside every limit: {_model_reason(data)}", proposed=proposed)


def propose_many(session: Session, strategy: Strategy | None, leads, channel,
                 earliest: datetime, *, step_no: int = 1, now: datetime | None = None,
                 use_model: bool | None = None,
                 max_model_calls: int = MAX_MODEL_CALLS) -> list[Slot]:
    """One Slot per lead, in order. At most `max_model_calls` leads are put to
    the model; the rest keep the baseline and say so."""
    if use_model is None:
        use_model = model_enabled(session)
    out: list[Slot] = []
    asked = 0
    for lead in leads:
        ask = bool(use_model) and asked < max_model_calls
        one = propose(session, strategy, lead, channel, earliest, step_no=step_no, now=now,
                      use_model=ask)
        if ask and one.basis != BASIS_BASELINE:
            asked += 1
        elif use_model and not ask:
            one = Slot(**{**one.__dict__, "reason": (
                f"{one.reason} The model was not consulted: the per-run limit of "
                f"{max_model_calls} model calls was reached.")})
        out.append(one)
    return out
