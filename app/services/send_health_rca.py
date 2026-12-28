"""Why a strategy's send week was unhealthy -- a REPORT, never a gate.

`send_health.weekly` says a strategy sent fewer than its weekly bar (the
owner's 22,500). This module answers his five questions about that week:

    why          which measured conditions stood between the strategy and the bar
    impact       how far below, and whether it is getting better or worse
    recovery     whether it can recover, and by what kind of action
    fix          what to do for next week
    needs        what the fix requires, in counts (never money -- see below)

Two halves, in this order:

1. DETERMINISTIC. Every cause is computed from rows and carries the count it
   rests on. No cause found is `insufficient_evidence`, not a story.
2. OPTIONAL MODEL PASS (`use_model=True`). The model is handed the facts --
   numbers and cause codes, no name, address, subject, body or free text a
   user typed -- and may only reword them. `violations()` then checks its
   answer in code: a number the facts do not hold, a cause the first half did
   not find, any money figure, or a malformed answer discards the whole thing
   and the deterministic summary is used instead. A prompt rule is advisory
   (M-86); the check is what holds.

The owner's answer P12-A3: "no it never hold send". This module writes no
row of its own, imports nothing from the dispatch path and is imported by
none of it (tests/test_send_health_rca.py). The one write it can cause is the
usage meter's: the optional model call is counted against the owner's daily
AI cap (`narrate`), and a recorded call adds `api_usage` rows. The hold and deferral prefixes below are
therefore literals, kept equal to the send path's own by a test.

Spec: docs/features/run-pipeline-v2-send-health.md.
"""

from __future__ import annotations

import json
import math
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.logging import get_logger
from app.db.models import (
    ChannelType,
    CustomSmtpAccount,
    GmailAccount,
    Lead,
    LeadStatus,
    Message,
    MessageStatus,
    Microsoft365Account,
    Product,
    Sequence,
    Strategy,
)
from app.services import anthropic_client, send_health, usage_meter

logger = get_logger("services.send_health_rca")

# --- literals mirrored from the send path (asserted equal in the tests) ------
HOLD_PREFIXES: tuple[str, ...] = ("bounce_shield: ", "champion_tracker: ", "plan_limit: ",
                                  "send_retries: ")
DAILY_CAP_PREFIX = "daily sending limit: "
NO_SENDER_PREFIX = "no sending account: "
SENDER_AUTH_PREFIX = "sender not authenticated: "
POOL_DEFERRED_PREFIX = "sending deferred: "
DAILY_APPROVAL_PREFIX = "daily_send_approval: "
#: fact suffix -> `message.error` prefix of a SCHEDULED message that was put off.
DEFERRAL_PREFIXES: dict[str, str] = {
    "daily_cap": DAILY_CAP_PREFIX, "pool": POOL_DEFERRED_PREFIX,
    "no_sender": NO_SENDER_PREFIX, "sender_auth": SENDER_AUTH_PREFIX,
    "daily_approval": DAILY_APPROVAL_PREFIX,
}
CAMPAIGN_ACTIVE = "active"

#: The wording call is metered under an EXISTING account-capped purpose
#: (usage_meter.ACCOUNT_CAPPED_PURPOSES), so the account's daily AI cap is
#: enforced on it and not only counted.
USAGE_PURPOSE = "drafting"
#: `narrate` was not told whose account to meter against, so it asked no model.
NOT_METERED = "not_metered"

DIAGNOSED = "diagnosed"
INSUFFICIENT_EVIDENCE = "insufficient_evidence"

# How a cause can be undone. The overall answer follows the WORST one found.
OWNER_ACTION = "owner_action"          # a person can clear it this week
SELF_CLEARING = "self_clearing"        # goes out in a later sending window
NEEDS_CAPACITY = "needs_capacity"      # more daily sending allowance
NEEDS_LEADS = "needs_leads"            # more verified leads
SLOW = "slow"                          # sender standing; not a one-week fix

RECOVERY_YES = "yes"
RECOVERY_ONLY_WITH_MORE = "only_with_more"
RECOVERY_NOT_BY_NEXT_WEEK = "not_by_next_week"
RECOVERY_UNKNOWN = "unknown"

QUESTIONS: tuple[str, ...] = ("why", "impact", "recovery", "fix", "needs")
ANSWER_MAX_CHARS = 1200

#: cause code -> the fact its count is.
FACT_OF: dict[str, str] = {
    "campaign_paused": "queued",
    "no_sending_mailbox": "mailboxes",
    "mailboxes_switched_off": "smtp_switched_off",
    "capacity_below_threshold": "weekly_capacity",
    "mailboxes_at_cap": "smtp_at_cap",
    "held_in_review_queue": "awaiting_review",
    "deferred_sends": "deferred_total",
    "held_by_guard": "guard_held",
    "too_few_verified_leads": "verified_leads",
    "bounces": "bounced",
    "sender_reputation_rejections": "rejected_downstream",
}

#: Words that NAME a cause. A model answer using one for a cause the
#: deterministic half did not find is discarded.
CAUSE_TERMS: dict[str, tuple[str, ...]] = {
    "campaign_paused": ("paused", "pause"),
    "no_sending_mailbox": ("no mailbox", "no sending account", "no sender"),
    "mailboxes_switched_off": ("switched off", "deactivated", "inactive", "disabled"),
    "capacity_below_threshold": ("capacity", "daily limit", "daily cap", "allowance"),
    "mailboxes_at_cap": ("at cap", "at its cap", "at their cap", "maxed"),
    "held_in_review_queue": ("review queue", "awaiting review", "approval", "approve"),
    "deferred_sends": ("deferred", "deferral", "put off"),
    "held_by_guard": ("bounce shield", "champion tracker", "plan limit"),
    "too_few_verified_leads": ("verified lead", "lead supply", "more leads",
                               "too few leads", "not enough leads"),
    "bounces": ("bounce",),
    "sender_reputation_rejections": ("reputation", "spam", "blocklist", "blacklist"),
}

MONEY = re.compile(r"[$€£]|\b(?:usd|eur|gbp|dollars?|euros?|cents?)\b", re.IGNORECASE)
_NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
_NUMBER_WORD = re.compile(
    r"\b(?:hundreds?|thousands?|millions?|billions?|dozens?|half|double|twice|triple)\b",
    re.IGNORECASE)

SYSTEM = (
    "You write the plain-language summary of a weekly email send-volume diagnosis "
    "for the account's owner. You are given FACTS as JSON: measured counts and a "
    "list of cause codes already established from data. Reword them; establish "
    "nothing. Rules: (1) use only numbers that appear in FACTS, written as they "
    "appear; (2) name only causes listed in FACTS.causes; (3) give no price, cost "
    "or currency; (4) no person, company or address; (5) be short and concrete. "
    "Return one JSON object with the string keys why, impact, recovery, fix, needs "
    "and a key causes listing the cause codes you relied on."
)
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": [*QUESTIONS, "causes"],
    "properties": {**{q: {"type": "string"} for q in QUESTIONS},
                   "causes": {"type": "array", "items": {"type": "string"}}},
}


@dataclass(frozen=True)
class Cause:
    code: str
    count: int          # the measured number this cause rests on
    detail: str         # why
    recoverable: str    # one of OWNER_ACTION .. SLOW
    fix: str            # what to do for next week
    needs: str          # what that requires


@dataclass(frozen=True)
class Diagnosis:
    health: send_health.WeeklySendHealth
    verdict: str                  # DIAGNOSED | INSUFFICIENT_EVIDENCE
    causes: tuple[Cause, ...]
    recovery: str
    facts: dict


@dataclass(frozen=True)
class Report:
    """What the caller mails. Nothing here has been sent or stored."""
    recipients: tuple[str, ...]
    subject: str
    text: str
    answers: dict[str, str]
    narrative_source: str               # "model" | "deterministic"
    narrative_rejections: tuple[str, ...]
    health: send_health.WeeklySendHealth
    diagnosis: Diagnosis


# --- the deterministic half --------------------------------------------------

def _count(db: Session, strategy_id: uuid.UUID, *where) -> int:
    return db.execute(
        select(func.count(Message.id))
        .join(Sequence, Sequence.id == Message.sequence_id)
        .where(Sequence.strategy_id == strategy_id,
               Message.channel == ChannelType.EMAIL, *where)
    ).scalar_one()


def _starts(prefixes: Iterable[str]):
    # autoescape: "daily_send_approval: " holds LIKE's own wildcard, "_".
    return or_(*[Message.error.startswith(p, autoescape=True) for p in prefixes])


def _mailbox_facts(db: Session, owner_user_id: uuid.UUID, start: datetime,
                   end: datetime, days: int) -> dict:
    """The OWNER's sending allowance. A mailbox serves every strategy of its
    owner, so this is an upper bound for one strategy, not its share."""
    boxes = db.execute(
        select(CustomSmtpAccount.id, CustomSmtpAccount.daily_limit,
               CustomSmtpAccount.is_active)
        .where(CustomSmtpAccount.user_id == owner_user_id,
               CustomSmtpAccount.removed_at.is_(None))
    ).all()
    active = [b for b in boxes if b.is_active]
    off = [b for b in boxes if not b.is_active]
    other = 0
    other_capacity = 0
    for model, cap in ((Microsoft365Account, settings.microsoft365_daily_cap),
                       (GmailAccount, settings.gmail_daily_cap)):
        if db.execute(select(func.count(model.id))
                      .where(model.user_id == owner_user_id)).scalar_one():
            other += 1
            other_capacity += cap
    # Custom SMTP sends first and a pool that cannot send DEFERS; another
    # provider carries mail only when there is no active custom mailbox (M-70).
    daily = sum(b.daily_limit for b in active) if active else other_capacity

    at_cap = 0
    if active:
        refs = {f"smtp:{b.id}": b.daily_limit for b in active}
        used = db.execute(
            select(Message.sender_ref, func.count(Message.id))
            .where(Message.sender_ref.in_(list(refs)),
                   Message.status.in_(send_health.LEFT_STATUSES),
                   Message.sent_at.is_not(None),
                   Message.sent_at >= start, Message.sent_at < end)
            .group_by(Message.sender_ref)
        ).all()
        at_cap = sum(1 for ref, n in used if n >= refs[ref] * days)
    return {
        "smtp_active": len(active), "smtp_switched_off": len(off), "smtp_at_cap": at_cap,
        "other_mailboxes": other, "mailboxes": len(active) + other,
        "switched_off_daily_capacity": sum(b.daily_limit for b in off),
        "daily_capacity": daily, "weekly_capacity": daily * days,
    }


def _pct(part: int, whole: int) -> float:
    return round(100 * part / whole, 1)


def _facts(db: Session, health: send_health.WeeklySendHealth, strategy: Strategy,
           owner_user_id: uuid.UUID) -> dict:
    start, end = health.window_start, health.window_end
    span = end - start
    days = max(span.days, 1)
    sid = strategy.id
    scheduled = Message.status == MessageStatus.SCHEDULED

    previous = send_health.sent_in_window(db, sid, start - span, start)
    deferred = {f"deferred_{kind}": _count(db, sid, scheduled, _starts([prefix]))
                for kind, prefix in DEFERRAL_PREFIXES.items()}
    facts: dict = {
        "threshold": health.threshold, "sent": health.sent, "shortfall": health.shortfall,
        "shortfall_pct": _pct(health.shortfall, health.threshold),
        "window_days": days, "previous_week_sent": previous,
        "change_vs_previous_week": health.sent - previous,
        "bounced": health.bounced, "rejected_downstream": health.rejected_downstream,
        "unsubscribed": health.unsubscribed,
        "bounce_rate_pct": None if health.bounce_rate is None
        else round(100 * health.bounce_rate, 1),
        "complaint_proxy_pct": None if health.complaint_rate is None
        else round(100 * health.complaint_rate, 1),
        "campaign_active": strategy.campaign_state == CAMPAIGN_ACTIVE,
        "queued": _count(db, sid, scheduled),
        "awaiting_review": _count(db, sid, Message.status == MessageStatus.AWAITING_REVIEW),
        "guard_held": _count(db, sid, Message.status == MessageStatus.FAILED,
                             _starts(HOLD_PREFIXES)),
        **deferred, "deferred_total": sum(deferred.values()),
        "verified_leads": db.execute(
            select(func.count(Lead.id)).where(
                Lead.strategy_id == sid, Lead.status == LeadStatus.VERIFIED)).scalar_one(),
        **_mailbox_facts(db, owner_user_id, start, end, days),
        # No price is measured anywhere in this module, so no cost is stated.
        "estimated_cost_usd": None,
    }
    facts["blocked_messages"] = (facts["awaiting_review"] + facts["guard_held"]
                                 + facts["deferred_total"])
    facts["blocked_covers_shortfall"] = facts["blocked_messages"] >= health.shortfall
    facts["on_hand"] = (facts["verified_leads"] + facts["queued"]
                        + facts["awaiting_review"] + facts["guard_held"])
    facts["leads_gap"] = max(health.threshold - facts["on_hand"], 0)
    facts["capacity_gap_per_day"] = max(
        math.ceil(health.threshold / days) - facts["daily_capacity"], 0)
    return facts


def _causes(f: dict) -> tuple[Cause, ...]:
    out: list[Cause] = []

    def add(code, detail, recoverable, fix, needs):
        out.append(Cause(code, f[FACT_OF[code]], detail, recoverable, fix, needs))

    if not f["campaign_active"]:
        add("campaign_paused",
            f"The campaign is paused, so none of its {f['queued']} queued emails can go.",
            OWNER_ACTION, "Resume the campaign once the reason it was paused is dealt with.",
            f"A decision to resume; {f['queued']} queued emails are waiting on it.")
    if f["mailboxes"] == 0:
        add("no_sending_mailbox",
            f"The account has {f['mailboxes']} mailboxes that can send.",
            OWNER_ACTION, "Connect a sending mailbox, or switch one back on.",
            f"At least one working mailbox; today there are {f['mailboxes']}.")
    elif f["weekly_capacity"] < f["threshold"]:
        add("capacity_below_threshold",
            f"The connected mailboxes allow at most {f['weekly_capacity']} emails in "
            f"{f['window_days']} days ({f['daily_capacity']} a day), below the bar of "
            f"{f['threshold']}. The bar cannot be reached with these mailboxes.",
            NEEDS_CAPACITY, "Add sending allowance: more mailboxes or higher daily limits.",
            f"{f['capacity_gap_per_day']} more emails a day of sending allowance.")
    if f["smtp_switched_off"]:
        add("mailboxes_switched_off",
            f"{f['smtp_switched_off']} mailboxes are switched off, worth "
            f"{f['switched_off_daily_capacity']} emails a day.",
            OWNER_ACTION, "Fix the login of each switched-off mailbox and switch it back on.",
            f"Working credentials for {f['smtp_switched_off']} mailboxes.")
    if f["smtp_at_cap"]:
        add("mailboxes_at_cap",
            f"{f['smtp_at_cap']} of {f['smtp_active']} active mailboxes used their whole "
            "allowance for the period.",
            NEEDS_CAPACITY, "Add sending allowance; these mailboxes had none left.",
            f"More allowance than the {f['daily_capacity']} emails a day available now.")
    if f["awaiting_review"]:
        add("held_in_review_queue",
            f"{f['awaiting_review']} emails are waiting in the review queue for a person "
            "to approve them.",
            OWNER_ACTION, "Approve or reject the held emails; approved ones go out in the "
            "next sending window.",
            f"A person to decide {f['awaiting_review']} held emails.")
    if f["deferred_total"]:
        add("deferred_sends",
            f"{f['deferred_total']} queued emails were deferred: {f['deferred_daily_cap']} "
            f"by a mailbox's daily limit, {f['deferred_pool']} because no mailbox in the "
            f"pool could send, {f['deferred_no_sender']} for no sending account, "
            f"{f['deferred_sender_auth']} for sender authentication and "
            f"{f['deferred_daily_approval']} by the daily send approval.",
            SELF_CLEARING, "Clear what each deferral names; cap deferrals go out by "
            "themselves in a later window.",
            f"{f['deferred_total']} deferred emails to be released.")
    if f["guard_held"]:
        add("held_by_guard",
            f"{f['guard_held']} emails are held by a send guard (Bounce Shield, Champion "
            "Tracker or a plan limit).",
            OWNER_ACTION, "Open the held emails and release or cancel each one.",
            f"A person to decide {f['guard_held']} held emails.")
    if f["on_hand"] < f["threshold"]:
        add("too_few_verified_leads",
            f"Only {f['verified_leads']} verified leads are waiting, and {f['on_hand']} "
            f"emails and leads are on hand in total against a bar of {f['threshold']}.",
            NEEDS_LEADS, "Source and verify more leads for this strategy before next week.",
            f"About {f['leads_gap']} more verified leads or queued emails.")
    if (f["bounced"] and f["sent"] >= settings.bounce_min_sends
            and f["bounced"] / f["sent"] > settings.bounce_rate_pause_threshold):
        add("bounces",
            f"{f['bounced']} of {f['sent']} emails sent bounced ({f['bounce_rate_pct']}%).",
            OWNER_ACTION, "Check the lead source and verification before sending more.",
            f"A cleaner list; {f['bounced']} addresses bounced.")
    if f["rejected_downstream"]:
        add("sender_reputation_rejections",
            f"{f['rejected_downstream']} emails were refused by the receiving side for "
            "the sender's standing, not for a bad address.",
            SLOW, "Lower the daily volume from the affected mailbox and check its "
            "authentication; standing recovers over weeks, not days.",
            f"Time and lower volume; {f['rejected_downstream']} emails were refused.")
    return tuple(out)


def _recovery(causes: tuple[Cause, ...]) -> str:
    kinds = {c.recoverable for c in causes}
    if not kinds:
        return RECOVERY_UNKNOWN
    if SLOW in kinds:
        return RECOVERY_NOT_BY_NEXT_WEEK
    if kinds & {NEEDS_CAPACITY, NEEDS_LEADS}:
        return RECOVERY_ONLY_WITH_MORE
    return RECOVERY_YES


def diagnose(db: Session, health: send_health.WeeklySendHealth, *,
             owner_user_id: uuid.UUID) -> Diagnosis | None:
    """The measured causes of an unhealthy week; None for a healthy one.
    Read-only. Raises `send_health.StrategyNotFound` for another owner (R-C4)."""
    strategy = send_health.owned_strategy(db, health.strategy_id, owner_user_id)
    if health.healthy:
        return None
    facts = _facts(db, health, strategy, owner_user_id)
    causes = _causes(facts)
    return Diagnosis(health=health,
                     verdict=DIAGNOSED if causes else INSUFFICIENT_EVIDENCE,
                     causes=causes, recovery=_recovery(causes), facts=facts)


_RECOVERY_TEXT = {
    RECOVERY_YES: "Yes. Every cause found can be cleared by a person or clears by itself.",
    RECOVERY_ONLY_WITH_MORE: "Only with more than the account has now: more sending "
                             "allowance or more verified leads, as listed.",
    RECOVERY_NOT_BY_NEXT_WEEK: "Not fully by next week. Part of it is the sender's "
                               "standing with receiving servers, which recovers slowly.",
    RECOVERY_UNKNOWN: "Unknown. Nothing measured explains the week, so nothing measured "
                      "says whether it will recover.",
}


def deterministic_summary(diagnosis: Diagnosis) -> dict[str, str]:
    """The five answers from the facts alone. Always available."""
    f = diagnosis.facts
    impact = (f"{f['sent']} emails were sent against a bar of {f['threshold']}: "
              f"{f['shortfall']} short ({f['shortfall_pct']}%). The period before it "
              f"sent {f['previous_week_sent']}, a change of "
              f"{f['change_vs_previous_week']}.")
    if f["blocked_messages"]:
        impact += (f" {f['blocked_messages']} emails are held or deferred, which "
                   + ("would cover the gap by themselves." if f["blocked_covers_shortfall"]
                      else "does not cover the gap."))
    no_cost = " No cost figure is given: no price was measured."
    if not diagnosis.causes:
        return {
            "why": "No measured cause. None of the conditions this report checks was "
                   "present, so it does not guess.",
            "impact": impact, "recovery": _RECOVERY_TEXT[RECOVERY_UNKNOWN],
            "fix": "Nothing specific can be recommended from the data.",
            "needs": "Unknown." + no_cost,
        }
    return {
        "why": " ".join(c.detail for c in diagnosis.causes),
        "impact": impact,
        "recovery": _RECOVERY_TEXT[diagnosis.recovery],
        "fix": " ".join(c.fix for c in diagnosis.causes),
        "needs": " ".join(c.needs for c in diagnosis.causes) + no_cost,
    }


# --- the model pass, and the check that polices it ---------------------------

def model_facts(diagnosis: Diagnosis) -> dict:
    """What the model is given: numbers, booleans and cause codes. Nothing a
    user typed and nothing that names a person, a company or a strategy."""
    return {**diagnosis.facts, "recovery": diagnosis.recovery,
            "causes": [{"code": c.code, "count": c.count, "recoverable": c.recoverable}
                       for c in diagnosis.causes]}


def _allowed_numbers(value) -> set[Decimal]:
    if isinstance(value, bool) or value is None:
        return set()
    if isinstance(value, (int, float)):
        return {Decimal(str(value)).normalize()}
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        return set().union(*[_allowed_numbers(v) for v in value]) if value else set()
    return set()


def violations(answer: object, diagnosis: Diagnosis) -> tuple[str, ...]:
    """Why a model answer may NOT be used; empty when it may."""
    if (not isinstance(answer, dict) or not isinstance(answer.get("causes"), list)
            or not all(isinstance(c, str) for c in answer["causes"])
            or not all(isinstance(answer.get(q), str) and answer[q].strip()
                       and len(answer[q]) <= ANSWER_MAX_CHARS for q in QUESTIONS)):
        return ("malformed",)
    found = {c.code for c in diagnosis.causes}
    allowed = _allowed_numbers(model_facts(diagnosis))
    text = " ".join(answer[q] for q in QUESTIONS)
    lowered = text.lower()
    out: list[str] = []
    for token in _NUMBER.findall(text):
        try:
            number = Decimal(token.replace(",", "")).normalize()
        except InvalidOperation:      # pragma: no cover - the pattern forbids it
            number = None
        if number not in allowed:
            out.append("number_not_in_facts")
            break
    if "number_not_in_facts" not in out and _NUMBER_WORD.search(text):
        out.append("number_not_in_facts")
    if MONEY.search(text):
        out.append("money_without_measured_input")
    if (set(answer["causes"]) - found
            or any(term in lowered for code, terms in CAUSE_TERMS.items()
                   if code not in found for term in terms)):
        out.append("cause_not_found")
    return tuple(out)


def narrate(diagnosis: Diagnosis, *, db: Session | None = None,
            owner_user_id: uuid.UUID | None = None,
            ) -> tuple[dict[str, str], str, tuple[str, ...]]:
    """(answers, source, rejections). One model call; any failure or any
    violation returns the deterministic summary. Never raises.

    METERED. The call runs inside `usage_meter.scope` for `owner_user_id`
    under `USAGE_PURPOSE`, so the account's daily AI cap counts it and can
    refuse it (a refusal is a model error here: the deterministic summary).
    Without BOTH `db` and `owner_user_id` there is nobody to meter against,
    so NO model is called: the deterministic summary is returned with the
    rejection `NOT_METERED`.

    The scope writes: when a real call was recorded it adds `api_usage` rows
    and COMMITS `db` on the way out -- whatever else the caller has pending
    on that session is committed with them."""
    fallback = deterministic_summary(diagnosis)
    if not diagnosis.causes:
        return fallback, "deterministic", ()      # no evidence, so no story
    if db is None or owner_user_id is None:
        logger.info("send_health_narrative_not_metered",
                    strategy_id=str(diagnosis.health.strategy_id))
        return fallback, "deterministic", (NOT_METERED,)
    try:
        with usage_meter.scope(db, strategy_id=diagnosis.health.strategy_id,
                               user_id=owner_user_id, purpose=USAGE_PURPOSE):
            answer = anthropic_client.get_client().complete_json(
                system=SYSTEM,
                prompt="FACTS:\n" + json.dumps(model_facts(diagnosis), sort_keys=True),
                max_tokens=900, temperature=anthropic_client.JUDGE_TEMPERATURE,
                schema=SCHEMA)
    except Exception as exc:  # noqa: BLE001 - a report must not die with the model
        logger.warning("send_health_narrative_failed",
                       strategy_id=str(diagnosis.health.strategy_id),
                       error_type=type(exc).__name__)
        return fallback, "deterministic", ("model_error",)
    problems = violations(answer, diagnosis)
    if problems:
        # Codes only: the rejected text is never logged or returned.
        logger.warning("send_health_narrative_rejected",
                       strategy_id=str(diagnosis.health.strategy_id), reasons=list(problems))
        return fallback, "deterministic", problems
    return {q: answer[q].strip() for q in QUESTIONS}, "model", ()


# --- the report --------------------------------------------------------------

SUBJECT = "Vectorae weekly send health: below the weekly bar"
_HEADINGS = {"why": "Why this happened", "impact": "How much it matters",
             "recovery": "Can it recover", "fix": "How to fix it for next week",
             "needs": "What the fix needs"}


def _render(product_name: str, diagnosis: Diagnosis, answers: dict[str, str],
            source: str) -> str:
    h, f = diagnosis.health, diagnosis.facts
    rate = "not available" if f["bounce_rate_pct"] is None else f"{f['bounce_rate_pct']}%"
    proxy = ("not available" if f["complaint_proxy_pct"] is None
             else f"{f['complaint_proxy_pct']}%")
    lines = [
        f"Strategy for: {product_name}",
        f"Period: {h.window_start.isoformat()} to {h.window_end.isoformat()}",
        f"Sent this week: {h.sent}",
        f"Weekly bar: {h.threshold}",
        f"Short by: {h.shortfall}",
        f"Bounced: {h.bounced} (rate {rate})",
        f"Refused for sender standing: {h.rejected_downstream}",
        (f"Unsubscribes: {h.unsubscribed} (complaint proxy {proxy}; this product has "
         "no complaint feed)"),
        "",
        "This report does not hold, delay or stop any email.",
        "",
    ]
    for question in QUESTIONS:
        lines += [_HEADINGS[question], answers[question], ""]
    lines.append("Figures above are measured. " + (
        "The wording of the five answers was written by a model from those figures and "
        "checked against them." if source == "model"
        else "The five answers were assembled from those figures without a model."))
    return "\n".join(lines)


def build_report(db: Session, *, strategy_id: uuid.UUID, owner_user_id: uuid.UUID,
                 now: datetime, recipients: Iterable[str],
                 threshold: int = send_health.DEFAULT_WEEKLY_THRESHOLD,
                 use_model: bool = False) -> Report | None:
    """The unhealthy-week report for one strategy, or None for a healthy week.

    Builds; does not send, store or schedule. `recipients` come from the
    caller (the P2.1 resolver) and are only carried through -- never logged.
    With `use_model=True` the wording call is metered against `owner_user_id`
    (see `narrate`): a recorded call adds `api_usage` rows and commits `db`.
    """
    if isinstance(recipients, (str, bytes)):
        raise TypeError("recipients must be a list of addresses, not one string")
    to = tuple(recipients)
    health = send_health.weekly(db, strategy_id=strategy_id, owner_user_id=owner_user_id,
                                now=now, threshold=threshold)
    diagnosis = diagnose(db, health, owner_user_id=owner_user_id)
    if diagnosis is None:
        return None
    if use_model:
        answers, source, rejections = narrate(diagnosis, db=db,
                                              owner_user_id=owner_user_id)
    else:
        answers, source, rejections = deterministic_summary(diagnosis), "deterministic", ()
    product_name = db.execute(
        select(Product.name).join(Strategy, Strategy.product_id == Product.id)
        .where(Strategy.id == health.strategy_id, Product.user_id == owner_user_id)
    ).scalar_one()
    logger.info("send_health_diagnosed", strategy_id=str(health.strategy_id),
                verdict=diagnosis.verdict, causes=[c.code for c in diagnosis.causes],
                recovery=diagnosis.recovery, narrative_source=source,
                recipient_count=len(to))
    return Report(recipients=to, subject=SUBJECT,
                  text=_render(product_name, diagnosis, answers, source),
                  answers=answers, narrative_source=source,
                  narrative_rejections=rejections, health=health, diagnosis=diagnosis)
