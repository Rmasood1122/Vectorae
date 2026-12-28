"""Four Doctor findings about mail that is late, unread or sent by mistake.

  queue_overdue           emails of a running campaign that missed more than two
                          sending rounds (send_queue_state's definition)
  mailbox_unreadable      one for each connected mailbox we cannot read: replies
                          and stop requests in it are being missed
  bounce_rate_over_limit  a campaign that runs although its bounce rate is over
                          the limit, which happens when it is resumed
  sequence_named_test     a sequence called "test" or "demo" that is writing to
                          people

READ-ONLY, and none has a button: each needs something only its owner can do or
decide. `strategies` is doctor.owned_strategies' owner-filtered list; the rest is
filtered by `user_id` here (R-C4). A check that fails is logged and skipped.
Spec: docs/features/doctor-mail-health.md
"""

from __future__ import annotations

import logging
import re
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import (
    CustomSmtpAccount,
    EnrollmentStatus,
    GmailAccount,
    Lead,
    Message,
    MessageStatus,
    Microsoft365Account,
    Outcome,
    OutcomeEvent,
    Sequence,
    SequenceEnrollment,
)
from app.services.doctor import CRITICAL, WARNING, finding, strategy_link

logger = logging.getLogger(__name__)


def _overdue(session: Session, user_id, strategies, now: datetime) -> list[dict]:
    from app.services import queue_overdue, send_queue_state  # noqa: PLC0415

    names = {s.id: n for s, n in strategies}
    again = queue_overdue.stamp(send_queue_state.next_sweep(now))
    out = []
    for sid, channels in send_queue_state.read(session, user_id, now).items():
        queue = send_queue_state.merged(channels)
        if queue.overdue and sid in names:
            out.append(finding(
                "queue_overdue", "sending", WARNING,
                f"“{names[sid]}” has {queue.overdue} email(s) that should have gone out by now.",
                f"Vectorae tries again at {again}. If the number does not go down, connect "
                "another mailbox or enroll fewer people at a time.",
                strategy_link(sid), strategy_id=sid, count=queue.overdue,
                detail="The oldest has waited since "
                       f"{queue_overdue.stamp(queue.oldest_overdue_at)}."))
    return out


def _unreadable(session: Session, user_id, _strategies, _now: datetime) -> list[dict]:
    from app.integrations import microsoft365  # noqa: PLC0415
    from app.services import mailbox_unreadable, ms365_inbox  # noqa: PLC0415

    def _mine(model, *where):
        return session.execute(select(model).where(model.user_id == user_id, *where)
                               .order_by(model.created_at)).scalars().all()

    boxes = [("smtp", a, a.imap_last_error) for a in _mine(
        CustomSmtpAccount, CustomSmtpAccount.is_active.is_(True),
        CustomSmtpAccount.removed_at.is_(None))]
    for account in _mine(Microsoft365Account):
        if microsoft365.can_read(account):
            boxes.append(("ms365", account, account.read_last_error))
        elif microsoft365.can_send(account):
            boxes.append(("ms365", account, ms365_inbox.ERROR_NO_CONSENT))
    boxes += [("gmail", a, None) for a in _mine(GmailAccount)]
    out = []
    for kind, account, stored in boxes:
        outage = mailbox_unreadable.outage(kind, account, stored)
        if outage is None:
            continue
        cause, repair = outage
        out.append(finding(
            "mailbox_unreadable", "sending", CRITICAL,
            f"Vectorae cannot read the inbox of {account.email_address or 'a mailbox'}. "
            "Replies and stop requests here are being missed.",
            repair, mailbox_unreadable.LINK,
            detail=f"Why: {cause}. Until it works, read that inbox yourself and unsubscribe "
                   "everyone who asks to stop."))
    return out


def _over_the_limit(session: Session, _user_id, strategies, _now: datetime) -> list[dict]:
    """The numbers of sequence_engine.check_bounce_rate, which pauses a campaign
    at the next bounce. One that is running and over the limit was resumed."""
    from app.services import compliance_rules, why_reasons  # noqa: PLC0415

    running = {s.id: (s, n) for s, n in strategies
               if s.campaign_state == why_reasons.CAMPAIGN_ACTIVE}
    if not running:
        return []
    bounced = dict(session.execute(
        select(Lead.strategy_id, func.count(Outcome.id)).select_from(Outcome)
        .join(Lead, Lead.id == Outcome.lead_id)
        .where(Lead.strategy_id.in_(list(running)), Outcome.event == OutcomeEvent.BOUNCED)
        .group_by(Lead.strategy_id)).all())
    if not bounced:
        return []
    sent = dict(session.execute(
        select(Lead.strategy_id, func.count(Message.id)).select_from(Message)
        .join(Lead, Lead.id == Message.lead_id)
        .where(Lead.strategy_id.in_(list(bounced)),
               Message.status.in_([MessageStatus.SENT, MessageStatus.BOUNCED]))
        .group_by(Lead.strategy_id)).all())
    out = []
    for sid, back in bounced.items():
        strategy, name = running[sid]
        total = sent.get(sid, 0)
        if not total or total < settings.bounce_min_sends:
            continue
        limit = compliance_rules.bounce_threshold(session, strategy)
        if back / total <= limit:
            continue
        out.append(finding(
            "bounce_rate_over_limit", "sending", WARNING,
            f"“{name}” is sending although {back / total:.1%} of its emails came back "
            f"(limit {limit:.1%}).",
            "The next email that comes back pauses it again. Pause it yourself, remove the "
            "addresses that were not checked, and resume it after that.",
            strategy_link(sid), strategy_id=sid, count=back,
            detail=f"{back} of {total} emails came back."))
    return out


_TEST_WORDS = frozenset({"test", "tests", "testing", "demo", "demos", "diagnostic",
                         "diagnostics", "dummy"})
#: Words that say nothing about what a sequence is for.
_FILLER = frozenset({"a", "the", "my", "new", "copy", "of", "for", "only", "run", "email",
                     "emails", "sequence", "campaign", "outreach", "send", "v"})


def named_like_a_test(name: str | None) -> bool:
    """True when the WHOLE name is test wording: "Demo", "Test sequence 2".
    "Free backflow test offer" and "Demo request follow-up" are real names."""
    words = set(re.findall(r"[^\W\d_]+", (name or "").lower()))
    return bool(words & _TEST_WORDS) and words <= _TEST_WORDS | _FILLER


def _named_test(session: Session, _user_id, strategies, _now: datetime) -> list[dict]:
    from app.services import sequence_engine  # noqa: PLC0415

    names = {s.id: n for s, n in strategies}
    if not names:
        return []
    rows = session.execute(
        select(Sequence.strategy_id, Sequence.name, func.count(SequenceEnrollment.id))
        .join(SequenceEnrollment, SequenceEnrollment.sequence_id == Sequence.id)
        .where(Sequence.strategy_id.in_(list(names)),
               Sequence.status.not_in(tuple(sequence_engine.STOPPED_SEQUENCE_STATUSES)),
               SequenceEnrollment.status == EnrollmentStatus.ACTIVE)
        .group_by(Sequence.id, Sequence.strategy_id, Sequence.name)
        .order_by(Sequence.name)).all()
    return [finding(
        "sequence_named_test", "sending", WARNING,
        f"The sequence “{name}” in “{names[sid]}” is named like a test and is writing to "
        f"{people} people.",
        "If it is a test, pause the campaign or delete the sequence. If it is real, give it "
        "another name.",
        "/campaigns", strategy_id=sid, count=people)
        for sid, name, people in rows if named_like_a_test(name)]


CHECKS = (_overdue, _unreadable, _over_the_limit, _named_test)


def findings(session: Session, user_id, strategies, now: datetime) -> list[dict]:
    out: list[dict] = []
    for check in CHECKS:
        try:
            out += check(session, user_id, strategies, now)
        except Exception:  # noqa: BLE001 -- one failing check must not hide the rest
            logger.exception("doctor: mail-health check %s failed", check.__name__)
            session.rollback()
    return out
