"""The kickoff mails of a Run Pipeline: one for the owner, one for each manager.

    send_kickoff(db, strategy, run_id=..., started_at=..., started_by=...,
                 trigger=..., result=..., enabled=<flag>, claim=..., release=...)

OFF BY DEFAULT. `enabled` defaults to False and nothing is read or sent while
it is False. The caller passes the deployment's flag; this module reads no
setting of its own, so it cannot be switched on by importing it.

WHO IS MAILED. `run_recipients.recipients_for` decides: the strategy's owner,
and EVERY mailable manager of the owner's workspace (owner decision
2026-12-13; it used to be the longest-standing one only). Each gets their own
mail (run_notice_template.render). With no manager the owner gets ONE mail
that also carries the manager's next steps -- the owner is told in the
manager's place, not mailed twice.

NEVER STOPS A RUN. `send_kickoff` does not raise: a failed lookup, a failed
render or a refused send is an outcome in the returned dict, named by reader
(`failed: ["manager"]`, and per manager in `managers`), and the run goes on.

ONCE PER RUN, AND RECORDED BEFORE THE SEND (M-110). The caller owns the run
record, so the caller supplies `claim(run_id, key) -> bool` and
`release(run_id, key)`. `claim` is called BEFORE the mail is handed over and
must answer True only for the one caller that took the slot; a False answer
is `already_sent` and nothing goes out. When the send then fails, `release`
gives the slot back so a retry can send. With no `claim` there is no
once-only guarantee: a repeated call mails again.

ONE CLAIM PER RECIPIENT (`claim_key`). The owner's key is `<kind>:owner`; a
manager's is `<kind>:manager:<user id>`, so each manager holds a slot of their
own: when one manager's send fails, only that slot is released and a retry
mails that manager alone. Keys are at most `CLAIM_KEY_MAX` (60) characters.

THE TRANSPORT is the account-email gateway (app/services/email_sender.py
send_email), the one that carries verification and onboarding mail. These are
service messages to the account's own people; they are not outreach, touch no
lead, and do not pass through a channel adapter.

WHAT IS LOGGED. The run id, the strategy id, the reader's role, the outcome
and an exception's TYPE. Never an address, a name, a subject or a body, and
never an exception's text (a mail provider's error can quote the address).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import Product, Strategy, User
from app.services import run_notice_template as template
from app.services import run_recipients
from app.services.email_sender import send_email

logger = get_logger("services.run_notice")

__all__ = ["send_kickoff", "deliver", "claim_key", "started_by_label", "strategy_name",
           "OFF", "SENT", "ALREADY_SENT", "FAILED", "PARTIAL", "NOT_ELIGIBLE", "NO_MANAGER",
           "NO_RECIPIENT", "KICKOFF", "CLAIM_KEY_MAX"]

# Outcomes. `status` is the whole call; `owner` is the owner's own; `manager`
# sums up every manager (`managers` holds each one's, by user id).
OFF = "off"
SENT = "sent"
ALREADY_SENT = "already_sent"
FAILED = "failed"
PARTIAL = "partial"              # at least one mail went and at least one failed
NOT_ELIGIBLE = "not_eligible"    # suspended, or the address is unverified
NO_MANAGER = "no_manager"        # the owner was told in the manager's place
NO_RECIPIENT = "no_recipient"    # nobody could be mailed at all

KICKOFF = "kickoff"

#: The widest claim key the caller's column has to hold.
CLAIM_KEY_MAX = 60

Claim = Callable[[str, str], bool]
Release = Callable[[str, str], None]
Mail = tuple[str, str, str]      # subject, html, text


def strategy_name(db: Session, strategy: Strategy) -> str:
    """What the reader knows the strategy by: its product's name."""
    product = db.get(Product, strategy.product_id)
    return (product.name if product is not None else "") or "your strategy"


def started_by_label(started_by: User | None, owner: User) -> str | None:
    """Who started the run, as words for the mail: the display name the person
    chose, else their part in the workspace. Never an address."""
    if started_by is None:
        return None
    name = (started_by.full_name or "").strip()
    if name:
        return name
    return "The workspace owner" if started_by.id == owner.id else "A workspace member"


def _rollup(outcomes: list[str]) -> str:
    if SENT in outcomes:
        return PARTIAL if FAILED in outcomes else SENT
    if FAILED in outcomes:
        return FAILED
    return ALREADY_SENT if ALREADY_SENT in outcomes else NO_RECIPIENT


def claim_key(kind: str, role: str, user_id: uuid.UUID | str) -> str:
    """The once-only slot of one recipient: `<kind>:owner` for the owner (a
    strategy has one), `<kind>:manager:<user id>` for a manager. Raises
    ValueError for a key wider than `CLAIM_KEY_MAX`, so an over-long `kind`
    fails that reader's send instead of being cut short into someone else's
    slot."""
    key = f"{kind}:{role}" if role == template.OWNER else f"{kind}:{role}:{user_id}"
    if len(key) > CLAIM_KEY_MAX:
        raise ValueError("claim key too long")
    return key


def deliver(db: Session, strategy: Strategy, *, kind: str, run_id: str,
            build: Callable[[str, User, bool], Mail],
            claim: Claim | None = None, release: Release | None = None,
            claim_scope: str | None = None) -> dict:
    """Resolve the readers -- the owner and every manager -- and send each
    their mail. Shared by the kickoff and the weekly update, so both go to
    the same people by construction.

    `build(role, reader, covers_manager)` returns (subject, html, text).
    Never raises.

    `claim` and `release` are called with `run_id` as their first argument,
    or with `claim_scope` when one is given -- the weekly update passes a
    strategy's scope so that two runs of one strategy share one slot.

    The report: `owner` is the owner's outcome; `managers` maps each
    manager's user id to theirs; `manager` sums them up (NO_MANAGER when
    there is none, PARTIAL when some were sent and some failed); `failed`
    names each ROLE with a failure once.
    """
    run_id, strategy_id = str(run_id), str(strategy.id)
    slot = str(claim_scope) if claim_scope else run_id
    report: dict = {"status": FAILED, template.OWNER: None, template.MANAGER: None,
                    "managers": {}, "manager_fallback": None, "failed": []}
    try:
        people = run_recipients.recipients_for(db, strategy)
    except Exception as exc:  # noqa: BLE001 -- a notice must never stop a run
        logger.error("run_notice_recipients_failed", kind=kind, run_id=run_id,
                     strategy_id=strategy_id, error_type=type(exc).__name__)
        return report
    report["manager_fallback"] = people.manager_fallback
    readers = [(template.OWNER, people.owner)]
    readers += [(template.MANAGER, manager) for manager in people.managers]
    outcomes: list[str] = []

    for role, reader in readers:
        outcome = _send_one(db, strategy, kind=kind, run_id=run_id, role=role, reader=reader,
                            covers_manager=people.manager_fallback, build=build,
                            claim=claim, release=release, slot=slot)
        outcomes.append(outcome)
        if role == template.OWNER:
            report[role] = outcome
        else:
            report["managers"][str(reader.id)] = outcome
        if outcome == FAILED and role not in report["failed"]:
            report["failed"].append(role)

    theirs = list(report["managers"].values())
    report[template.MANAGER] = _rollup(theirs) if theirs else NO_MANAGER
    report["status"] = _rollup(outcomes)
    logger.info("run_notice_done", kind=kind, run_id=run_id, strategy_id=strategy_id,
                status=report["status"], owner=report[template.OWNER],
                manager=report[template.MANAGER], managers=len(theirs))
    return report


def _send_one(db: Session, strategy: Strategy, *, kind: str, run_id: str, role: str,
              reader: User, covers_manager: bool, build: Callable[[str, User, bool], Mail],
              claim: Claim | None, release: Release | None, slot: str) -> str:
    """One reader's mail: claim their slot, build, send. Returns their
    outcome; never raises. A failure releases only this reader's slot."""
    if not run_recipients.mailable(reader):
        return NOT_ELIGIBLE
    key = None
    claimed = False
    try:
        key = claim_key(kind, role, reader.id)
        if claim is not None:
            if not claim(slot, key):
                return ALREADY_SENT
            claimed = True
        subject, html, text = build(role, reader, covers_manager)
        send_email(to=reader.email, subject=subject, html=html, text=text)
        return SENT
    except Exception as exc:  # noqa: BLE001 -- reported by reader, never raised
        logger.error("run_notice_send_failed", kind=kind, run_id=run_id,
                     strategy_id=str(strategy.id), role=role, user_id=str(reader.id),
                     error_type=type(exc).__name__)
        if claimed and release is not None:
            try:
                release(slot, key)
            except Exception as rexc:  # noqa: BLE001
                logger.error("run_notice_release_failed", kind=kind, run_id=run_id,
                             role=role, user_id=str(reader.id),
                             error_type=type(rexc).__name__)
        return FAILED


def send_kickoff(db: Session, strategy: Strategy, *, run_id, started_at: datetime,
                 started_by: User | None = None, trigger: str = "manual",
                 result: dict | None = None, enabled: bool = False,
                 claim: Claim | None = None, release: Release | None = None) -> dict:
    """Mail the owner and every manager that this run started. See the module
    docstring for `enabled`, `claim` and `release`. Never raises.

    `strategy` is already ownership-checked by the caller; `run_id`,
    `started_at` and `started_by` are the run record's own values; `result`
    is what app/services/pipeline_run.py run() returned, or None.
    """
    if not enabled:
        return {"status": OFF, template.OWNER: None, template.MANAGER: None,
                "managers": {}, "manager_fallback": None, "failed": []}

    def build(role: str, reader: User, covers_manager: bool) -> Mail:
        owner = run_recipients.recipients_for(db, strategy).owner
        facts = template.RunFacts(
            run_id=str(run_id), strategy_name=strategy_name(db, strategy),
            started_at=started_at, started_by=started_by_label(started_by, owner),
            trigger=trigger, result=result)
        return template.render(role, facts, reader_name=reader.full_name,
                               tz_name=reader.timezone, covers_manager=covers_manager)

    return deliver(db, strategy, kind=KICKOFF, run_id=str(run_id), build=build,
                   claim=claim, release=release)
