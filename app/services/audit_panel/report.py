"""The two auditor passes and the one report.

Pass A reads leads and spend; pass B reads sending and compliance. Each turns
the collected numbers into findings by fixed rules, so the audit is the same
with or without a model. A model may only REWORD a finding, from the numbers
handed to it, and `wording_ok` checks in code that every number in its text is
one of those numbers; anything else keeps the rule's own sentence.

READ-ONLY BY DEFAULT: nothing here writes a row, sends, pauses or deletes.
Actions are proposed by name (contract.ACTIONS) for a person to take. With
`actions_enabled=True` -- and only then -- `run_panel` hands a proposed
`pause_campaign` to actions.py, which pauses through the existing control.
No other proposal is ever executed.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.services import anthropic_client, usage_meter
from app.services.audit_panel import (
    _scope,
    actions,
    collectors_compliance,
    collectors_leads,
    collectors_sending,
    collectors_spend,
)
from app.services.audit_panel.contract import (
    ACTIONS,
    AREA_COMPLIANCE,
    AREA_LEADS,
    AREA_SENDING,
    AREA_SPEND,
    AUDIT_EVERY_DAYS,
    CRITICAL,
    INFO,
    ROLE_MANAGER,
    ROLE_OWNER,
    SEVERITIES,
    WARNING,
    WORDING_MODEL,
    AuditPass,
    Facts,
    Finding,
    PanelReport,
    Recipient,
)

logger = get_logger(__name__)

PASSES: tuple[AuditPass, ...] = (
    AuditPass("A", "Leads and spend", (AREA_LEADS, AREA_SPEND)),
    AuditPass("B", "Sending and compliance", (AREA_SENDING, AREA_COMPLIANCE)),
)
COLLECTORS = {
    AREA_LEADS: collectors_leads.collect,
    AREA_SPEND: collectors_spend.collect,
    AREA_SENDING: collectors_sending.collect,
    AREA_COMPLIANCE: collectors_compliance.collect,
}
AREA_TITLES = {AREA_LEADS: "Leads", AREA_SPEND: "Spend", AREA_SENDING: "Sending",
               AREA_COMPLIANCE: "Compliance"}

NEAR_CAP_PCT = 80
REVIEW_WAIT_WARN_HOURS = 24
# Metered as "review": one of usage_meter.ACCOUNT_CAPPED_PURPOSES, so the
# account's daily cap is ENFORCED on the wording calls, not only counted.
MODEL_PURPOSE = "review"
MODEL_MAX_TOKENS = 900
SENTENCE_MAX_CHARS = 400


def due(last_run_at: datetime | None, now: datetime) -> bool:
    """True when a strategy never audited, or last audited three or more days
    before `now`. A `last_run_at` in the future is not due."""
    if last_run_at is None:
        return True
    return _scope.aware(now) - _scope.aware(last_run_at) >= timedelta(days=AUDIT_EVERY_DAYS)


# --------------------------------------------------------------------------
# Wording
# --------------------------------------------------------------------------


def _num(value) -> str:
    if isinstance(value, float) and value != int(value):
        return f"{value:,.2f}".rstrip("0").rstrip(".")
    return f"{int(value):,}"


def _money(value) -> str:
    return f"${float(value):,.2f}"


def _count(n, one: str, many: str) -> str:
    return f"{_num(n)} {one if n == 1 else many}"


_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
# Quantities a digit check cannot see. "one" is left out: it is also a pronoun.
_SPELLED = re.compile(
    r"\b(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
    r"fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|"
    r"eighty|ninety|hundred|hundreds|thousand|thousands|million|millions|half|halves|"
    r"double|doubled|twice|triple|tripled|dozen|dozens|quarter|couple)\b", re.IGNORECASE)
_UNSAFE = re.compile(r"@|https?:|www\.|[\r\n\t]|[<>{}`]")


def wording_ok(text, evidence: dict) -> bool:
    """True when `text` is one short plain line and every number in it is a
    value in `evidence`. Spelled-out quantities, addresses and links are
    refused outright because they cannot be checked."""
    if not isinstance(text, str) or not text.strip() or len(text) > SENTENCE_MAX_CHARS:
        return False
    if _UNSAFE.search(text) or _SPELLED.search(text):
        return False
    allowed = [float(v) for v in evidence.values()]
    for token in _NUMBER.findall(text):
        try:
            value = float(token.replace(",", ""))
        except ValueError:
            return False
        if not any(abs(value - known) < 1e-9 for known in allowed):
            return False
    return True


# --------------------------------------------------------------------------
# Rules: numbers in, findings out
# --------------------------------------------------------------------------


def _pick(n: dict, *keys: str) -> dict:
    return {k: n[k] for k in keys if k in n}


def _lead_findings(n: dict, ctx: dict) -> list[Finding]:
    out: list[Finding] = []
    w = n["window_days"]
    if n["leads_total"] == 0:
        out.append(Finding(AREA_LEADS, "leads_none", WARNING,
                           "This strategy has 0 leads, so there is nobody to email.",
                           _pick(n, "leads_total")))
    else:
        out.append(Finding(
            AREA_LEADS, "leads_funnel", INFO,
            f"This strategy has {_count(n['leads_total'], 'lead', 'leads')}: "
            f"{_num(n['leads_verified'])} ready to email, {_num(n['leads_contacted'])} already "
            f"emailed, {_num(n['leads_email_found'])} waiting to be checked and "
            f"{_num(n['leads_dropped'])} set aside. {_num(n['leads_new_in_window'])} were "
            f"added in the last {_count(w, 'day', 'days')}.",
            _pick(n, "leads_total", "leads_verified", "leads_contacted", "leads_email_found",
                  "leads_dropped", "leads_new_in_window", "window_days")))
    if n["searches_stalled"]:
        k = n["searches_stalled"]
        out.append(Finding(
            AREA_LEADS, "leads_search_stalled", CRITICAL,
            f"{_count(k, 'lead search', 'lead searches')} stopped part-way and never "
            "finished. No new search can start for this strategy until it is cleared.",
            _pick(n, "searches_stalled", "searches_running", "leads_email_found"),
            ACTIONS["clear_stalled_search"]))
    if n["leads_email_found"] and not n["searches_running"]:
        k = n["leads_email_found"]
        out.append(Finding(
            AREA_LEADS, "leads_waiting_verification", WARNING,
            f"{_count(k, 'lead has', 'leads have')} an email address that was never checked, "
            "and no search is running to check them. They cannot be emailed until they are.",
            _pick(n, "leads_email_found", "searches_running"),
            ACTIONS["resume_lead_verification"]))
    if n["searches_failed_in_window"]:
        k = n["searches_failed_in_window"]
        out.append(Finding(
            AREA_LEADS, "leads_search_failed", WARNING,
            f"{_count(k, 'lead search', 'lead searches')} failed in the last "
            f"{_count(w, 'day', 'days')}.",
            _pick(n, "searches_failed_in_window", "window_days")))
    return out


def _spend_findings(n: dict, ctx: dict) -> list[Finding]:
    w = n["window_days"]
    out = [Finding(
        AREA_SPEND, "spend_summary", INFO,
        f"The account has spent {_money(n['account_spend_today_usd'])} on AI today. This "
        f"strategy accounts for {_money(n['strategy_spend_today_usd'])} of that, and "
        f"{_money(n['strategy_spend_in_window_usd'])} over the last {_count(w, 'day', 'days')}.",
        _pick(n, "account_spend_today_usd", "strategy_spend_today_usd",
              "strategy_spend_in_window_usd", "window_days"))]
    if not n["daily_cap_set"]:
        return out
    used = n["daily_cap_used_pct"]
    evidence = _pick(n, "account_spend_today_usd", "daily_cap_usd", "daily_cap_used_pct")
    action = None if n["monthly_cap_set"] else ACTIONS["set_monthly_spend_cap"]
    if used >= 100:
        out.append(Finding(
            AREA_SPEND, "spend_daily_cap_reached", CRITICAL,
            f"The account has spent {_money(n['account_spend_today_usd'])} on AI today, which "
            f"reaches its daily limit of {_money(n['daily_cap_usd'])}. Research and lead "
            "scoring stop until the next day begins (UTC).", evidence, action))
    elif used >= NEAR_CAP_PCT:
        out.append(Finding(
            AREA_SPEND, "spend_near_daily_cap", WARNING,
            f"The account has used {_num(used)}% of today's AI spending limit "
            f"({_money(n['account_spend_today_usd'])} of {_money(n['daily_cap_usd'])}). "
            "Research and lead scoring stop when the limit is reached.", evidence, action))
    return out


def _sending_findings(n: dict, ctx: dict) -> list[Finding]:
    w = n["window_days"]
    pause = ACTIONS["pause_campaign"] if ctx["campaign_active"] else None
    out = [Finding(
        AREA_SENDING, "sending_summary", INFO,
        f"{_count(n['sent_in_window'], 'message was', 'messages were')} sent in the last "
        f"{_count(w, 'day', 'days')}. {_num(n['replies_in_window'])} got a reply and "
        f"{_num(n['bounced_in_window'])} bounced.",
        _pick(n, "sent_in_window", "replies_in_window", "bounced_in_window", "window_days"))]
    if (n["sent_in_window"] >= n["bounce_min_sends"]
            and n["bounce_rate_pct"] >= n["bounce_limit_pct"]):
        out.append(Finding(
            AREA_SENDING, "sending_bounce_rate_high", CRITICAL,
            f"{_num(n['bounced_in_window'])} of the {_num(n['sent_in_window'])} messages sent "
            f"in the last {_count(w, 'day', 'days')} bounced. That is "
            f"{_num(n['bounce_rate_pct'])}%, above the {_num(n['bounce_limit_pct'])}% limit "
            "that protects the sending reputation.",
            _pick(n, "bounced_in_window", "sent_in_window", "bounce_rate_pct",
                  "bounce_limit_pct", "window_days"), pause))
    if n["rejected_by_receiver_in_window"]:
        k = n["rejected_by_receiver_in_window"]
        out.append(Finding(
            AREA_SENDING, "sending_rejected_by_receiver", CRITICAL,
            f"{_count(k, 'message was', 'messages were')} refused by the receiving mail "
            f"system in the last {_count(w, 'day', 'days')} because of the sender's "
            "reputation, not because the address was wrong.",
            _pick(n, "rejected_by_receiver_in_window", "window_days"), pause))
    if n["awaiting_review_now"]:
        k, hours = n["awaiting_review_now"], n["oldest_review_wait_hours"]
        out.append(Finding(
            AREA_SENDING, "sending_review_queue_waiting",
            WARNING if hours >= REVIEW_WAIT_WARN_HOURS else INFO,
            f"{_count(k, 'message is', 'messages are')} waiting for a person to approve "
            f"{'it' if k == 1 else 'them'}. The oldest has waited "
            f"{_count(hours, 'hour', 'hours')}.",
            _pick(n, "awaiting_review_now", "oldest_review_wait_hours"),
            ACTIONS["review_held_messages"]))
    if n["held_by_guard_now"]:
        k = n["held_by_guard_now"]
        out.append(Finding(
            AREA_SENDING, "sending_held_by_guard", WARNING,
            f"{_count(k, 'message is', 'messages are')} held by a safety check and will not "
            "send until the reason is dealt with.", _pick(n, "held_by_guard_now")))
    if n["failed_in_window"]:
        k = n["failed_in_window"]
        out.append(Finding(
            AREA_SENDING, "sending_failures", WARNING,
            f"{_count(k, 'message', 'messages')} failed to send in the last "
            f"{_count(w, 'day', 'days')}.", _pick(n, "failed_in_window", "window_days")))
    if not ctx["campaign_active"]:
        k = n["scheduled_now"]
        out.append(Finding(
            AREA_SENDING, "sending_campaign_not_active", WARNING,
            f"Sending is switched off for this strategy. {_count(k, 'message is', 'messages are')} "
            "queued and will not go out unless a person resumes it.",
            _pick(n, "scheduled_now")))
    return out


def _compliance_findings(n: dict, ctx: dict) -> list[Finding]:
    w = n["window_days"]
    out = [Finding(
        AREA_COMPLIANCE, "compliance_summary", INFO,
        f"{_count(n['unsubscribes_in_window'], 'person', 'people')} unsubscribed in the last "
        f"{_count(w, 'day', 'days')} ({_num(n['unsubscribes_total'])} in total), and "
        f"{_num(n['suppressed_leads'])} of this strategy's leads are on the do-not-contact "
        "list.",
        _pick(n, "unsubscribes_in_window", "unsubscribes_total", "suppressed_leads",
              "window_days"))]
    if n["emails_sent_without_unsubscribe_in_window"]:
        k = n["emails_sent_without_unsubscribe_in_window"]
        out.append(Finding(
            AREA_COMPLIANCE, "compliance_sent_without_unsubscribe", CRITICAL,
            f"{_count(k, 'email', 'emails')} sent in the last {_count(w, 'day', 'days')} "
            "carried no unsubscribe link on record. Every marketing email must carry one.",
            _pick(n, "emails_sent_without_unsubscribe_in_window", "window_days"),
            ACTIONS["pause_campaign"] if ctx["campaign_active"] else None))
    if n["queued_to_suppressed"]:
        k = n["queued_to_suppressed"]
        out.append(Finding(
            AREA_COMPLIANCE, "compliance_queued_to_suppressed", WARNING,
            f"{_count(k, 'queued message is', 'queued messages are')} addressed to someone on "
            "the do-not-contact list. The send step refuses these when their turn comes; they "
            "are listed here so a person knows.", _pick(n, "queued_to_suppressed")))
    if n["copy_guard_holds_now"]:
        k = n["copy_guard_holds_now"]
        out.append(Finding(
            AREA_COMPLIANCE, "compliance_copy_guard_holds", WARNING,
            f"{_count(k, 'message is', 'messages are')} held because a copy check found a "
            "problem in the wording. Nothing held this way sends until a person corrects the "
            "step's brief.", _pick(n, "copy_guard_holds_now")))
    if n["sends_refused_by_a_rule_in_window"]:
        k = n["sends_refused_by_a_rule_in_window"]
        out.append(Finding(
            AREA_COMPLIANCE, "compliance_sends_refused", INFO,
            f"{_count(k, 'send was', 'sends were')} refused by a compliance rule in the last "
            f"{_count(w, 'day', 'days')}. That is the rules working.",
            _pick(n, "sends_refused_by_a_rule_in_window", "window_days")))
    return out


RULES = {AREA_LEADS: _lead_findings, AREA_SPEND: _spend_findings,
         AREA_SENDING: _sending_findings, AREA_COMPLIANCE: _compliance_findings}


def _not_checked(area: str) -> Finding:
    return Finding(area, f"{area}_not_checked", WARNING,
                   f"{AREA_TITLES[area]} was NOT checked in this audit because that check "
                   f"failed to run. Treat {AREA_TITLES[area].lower()} as unknown, not as "
                   "healthy.", {"checks_not_run": 1})


# --------------------------------------------------------------------------
# The model: wording only
# --------------------------------------------------------------------------

MODEL_SYSTEM = (
    "You are an auditor writing for a busy manager who is not technical. You are given "
    "findings about one outbound campaign. For each finding rewrite the `plain` sentence so "
    "it is clear and easy to understand, in at most two short sentences on one line. Use "
    "ONLY the numbers in that finding's `facts`, written as digits. Never spell a number as "
    "a word, never add a number, a name, an address, a link, a cause or advice that is not "
    "in the finding. Reply with JSON only: "
    "{\"sentences\": [{\"code\": \"<code>\", \"text\": \"<text>\"}]}."
)


#: A list of pairs, not an object keyed by code: structured outputs need
#: `additionalProperties: false`, which an object with free keys cannot have.
WORDING_SCHEMA = {
    "type": "object",
    "properties": {"sentences": {"type": "array", "items": {
        "type": "object",
        "properties": {"code": {"type": "string"}, "text": {"type": "string"}},
        "required": ["code", "text"],
        "additionalProperties": False,
    }}},
    "required": ["sentences"],
    "additionalProperties": False,
}


def _reword(db: Session, strategy_id, owner_id, audit_pass: AuditPass,
            findings: list[Finding]) -> bool:
    """One model call for one pass. Replaces a finding's sentence only when
    `wording_ok`. Returns True when at least one sentence was replaced. Never
    raises: any failure leaves every finding as the rules wrote it."""
    if not findings:
        return False
    payload = {"auditor": audit_pass.key, "findings": [
        {"code": f.code, "area": f.area, "severity": f.severity, "facts": f.evidence,
         "plain": f.sentence} for f in findings]}
    try:
        with usage_meter.scope(db, strategy_id=strategy_id, user_id=owner_id,
                               purpose=MODEL_PURPOSE):
            answer = anthropic_client.get_client().complete_json(
                MODEL_SYSTEM, json.dumps(payload, sort_keys=True), max_tokens=MODEL_MAX_TOKENS,
                schema=WORDING_SCHEMA)
    except Exception as exc:  # noqa: BLE001 - the audit never depends on the model
        logger.warning("audit_panel_wording_unavailable", auditor=audit_pass.key,
                       error_type=type(exc).__name__)
        return False
    rows = answer.get("sentences") if isinstance(answer, dict) else None
    if not isinstance(rows, list):
        return False
    sentences = {row["code"]: row["text"] for row in rows
                 if isinstance(row, dict) and isinstance(row.get("code"), str)
                 and isinstance(row.get("text"), str)}
    used = refused = 0
    for finding in findings:
        text = sentences.get(finding.code)
        if text is None:
            continue
        if wording_ok(text, finding.evidence):
            finding.sentence, finding.wording = text.strip(), WORDING_MODEL
            used += 1
        else:
            refused += 1
    logger.info("audit_panel_wording", auditor=audit_pass.key, used=used, refused=refused)
    return used > 0


def _model_allowed(facts: dict[str, Facts]) -> bool:
    """No wording call when the day's cap is spent, or when spend is unknown."""
    spend = facts.get(AREA_SPEND)
    if spend is None:
        return False
    return spend.numbers.get("daily_cap_used_pct", 0) < 100


# --------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------

_HEADINGS = {CRITICAL: "NEEDS ACTION NOW", WARNING: "WORTH A LOOK", INFO: "FOR INFORMATION"}
_OVERALL = {"critical": "NEEDS ACTION", "warning": "WORTH A LOOK", "healthy": "HEALTHY"}


def _label(key: str, window_days: int) -> str:
    text = key.replace("_", " ")
    text = text.replace(" in window", f" in the last {window_days} days")
    text = re.sub(r" now$", " right now", text)
    text = re.sub(r" usd\b", " (US dollars)", text)
    return re.sub(r" pct\b", " (%)", text)


def _recipient_line(recipient: Recipient | None) -> str:
    if recipient is None:
        return ("Prepared for: NO RECIPIENT. No Manager and no Owner could be named for this "
                "workspace, so this report was not sent to anyone.")
    if recipient.role == ROLE_MANAGER:
        return "Prepared for: the workspace Manager"
    return "Prepared for: the Owner, because this workspace has no Manager"


def render(result: PanelReport) -> str:
    counts = result.counts()
    w = result.window_days
    lines = [
        "VECTORAE STRATEGY AUDIT",
        f"Strategy: {result.strategy_id}",
        (f"Date: {result.generated_at:%Y-%m-%d %H:%M} UTC. Covers the last {w} days. "
         f"The next audit is due in {AUDIT_EVERY_DAYS} days."),
        _recipient_line(result.recipient),
        "",
        f"Overall: {_OVERALL[result.status]}. "
        + ("Nothing needs action." if result.status == "healthy" else
           f"{counts[CRITICAL]} need action now, {counts[WARNING]} are worth a look, "
           f"{counts[INFO]} are for information."),
    ]
    for severity in SEVERITIES:
        lines += ["", _HEADINGS[severity]]
        chosen = [f for f in result.findings if f.severity == severity]
        if not chosen:
            lines.append("  None.")
        for i, f in enumerate(chosen, 1):
            lines.append(f"  {i}. [{AREA_TITLES[f.area]}] {f.sentence}")
            lines.append("     Numbers: " + "; ".join(
                f"{_label(k, w)} = {_num(v)}" for k, v in f.evidence.items()))
            if f.suggested_action is not None:
                lines.append(f"     Suggested next step: {f.suggested_action.label}. "
                             f"{f.suggested_action.note}")
    lines += ["", "WHAT EACH AUDITOR CHECKED"]
    for audit_pass in result.passes:
        lines.append(f"Auditor {audit_pass.key}: {audit_pass.title}")
        for area in audit_pass.areas:
            facts = result.facts.get(area)
            if facts is None:
                lines.append(f"  {AREA_TITLES[area]}: NOT CHECKED (the check failed to run)")
                continue
            lines.append(f"  {AREA_TITLES[area]}:")
            lines += [f"    {_label(k, w)}: {_num(v)}" for k, v in facts.numbers.items()]
            lines += [f"    {_label(k, w)}: {v}" for k, v in facts.labels.items()]
    done = [ACTIONS[code] for code in result.executed_actions]
    failed = [ACTIONS[code] for code in result.failed_actions]
    lines += ["", "WHAT THE AUDIT DID"]
    if not done and not failed:
        lines.append("  Nothing.")
    lines += [f"  - {_DONE[a.code]} {a.note}" for a in done]
    lines += [f"  - {_NOT_DONE[a.code]}" for a in failed]
    left = [a for a in result.proposed_actions if a not in done]
    lines += ["", ("SUGGESTED NEXT STEPS (a person decides; the audit did none of them)"
                   if not done else
                   "SUGGESTED NEXT STEPS (a person decides; the audit did not do these)")]
    if not left:
        lines.append("  None.")
    lines += [f"  - {a.label}. {a.note}" for a in left]
    if done:
        closing = ("This audit paused sending for this strategy and changed nothing else. A "
                   "person can resume it. It read this strategy's own numbers and wrote this "
                   "report. It sent no message and deleted nothing.")
    else:
        closing = ("This audit changed nothing. It read this strategy's own numbers and wrote "
                   "this report. It sent no message, paused nothing and deleted nothing.")
    lines += ["", closing]
    return "\n".join(lines)


# One sentence per action the panel may execute (actions.EXECUTABLE).
_DONE = {actions.PAUSE_CAMPAIGN: "Paused this campaign."}
_NOT_DONE = {actions.PAUSE_CAMPAIGN: (
    "The audit could NOT pause this campaign: the pause failed. It is still sending. "
    "A person should pause it now.")}


def _act(db: Session, strategy_id, owner_id, proposed: list) -> tuple[list[str], list[str]]:
    """Carry out the proposals the panel may execute -- `pause_campaign` and
    no other. Returns (executed, failed) codes. Never raises: a failed action
    is reported, and the report is still written."""
    executed: list[str] = []
    failed: list[str] = []
    for action in proposed:
        if action.code not in actions.EXECUTABLE:
            continue                                  # stays a proposal for a person
        try:
            if actions.execute(db, strategy_id, owner_id, action.code):
                executed.append(action.code)
        except Exception as exc:  # noqa: BLE001 - the report must still be written
            db.rollback()
            failed.append(action.code)
            logger.error("audit_panel_action_failed", action=action.code,
                         strategy_id=str(strategy_id), error_type=type(exc).__name__)
    return executed, failed


def run_panel(db: Session, strategy_id, owner_id, *, now: datetime,
              recipient: Recipient | None, use_model: bool = False,
              actions_enabled: bool = False,
              window_days: int = AUDIT_EVERY_DAYS) -> PanelReport:
    """Audit one strategy owned by `owner_id` and return the report.

    `recipient` is resolved by the caller. `use_model=True` lets a model
    reword findings (two calls, one per pass). Give this its own session: a
    failed collector rolls the session back.

    `actions_enabled` (default False: nothing is written). With True the
    panel may do ONE thing by itself: when its findings propose
    `pause_campaign`, it pauses the campaign through the existing
    `campaign_control.pause` (actions.py), which commits `db`, and names it
    in `executed_actions` and the report text. No other proposal is ever
    executed, and a pause that fails is in `failed_actions`.

    Raises StrategyNotFound for a strategy `owner_id` does not own."""
    if recipient is not None and recipient.role not in (ROLE_MANAGER, ROLE_OWNER):
        raise ValueError("an audit report goes to the Manager or the Owner only")
    strategy = _scope.owned_strategy(db, strategy_id, owner_id)
    now = _scope.aware(now)
    ctx = {"campaign_active": (strategy.campaign_state or "active") == "active"}

    facts: dict[str, Facts] = {}
    not_checked: list[str] = []
    per_pass: list[tuple[AuditPass, list[Finding]]] = []
    for audit_pass in PASSES:
        found: list[Finding] = []
        for area in audit_pass.areas:
            try:
                facts[area] = COLLECTORS[area](db, strategy.id, owner_id, now=now,
                                               window_days=window_days)
                found += RULES[area](facts[area].numbers, ctx)
            except Exception as exc:  # noqa: BLE001 - one failed check must not hide the rest
                # The exception TEXT is not logged or reported: it can quote a row.
                logger.warning("audit_panel_check_failed", area=area,
                               strategy_id=str(strategy.id), error_type=type(exc).__name__)
                db.rollback()
                facts.pop(area, None)
                not_checked.append(area)
                found.append(_not_checked(area))
        per_pass.append((audit_pass, found))

    model_used = False
    if use_model and _model_allowed(facts):
        for audit_pass, found in per_pass:
            model_used = _reword(db, strategy.id, owner_id, audit_pass, found) or model_used

    findings = sorted((f for _, found in per_pass for f in found),
                      key=lambda f: SEVERITIES.index(f.severity))
    proposed: list = []
    for f in findings:
        if f.suggested_action is not None and f.suggested_action not in proposed:
            proposed.append(f.suggested_action)
    executed: list[str] = []
    failed: list[str] = []
    if actions_enabled:
        executed, failed = _act(db, strategy.id, owner_id, proposed)
    result = PanelReport(
        strategy_id=strategy.id, generated_at=now, window_days=window_days, passes=PASSES,
        facts=facts, findings=findings, not_checked=not_checked, proposed_actions=proposed,
        executed_actions=executed, recipient=recipient, model_used=model_used,
        failed_actions=failed)
    result.text = render(result)
    logger.info("audit_panel_run", strategy_id=str(strategy.id), status=result.status,
                findings=len(findings), not_checked=len(not_checked),
                proposed_actions=len(proposed), executed_actions=len(executed),
                failed_actions=len(failed), model_used=model_used)
    return result
