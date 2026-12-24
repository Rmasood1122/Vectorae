"""Which writing patterns get this account replies, learned weekly and applied.

Every week, per account: read the emails sent in the last WINDOW_DAYS, note
which patterns each one carries (copy_patterns) and whether a PERSON replied,
and compare emails with a pattern against emails without it. A pattern that
clearly gets more replies is asked for in new emails; one that clearly gets
fewer is told to stay out, and a draft that still carries it is rewritten once.

Guards against learning from noise, which is the easy mistake here:

  * like is compared with like: first emails and follow-ups are separate
    groups (Cochran-Mantel-Haenszel), because step 3 is shorter AND gets fewer
    replies whatever it says;
  * nothing is judged under MIN_REPLIES replies in all and MIN_ARM emails on
    each side: the run says `insufficient` and changes nothing;
  * several patterns are tested at once, so p-values are corrected
    (Benjamini-Hochberg) or one would "win" by luck most months;
  * HOLDOUT_PERCENT of leads never get the learned guidance. They are what
    shows whether applying it helps, and if replies are clearly lower with the
    guidance it is withdrawn.

It finds association, not cause. Automatic replies, bounces and opt-outs do
not count as replies. Spec: docs/features/reply-patterns.md.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import (
    ChannelType,
    InboundReply,
    Lead,
    Message,
    MessageStatus,
    Product,
    ReplyPatternRun,
    Strategy,
)
from app.services import copy_patterns, custom_smtp_service, mailbox_signature, reply_intent
from app.services.spam_rules import SpamReason

logger = get_logger(__name__)

WINDOW_DAYS = 180
#: An email younger than this may still be answered, so it is not judged yet.
MATURE_DAYS = 7
MAX_EMAILS = 20_000
MIN_ARM = 100
MIN_REPLIES = 10
FALSE_DISCOVERY = 0.10
HOLDOUT_PERCENT = 20
#: A reading older than this no longer steers new emails (the job stopped).
STALE_DAYS = 21

INSUFFICIENT, NO_PATTERN, APPLIED, WITHDRAWN = (
    "insufficient", "no_pattern", "applied", "withdrawn")
STATUSES = (INSUFFICIENT, NO_PATTERN, APPLIED, WITHDRAWN)

PREFER, AVOID, NONE = "prefer", "avoid", "none"


# --------------------------------------------------------------------------
# The statistics
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class SentEmail:
    step_no: int
    patterns: frozenset[str]
    replied: bool
    arm: str | None = None   # "applied" | "holdout" | None (before any guidance)


@dataclass(frozen=True)
class Comparison:
    """Emails with something against emails without it."""

    with_sent: int
    with_replied: int
    without_sent: int
    without_replied: int
    p_value: float
    more_replies: bool

    @property
    def enough(self) -> bool:
        return min(self.with_sent, self.without_sent) >= MIN_ARM


def compare(emails: list[SentEmail], has) -> Comparison:
    """Cochran-Mantel-Haenszel over two strata: first emails and follow-ups."""
    observed = expected = variance = 0.0
    totals = [0, 0, 0, 0]
    for first in (True, False):
        cells = [0, 0, 0, 0]   # with/replied, with/silent, without/replied, without/silent
        for e in emails:
            if (e.step_no == 1) is first:
                cells[(0 if has(e) else 2) + (0 if e.replied else 1)] += 1
        a, b, c, d = cells
        totals = [t + x for t, x in zip(totals, (a, a + b, c, c + d))]
        n = a + b + c + d
        if n < 2:
            continue
        observed += a
        expected += (a + b) * (a + c) / n
        variance += (a + b) * (c + d) * (a + c) * (b + d) / (n * n * (n - 1))
    p_value = 1.0
    if variance > 0:
        chi2 = max(abs(observed - expected) - 0.5, 0.0) ** 2 / variance
        p_value = math.erfc(math.sqrt(chi2 / 2))
    return Comparison(with_replied=totals[0], with_sent=totals[1], without_replied=totals[2],
                      without_sent=totals[3], p_value=p_value,
                      more_replies=observed > expected)


def discoveries(p_values: dict[str, float], rate: float = FALSE_DISCOVERY) -> set[str]:
    """Benjamini-Hochberg: the keys that survive correction for many tests."""
    ranked = sorted(p_values.items(), key=lambda kv: kv[1])
    passing = 0
    for i, (_key, p) in enumerate(ranked, start=1):
        if p <= rate * i / len(ranked):
            passing = i
    return {key for key, _p in ranked[:passing]}


def read_patterns(emails: list[SentEmail]) -> list[dict]:
    """One finding per pattern, `action` prefer / avoid / none."""
    tested = {p.key: compare(emails, lambda e, k=p.key: k in e.patterns)
              for p in copy_patterns.PATTERNS}
    kept = discoveries({k: c.p_value for k, c in tested.items() if c.enough})
    return [{
        "key": key,
        "action": (PREFER if c.more_replies else AVOID) if key in kept else NONE,
        "with_sent": c.with_sent, "with_replied": c.with_replied,
        "without_sent": c.without_sent, "without_replied": c.without_replied,
        "p_value": round(c.p_value, 4),
    } for key, c in tested.items()]


def read_lift(emails: list[SentEmail]) -> dict | None:
    """Replies with the guidance applied against the leads held out from it."""
    armed = [e for e in emails if e.arm]
    if not armed:
        return None
    c = compare(armed, lambda e: e.arm == "applied")
    return {"applied": {"sent": c.with_sent, "replied": c.with_replied},
            "holdout": {"sent": c.without_sent, "replied": c.without_replied},
            "p_value": round(c.p_value, 4),
            "worse": c.enough and not c.more_replies and c.p_value < 0.05}


def decide(emails: list[SentEmail]) -> tuple[str, list[dict], dict | None]:
    """(status, findings, lift) for one account."""
    findings, lift = read_patterns(emails), read_lift(emails)
    if sum(e.replied for e in emails) < MIN_REPLIES or len(emails) < 2 * MIN_ARM:
        for finding in findings:
            finding["action"] = NONE
        return INSUFFICIENT, findings, lift
    if lift and lift["worse"]:
        return WITHDRAWN, findings, lift
    usable = any(f["action"] != NONE and copy_patterns.BY_KEY[f["key"]].applies
                 for f in findings)
    return (APPLIED if usable else NO_PATTERN), findings, lift


# --------------------------------------------------------------------------
# The weekly run
# --------------------------------------------------------------------------


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _answered(session: Session, user_id, since: datetime,
              sent: dict) -> set:
    """Ids of the emails a person answered. A reply names its email, or else
    belongs to the last email its lead had been sent by then."""
    by_lead: dict = {}
    for message_id, (lead_id, sent_at) in sent.items():
        by_lead.setdefault(lead_id, []).append((sent_at, message_id))
    answered = set()
    rows = session.execute(
        select(InboundReply.message_id, InboundReply.lead_id, InboundReply.received_at,
               InboundReply.created_at, InboundReply.classification,
               InboundReply.authenticity_kind, InboundReply.intent_label)
        .join(Lead, Lead.id == InboundReply.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == user_id, InboundReply.channel == "email",
               InboundReply.created_at >= since))
    for r in rows:
        kind = SimpleNamespace(classification=r.classification,
                               authenticity_kind=r.authenticity_kind)
        if (reply_intent.machine_reply(kind) or r.classification == "unsubscribe_request"
                or r.intent_label == reply_intent.UNSUBSCRIBE):
            continue
        if r.message_id is not None:
            # It names its email. One that is not a sequence email (an answer
            # the owner wrote) earns no other email the credit.
            if r.message_id in sent:
                answered.add(r.message_id)
            continue
        at = _aware(r.received_at or r.created_at)
        earlier = [m for m in by_lead.get(r.lead_id, []) if m[0] <= at]
        if earlier:
            answered.add(max(earlier, key=lambda m: m[0])[1])
    return answered


def load_emails(session: Session, user_id, now: datetime) -> list[SentEmail]:
    """The account's own sent sequence emails, old enough to judge (R-C4)."""
    since, until = now - timedelta(days=WINDOW_DAYS), now - timedelta(days=MATURE_DAYS)
    facts, sent = {}, {}
    # The signature is the mailbox's, not the writing: a phone number in it is
    # not "mentions a number". Drafts are judged unsigned, so this must be too.
    boxes = custom_smtp_service.list_accounts(session, user_id, include_inactive=True,
                                              include_removed=True)
    rows = session.execute(
        select(Message.id, Message.lead_id, Message.step_no, Message.subject, Message.body,
               Message.sent_at, Message.personalization_json)
        .join(Lead, Lead.id == Message.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == user_id, Message.channel == ChannelType.EMAIL,
               Message.status == MessageStatus.SENT, Message.origin.is_(None),
               Message.body.is_not(None), Message.sent_at >= since, Message.sent_at < now)
        .order_by(Message.sent_at.desc()).limit(MAX_EMAILS)
        .execution_options(yield_per=500))
    for r in rows:
        used = (r.personalization_json or {}).get("reply_patterns") or {}
        facts[r.id] = (r.step_no, copy_patterns.found(
            r.subject, mailbox_signature.unsigned(r.body, boxes)), used.get("arm"))
        # Every email, so a reply to a recent one is not credited to an older
        # one; only those old enough are judged, below.
        sent[r.id] = (r.lead_id, _aware(r.sent_at))
    answered = _answered(session, user_id, since, sent)
    return [SentEmail(step_no=step, patterns=patterns, replied=mid in answered, arm=arm)
            for mid, (step, patterns, arm) in facts.items() if sent[mid][1] < until]


def run_for_user(session: Session, user_id, now: datetime | None = None) -> ReplyPatternRun | None:
    """Read one account's emails and store the result. None = nothing to read.

    The newest row is the one in force, so a pattern that stops holding up is
    dropped by the next run without anything having to undo it."""
    emails = load_emails(session, user_id, now or datetime.now(timezone.utc))
    if not emails:
        return None
    status, findings, lift = decide(emails)
    run = ReplyPatternRun(user_id=user_id, emails=len(emails),
                          replies=sum(e.replied for e in emails), status=status,
                          findings_json=findings, lift_json=lift,
                          created_at=now or datetime.now(timezone.utc))
    session.add(run)
    session.commit()
    logger.info("reply_patterns_run", user_id=str(user_id), run_id=str(run.id), status=status)
    return run


def run_all(session: Session, now: datetime | None = None) -> dict:
    """Every account that sent an email in the window. One account's failure
    is counted and does not stop the rest."""
    now = now or datetime.now(timezone.utc)
    if not enabled(session):
        return {"accounts": 0, "failed": 0, "enabled": False}
    users = session.execute(
        select(Product.user_id).distinct()
        .join(Strategy, Strategy.product_id == Product.id)
        .join(Lead, Lead.strategy_id == Strategy.id)
        .join(Message, Message.lead_id == Lead.id)
        .where(Message.channel == ChannelType.EMAIL, Message.status == MessageStatus.SENT,
               Message.sent_at >= now - timedelta(days=WINDOW_DAYS))).scalars().all()
    done = failed = 0
    for user_id in users:
        try:
            done += run_for_user(session, user_id, now) is not None
        except Exception as exc:  # noqa: BLE001 -- one account must not stop the rest
            session.rollback()
            failed += 1
            logger.error("reply_patterns_failed", user_id=str(user_id),
                         error=type(exc).__name__)
    return {"accounts": done, "failed": failed, "enabled": True}


# --------------------------------------------------------------------------
# Applying it to a new email
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Guidance:
    """What the learned patterns mean for ONE email. Empty when nothing is in
    force; for a held-out lead only `used` is set, so the arm is recorded."""

    prompt: str | None = None
    avoid: tuple[str, ...] = ()
    used: dict | None = None

    def problems(self, subject: str, body: str) -> list[SpamReason]:
        """The avoided patterns this draft still carries, as repairs to make.
        They carry no spam points: they never hold an email."""
        carried = copy_patterns.found(subject, body)
        return [SpamReason(f"pattern:{key}", 0.0,
                           f"{copy_patterns.BY_KEY[key].label}: emails like this get fewer "
                           "replies.", copy_patterns.BY_KEY[key].avoid)
                for key in self.avoid if key in carried]


def enabled(session: Session) -> bool:
    from app.services import system_settings  # noqa: PLC0415

    return bool(system_settings.get(session, "reply_patterns_enabled"))


def latest_run(session: Session, user_id) -> ReplyPatternRun | None:
    return session.execute(
        select(ReplyPatternRun).where(ReplyPatternRun.user_id == user_id)
        .order_by(ReplyPatternRun.created_at.desc()).limit(1)).scalar_one_or_none()


def run_in_force(session: Session, user_id, now: datetime | None = None) -> ReplyPatternRun | None:
    """The run new emails follow, or None: switched off, nothing applied, or
    the last reading is too old. The one place that decides this."""
    if user_id is None or not enabled(session):
        return None
    run = latest_run(session, user_id)
    now = now or datetime.now(timezone.utc)
    if run is None or run.status != APPLIED or stale(run, now):
        return None
    return run


def stale(run: ReplyPatternRun, now: datetime) -> bool:
    return now - _aware(run.created_at) > timedelta(days=STALE_DAYS)


def held_out(lead_id) -> bool:
    """The same leads every time, so one person never moves between groups."""
    digest = hashlib.sha256(f"reply-patterns:{lead_id}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % 100 < HOLDOUT_PERCENT


def guidance_for(session: Session, user_id, lead_id, now: datetime | None = None) -> Guidance:
    """The learned patterns to write this lead's email with."""
    run = run_in_force(session, user_id, now)
    if run is None:
        return Guidance()
    actions = {f["key"]: f["action"] for f in run.findings_json or []
               if f["key"] in copy_patterns.BY_KEY and copy_patterns.BY_KEY[f["key"]].applies}
    for kept, yields in copy_patterns.CONFLICTS:
        if NONE != actions.get(kept, NONE) != actions.get(yields, NONE):
            actions.pop(yields, None)
    prefer = tuple(k for k, a in actions.items() if a == PREFER)
    avoid = tuple(k for k, a in actions.items() if a == AVOID)
    if held_out(lead_id):
        return Guidance(used={"run_id": str(run.id), "arm": "holdout"})
    lines = ([copy_patterns.BY_KEY[k].prefer for k in prefer]
             + [copy_patterns.BY_KEY[k].avoid for k in avoid])
    return Guidance(
        prompt=("WHAT GETS REPLIES (measured on this sender's own past emails; follow it "
                "unless the step brief says otherwise):\n" + "\n".join(f"- {x}" for x in lines)),
        avoid=avoid,
        used={"run_id": str(run.id), "arm": "applied", "prefer": list(prefer),
              "avoid": list(avoid)})
