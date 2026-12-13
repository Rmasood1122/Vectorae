"""The review queue fails CLOSED.

Changed requirement (supersedes `test_the_gate_fails_open_when_it_breaks`,
which asserted the opposite and is inverted in `tests/test_send_review.py`
naming this file): a broken review system must not transmit AI copy that no
person approved. Three of the first twelve delivered emails carried false
claims, so "the triggers are a safety net over an already-compliant pipeline"
no longer describes what the queue is for -- it is the last thing between
generated words and a prospect.

Failing closed is only safe if it is VISIBLE and RECOVERABLE, which is the
property these tests pin:
  * a broken gate holds instead of sending,
  * the hold leaves a PENDING review row, so the message appears in the queue
    a person can act on (a hold with no row is stranded for ever -- the gate
    rolls its transaction back, so the row has to be written deliberately),
  * a gate that cannot even record the hold DEFERS, so the message returns to
    the send queue and is retried rather than sent unreviewed or lost.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import send_review

NOW = datetime(2026, 9, 16, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def review_on(monkeypatch):
    from app.services import send_review as service

    monkeypatch.setattr(service, "enabled", lambda db, code=None: True)


@pytest.fixture()
def lead(db_session, verified_strategy):
    row = m.Lead(strategy_id=verified_strategy.id, source="apollo", external_id="SRFC1",
                 full_name="Sara Khan", title="Operations Manager",
                 company="Blaze Safety", email="sara@blaze.test",
                 status=m.LeadStatus.VERIFIED)
    db_session.add(row)
    db_session.commit()
    return row


def _message(db_session, sequence, lead) -> m.Message:
    message = m.Message(sequence_id=sequence.id, lead_id=lead.id,
                        channel=m.ChannelType.EMAIL, step_no=1, template="t",
                        subject="Quick question", body="Hi Sara — who owns inspections?",
                        status=m.MessageStatus.SCHEDULED)
    db_session.add(message)
    db_session.commit()
    return message


def _break_lookup(monkeypatch):
    monkeypatch.setattr(send_review, "review_for",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db gone")))


class TestABrokenGateDoesNotSend:
    def test_a_broken_gate_holds_instead_of_sending(self, db_session, lead, email_sequence,
                                                    monkeypatch):
        _break_lookup(monkeypatch)
        message = _message(db_session, email_sequence, lead)
        decision = send_review.gate(db_session, lead, message, "s", "b", now=NOW)
        assert decision["action"] != "send"
        assert decision["action"] == "hold"

    def test_the_hold_is_visible_in_the_queue(self, db_session, lead, email_sequence,
                                              monkeypatch):
        """A hold with no SendReview row can never be approved: the queue reads
        rows, not message statuses. The gate rolled back, so the row is written
        in a transaction of its own."""
        _break_lookup(monkeypatch)
        message = _message(db_session, email_sequence, lead)
        send_review.gate(db_session, lead, message, "s", "b", now=NOW)
        row = db_session.execute(select(m.SendReview).where(
            m.SendReview.message_id == message.id)).scalar_one_or_none()
        assert row is not None
        assert row.status == send_review.PENDING
        codes = [t.get("code") for t in (row.triggers_json or [])]
        assert send_review.REVIEW_SYSTEM_ERROR in codes

    def test_the_held_copy_is_the_copy_that_was_rendered(self, db_session, lead,
                                                         email_sequence, monkeypatch):
        """A reviewer has to see the words that would have gone out."""
        _break_lookup(monkeypatch)
        message = _message(db_session, email_sequence, lead)
        send_review.gate(db_session, lead, message, "Subject A", "Body A", now=NOW)
        row = db_session.execute(select(m.SendReview).where(
            m.SendReview.message_id == message.id)).scalar_one()
        assert row.subject_snapshot == "Subject A"
        assert row.body_snapshot == "Body A"


class TestAGateThatCannotRecord:
    def test_it_defers_rather_than_sending_unreviewed_copy(self, db_session, lead,
                                                           email_sequence, monkeypatch):
        """Last resort: the message goes back to the send queue, not to the
        prospect. Deferring is recoverable; sending is not."""
        _break_lookup(monkeypatch)
        monkeypatch.setattr(send_review, "_record_system_error",
                            lambda *a, **k: None)
        message = _message(db_session, email_sequence, lead)
        decision = send_review.gate(db_session, lead, message, "s", "b", now=NOW)
        assert decision["action"] == "defer"
        assert decision["action"] != "send"
