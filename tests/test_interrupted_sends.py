"""Emails whose sending broke off (app/services/interrupted_sends.py,
docs/features/contact-gap-and-queue.md). The rule under test: an email that may
have gone out is never sent again unless its owner says so."""

from __future__ import annotations

from datetime import timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import interrupted_sends as broken_off
from app.workers import outreach_tasks as tasks
from tests.conftest import NOW
from tests.test_unsubscribe_gate import Live, _send, queued, smtp  # noqa: F401 -- fixtures

UNCONFIRMED = "timed out -- the SMTP server did not confirm this send"


@pytest.fixture()
def owner(db_session, verified_strategy):
    return db_session.get(m.Product, verified_strategy.product_id).user_id


@pytest.fixture()
def stranger(db_session):
    user = m.User(email="other@leadpilot.dev", email_verified=True)
    db_session.add(user)
    db_session.commit()
    return user.id


def _message(db, sequence):
    return db.execute(select(m.Message).where(m.Message.sequence_id == sequence.id)
                      .order_by(m.Message.created_at, m.Message.id)).scalars().first()


def _stop(db, message, *, ago=timedelta(hours=2), status=m.MessageStatus.SENDING, error=None,
          body="Hi Lead, a short note."):
    """Leave `message` the way a worker that died did."""
    message.status, message.error, message.body = status, error, body
    message.subject = "A question"
    message.updated_at = NOW - ago
    db.commit()
    return message


def _refused(call, *args, status, **kwargs):
    with pytest.raises(broken_off.InterruptedSendError) as caught:
        call(*args, **kwargs)
    assert caught.value.status == status
    return caught.value.detail


class TestPutBackByItself:
    def test_an_email_that_was_never_written_is_queued_again(self, db_session, enrolled):
        message = _stop(db_session, _message(db_session, enrolled), body=None)
        assert broken_off.requeue_never_sent(db_session, NOW) == 1
        db_session.refresh(message)
        assert message.status is m.MessageStatus.SCHEDULED
        assert message.scheduled_at.replace(tzinfo=timezone.utc) == NOW + timedelta(hours=1)

    @pytest.mark.parametrize("changes", [
        {"body": "Hi Lead"},                                            # may have gone out
        {"ago": timedelta(minutes=10), "body": None},                   # still being worked on
        {"status": m.MessageStatus.FAILED, "error": UNCONFIRMED},
    ])
    def test_nothing_else_is(self, db_session, enrolled, changes):
        message = _stop(db_session, _message(db_session, enrolled), **changes)
        before = message.status
        assert broken_off.requeue_never_sent(db_session, NOW) == 0
        db_session.refresh(message)
        assert message.status is before

    def test_one_that_stops_its_worker_every_time_is_held(self, db_session, enrolled):
        message = _message(db_session, enrolled)
        for _ in range(broken_off.TRIES):
            message.scheduled_at = NOW - timedelta(days=1)
            _stop(db_session, message, body=None)
            assert broken_off.requeue_never_sent(db_session, NOW) == 1
            db_session.refresh(message)
        assert message.status is m.MessageStatus.FAILED
        assert message.error.startswith(broken_off.HOLD_PREFIX)

    def test_the_dispatch_task_does_it_before_it_dispatches(self, db_session, monkeypatch):
        order = []
        monkeypatch.setattr(tasks, "SessionLocal", lambda: db_session)
        monkeypatch.setattr(db_session, "close", lambda: None)
        monkeypatch.setattr(broken_off, "requeue_never_sent", lambda _db: order.append("back"))
        monkeypatch.setattr(tasks, "dispatch_due_messages_impl",
                            lambda _db: order.append("dispatch") or [])
        tasks.dispatch_due_messages.run()
        assert order == ["back", "dispatch"]


class TestTheList:
    @pytest.mark.parametrize("changes,state,may_have_gone_out", [
        ({}, "interrupted", True),
        ({"status": m.MessageStatus.FAILED, "error": UNCONFIRMED}, "unconfirmed", True),
        ({"status": m.MessageStatus.FAILED, "error": "send_retries: [503] (tried 4 times)"},
         "retries_used_up", False)])
    def test_what_is_on_it(self, db_session, enrolled, owner, gmail_account, changes, state,
                           may_have_gone_out):
        message = _message(db_session, enrolled)
        message.sender_ref = str(gmail_account.id)
        _stop(db_session, message, **changes)
        (row,) = broken_off.list_interrupted(db_session, owner, now=NOW)
        assert (row["message_id"], row["state"]) == (str(message.id), state)
        assert row["may_have_gone_out"] is row["can_mark_went_out"] is may_have_gone_out
        assert row["mailbox"] == gmail_account.email_address
        assert row["sequence_name"] == enrolled.name and row["subject"] == "A question"

    def test_a_held_whatsapp_message_can_be_released_too(self, db_session, enrolled, owner):
        message = _message(db_session, enrolled)
        message.channel = m.ChannelType.WHATSAPP
        _stop(db_session, message)
        assert broken_off.list_interrupted(db_session, owner, now=NOW) == []
        _stop(db_session, message, status=m.MessageStatus.FAILED, error="send_retries: [503]")
        (row,) = broken_off.list_interrupted(db_session, owner, now=NOW)
        assert (row["channel"], row["state"]) == ("whatsapp", "retries_used_up")
        broken_off.send_again(db_session, owner, message.id, now=NOW)
        db_session.refresh(message)
        assert message.status is m.MessageStatus.SCHEDULED

    def test_what_is_not(self, db_session, enrolled, owner):
        message = _message(db_session, enrolled)
        assert broken_off.list_interrupted(db_session, owner, now=NOW) == []
        _stop(db_session, message, ago=timedelta(minutes=5))
        assert broken_off.list_interrupted(db_session, owner, now=NOW) == [], "being sent now"
        _stop(db_session, message, status=m.MessageStatus.FAILED, error="recipient refused")
        assert broken_off.list_interrupted(db_session, owner, now=NOW) == []

    def test_a_step_that_went_out_another_way_is_settled(self, db_session, enrolled, owner):
        message = _stop(db_session, _message(db_session, enrolled))
        db_session.add(m.Message(sequence_id=enrolled.id, lead_id=message.lead_id, step_no=1,
                                 channel=m.ChannelType.EMAIL, template="x",
                                 status=m.MessageStatus.SENT, sent_at=NOW))
        db_session.commit()
        assert broken_off.list_interrupted(db_session, owner, now=NOW) == []
        _refused(broken_off.send_again, db_session, owner, message.id, now=NOW, status=409)


class TestOwnership:
    """R-C4: another account's email is answered as one that does not exist."""

    def test_a_stranger_sees_and_changes_nothing(self, db_session, enrolled, stranger):
        message = _stop(db_session, _message(db_session, enrolled))
        assert broken_off.list_interrupted(db_session, stranger, now=NOW) == []
        for call in (broken_off.mark_went_out, broken_off.send_again):
            theirs = _refused(call, db_session, stranger, message.id, now=NOW, status=404)
            missing = _refused(call, db_session, stranger, "not-an-id", now=NOW, status=404)
            assert theirs == missing
        db_session.refresh(message)
        assert message.status is m.MessageStatus.SENDING


class TestItWentOut:
    def test_it_is_recorded_as_sent_when_it_was_and_the_sequence_goes_on(
            self, db_session, enrolled, owner):
        message = _stop(db_session, _message(db_session, enrolled))
        out = broken_off.mark_went_out(db_session, owner, str(message.id), now=NOW)
        db_session.refresh(message)
        assert out["status"] == "sent" and message.status is m.MessageStatus.SENT
        assert message.sent_at.replace(tzinfo=timezone.utc) == NOW - timedelta(hours=2)
        lead = db_session.get(m.Lead, message.lead_id)
        assert lead.status is m.LeadStatus.CONTACTED
        (outcome,) = db_session.execute(select(m.Outcome).where(
            m.Outcome.message_id == message.id)).scalars().all()
        assert outcome.event is m.OutcomeEvent.SENT
        assert outcome.meta_json["source"] == "owner_confirmed"
        assert db_session.execute(select(m.Message.status).where(
            m.Message.sequence_id == enrolled.id, m.Message.lead_id == lead.id,
            m.Message.step_no == 2)).scalar_one() is m.MessageStatus.SCHEDULED

    def test_a_second_click_changes_nothing(self, db_session, enrolled, owner):
        message = _stop(db_session, _message(db_session, enrolled))
        broken_off.mark_went_out(db_session, owner, message.id, now=NOW)
        _refused(broken_off.mark_went_out, db_session, owner, message.id, now=NOW, status=409)
        _refused(broken_off.send_again, db_session, owner, message.id, now=NOW, status=409)
        assert len(db_session.execute(select(m.Outcome.id)).all()) == 1

    def test_one_that_certainly_did_not_go_out_cannot_be_marked(self, db_session, enrolled,
                                                                owner):
        message = _stop(db_session, _message(db_session, enrolled),
                        status=m.MessageStatus.FAILED, error="send_retries: [503]")
        _refused(broken_off.mark_went_out, db_session, owner, message.id, now=NOW, status=409)

    def test_a_worker_that_comes_back_first_wins(self, db_session, enrolled, owner, monkeypatch):
        """The row changed between the read and the write."""
        message = _stop(db_session, _message(db_session, enrolled))
        real = broken_off._another_copy

        def meanwhile(db, row):
            found = real(db, row)
            db.execute(m.Message.__table__.update().where(m.Message.id == row.id)
                       .values(status=m.MessageStatus.SENT, sent_at=NOW))
            db.commit()
            return found

        monkeypatch.setattr(broken_off, "_another_copy", meanwhile)
        _refused(broken_off.send_again, db_session, owner, message.id, now=NOW, status=409)
        db_session.refresh(message)
        assert message.status is m.MessageStatus.SENT


class TestSendAgain:
    @pytest.fixture()
    def stopped(self, db_session, queued, monkeypatch, smtp):  # noqa: F811
        """An email whose first try transmitted and then broke off, so its
        stored text is what the recipient may already have."""
        Live(monkeypatch)
        assert _send(db_session, queued) == "sent"
        smtp.wire.clear()
        for later in db_session.execute(select(m.Message).where(
                m.Message.lead_id == queued.lead_id, m.Message.step_no == 2)).scalars():
            db_session.delete(later)
        db_session.execute(m.Outcome.__table__.delete())
        queued.sent_at = None
        return _stop(db_session, queued, body=queued.body)

    @pytest.fixture()
    def no_writing(self, monkeypatch):
        def refuse(*_a, **_k):
            raise AssertionError("the stored text is sent, not a new one")

        monkeypatch.setattr(tasks, "render_message", refuse)

    def test_the_same_text_goes_out_once(self, db_session, stopped, owner, smtp,  # noqa: F811
                                         no_writing):
        text = stopped.body
        out = broken_off.send_again(db_session, owner, stopped.id, now=NOW)
        assert out["status"] == "scheduled" and smtp.wire == [], "it only queues"
        assert _send(db_session, stopped) == "sent"
        assert len(smtp.wire) == 1
        assert stopped.body == text, "word for word, with one footer and one signature"
        assert b"List-Unsubscribe-Post" in smtp.wire[0]

    def test_every_check_runs_again(self, db_session, stopped, owner, smtp,  # noqa: F811
                                    no_writing):
        broken_off.send_again(db_session, owner, stopped.id, now=NOW)
        lead = db_session.get(m.Lead, stopped.lead_id)
        db_session.add(m.SuppressionEntry(email=lead.email, reason="unsubscribed"))
        db_session.commit()
        assert _send(db_session, stopped).startswith("cancelled")
        assert smtp.wire == []

    def test_text_the_guards_refuse_is_written_again_not_held_for_ever(
            self, db_session, stopped, owner, smtp):  # noqa: F811
        stopped.body = stopped.body.replace("\n", " The report is attached.\n", 1) \
            if "\n" in stopped.body else "The report is attached. " + stopped.body
        stopped.updated_at = NOW - timedelta(hours=3)
        db_session.commit()
        broken_off.send_again(db_session, owner, stopped.id, now=NOW)
        assert _send(db_session, stopped) == "held_copy_claims_attachment"
        assert stopped.body is None and smtp.wire == []
        assert _send(db_session, stopped, NOW + timedelta(days=1)) == "sent"
        assert "attached" not in stopped.body

    def test_it_gets_its_tries_back(self, db_session, enrolled, owner):
        message = _message(db_session, enrolled)
        for _ in range(broken_off.TRIES):
            message.scheduled_at = NOW - timedelta(days=1)
            broken_off.back_off(db_session, message, "[503] later", NOW)
        assert message.status is m.MessageStatus.FAILED
        broken_off.send_again(db_session, owner, message.id, now=NOW)
        assert broken_off.failures(db_session, message) == 0
        assert not broken_off.back_off(db_session, message, "[503] later", NOW)
        assert message.status is m.MessageStatus.SCHEDULED
