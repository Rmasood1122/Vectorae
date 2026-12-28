"""The Doctor: one place that finds the small things stopping Vectorae from
working, says each in plain words with the fix, and repairs the few that are
safe to repair on its own.

WHAT IT LOOKS AT (each finding has a category)
  leads    research pipelines that stopped making progress, failed or ran out
           of budget; lead searches that failed, stalled or found nobody.
  sending  every blocking reason send_diagnostics gives for a running
           campaign (Gmail not connected or revoked, campaign paused, plan,
           caps...), sends that failed in the last 24 hours, and messages
           stuck mid-send.
  limits   the account's daily AI limit, the Spend Guard monthly cap, and
           vendor APIs (Apollo, Hunter, Gmail, ...) paused by their circuit
           breaker after repeated errors or 429s.
  system   (admins only) background workers down, task failures in the last
           24 hours, deployment config warnings, and the account-level
           problems above counted across every account.

SAME CHECKS, NOT COPIES. Send problems come from send_diagnostics.diagnose
(itself pinned to the send path), the AI limit from usage_meter, the monthly
cap from spend_guard, vendor pauses from the Redis keys the shared
CircuitBreaker in app/integrations/plumbing.py writes, worker liveness from
health_checks.check_celery_heartbeat, config warnings from
identity.config_warnings.

OWNERSHIP. examine_account reads only rows reached through the account's own
products (Product.user_id == user_id). Vendor pauses are deployment-wide
facts with no tenant data in them. examine_system is admin-only and returns
counts, never another account's rows.

PIPELINE-HEALTH CHECKS (app/services/doctor_pipeline_health.py, PR1 of 4;
docs/features/pipeline-health-checks.md). Six more READ-ONLY findings
composed from existing services, added to the "leads" and "sending"
categories above: recoverable/stranded leads, batches stuck with unverified
emails, leads with no F-P-T-A score, overlapping sequences on one strategy,
a diverged send-approval state, and an exhausted SMTP mailbox pool. None of
them carries a `fix`/`auto_fix` yet -- report-only in this PR.

MAIL-HEALTH CHECKS (app/services/doctor_mail_health.py,
docs/features/doctor-mail-health.md): late mail, a mailbox that cannot be read,
a bounce rate over the limit in a running campaign, a sequence named like a test.

WHAT IT REPAIRS ON ITS OWN (apply_safe_fixes; system setting
doctor_autofix_enabled, default on)
  resume_stuck_pipeline  A strategy researching/verifying with no progress
                         for doctor_stuck_pipeline_minutes and NO recorded
                         error -- the worker died (deploy, eviction, OOM).
                         The pipeline is resumable by construction, so it is
                         re-enqueued exactly as POST /strategies/{id}/resume
                         does, after the same two checks (daily AI limit,
                         Spend Guard forecast). At most once per strategy per
                         week.
  fail_stuck_pipeline    A stuck strategy that HAS a recorded error (a restart
                         would repeat it) or was already auto-resumed and is
                         stuck again. Moved to FAILED so its owner sees a red
                         "failed" with a Resume button instead of a spinner
                         for work that stopped -- the same state
                         workers/tasks.py sets when a pipeline gives up.

WHAT IT NEVER DOES. Send, resend, cancel, reschedule or approve a message;
change a cap, a plan, consent or the suppression list; reset a circuit
breaker (a paused vendor resumes by itself; reopening early hammers an API
that is rate-limiting us); touch a message stuck in "sending" (it may already
have gone out -- outreach_tasks never resends it, and neither does this);
re-run a lead search (that spends paid vendor credits). Those are diagnosed
and left to a person.

Every automatic repair, applied or refused, is a doctor_actions row, and the
owner's panel lists them.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer

from app.db.models import (
    BatchStage,
    DoctorAction,
    Lead,
    LeadBatch,
    Message,
    MessageStatus,
    Product,
    ResearchStep,
    Sequence,
    Strategy,
    StrategyStatus,
    User,
)

logger = logging.getLogger(__name__)

CRITICAL, WARNING, INFO = "critical", "warning", "info"
_SEVERITY_ORDER = {CRITICAL: 0, WARNING: 1, INFO: 2}
CATEGORIES = ("leads", "sending", "limits", "system")

FIX_RESUME = "resume_stuck_pipeline"
FIX_FAIL = "fail_stuck_pipeline"
APPLIED, REFUSED = "applied", "refused"

STUCK_STATUSES = (StrategyStatus.RESEARCHING, StrategyStatus.VERIFYING)
LIVE_STATUSES = (StrategyStatus.VERIFIED, StrategyStatus.EXECUTING)
MAX_AUTO_RESUMES = 1
AUTO_RESUME_WINDOW = timedelta(days=7)
STUCK_SENDING_AFTER = timedelta(minutes=30)
RECENT = timedelta(hours=24)
BATCH_LOOKBACK = timedelta(days=7)
BATCH_STUCK_AFTER = timedelta(minutes=60)
NEAR_LIMIT = 0.8
# send_diagnostics runs several queries per strategy; the most recently
# active campaigns are the ones a person is waiting on.
MAX_CAMPAIGNS_DIAGNOSED = 25
RECENT_ACTIONS = 20

PRICING_LINK = "/pricing"
USAGE_LINK = "/usage"
INTERRUPTED_LINK = "/interrupted"
INTEGRATIONS_LINK = "/settings?tab=integrations"
TASK_ERRORS_LINK = "/admin/task-errors"
SETTINGS_LINK = "/admin/system-settings"

FAIL_TEXT = ("Stopped by the Doctor: no progress for {minutes} minutes{why}. "
             "Press Resume to continue from the last finished step.")

# Send-diagnostics reasons about the ACCOUNT, not one campaign: reported once
# with the number of campaigns they stop, instead of once per campaign.
ACCOUNT_LEVEL_REASONS = frozenset({
    "gmail_not_connected", "gmail_token_invalid", "smtp_mailboxes_inactive",
    "channel_not_in_plan",
    "whatsapp_not_configured", "whatsapp_no_template", "phone_calling_off",
    "owner_missing", "autopilot_flag_off",
})
CRITICAL_REASONS = frozenset({"gmail_not_connected", "gmail_token_invalid",
                              "smtp_mailboxes_inactive"})

PROVIDER_LABELS = {
    "apollo": "Apollo (lead search)", "hunter": "Hunter (email finding)",
    "gmail": "Gmail", "google_calendar": "Google Calendar", "calendly": "Calendly",
    "whatsapp_cloud": "WhatsApp", "vapi": "AI phone calls (Vapi)",
    "elevenlabs": "ElevenLabs (voice)",
}


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _usd(micros: int | None) -> str:
    return f"${(micros or 0) / 1_000_000:,.2f}"


def finding(code: str, category: str, severity: str, title: str,
            fix: str | None = None, link: str | None = None, *,
            detail: str | None = None, count: int | None = None,
            strategy_id=None, auto_fix: str | None = None) -> dict:
    return {"code": code, "category": category, "severity": severity, "title": title,
            "detail": detail, "fix": fix, "link": link, "count": count,
            "strategy_id": str(strategy_id) if strategy_id else None, "auto_fix": auto_fix}


def strategy_link(strategy_id) -> str:
    return f"/strategies/detail?id={strategy_id}"


# --------------------------------------------------------------------------
# Error text -> a cause in plain words. Only the cause is shown: raw error
# text can carry hostnames, keys or provider internals.
# --------------------------------------------------------------------------


def _spend_cap_prefix() -> str:
    from app.services import spend_guard  # noqa: PLC0415

    return spend_guard.STOP_PREFIX


_CAUSES: tuple[tuple[str, re.Pattern, str], ...] = (
    ("rate_limited", re.compile(r"\b429\b|rate.?limit|too many requests", re.I),
     "the provider's rate limit was hit"),
    ("provider_paused", re.compile(r"CircuitOpen|circuit open", re.I),
     "the provider was paused after repeated errors"),
    ("out_of_credits", re.compile(r"\b402\b|quota|credits|insufficient|payment required", re.I),
     "the provider account is out of credits or quota"),
    ("credentials", re.compile(r"\b40[13]\b|invalid_grant|unauthori[sz]ed|forbidden|"
                               r"invalid api key|authenticat|GmailNotConnected|revoked", re.I),
     "the provider refused the credentials"),
    ("bounced", re.compile(r"bounce|mailbox unavailable|user unknown|\b550\b", re.I),
     "the address bounced"),
    ("network", re.compile(r"timeout|timed out|ConnectionError|connection (reset|refused)|"
                           r"temporarily unavailable|\b50[234]\b", re.I),
     "the provider did not answer in time"),
)


def classify_error(text: str | None) -> tuple[str, str]:
    """(cause code, plain words) for a stored error string."""
    if not text:
        return "unknown", "no error was recorded"
    if _spend_cap_prefix() in text.lower():
        return "spend_cap", "the account's monthly spend cap was reached"
    for code, pattern, words in _CAUSES:
        if pattern.search(text):
            return code, words
    return "other", "an unexpected error"


_LEAD_FIX = {
    "rate_limited": "The limit resets on its own. Search again in an hour, or ask "
                    "for fewer leads per run.",
    "provider_paused": "Nothing to do: the provider resumes by itself after a short "
                       "cool-down. Search again afterwards.",
    "out_of_credits": "Top up the lead-provider plan (an admin), or switch the lead "
                      "source.",
    "credentials": "An admin checks the lead provider's API key.",
    "spend_cap": "Raise the monthly spend cap, or wait for next month.",
    "network": "Usually temporary. Search for leads again.",
}
_LEAD_FIX_DEFAULT = "Search for leads again; if it fails the same way, contact support."

_SEND_FIX = {
    "credentials": ("Reconnect Gmail.", INTEGRATIONS_LINK),
    "rate_limited": ("Gmail's daily sending limit was hit; sending resumes tomorrow. "
                     "Lower the daily cap if it keeps happening.", None),
    "bounced": ("Those addresses are invalid. Turn on Bounce Shield, or verify leads "
                "before sending.", None),
    "network": ("Usually temporary. Failed messages are not retried automatically; "
                "check them on the campaign.", None),
}
_SEND_FIX_DEFAULT = ("Open the campaign to see the failed messages.", None)


# --------------------------------------------------------------------------
# Ownership-scoped reads
# --------------------------------------------------------------------------


#: Research documents are hundreds of kilobytes per strategy and no check reads
#: them (docs/features/dashboard-queue-truth.md section 5).
WITHOUT_DOCUMENTS = tuple(defer(column) for column in (
    Strategy.strategy_document, Strategy.gtm_document, Strategy.verified_passes_json,
    Strategy.market_signals_json))


def owned_strategies(session: Session, user_id) -> list[tuple[Strategy, str]]:
    """(strategy, product name) for every strategy the account owns."""
    return list(session.execute(
        select(Strategy, Product.name).join(Product, Product.id == Strategy.product_id)
        .options(*WITHOUT_DOCUMENTS)
        .where(Product.user_id == user_id)
        .order_by(Strategy.updated_at.desc())
    ).tuples())


def _owned_strategy_ids(user_id):
    return (select(Strategy.id).join(Product, Product.id == Strategy.product_id)
            .where(Product.user_id == user_id))


def last_progress(session: Session, strategy: Strategy) -> datetime:
    """When the pipeline last did something: the strategy row changing, or a
    research step committing. The engine writes a ResearchStep per step and
    does not touch the strategy row, so updated_at alone would call a healthy
    run stuck."""
    latest_step = session.execute(
        select(func.max(ResearchStep.created_at)).where(ResearchStep.strategy_id == strategy.id)
    ).scalar_one_or_none()
    candidates = [t for t in (_aware(strategy.updated_at), _aware(latest_step)) if t]
    return max(candidates) if candidates else _now()


def _stuck_minutes(session: Session) -> int:
    from app.services import system_settings  # noqa: PLC0415

    return max(int(system_settings.get(session, "doctor_stuck_pipeline_minutes")), 15)


def autofix_enabled(session: Session) -> bool:
    from app.services import system_settings  # noqa: PLC0415

    return bool(system_settings.get(session, "doctor_autofix_enabled"))


def _resumes(session: Session, strategy_id, since: datetime) -> list[DoctorAction]:
    return list(session.execute(
        select(DoctorAction).where(DoctorAction.strategy_id == strategy_id,
                                   DoctorAction.code == FIX_RESUME,
                                   DoctorAction.outcome == APPLIED,
                                   DoctorAction.created_at >= since)
        .order_by(DoctorAction.created_at.desc())
    ).scalars())


def stuck_plan(session: Session, strategy: Strategy, now: datetime,
               stuck_minutes: int) -> str | None:
    """What the Doctor would do with a stuck strategy: FIX_RESUME, FIX_FAIL,
    or None (an automatic restart is already under way -- give it time)."""
    if strategy.error:
        return FIX_FAIL          # the task recorded a real error; a restart repeats it
    resumes = _resumes(session, strategy.id, now - AUTO_RESUME_WINDOW)
    if len(resumes) < MAX_AUTO_RESUMES:
        return FIX_RESUME
    if _aware(resumes[0].created_at) > now - timedelta(minutes=stuck_minutes):
        return None
    return FIX_FAIL


def _stuck(session: Session, strategies, now: datetime, stuck_minutes: int):
    cutoff = now - timedelta(minutes=stuck_minutes)
    for strategy, name in strategies:
        if strategy.status in STUCK_STATUSES:
            progress = last_progress(session, strategy)
            if progress <= cutoff:
                yield strategy, name, progress


# --------------------------------------------------------------------------
# Account checks
# --------------------------------------------------------------------------


def _lead_findings(session: Session, strategies, now: datetime, stuck_minutes: int,
                   autofix_on: bool) -> list[dict]:
    out: list[dict] = []
    for strategy, name, progress in _stuck(session, strategies, now, stuck_minutes):
        idle = int((now - progress).total_seconds() // 60)
        plan = stuck_plan(session, strategy, now, stuck_minutes)
        if plan == FIX_RESUME:
            fix = ("The Doctor restarts it automatically from the last finished step."
                   if autofix_on else "Press Resume on the strategy.")
        elif plan == FIX_FAIL:
            fix = ("The Doctor marks it failed so you can resume it."
                   if autofix_on else "Press Resume on the strategy.")
        else:
            fix = "The Doctor already restarted it; give it a little longer."
        out.append(finding(
            "pipeline_stuck", "leads", CRITICAL,
            f"Research for “{name}” has made no progress for {idle} minutes.",
            fix, strategy_link(strategy.id), strategy_id=strategy.id,
            detail=f"Cause: {classify_error(strategy.error)[1]}." if strategy.error else
            "The background worker most likely restarted mid-run.",
            auto_fix=plan if autofix_on else None))
    for strategy, name in strategies:
        if strategy.status is StrategyStatus.FAILED:
            out.append(finding(
                "pipeline_failed", "leads", WARNING, f"Research for “{name}” failed.",
                "Open the strategy and press Resume -- it continues from the last "
                "finished step.", strategy_link(strategy.id), strategy_id=strategy.id,
                detail=f"Cause: {classify_error(strategy.error)[1]}."))
        elif strategy.status is StrategyStatus.BUDGET_EXHAUSTED:
            out.append(finding(
                "pipeline_budget_exhausted", "limits", WARNING,
                f"Research for “{name}” stopped at its AI budget.",
                "Resume it with a larger budget.", strategy_link(strategy.id),
                strategy_id=strategy.id))
        elif strategy.status is StrategyStatus.NEEDS_HUMAN_REVIEW:
            out.append(finding(
                "verification_needs_review", "leads", WARNING,
                f"“{name}” needs your review before outreach can start.",
                "Re-run verification or sign off the failed checks.",
                strategy_link(strategy.id), strategy_id=strategy.id))
    out.extend(_batch_findings(session, strategies, now))
    return out


def _batch_findings(session: Session, strategies, now: datetime) -> list[dict]:
    """The latest lead search of each strategy in the last week. Only the
    latest: an older failure followed by a good run is already fixed."""
    names = {s.id: n for s, n in strategies}
    if not names:
        return []
    batches = session.execute(
        select(LeadBatch).where(LeadBatch.strategy_id.in_(list(names)),
                                LeadBatch.created_at >= now - BATCH_LOOKBACK)
        .order_by(LeadBatch.created_at.desc())
    ).scalars().all()
    latest: dict = {}
    for batch in batches:
        latest.setdefault(batch.strategy_id, batch)
    out: list[dict] = []
    for sid, batch in latest.items():
        name, link = names[sid], strategy_link(sid)
        if batch.stage is BatchStage.FINALIZED:
            counts = (batch.summary_json or {}).get("counts") or {}
            total = int((batch.summary_json or {}).get("total") or 0)
            if counts and int(counts.get("verified", 0)) == 0:
                out.append(finding(
                    "lead_search_found_none", "leads", WARNING,
                    f"The last lead search for “{name}” found no usable leads "
                    f"({total} found, none verified).",
                    "Broaden the ideal-customer profile (titles, industries, "
                    "locations), or try another lead source.", link, strategy_id=sid))
            continue
        from app.services import lead_search_recovery  # noqa: PLC0415

        if lead_search_recovery.was_cleared(batch):
            # A person cleared it (docs/features/stuck-lead-search.md): that
            # is their own action, not a failure to report back to them.
            continue
        if batch.error or batch.stage is BatchStage.FAILED:
            cause, words = classify_error(batch.error)
            if cause == "spend_cap":
                out.append(finding(
                    "lead_search_spend_cap", "limits", WARNING,
                    f"The lead search for “{name}” stopped at the monthly spend cap.",
                    _LEAD_FIX["spend_cap"], USAGE_LINK, strategy_id=sid))
                continue
            out.append(finding(
                "lead_search_failed", "leads", CRITICAL if cause != "network" else WARNING,
                f"The lead search for “{name}” failed: {words}.",
                _LEAD_FIX.get(cause, _LEAD_FIX_DEFAULT), link, strategy_id=sid,
                detail=f"Stopped at the {batch.stage.value.replace('_', ' ')} stage."))
        elif _aware(batch.updated_at) <= now - BATCH_STUCK_AFTER:
            out.append(_stopped_search_finding(name, sid, batch))
    # A search that stopped more than BATCH_LOOKBACK ago is not in `latest`
    # at all, and it is the one that matters most: it has blocked the
    # strategy's sourcing ever since (M-46). Same finding, same fix.
    reported = {f["strategy_id"] for f in out if f["code"] == "lead_search_stuck"}
    older = session.execute(
        select(LeadBatch).where(LeadBatch.strategy_id.in_(list(names)),
                                LeadBatch.created_at < now - BATCH_LOOKBACK,
                                LeadBatch.stage.not_in((BatchStage.FINALIZED,
                                                        BatchStage.FAILED)),
                                LeadBatch.updated_at <= now - BATCH_STUCK_AFTER)
        .order_by(LeadBatch.created_at)
    ).scalars().all()
    for batch in older:
        if str(batch.strategy_id) not in reported:
            reported.add(str(batch.strategy_id))
            out.append(_stopped_search_finding(names[batch.strategy_id],
                                               batch.strategy_id, batch))
    return out


def _stopped_search_finding(name: str, strategy_id, batch: LeadBatch) -> dict:
    """`lead_search_stuck`: a search that is listed as running and has not
    moved for over an hour. Its fix is the owner's own to press
    (doctor_fixes -> lead_search_recovery.clear_stalled); the wording is Run
    Pipeline's (pipeline_run.stalled_message)."""
    started, moved = _aware(batch.created_at), _aware(batch.updated_at)
    return finding(
        "lead_search_stuck", "leads", WARNING,
        f"The lead search for “{name}” that started on {started:%Y-%m-%d} stopped and "
        "never finished.",
        "Clear it to start a new one: open the strategy and use Clear stuck search on its "
        "Stuck leads card. Clearing deletes no lead, and no new search starts for this "
        "strategy until it is cleared.",
        strategy_link(strategy_id), strategy_id=strategy_id,
        detail=(f"It has been at the {batch.stage.value.replace('_', ' ')} stage with no "
                f"progress since {moved:%Y-%m-%d %H:%M} UTC."))


def _has_outreach(session: Session, strategy: Strategy) -> bool:
    from app.services import autopilot  # noqa: PLC0415

    if session.execute(select(Sequence.id).where(Sequence.strategy_id == strategy.id)
                       .limit(1)).first() is not None:
        return True
    row = autopilot.row_for(session, strategy.id)
    return bool(row is not None and row.enabled)


def _sending_findings(session: Session, user_id, strategies, now: datetime,
                      failed_checks: list[str]) -> list[dict]:
    from app.services import send_diagnostics  # noqa: PLC0415

    out: list[dict] = []
    account_level: dict[str, dict] = {}
    campaigns = [(s, n) for s, n in strategies
                 if s.status in LIVE_STATUSES and _has_outreach(session, s)]
    for strategy, name in campaigns[:MAX_CAMPAIGNS_DIAGNOSED]:
        try:
            diagnosis = send_diagnostics.diagnose(session, strategy, now=now)
        except Exception:  # noqa: BLE001 -- one bad campaign must not hide the rest
            logger.exception("doctor: send diagnosis failed for strategy %s", strategy.id)
            session.rollback()
            failed_checks.append("send_diagnostics")
            continue
        reasons = list(diagnosis["general"])
        for channel in diagnosis["channels"]:
            reasons.extend(dict(r, channel=channel["label"]) for r in channel["reasons"])
        for reason in reasons:
            if not reason.get("blocking"):
                continue
            code = reason["code"]
            severity = CRITICAL if code in CRITICAL_REASONS else WARNING
            if code in ACCOUNT_LEVEL_REASONS:
                entry = account_level.setdefault(code, finding(
                    code, "sending", severity, reason["title"], reason.get("fix"),
                    reason.get("link"), count=0))
                entry["count"] += 1
                entry["detail"] = f"Stops {entry['count']} campaign(s)."
                continue
            where = f" ({reason['channel']})" if reason.get("channel") else ""
            out.append(finding(
                code, "sending", severity, f"“{name}”{where}: {reason['title']}",
                reason.get("fix"), reason.get("link"), detail=reason.get("detail"),
                count=reason.get("count"), strategy_id=strategy.id))
    out.extend(account_level.values())

    owned_leads = (select(Lead.id).where(Lead.strategy_id.in_(_owned_strategy_ids(user_id))))
    failed = session.execute(
        select(Message.error).where(Message.lead_id.in_(owned_leads),
                                    Message.status == MessageStatus.FAILED,
                                    Message.updated_at >= now - RECENT)
    ).scalars().all()
    by_cause: dict[str, list] = {}
    for error in failed:
        cause, words = classify_error(error)
        by_cause.setdefault(cause, [0, words])[0] += 1
    for cause, (count, words) in sorted(by_cause.items(), key=lambda kv: -kv[1][0]):
        fix, link = _SEND_FIX.get(cause, _SEND_FIX_DEFAULT)
        out.append(finding(
            f"messages_failed_{cause}", "sending",
            CRITICAL if cause == "credentials" else WARNING,
            f"{count} message(s) failed to send in the last 24 hours: {words}.",
            fix, link, count=count))

    stuck = int(session.execute(
        select(func.count(Message.id)).where(Message.lead_id.in_(owned_leads),
                                             Message.status == MessageStatus.SENDING,
                                             Message.updated_at <= now - STUCK_SENDING_AFTER)
    ).scalar_one() or 0)
    if stuck:
        out.append(finding(
            "messages_stuck_sending", "sending", CRITICAL,
            f"{stuck} message(s) were interrupted mid-send.",
            "Look in the Sent folder of the mailbox each one was sent from, then say on the "
            "Interrupted emails page whether it went out or should be sent again. Vectorae "
            "never resends these by itself, so nothing is sent twice.",
            INTERRUPTED_LINK, count=stuck))
    return out


def _limit_findings(session: Session, user_id, now: datetime) -> list[dict]:
    from app.services import spend_guard, usage_meter  # noqa: PLC0415

    out: list[dict] = []
    cap, plan = usage_meter.account_daily_cap(session, user_id)
    if cap:
        spent = usage_meter.account_spent_today_micros(session, user_id, now=now)
        label = (plan or "current").title()
        if spent >= cap:
            out.append(finding(
                "ai_daily_limit_reached", "limits", CRITICAL,
                f"Today's AI limit on the {label} plan is used up ({_usd(spent)} of "
                f"{_usd(cap)}). Research, writing and scoring pause until tomorrow.",
                "It resets at midnight UTC, or upgrade for a higher limit.", PRICING_LINK))
        elif spent >= cap * NEAR_LIMIT:
            out.append(finding(
                "ai_daily_limit_near", "limits", WARNING,
                f"{int(spent * 100 / cap)}% of today's AI limit is used ({_usd(spent)} of "
                f"{_usd(cap)}).", "Large research runs may stop until midnight UTC.",
                USAGE_LINK))
    if spend_guard.enabled(session):
        month_cap = spend_guard.cap_micros(session, user_id)
        if month_cap:
            total = spend_guard.month_spend(session, user_id, now=now)["total_micros"]
            if total >= month_cap:
                out.append(finding(
                    "monthly_spend_cap_reached", "limits", CRITICAL,
                    f"This month's spend cap is reached ({_usd(total)} of {_usd(month_cap)}). "
                    "Paid lead searches and research stop until next month.",
                    "Raise the cap, or wait for next month.", USAGE_LINK))
            elif total >= month_cap * NEAR_LIMIT:
                out.append(finding(
                    "monthly_spend_cap_near", "limits", WARNING,
                    f"{int(total * 100 / month_cap)}% of this month's spend cap is used.",
                    "Raise the cap if you plan more lead searches this month.", USAGE_LINK))
    return out


def paused_providers(redis=None) -> list[dict]:
    """Vendors paused by the shared circuit breaker, from the Redis keys it
    writes (cb:{provider}:open, TTL = seconds left). Raises if Redis cannot
    be read; callers decide what that means."""
    from app.integrations import plumbing  # noqa: PLC0415

    redis = redis or plumbing.get_redis()
    out = []
    for key in redis.scan_iter(match="cb:*:open"):
        key = key.decode() if isinstance(key, bytes) else key
        provider = key[len("cb:"):-len(":open")]
        ttl = redis.ttl(key)
        if ttl and ttl > 0:
            out.append({"provider": provider, "seconds_left": int(ttl)})
    return sorted(out, key=lambda p: p["provider"])


def _provider_findings(providers: list[dict]) -> list[dict]:
    out = []
    for p in providers:
        label = PROVIDER_LABELS.get(p["provider"], p["provider"].replace("_", " ").title())
        minutes = max(1, -(-p["seconds_left"] // 60))
        out.append(finding(
            f"provider_paused_{p['provider']}", "limits", WARNING,
            f"{label} is paused for about {minutes} more minute(s) after repeated "
            "errors or rate limits.",
            "Nothing to do: it resumes by itself. Work that needs it waits until then."))
    return out


def recent_actions(session: Session, user_id, limit: int = RECENT_ACTIONS) -> list[dict]:
    rows = session.execute(
        select(DoctorAction).where(DoctorAction.user_id == user_id)
        .order_by(DoctorAction.created_at.desc()).limit(limit)
    ).scalars().all()
    return [action_out(r) for r in rows]


def action_out(row: DoctorAction) -> dict:
    created = _aware(row.created_at)
    return {"id": str(row.id), "code": row.code, "outcome": row.outcome,
            "detail": row.detail, "strategy_id": str(row.strategy_id) if row.strategy_id else None,
            "created_at": created.isoformat() if created else None}


def _report(findings: list[dict], now: datetime, **extra: Any) -> dict:
    findings = sorted(findings, key=lambda f: (_SEVERITY_ORDER[f["severity"]],
                                               CATEGORIES.index(f["category"]), f["code"]))
    summary = {s: sum(1 for f in findings if f["severity"] == s) for s in (CRITICAL, WARNING, INFO)}
    status = "critical" if summary[CRITICAL] else "warning" if summary[WARNING] else "healthy"
    return {"checked_at": now.isoformat(), "status": status, "summary": summary,
            "findings": findings, **extra}


def examine_account(session: Session, user_id, *, now: datetime | None = None,
                    redis=None) -> dict:
    """Every problem on one account, worst first. READ-ONLY."""
    now = _aware(now) or _now()
    strategies = owned_strategies(session, user_id)
    autofix_on = autofix_enabled(session)
    failed_checks: list[str] = []
    findings: list[dict] = []
    findings += _lead_findings(session, strategies, now, _stuck_minutes(session), autofix_on)
    findings += _sending_findings(session, user_id, strategies, now, failed_checks)
    findings += _limit_findings(session, user_id, now)
    try:
        findings += _provider_findings(paused_providers(redis))
    except Exception:  # noqa: BLE001 -- Redis down is a system finding, not an owner's
        logger.warning("doctor: could not read circuit-breaker state", exc_info=True)
        failed_checks.append("provider_pauses")
    from app.services import doctor_mail_health, doctor_pipeline_health  # noqa: PLC0415

    findings += doctor_pipeline_health.account_findings(session, user_id, strategies, now)
    findings += doctor_mail_health.findings(session, user_id, strategies, now)
    return _report(findings, now, autofix_enabled=autofix_on,
                   actions=recent_actions(session, user_id),
                   checks_failed=sorted(set(failed_checks)))


# --------------------------------------------------------------------------
# System checks (admins)
# --------------------------------------------------------------------------


def _task_error_findings(session: Session, now: datetime) -> list[dict]:
    from app.models.task_error import TaskError  # noqa: PLC0415
    from app.workers.monitoring import CRITICAL_TASK_NAMES  # noqa: PLC0415

    since = (now - RECENT).astimezone(timezone.utc).replace(tzinfo=None)  # ts is naive UTC
    rows = session.execute(
        select(TaskError.task_name, func.count(TaskError.id), func.max(TaskError.ts))
        .where(TaskError.resolved_at.is_(None), TaskError.ts >= since)
        .group_by(TaskError.task_name)
    ).all()
    out = []
    for task_name, count, _last in sorted(rows, key=lambda r: -r[1]):
        sample = session.execute(
            select(TaskError.error_type, TaskError.error_message)
            .where(TaskError.task_name == task_name, TaskError.resolved_at.is_(None))
            .order_by(TaskError.ts.desc()).limit(1)).first()
        cause = classify_error(f"{sample[0]} {sample[1]}" if sample else None)[1]
        out.append(finding(
            "task_failures", "system", CRITICAL if task_name in CRITICAL_TASK_NAMES else WARNING,
            f"Background task {task_name} failed {count} time(s) in the last 24 hours "
            f"({cause}).",
            "Read the errors, fix the cause, then mark them resolved.", TASK_ERRORS_LINK,
            count=int(count), detail=f"Latest error type: {sample[0]}." if sample else None))
    return out


def _cross_account_findings(session: Session, now: datetime, stuck_minutes: int) -> list[dict]:
    out = []
    strategies = [(s, "") for s in session.execute(
        select(Strategy).options(*WITHOUT_DOCUMENTS)
        .where(Strategy.status.in_(STUCK_STATUSES))).scalars()]
    stuck = list(_stuck(session, strategies, now, stuck_minutes))
    if stuck:
        out.append(finding(
            "pipelines_stuck", "system", CRITICAL,
            f"{len(stuck)} research pipeline(s) across all accounts have made no progress "
            f"for {stuck_minutes}+ minutes.",
            "The Doctor's sweep restarts or fails them; if they keep appearing, check the "
            "worker logs.", count=len(stuck)))
    in_flight = int(session.execute(
        select(func.count(Message.id)).where(Message.status == MessageStatus.SENDING,
                                             Message.updated_at <= now - STUCK_SENDING_AFTER)
    ).scalar_one() or 0)
    if in_flight:
        out.append(finding(
            "messages_stuck_sending", "system", CRITICAL,
            f"{in_flight} message(s) across all accounts are stuck mid-send.",
            "A worker died while transmitting. They are never resent automatically; the "
            "owners see this on their Doctor panel.", count=in_flight))
    failing = int(session.execute(
        select(func.count(LeadBatch.id)).where(LeadBatch.error.is_not(None),
                                               LeadBatch.stage != BatchStage.FINALIZED,
                                               LeadBatch.updated_at >= now - RECENT)
    ).scalar_one() or 0)
    if failing:
        out.append(finding(
            "lead_searches_failing", "system", WARNING,
            f"{failing} lead search(es) failed in the last 24 hours.",
            "Check the lead provider's key, credits and rate limits.", count=failing))
    return out


def examine_system(session: Session, *, now: datetime | None = None, celery: dict | None = None,
                   redis=None) -> dict:
    """Deployment-wide health for admins. Counts only, never another account's
    rows. `celery` is health_checks.check_celery_heartbeat's result when the
    caller could read it (the check is async)."""
    from app.services import identity  # noqa: PLC0415

    now = _aware(now) or _now()
    findings: list[dict] = []
    failed_checks: list[str] = []
    if celery is not None and celery.get("status") != "ok":
        findings.append(finding(
            "workers_down", "system", CRITICAL,
            "Background workers are not running: nothing is researched, searched or sent.",
            "Restart the worker and beat services, then check their logs.",
            detail=celery.get("reason") or celery.get("error")))
    try:
        findings += _provider_findings(paused_providers(redis))
    except Exception:  # noqa: BLE001
        logger.warning("doctor: could not read circuit-breaker state", exc_info=True)
        findings.append(finding(
            "redis_unreachable", "system", CRITICAL,
            "Redis cannot be read: rate limits, vendor pauses and the task queue depend on it.",
            "Check the Redis service and REDIS_URL."))
    try:
        findings += _task_error_findings(session, now)
    except Exception:  # noqa: BLE001
        logger.exception("doctor: task error check failed")
        session.rollback()
        failed_checks.append("task_errors")
    findings += _cross_account_findings(session, now, _stuck_minutes(session))
    for warning in identity.config_warnings():
        findings.append(finding(
            f"config_{warning.get('key', 'warning')}", "system",
            CRITICAL if warning.get("level") == "error" else WARNING,
            warning.get("message", "Deployment configuration problem.")))
    autofix_on = autofix_enabled(session)
    if not autofix_on:
        findings.append(finding(
            "doctor_autofix_off", "system", INFO,
            "The Doctor's automatic repairs are switched off (diagnose only).",
            "Switch on doctor_autofix_enabled to let it restart stuck pipelines.",
            SETTINGS_LINK))
    return _report(findings, now, autofix_enabled=autofix_on,
                   checks_failed=sorted(set(failed_checks)))


# --------------------------------------------------------------------------
# Safe repairs
# --------------------------------------------------------------------------


def _record(session: Session, user_id, strategy_id, code: str, outcome: str,
            detail: str) -> DoctorAction:
    row = DoctorAction(user_id=user_id, strategy_id=strategy_id, code=code,
                       outcome=outcome, detail=detail[:500])
    session.add(row)
    return row


def _resume(session: Session, strategy: Strategy, owner: User | None, name: str) -> DoctorAction:
    """Re-enqueue a stuck pipeline after the checks POST /strategies/{id}/resume
    makes: the daily AI limit and the Spend Guard forecast."""
    from fastapi import HTTPException  # noqa: PLC0415

    from app.api import spend_guard as spend_guard_api  # noqa: PLC0415
    from app.api.metering import refuse_if_daily_limit_reached  # noqa: PLC0415
    from app.workers import tasks as worker_tasks  # noqa: PLC0415

    owner_id = owner.id if owner is not None else None
    if owner is None or owner.is_suspended:
        row = _record(session, owner_id, strategy.id, FIX_RESUME, REFUSED,
                      f"Did not restart “{name}”: the account is suspended or missing.")
        session.commit()
        return row
    try:
        refuse_if_daily_limit_reached(session, owner.id)
        spend_guard_api.guard_strategy_resume(session, owner, strategy)
    except HTTPException:
        row = _record(session, owner.id, strategy.id, FIX_RESUME, REFUSED,
                      f"Did not restart “{name}”: it would exceed the account's AI or "
                      "spend limit.")
        session.commit()
        return row
    row = _record(session, owner.id, strategy.id, FIX_RESUME, APPLIED,
                  f"Restarted research for “{name}” from its last finished step.")
    session.commit()     # recorded BEFORE enqueue: a crash can never allow a second restart
    try:
        worker_tasks.run_pipeline.delay(str(strategy.id))
    except Exception:  # noqa: BLE001
        logger.exception("doctor: could not enqueue resume for %s", strategy.id)
        row.outcome = REFUSED
        row.detail = f"Could not restart “{name}”: the task queue is unreachable."
        session.commit()
    return row


def _fail(session: Session, strategy: Strategy, owner_id, name: str,
          stuck_minutes: int) -> DoctorAction:
    why = "" if strategy.error else " after an automatic restart"
    strategy.status = StrategyStatus.FAILED
    if not strategy.error:
        strategy.error = FAIL_TEXT.format(minutes=stuck_minutes, why=why)
    row = _record(session, owner_id, strategy.id, FIX_FAIL, APPLIED,
                  f"Marked research for “{name}” as failed so it can be resumed.")
    session.commit()
    return row


def apply_safe_fixes(session: Session, user_id, *, now: datetime | None = None) -> list[dict]:
    """Repair what is safe to repair on one account. Returns the actions taken
    (applied or refused). Does nothing when doctor_autofix_enabled is off."""
    if not autofix_enabled(session):
        return []
    now = _aware(now) or _now()
    stuck_minutes = _stuck_minutes(session)
    owner = session.get(User, user_id)
    actions = []
    for strategy, name, _progress in list(_stuck(session, owned_strategies(session, user_id),
                                                 now, stuck_minutes)):
        plan = stuck_plan(session, strategy, now, stuck_minutes)
        if plan == FIX_RESUME:
            actions.append(_resume(session, strategy, owner, name))
        elif plan == FIX_FAIL:
            actions.append(_fail(session, strategy, user_id, name, stuck_minutes))
    for row in actions:
        logger.info("doctor.%s strategy=%s outcome=%s", row.code, row.strategy_id, row.outcome)
    return [action_out(r) for r in actions]


def sweep(session: Session, *, now: datetime | None = None) -> dict:
    """The scheduled pass: apply safe fixes on every account that has a stuck
    pipeline. Accounts are found through their stuck strategies, so a quiet
    deployment does one query."""
    if not autofix_enabled(session):
        return {"accounts": 0, "applied": 0, "refused": 0, "autofix": False}
    now = _aware(now) or _now()
    stuck_minutes = _stuck_minutes(session)
    rows = session.execute(
        select(Strategy, Product.user_id).join(Product, Product.id == Strategy.product_id)
        .options(*WITHOUT_DOCUMENTS)
        .where(Strategy.status.in_(STUCK_STATUSES))
    ).tuples().all()
    owners = {uid for s, uid in rows
              if last_progress(session, s) <= now - timedelta(minutes=stuck_minutes)}
    applied = refused = 0
    for user_id in owners:
        try:
            for action in apply_safe_fixes(session, user_id, now=now):
                applied += action["outcome"] == APPLIED
                refused += action["outcome"] == REFUSED
        except Exception:  # noqa: BLE001 -- one account must not stop the sweep
            logger.exception("doctor: sweep failed for account %s", user_id)
            session.rollback()
    return {"accounts": len(owners), "applied": applied, "refused": refused, "autofix": True}
