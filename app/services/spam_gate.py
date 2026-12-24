"""The spam gate: every email to a prospect is checked before it is sent.

Check -> list the reasons -> fix each one -> check again. An email that reads
clean is sent. One that is still tagged after the last round is NOT sent: it
goes to the review queue with its reasons, for a person to edit.

Two entry points, because the words change after they are written:

  clear_draft   a MODEL-written email, right after it is written and before
                claims are checked, signed and footed. May rewrite it.
  check_final   ANY email, on the exact words about to be transmitted (after
                the signature, footer and any reviewer edit). Never rewrites:
                the words may be a person's.

The rules are spam_rules; the repairs are spam_repair. Not a consent or
suppression check, and it removes none: those run before this and still
decide on their own (R-L1). Spec: docs/features/spam-gate.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import ChannelType, Message
from app.services import spam_repair, spam_rules
from app.services.spam_rules import SpamReason, SpamReport

logger = get_logger(__name__)

#: How often the model may be asked to rewrite one email before it is held.
MAX_REWRITES = 2

CLEAN, FIXED, TAGGED = "clean", "fixed", "tagged"


@dataclass(frozen=True)
class Draft:
    subject: str
    body: str


@dataclass(frozen=True)
class DraftResult:
    draft: Draft
    report: SpamReport
    #: The reasons of the first check, when it tagged the email.
    first_reasons: tuple[SpamReason, ...] = field(default_factory=tuple)
    rewrites: int = 0


def enabled(session: Session) -> bool:
    from app.services import system_settings  # noqa: PLC0415

    return bool(system_settings.get(session, "spam_gate_enabled"))


def is_threaded(session: Session, message: Message) -> bool:
    """Is there an earlier email conversation with this person? Then "Re:" is
    honest. Read from what was sent, not from the step number: step 1 may have
    been a LinkedIn message. An answer to a reply carries an `origin`, and a
    saved opener goes to someone from the owner's own correspondence."""
    if message.origin is not None or (message.personalization_json or {}).get(
            "email_network_saved_opener"):
        return True
    return session.execute(
        select(Message.id).where(
            Message.lead_id == message.lead_id, Message.id != message.id,
            Message.channel == ChannelType.EMAIL, Message.sent_at.is_not(None)).limit(1)
    ).first() is not None


def clear_draft(draft: Draft, *, threaded: bool, clean_body: Callable[[str], str],
                must_keep: tuple[str, ...] = (), keep_case: tuple[str, ...] = (),
                style_problems: Callable[[Draft], list[SpamReason]] | None = None,
                check_spam: bool = True) -> DraftResult:
    """Check, fix every reason found, and check again.

    `clean_body` is applied to every rewrite: it removes links the sender did
    not authorise. `must_keep` are strings a rewrite may not lose (the booking
    link). `keep_case` are names a case repair leaves alone. `style_problems`
    are wording problems outside spam (patterns that got no replies): they are
    repaired once, and never stop an email that reads clean. `check_spam` False
    (the gate is switched off) leaves only those.
    """
    def read(d: Draft) -> SpamReport:
        if not check_spam:
            return SpamReport()
        return spam_rules.score(d.subject, d.body, threaded=threaded)

    style = style_problems or (lambda _draft: [])
    first = report = read(draft)
    if report.tagged:
        draft = Draft(*spam_repair.mechanical(draft.subject, draft.body, threaded=threaded,
                                              keep_case=keep_case))
        report = read(draft)

    # A link that must stay and is itself the problem: no rewrite can help, so
    # none is paid for and a person decides.
    stuck = check_spam and any(spam_rules.score(None, kept).tagged and kept in draft.body
                               for kept in must_keep)
    rewrites = 0
    while not stuck and rewrites < MAX_REWRITES:
        wording = style(draft) if rewrites == 0 else []
        # Once tagged, EVERY remaining reason is fixed, not just enough of
        # them to slip under the threshold.
        spam = list(report.reasons) if first.tagged else []
        if not (spam or wording):
            break
        rewrites += 1
        try:
            rewritten = spam_repair.rewrite(draft.subject, draft.body, [*spam, *wording],
                                            clean_body=clean_body, must_keep=must_keep)
        except ValueError:
            # The model answered with something that is not an email. Not an
            # outage: retrying later would pay for the same answer for ever.
            logger.warning("spam_gate_rewrite_unreadable")
            continue
        except Exception:
            # Still tagged: let the send task retry later, as it does when the
            # first draft cannot be written. Otherwise the email is sendable
            # as it stands and a failed polish must not stop it.
            if report.tagged:
                raise
            logger.warning("spam_gate_rewrite_failed", exc_info=True)
            break
        if rewritten is None:
            continue
        candidate = Draft(*rewritten)
        again = read(candidate)
        if again.score <= report.score:
            draft, report = candidate, again
    return DraftResult(draft=draft, report=report,
                       first_reasons=first.reasons if first.tagged else (),
                       rewrites=rewrites)


def check_final(session: Session, message: Message, subject: str | None,
                body: str | None) -> SpamReport:
    """The verdict on the exact words about to be sent."""
    return spam_rules.score(subject, body, threaded=is_threaded(session, message))


def explain(report: SpamReport, signature: str | None = None) -> list[str]:
    """Each reason with its fix, in words for the person who has to act. One
    that sits in the mailbox signature says so: the signature is put on again
    at every send, so editing the email cannot remove it."""
    signed = set(spam_rules.score(None, signature).codes) if signature else set()
    return [f"{r.detail} {r.fix}" + (" It is in the mailbox signature: change it in the "
                                    "mailbox settings." if r.code in signed else "")
            for r in report.reasons]


def record_draft(message: Message, result: DraftResult) -> None:
    """Note on the row that the first check tagged this email (caller commits)."""
    if result.first_reasons:
        message.spam_tagged = True
        message.spam_reasons_json = [r.code for r in result.first_reasons]


def record_final(message: Message, report: SpamReport, now: datetime | None = None) -> None:
    """Store how the check ended (caller commits)."""
    if report.tagged:
        message.spam_tagged = True
        message.spam_reasons_json = report.codes
        message.spam_verdict = TAGGED
    else:
        message.spam_verdict = FIXED if message.spam_tagged else CLEAN
        message.spam_tagged = bool(message.spam_tagged)
    message.spam_score = report.score
    message.spam_checked_at = now or datetime.now(timezone.utc)
