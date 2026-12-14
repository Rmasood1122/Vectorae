"""Run Pipeline v2: the three scheduled reports.

  weekly_run_digest     daily   the weekly update each kickoff mail promised
                                (app/services/run_weekly_digest.py)
  send_health_report    daily   one report per strategy per finished ISO week
                                when it sent under the weekly bar
                                (app/services/send_health_rca.py)
  strategy_audit_panel  daily   the audit panel, every three days per
                                strategy (app/services/audit_panel/)

EVERY ONE IS OFF BY DEFAULT. Each task reads its own switch first and returns
`{"status": "disabled"}` after that one settings read: no strategy is looked
at, nothing is measured, nothing is mailed.

ONCE ONLY, RECORDED BEFORE THE THING (M-110). Each strategy's slot is taken in
`pipeline_claims` under SCOPE_STRATEGY before its report is built, so a second
sweep, a redelivered task or two beats in a deploy overlap (M-37) cannot mail
the same report twice. The price is a slot taken for a report that then
failed; where the task can tell, it gives the slot back and the next daily
sweep tries again.

NONE OF THIS IS ON THE SEND PATH (R-L1). These are service mails to the
account's own people through the account-email gateway. No outreach message
is read for sending, held, moved or released by anything here, and the health
report is a report only (owner answer 7: it never holds a send). The audit may
do ONE thing by itself -- pause a campaign, through the control a person uses
(owner decision 2026-12-13); every other action stays a proposal in its text.

TENANCY (R-C4). A sweep walks strategies of every account, as every beat job
does, and resolves each strategy's owner from its own product. Every service
called below is handed that owner and filters by it.

LOGGING (M-108). Ids, counts, codes and an exception's TYPE. Never an address,
a name, a subject, a body or an exception's text.

On `default`: short database work and a handful of service mails.
"""

from __future__ import annotations

import contextlib
import html
from datetime import datetime, timedelta, timezone

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import PipelineRun, Product, Sequence, SequenceStatus, Strategy
from app.workers.celery_app import celery_app

logger = get_logger("workers.run_report_tasks")

DIGEST_FLAG = "run_weekly_digest_enabled"
HEALTH_FLAG = "send_health_enabled"
HEALTH_MODEL_FLAG = "send_health_rca_model_enabled"
AUDIT_FLAG = "audit_panel_enabled"
AUDIT_MODEL_FLAG = "audit_panel_model_enabled"

DISABLED = {"status": "disabled"}

#: `pipeline_claims.key` prefixes (the column is 60 characters wide).
HEALTH_KEY = "health:"          # health:2026W50
AUDIT_KEY = "audit:"            # audit:2026-12-13
_AUDIT_DATE = "%Y-%m-%d"

#: campaign_control.STOPPED, as a literal (that module imports the send
#: engine). run_weekly_digest keeps the same literal, with a test.
_CAMPAIGN_STOPPED = "stopped"

_AUDIT_SUBJECT = {"critical": "Vectorae strategy audit: needs action now",
                  "warning": "Vectorae strategy audit: worth a look",
                  "healthy": "Vectorae strategy audit: healthy"}


def _now(now: datetime | None) -> datetime:
    now = now or datetime.now(timezone.utc)
    return now if now.tzinfo else now.replace(tzinfo=timezone.utc)


def _flag(db: Session, key: str) -> bool:
    """A switch, read defensively: only a stored `true` is on (M-82)."""
    from app.services import system_settings  # noqa: PLC0415

    try:
        return system_settings.get(db, key) is True
    except Exception:  # noqa: BLE001 -- unreadable means off
        return False


def _as_html(text: str) -> str:
    return ('<pre style="font-family:inherit;white-space:pre-wrap">'
            + html.escape(text) + "</pre>")


def _mail(addresses: list[str], subject: str, text: str, *, what: str, strategy_id) -> int:
    """Send one text to each address; how many went. Never raises."""
    from app.services.email_sender import send_email  # noqa: PLC0415

    sent = 0
    body = _as_html(text)
    for address in addresses:
        try:
            send_email(to=address, subject=subject, html=body, text=text)
            sent += 1
        except Exception as exc:  # noqa: BLE001 -- counted, never raised
            logger.error("run_report_mail_failed", report=what, strategy_id=str(strategy_id),
                         error_type=type(exc).__name__)
    return sent


def _release(db: Session, strategy_id, key: str) -> None:
    from app.services import pipeline_claims  # noqa: PLC0415

    try:
        db.rollback()
        pipeline_claims.release(db, pipeline_claims.SCOPE_STRATEGY, strategy_id, key)
    except Exception as exc:  # noqa: BLE001
        logger.error("run_report_release_failed", strategy_id=str(strategy_id),
                     error_type=type(exc).__name__)


def sending_strategies(db: Session) -> list[tuple]:
    """(strategy id, owner user id) of every strategy with at least one ACTIVE
    sequence whose campaign is not permanently stopped. A PAUSED campaign is
    kept: a pause is a cause a report names, not a reason to stay silent."""
    return [tuple(row) for row in db.execute(
        select(Strategy.id, Product.user_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(or_(Strategy.campaign_state.is_(None),
                   Strategy.campaign_state != _CAMPAIGN_STOPPED),
               exists().where(Sequence.strategy_id == Strategy.id,
                              Sequence.status == SequenceStatus.ACTIVE))
        .order_by(Strategy.created_at.asc(), Strategy.id.asc())).all()]


# --------------------------------------------------------------------------
# 1. The weekly update
# --------------------------------------------------------------------------


def weekly_digest_impl(db: Session, now: datetime | None = None) -> dict:
    """One weekly update per STRATEGY that has a recorded run, when a week is
    due (run_weekly_digest.send_weekly decides; it also stops for a strategy
    that is stopped, ended or deleted).

    The strategy's ONE clock is its first recorded run's `started_at`, and
    every reader's slot is claimed under the strategy, so however many times
    Run Pipeline was pressed there is one update a week per reader."""
    if not _flag(db, DIGEST_FLAG):
        return dict(DISABLED)
    from app.services import pipeline_claims, run_weekly_digest  # noqa: PLC0415

    now = _now(now)
    counts: dict = {"status": "ran", "strategies": 0, "errors": 0}
    firsts = db.execute(
        select(PipelineRun.strategy_id, func.min(PipelineRun.started_at))
        .group_by(PipelineRun.strategy_id).order_by(PipelineRun.strategy_id)).all()
    for strategy_id, first_started in firsts:
        counts["strategies"] += 1
        try:
            strategy = db.get(Strategy, strategy_id)
            if strategy is None or first_started is None:
                continue
            run_id = db.execute(
                select(PipelineRun.id).where(PipelineRun.strategy_id == strategy_id)
                .order_by(PipelineRun.started_at.asc(), PipelineRun.id.asc())
                .limit(1)).scalar_one()

            def claim(_slot, key, _sid=strategy_id) -> bool:
                return pipeline_claims.claim(db, pipeline_claims.SCOPE_STRATEGY, _sid, key)

            def release(_slot, key, _sid=strategy_id) -> None:
                pipeline_claims.release(db, pipeline_claims.SCOPE_STRATEGY, _sid, key)

            report = run_weekly_digest.send_weekly(
                db, strategy, run_id=run_id, started_at=first_started, now=now,
                enabled=True, claim=claim, release=release,
                claim_scope=run_weekly_digest.strategy_claim_scope(strategy))
            counts[report["status"]] = counts.get(report["status"], 0) + 1
        except Exception as exc:  # noqa: BLE001 -- one strategy never costs the others
            db.rollback()
            counts["errors"] += 1
            logger.error("weekly_run_digest_failed", strategy_id=str(strategy_id),
                         error_type=type(exc).__name__)
    logger.info("weekly_run_digest_complete",
                **{k: v for k, v in counts.items() if isinstance(v, int)})
    return counts


# --------------------------------------------------------------------------
# 2. Weekly send health
# --------------------------------------------------------------------------


def health_week(now: datetime) -> tuple[datetime, str]:
    """(the end of the last finished ISO week, its label). The week ends on
    Monday 00:00 UTC, so whichever day of the week the sweep runs it measures
    the same seven days and claims the same key."""
    now = _now(now).astimezone(timezone.utc)
    end = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0,
                                                         microsecond=0)
    year, week, _ = (end - timedelta(days=1)).isocalendar()
    return end, f"{year}W{week:02d}"


def send_health_impl(db: Session, now: datetime | None = None) -> dict:
    """For each sending strategy, once per finished ISO week: measure the
    week, and when it is under the weekly bar mail the diagnosis to the owner
    and every manager. A healthy week mails nobody.

    A REPORT, NEVER A GATE: nothing here writes to a message, a sequence or a
    campaign, and nothing on the send path reads what is measured."""
    if not _flag(db, HEALTH_FLAG):
        return dict(DISABLED)
    from app.services import pipeline_claims, run_recipients  # noqa: PLC0415
    from app.services import send_health_rca as rca  # noqa: PLC0415

    week_end, label = health_week(_now(now))
    use_model = _flag(db, HEALTH_MODEL_FLAG)
    key = HEALTH_KEY + label
    counts = {"status": "ran", "week": label, "strategies": 0, "already_done": 0,
              "healthy": 0, "reported": 0, "no_recipient": 0, "mail_failed": 0, "errors": 0}
    for strategy_id, owner_id in sending_strategies(db):
        counts["strategies"] += 1
        try:
            if not pipeline_claims.claim(db, pipeline_claims.SCOPE_STRATEGY, strategy_id, key):
                counts["already_done"] += 1
                continue
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            counts["errors"] += 1
            logger.error("send_health_report_failed", strategy_id=str(strategy_id),
                         error_type=type(exc).__name__)
            continue
        try:
            strategy = db.get(Strategy, strategy_id)
            people = run_recipients.recipients_for(db, strategy)
            readers = [u for u in (people.owner, *people.managers)
                       if run_recipients.mailable(u)]
            report = rca.build_report(
                db, strategy_id=strategy_id, owner_user_id=owner_id, now=week_end,
                recipients=[u.email for u in readers], use_model=use_model)
            if report is None:
                counts["healthy"] += 1
                continue
            if not report.recipients:
                counts["no_recipient"] += 1
                _release(db, strategy_id, key)
                continue
            if _mail(list(report.recipients), report.subject, report.text,
                     what="send_health", strategy_id=strategy_id):
                counts["reported"] += 1
            else:
                counts["mail_failed"] += 1
                _release(db, strategy_id, key)
        except Exception as exc:  # noqa: BLE001 -- one strategy never costs the others
            counts["errors"] += 1
            logger.error("send_health_report_failed", strategy_id=str(strategy_id),
                         error_type=type(exc).__name__)
            _release(db, strategy_id, key)
    logger.info("send_health_report_complete",
                **{k: v for k, v in counts.items() if isinstance(v, int)}, week=label)
    return counts


# --------------------------------------------------------------------------
# 3. The strategy audit panel
# --------------------------------------------------------------------------


def last_audited(db: Session, strategy_id) -> datetime | None:
    """When this strategy was last audited: the date in its newest `audit:`
    claim. No column holds it; the claim that makes the audit once-only is
    also its record."""
    from app.services import pipeline_claims  # noqa: PLC0415

    dates = []
    for key in pipeline_claims.keys(db, pipeline_claims.SCOPE_STRATEGY, strategy_id,
                                    AUDIT_KEY):
        try:
            dates.append(datetime.strptime(key[len(AUDIT_KEY):], _AUDIT_DATE)
                         .replace(tzinfo=timezone.utc))
        except ValueError:
            continue
    return max(dates) if dates else None


def audit_panel_impl(db: Session, now: datetime | None = None, *,
                     session_factory=None) -> dict:
    """Audit every sending strategy that is due (never audited, or last
    audited three or more days ago) and mail the report to the workspace's
    managers -- to the owner when there is no manager.

    Each panel runs on a session of ITS OWN from `session_factory` (a failed
    check rolls that session back and a pause commits it); `db` holds only
    the sweep's own reads and claims.

    `actions_enabled=True`: the panel may PAUSE a campaign by itself, through
    campaign_control.pause, and nothing else (owner decision 2026-12-13;
    app/services/audit_panel/actions.py). Every other action is a proposal in
    the report's text for a person."""
    if not _flag(db, AUDIT_FLAG):
        return dict(DISABLED)
    from app.services import audit_panel, pipeline_claims, run_recipients  # noqa: PLC0415
    from app.services.audit_panel import contract  # noqa: PLC0415

    if session_factory is None:
        from app.db.base import SessionLocal as session_factory  # noqa: PLC0415, N813

    now = _now(now)
    use_model = _flag(db, AUDIT_MODEL_FLAG)
    key = AUDIT_KEY + now.astimezone(timezone.utc).strftime(_AUDIT_DATE)
    counts = {"status": "ran", "strategies": 0, "not_due": 0, "already_done": 0,
              "audited": 0, "paused": 0, "mailed": 0, "no_recipient": 0,
              "mail_failed": 0, "errors": 0}
    for strategy_id, owner_id in sending_strategies(db):
        counts["strategies"] += 1
        try:
            if not audit_panel.due(last_audited(db, strategy_id), now):
                counts["not_due"] += 1
                continue
            if not pipeline_claims.claim(db, pipeline_claims.SCOPE_STRATEGY, strategy_id, key):
                counts["already_done"] += 1
                continue
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            counts["errors"] += 1
            logger.error("strategy_audit_failed", strategy_id=str(strategy_id),
                         error_type=type(exc).__name__)
            continue
        try:
            with contextlib.closing(session_factory()) as own:
                strategy = own.get(Strategy, strategy_id)
                people = run_recipients.recipients_for(own, strategy)
                if people.managers:
                    recipient = contract.Recipient(contract.ROLE_MANAGER, people.managers[0].id)
                    addresses = [u.email for u in people.managers]
                elif run_recipients.mailable(people.owner):
                    recipient = contract.Recipient(contract.ROLE_OWNER, people.owner.id)
                    addresses = [people.owner.email]
                else:
                    recipient, addresses = None, []
                report = audit_panel.run_panel(
                    own, strategy_id, owner_id, now=now, recipient=recipient,
                    use_model=use_model, actions_enabled=True)
                text, status = report.text, report.status
                paused = audit_panel.actions.PAUSE_CAMPAIGN in report.executed_actions
        except Exception as exc:  # noqa: BLE001 -- one strategy never costs the others
            counts["errors"] += 1
            logger.error("strategy_audit_failed", strategy_id=str(strategy_id),
                         error_type=type(exc).__name__)
            _release(db, strategy_id, key)
            continue
        counts["audited"] += 1
        counts["paused"] += int(paused)
        if not addresses:
            counts["no_recipient"] += 1
            logger.warning("strategy_audit_no_recipient", strategy_id=str(strategy_id),
                           paused=paused)
        elif _mail(addresses, _AUDIT_SUBJECT.get(status, _AUDIT_SUBJECT["warning"]), text,
                   what="strategy_audit", strategy_id=strategy_id):
            counts["mailed"] += 1
        else:
            # The slot is KEPT: the panel ran, and may have paused the
            # campaign. Running it again to retry a mail could act again.
            counts["mail_failed"] += 1
    logger.info("strategy_audit_complete",
                **{k: v for k, v in counts.items() if isinstance(v, int)})
    return counts


# --------------------------------------------------------------------------
# Celery entry points. Never retried: the next daily sweep is the retry, and
# a claim already taken makes a repeat cost one refused insert per strategy.
# --------------------------------------------------------------------------


def _run(impl) -> dict:
    from app.db.base import SessionLocal  # noqa: PLC0415

    with contextlib.closing(SessionLocal()) as db:
        return impl(db)


@celery_app.task(name="app.workers.run_report_tasks.weekly_run_digest", max_retries=0)
def weekly_run_digest() -> dict:
    return _run(weekly_digest_impl)


@celery_app.task(name="app.workers.run_report_tasks.send_health_report", max_retries=0)
def send_health_report() -> dict:
    return _run(send_health_impl)


@celery_app.task(name="app.workers.run_report_tasks.strategy_audit_panel", max_retries=0)
def strategy_audit_panel() -> dict:
    return _run(audit_panel_impl)
