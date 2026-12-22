"""An approved email leaves from the mailbox it is signed as.

Spec: docs/features/sender-match-guard.md. Driven through the real send path;
only the transmit is replaced.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.db import models as m
from app.services import custom_smtp_service as svc
from app.services import send_review
from tests.conftest import NOW
from tests.test_sender_account_priority import _enroll, _smtp, wired  # noqa: F401


@pytest.fixture(autouse=True)
def review_on(monkeypatch):
    """Undo conftest's `send_review_off`, for the VIP trigger only."""
    monkeypatch.setattr(send_review, "enabled",
                        lambda db, code=None: code in (None, send_review.VIP_TITLE))


def _hold(db, wired, sequence):  # noqa: F811
    """Send one message to a VIP lead: it is held, signed as the mailbox picked."""
    message = _enroll(db, sequence)[0]
    db.get(m.Lead, message.lead_id).title = "Owner"
    db.commit()
    assert wired.send_message_impl(db, message.id, now=NOW) == "held_for_review"
    return message, send_review.review_for(db, message.id)


def _sent_from(db, account, count, message):
    """`count` earlier sends today from this mailbox."""
    for i in range(count):
        db.add(m.Message(sequence_id=message.sequence_id, lead_id=message.lead_id,
                         channel=m.ChannelType.EMAIL, step_no=50 + i, template="x",
                         status=m.MessageStatus.SENT, sender_ref=f"smtp:{account.id}",
                         scheduled_at=NOW, sent_at=NOW - timedelta(minutes=5)))
    db.commit()


class TestTheApprovedWordsKeepTheirMailbox:
    def test_it_sends_from_the_signed_mailbox_though_another_ranks_first(
            self, db_session, fake_claude, wired, email_sequence, verified_leads,  # noqa: F811
            verified_strategy):
        signed = _smtp(db_session, verified_strategy, name="one")
        message, review = _hold(db_session, wired, email_sequence)
        assert message.sender_ref == f"smtp:{signed.id}"
        _smtp(db_session, verified_strategy, name="two")
        _sent_from(db_session, signed, 3, message)
        send_review.approve(db_session, review, now=NOW)

        assert wired.send_message_impl(db_session, message.id, now=NOW) == "sent"
        assert wired.used == [signed]

    def test_at_its_cap_it_waits_and_no_other_mailbox_sends_it(
            self, db_session, fake_claude, wired, email_sequence, verified_leads,  # noqa: F811
            verified_strategy):
        signed = _smtp(db_session, verified_strategy, name="one")
        message, review = _hold(db_session, wired, email_sequence)
        _smtp(db_session, verified_strategy, name="two")
        _sent_from(db_session, signed, 25, message)
        send_review.approve(db_session, review, now=NOW)

        assert wired.send_message_impl(db_session, message.id, now=NOW) == "deferred_cap"
        assert wired.used == [] and message.status is m.MessageStatus.SCHEDULED

    def test_a_mailbox_switched_off_since_does_not_strand_it(
            self, db_session, fake_claude, wired, email_sequence, verified_leads,  # noqa: F811
            verified_strategy):
        signed = _smtp(db_session, verified_strategy, name="one")
        message, review = _hold(db_session, wired, email_sequence)
        other = _smtp(db_session, verified_strategy, name="two")
        signed.is_active = False
        db_session.commit()
        send_review.approve(db_session, review, now=NOW)

        assert wired.send_message_impl(db_session, message.id, now=NOW) == "sent"
        assert wired.used == [other]


def test_held_emails_count_when_mailboxes_are_ranked(
        db_session, fake_claude, wired, email_sequence, verified_leads,  # noqa: F811
        verified_strategy):
    first = _smtp(db_session, verified_strategy, name="one")
    _hold(db_session, wired, email_sequence)
    second = _smtp(db_session, verified_strategy, name="two")
    assert svc.pick_account(db_session, first.user_id, now=NOW) == second
