"""The send queue: what is dispatched, when a message comes due again, what a
failure does to it, and which addresses are refused
(docs/features/contact-gap-and-queue.md)."""

from __future__ import annotations

import smtplib
import uuid
from datetime import timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError, PendingRollbackError

from app.config import settings
from app.db import models as m
from app.integrations.outreach_base import InboundMessage, OutboundMessage, SendResult
from app.services import sequence_engine as engine
from app.services import why_reasons
from app.workers import outreach_tasks as tasks
from tests.conftest import NOW

HOUR = timedelta(hours=1)


def _queue(db, sequence):
    return db.execute(select(m.Message).where(m.Message.sequence_id == sequence.id)
                      .order_by(m.Message.created_at, m.Message.id)).scalars().all()


def _go(db, message, channel, now=NOW):
    result = tasks.send_message_impl(db, message.id, channel=channel, now=now)
    db.refresh(message)
    return result


def _due(message):
    return message.scheduled_at.replace(tzinfo=timezone.utc)


def _why(message):
    return why_reasons.message_reason(message.error, message.status.value)


def _dispatched(db, now):
    out = []
    tasks.dispatch_due_messages_impl(db, now=now, enqueue=lambda mid, _wait: out.append(mid))
    return out


def _enrollment(db, message):
    return db.execute(select(m.SequenceEnrollment).where(
        m.SequenceEnrollment.sequence_id == message.sequence_id,
        m.SequenceEnrollment.lead_id == message.lead_id)).scalar_one()


class TestEarlyMorning:
    """Finding from the live log: 100 of 100 sends were `deferred_window`, and
    each one went to another DAY."""

    @pytest.mark.parametrize("day", range(5))
    def test_mail_due_at_dawn_goes_out_later_the_same_day(self, db_session, enrolled,
                                                          fake_channel, day):
        monday = NOW - timedelta(days=1)
        dawn = (monday + timedelta(days=day)).replace(hour=5, minute=4)
        for message in _queue(db_session, enrolled):
            message.scheduled_at = dawn
            db_session.commit()
            assert _go(db_session, message, fake_channel, now=dawn) == "deferred_window"
            assert _due(message).date() == dawn.date()
            assert 9 <= _due(message).hour < 17, "inside the permitted hours"
            assert _why(message) == "send_window"
            assert _go(db_session, message, fake_channel, now=_due(message)) == "sent"
            assert message.error is None

    def test_a_weekend_still_waits_for_monday(self, db_session, enrolled, fake_channel):
        message = _queue(db_session, enrolled)[0]
        saturday = (NOW + timedelta(days=4)).replace(hour=5)
        message.scheduled_at = saturday
        db_session.commit()
        assert _go(db_session, message, fake_channel, now=saturday) == "deferred_window"
        assert _due(message).strftime("%A") == "Monday"

    def test_the_persons_own_hours_stay_hard_and_are_explained(self, db_session, enrolled,
                                                               fake_channel, monkeypatch):
        from app.services import send_time

        later = NOW + timedelta(hours=3)
        monkeypatch.setattr(send_time, "override_hold", lambda *_a, **_k: later)
        message = _queue(db_session, enrolled)[0]
        assert _go(db_session, message, fake_channel) == "deferred_override_window"
        assert _due(message) == later and _why(message) == "send_window"


class TestDispatch:
    def test_a_person_who_is_paused_takes_no_slot(self, db_session, enrolled, fake_channel):
        """Finding 15: their email was due on every sweep, first in line."""
        paused, *others = _queue(db_session, enrolled)
        paused.scheduled_at = NOW - HOUR
        enrollment = _enrollment(db_session, paused)
        enrollment.status = m.EnrollmentStatus.PAUSED
        enrollment.paused_until = NOW + timedelta(days=9)
        db_session.commit()
        assert set(_dispatched(db_session, NOW)) == {str(message.id) for message in others}
        assert _go(db_session, paused, fake_channel) == "enrollment_paused", "the gate still runs"

        later = NOW + timedelta(days=9, hours=1)
        assert str(paused.id) in _dispatched(db_session, later), "it comes back by itself"

    def test_a_task_whose_message_was_moved_later_does_nothing(self, db_session, enrolled,
                                                               fake_channel, monkeypatch):
        """Finding 13: a duplicate or retried task sent mail days early."""
        message = _queue(db_session, enrolled)[0]
        message.scheduled_at = NOW + timedelta(days=2)
        db_session.commit()
        monkeypatch.setattr(tasks, "SessionLocal", lambda: db_session)
        monkeypatch.setattr(db_session, "close", lambda: None)
        monkeypatch.setattr(tasks, "_get_channel", lambda *_a: fake_channel)
        monkeypatch.setattr(tasks, "_now", lambda: NOW)
        assert tasks.send_message.run(str(message.id)) == "not_due"
        assert fake_channel.sent == []
        monkeypatch.setattr(tasks, "_now", lambda: NOW + timedelta(days=2))
        assert tasks.send_message.run(str(message.id)) == "sent"

    def test_pausing_a_person_says_why_their_mail_waits(self, db_session, enrolled):
        message = _queue(db_session, enrolled)[0]
        enrollment = _enrollment(db_session, message)
        engine.pause_enrollment(db_session, enrollment, NOW + timedelta(days=5))
        db_session.refresh(message)
        assert _why(message) == "lead_paused"
        engine.resume_due_enrollments(db_session, NOW + timedelta(days=6))
        db_session.refresh(message)
        assert message.error is None


class TestRepeatedFailures:
    """Finding 14: a failing message was tried on every sweep, for ever."""

    def test_it_waits_longer_each_time_and_is_then_held(self, db_session, enrolled,
                                                        fake_channel):
        message, now, waits = _queue(db_session, enrolled)[0], NOW, []
        for _ in range(3):
            fake_channel.result_queue = [SendResult(ok=False, error="[503] try later")]
            assert _go(db_session, message, fake_channel, now=now) == "failed_transient"
            assert message.status is m.MessageStatus.SCHEDULED and _why(message) == "send_retry"
            waits.append(_due(message) - now)
            now = _due(message)
        assert waits[0] == HOUR and waits[1] >= 4 * HOUR and waits[2] >= timedelta(days=1)
        fake_channel.result_queue = [SendResult(ok=False, error="[503] try later")]
        assert _go(db_session, message, fake_channel, now=now) == "failed_transient"
        assert message.status is m.MessageStatus.FAILED and _why(message) == "send_gave_up"
        assert "[503] try later" in message.error, "what the service said is kept"
        assert str(message.id) not in _dispatched(db_session, now + timedelta(days=30))
        assert tasks._has_pending_message(db_session, _enrollment(db_session, message)), \
            "a held step is not written a second time by the follow-up sweep"

    def test_it_never_takes_the_slot_of_healthy_mail(self, db_session, enrolled, fake_channel,
                                                     monkeypatch):
        monkeypatch.setattr(settings, "send_stagger_seconds", 3600)    # one opener a sweep
        bad, good, _third = _queue(db_session, enrolled)
        bad.scheduled_at = NOW - timedelta(hours=9)
        good.scheduled_at = NOW - timedelta(hours=1)
        db_session.commit()
        sweep = NOW.replace(minute=4)
        assert _dispatched(db_session, sweep) == [str(bad.id)]
        fake_channel.result_queue = [SendResult(ok=False, error="boom")]
        _go(db_session, bad, fake_channel, now=sweep)
        assert _dispatched(db_session, sweep + timedelta(minutes=30))[0] == str(good.id)
        assert _dispatched(db_session, sweep + timedelta(hours=2))[0] == str(good.id), \
            "even when it is due again"

    def test_an_error_before_the_hand_over_backs_off_too(self, db_session, enrolled,
                                                         fake_channel, monkeypatch):
        def broken(*_a, **_k):
            raise ValueError("render failed")

        monkeypatch.setattr(tasks, "_render_email_outbound", broken)
        message = _queue(db_session, enrolled)[0]
        with pytest.raises(ValueError):
            _go(db_session, message, fake_channel)
        db_session.refresh(message)
        assert message.status is m.MessageStatus.SCHEDULED and _due(message) == NOW + HOUR
        assert _why(message) == "send_retry"

    def test_a_limit_of_ours_does_not_use_up_a_try(self, db_session, enrolled, fake_channel,
                                                   monkeypatch):
        from app.integrations.plumbing import CircuitOpenError

        def down(*_a, **_k):
            raise CircuitOpenError("anthropic", 60)

        monkeypatch.setattr(tasks, "_render_email_outbound", down)
        message, now = _queue(db_session, enrolled)[0], NOW
        for _ in range(6):
            with pytest.raises(CircuitOpenError):
                _go(db_session, message, fake_channel, now=now)
            db_session.refresh(message)
            assert message.status is m.MessageStatus.SCHEDULED
            assert _due(message) >= now + HOUR
            now = _due(message)


# --------------------------------------------------------------------------
# Addresses
# --------------------------------------------------------------------------


def _refusal(code, text, address="lead0@co0.com"):
    return smtplib.SMTPRecipientsRefused({address: (code, text)})


def _smtp_answer(db, strategy, exc):
    from app.services.smtp_channel import SmtpChannel
    from tests.test_sender_account_priority import _smtp

    message = OutboundMessage(message_id=str(uuid.uuid4()), lead_id=str(uuid.uuid4()),
                              to_address="lead0@co0.com", subject="s", body="b", headers={})
    return SmtpChannel(account=_smtp(db, strategy))._send_failure(exc, "data", message)


class TestRefusedRecipient:
    """Finding 7."""

    @pytest.mark.parametrize("code,text,dead", [
        (550, b"5.1.1 user unknown", "5.1.1"),
        (550, b"5.2.1 mailbox disabled", "5.2.1"),
        (550, b"no such user here", "550"),
        (552, b"5.2.2 mailbox full", None),
        (552, b"5.2.2 user is over quota", None),
    ])
    def test_only_an_answer_about_the_address_makes_it_a_dead_address(
            self, db_session, verified_strategy, code, text, dead):
        result = _smtp_answer(db_session, verified_strategy, _refusal(code, text))
        assert result.permanent_failure and (result.raw or {}).get("dead_address") == dead
        assert result.error.startswith("recipient refused: ") and "@" not in result.error

    @pytest.mark.parametrize("code,text", [
        (550, b"5.7.1 sending quota exceeded"), (550, b"5.7.708 poor reputation"),
        (554, b"5.7.0 policy violation"), (550, b"5.7.1 relay access denied"),
        (550, b"5.4.5 daily sending limit exceeded"), (554, b"5.1.8 bad sender address"),
        (550, b"sending quota exceeded"), (550, b"rejected, your address is on a blocklist"),
    ])
    def test_a_refusal_because_of_our_own_mailbox_is_tried_again(
            self, db_session, verified_strategy, code, text):
        """It says nothing about the person, so it must not end their sequence
        (review of release 2A, item 1)."""
        result = _smtp_answer(db_session, verified_strategy, _refusal(code, text))
        assert not result.permanent_failure and "dead_address" not in (result.raw or {})
        assert result.error.startswith("mailbox refused by its own server: ")

    def test_a_temporary_answer_is_tried_again(self, db_session, verified_strategy):
        result = _smtp_answer(db_session, verified_strategy, _refusal(450, b"4.2.1 greylisted"))
        assert not result.permanent_failure and "@" not in result.error

    def test_a_dead_address_is_recorded_as_a_bounce(self, db_session, enrolled, fake_channel):
        message = _queue(db_session, enrolled)[0]
        fake_channel.result_queue = [SendResult(
            ok=False, permanent_failure=True, error="recipient refused: 550 5.1.1",
            raw={"dead_address": "5.1.1"})]
        assert _go(db_session, message, fake_channel) == "failed_permanent"
        assert message.status is m.MessageStatus.BOUNCED
        assert db_session.get(m.Lead, message.lead_id).status is m.LeadStatus.DROPPED
        assert _enrollment(db_session, message).stop_reason == "bounced"
        assert db_session.execute(select(func.count(m.SuppressionEntry.id))).scalar_one() == 0

    def _follow_up_due(self, db, sequence, monkeypatch, error, copies=1):
        monkeypatch.setattr(tasks, "_acquire_followup_lock", lambda *_a: True)
        sent = _queue(db, sequence)[0]
        sent.status, sent.sent_at = m.MessageStatus.SENT, NOW - timedelta(days=9)
        for _ in range(copies):
            db.add(m.Message(sequence_id=sequence.id, lead_id=sent.lead_id,
                             channel=m.ChannelType.EMAIL, step_no=2, template="Step 2 brief",
                             status=m.MessageStatus.FAILED, error=error,
                             scheduled_at=NOW - timedelta(days=4)))
        db.commit()
        enrollment = _enrollment(db, sent)
        due = tasks.check_followup_due_impl(db, now=NOW, enqueue=lambda *_a: None)
        return (str(enrollment.id), 2) in due, enrollment

    @pytest.mark.parametrize("error,copies", [
        ("recipient refused: 552 5.2.2", 1),
        ("the SMTP server did not confirm this send", 1), ("[400] bad request", 2)])
    def test_a_step_that_failed_for_good_is_not_written_again(
            self, db_session, enrolled, monkeypatch, error, copies):
        again, enrollment = self._follow_up_due(db_session, enrolled, monkeypatch, error, copies)
        assert not again
        assert tasks.send_followup_impl(db_session, enrollment.id, 2,
                                        now=NOW) == "skipped_failed_for_good"

    @pytest.mark.parametrize("error", [
        "[400] bad request",
        "recipient refused",      # stored before the reason was: it may have been our quota
    ])
    def test_one_other_failure_is_still_recovered(self, db_session, enrolled, monkeypatch, error):
        again, _enrollment_row = self._follow_up_due(db_session, enrolled, monkeypatch, error)
        assert again


class TestOurMailboxIsRefused:
    """Review of release 2A, item 1: "sending quota exceeded" ended the sequence
    of everybody it was answered for, and nothing listed them."""

    @pytest.fixture()
    def quota(self, monkeypatch):
        """Every mailbox named in `full` answers RCPT TO with a quota refusal."""
        from tests.test_unsubscribe_gate import Smtp

        server = Smtp(monkeypatch)
        server.full, take = set(), server.send_message

        def send_message(message):
            if any(address in str(message["From"]) for address in server.full):
                raise smtplib.SMTPRecipientsRefused(
                    {str(message["To"]): (550, b"5.7.1 sending quota exceeded")})
            take(message)

        server.send_message = send_message
        return server

    def _follow_ups(self, db, sequence):
        """Three people whose second email is due now."""
        rows = _queue(db, sequence)
        for row in rows:
            row.status, row.sent_at = m.MessageStatus.SENT, NOW - timedelta(days=9)
        db.commit()
        return [engine.schedule_next_step(db, row, now=NOW - timedelta(days=5)) for row in rows]

    def test_the_next_emails_take_another_mailbox_and_nobody_is_lost(
            self, db_session, fake_claude, enrolled, verified_strategy, quota):
        from tests.test_sender_account_priority import _smtp

        full = _smtp(db_session, verified_strategy, "full")
        _smtp(db_session, verified_strategy, "healthy")
        quota.full = {full.email_address}
        for row in self._follow_ups(db_session, enrolled):
            row.scheduled_at = NOW
        db_session.commit()
        waiting = [row for row in _queue(db_session, enrolled) if row.step_no == 2]
        assert len(waiting) == 3
        first, *others = waiting
        assert _go(db_session, first, None) == "failed_transient"
        assert first.sender_ref == f"smtp:{full.id}" and _why(first) == "send_retry"
        assert [_go(db_session, row, None) for row in others] == ["sent", "sent"], \
            "the refused mailbox is not picked for the next emails"
        assert _go(db_session, first, None, now=_due(first)) == "sent"
        assert all(_enrollment(db_session, row).status is m.EnrollmentStatus.ACTIVE
                   for row in waiting)

    def test_when_no_mailbox_can_send_it_is_held_and_listed(
            self, db_session, fake_claude, enrolled, verified_strategy, quota):
        from app.services import interrupted_sends
        from tests.test_sender_account_priority import _smtp

        full = _smtp(db_session, verified_strategy, "full")
        quota.full = {full.email_address}
        message, now = _queue(db_session, enrolled)[0], NOW
        for _ in range(interrupted_sends.TRIES):
            assert _go(db_session, message, None, now=now) == "failed_transient"
            now = _due(message)
        assert _why(message) == "send_gave_up"
        (row,) = interrupted_sends.list_interrupted(db_session, full.user_id, now=now)
        assert (row["message_id"], row["state"]) == (str(message.id), "retries_used_up")
        assert db_session.get(m.Lead, message.lead_id).status is not m.LeadStatus.DROPPED

        quota.full = set()
        interrupted_sends.send_again(db_session, full.user_id, message.id, now=now)
        assert _go(db_session, message, None, now=now) == "sent"


class TestAddressThatBounced:
    """Finding 8: the address stayed mailable as another lead."""

    @pytest.fixture()
    def twin(self, db_session, verified_strategy, verified_leads):
        """The same address, bounced as a lead of another strategy."""
        strategy = m.Strategy(product_id=verified_strategy.product_id,
                              flow_type=verified_strategy.flow_type,
                              status=m.StrategyStatus.VERIFIED)
        db_session.add(strategy)
        db_session.flush()
        lead = m.Lead(strategy_id=strategy.id, source="apollo", external_id="twin",
                      full_name="Lead 0", company="Co 0", email="Lead0@CO0.com",
                      status=m.LeadStatus.DROPPED)
        db_session.add(lead)
        db_session.commit()
        return lead

    def _bounced(self, db, lead, **meta):
        db.add(m.Outcome(lead_id=lead.id, event=m.OutcomeEvent.BOUNCED, channel="email",
                         meta_json=meta or None))
        db.commit()

    def _message(self, db, sequence, lead):
        return next(x for x in _queue(db, sequence) if x.lead_id == lead.id)

    def test_it_is_not_mailed_from_any_strategy(self, db_session, enrolled, fake_channel, twin,
                                                verified_leads):
        self._bounced(db_session, twin)
        message = self._message(db_session, enrolled, verified_leads[0])
        assert _go(db_session, message, fake_channel) == "cancelled_bounced_address"
        assert fake_channel.sent == []
        assert message.status is m.MessageStatus.CANCELLED and _why(message) == "bounced_before"
        enrollment = _enrollment(db_session, message)
        assert enrollment.status is m.EnrollmentStatus.STOPPED
        assert why_reasons.stop_reason(enrollment.stop_reason) == "lead_bounced"
        assert db_session.execute(select(func.count(m.SuppressionEntry.id))).scalar_one() == 0, \
            "refused for this account, never put on the global list"

    @pytest.mark.parametrize("status", ["4.2.2", "5.7.708"])
    def test_a_temporary_or_reputation_failure_does_not_count(
            self, db_session, enrolled, fake_channel, twin, verified_leads, status):
        self._bounced(db_session, twin, status=status)
        message = self._message(db_session, enrolled, verified_leads[0])
        assert _go(db_session, message, fake_channel) == "sent"

    @pytest.mark.parametrize("sent_to,counts", [("old@co0.com", False), ("lead0@co0.com", True)])
    def test_only_a_bounce_of_this_very_address_counts(
            self, db_session, enrolled, verified_leads, verified_strategy, sent_to, counts):
        """The lead's address may have been corrected since; which address an
        email really went to is in its unsubscribe link."""
        from app.services import notifications

        lead = verified_leads[0]
        earlier = m.Message(sequence_id=enrolled.id, lead_id=lead.id, step_no=1,
                            channel=m.ChannelType.EMAIL, template="x", origin="earlier",
                            status=m.MessageStatus.BOUNCED,
                            unsubscribe_token=engine.make_unsubscribe_token(lead.id, sent_to))
        db_session.add(earlier)
        db_session.flush()
        db_session.add(m.Outcome(lead_id=lead.id, message_id=earlier.id, channel="email",
                                 event=m.OutcomeEvent.BOUNCED))
        db_session.commit()
        owner = notifications.owner_of_strategy(db_session, verified_strategy)
        assert engine.bounced_before(db_session, owner, lead) is counts

    def test_another_accounts_bounce_says_nothing(self, db_session, enrolled, fake_channel, twin,
                                                  verified_leads, verified_strategy):
        user = m.User(email="other@leadpilot.dev", email_verified=True)
        db_session.add(user)
        db_session.flush()
        ours = db_session.get(m.Product, verified_strategy.product_id)
        product = m.Product(user_id=user.id, name="Other", description="Other", type=ours.type)
        db_session.add(product)
        db_session.flush()
        db_session.get(m.Strategy, twin.strategy_id).product_id = product.id
        self._bounced(db_session, twin)
        message = self._message(db_session, enrolled, verified_leads[0])
        assert _go(db_session, message, fake_channel) == "sent"

    @pytest.mark.parametrize("status,answer", [
        ("5.1.1", "cancelled_bounced_address"),
        ("4.4.7", "sent"),        # gave up after days; the address may be fine
        (None, "cancelled_bounced_address")])
    def test_a_notice_from_the_inbox_counts_by_its_own_code(
            self, db_session, enrolled, fake_channel, twin, verified_leads, gmail_account,
            status, answer):
        """The reader and this check meet in the stored bounce: the reader has
        to write down the code (docs/features/reply-and-bounce-reading.md)."""
        notice = {"recipient": "lead0@co0.com", "recipients": ["lead0@co0.com"],
                  "action": "failed", "status": status}
        ours = self._message(db_session, enrolled, verified_leads[0])
        verified_leads[0].email = "moved@co0.com"      # the notice is about the twin
        twin.email = "lead0@co0.com"
        db_session.commit()
        assert tasks.route_inbound_impl(db_session, InboundMessage(
            from_address="mailer-daemon@mx.example.com", to_address=None, body="",
            subject="Undeliverable", thread_ref=None, provider_message_id="n1", received_at=NOW,
            raw={"bounce": notice}), gmail_account) == "bounce"
        verified_leads[0].email = "lead0@co0.com"
        db_session.commit()
        assert _go(db_session, ours, fake_channel) == answer

    def test_a_check_that_cannot_run_sends_nothing(self, db_session, enrolled, fake_channel,
                                                   monkeypatch):
        def broken(*_a, **_k):
            raise RuntimeError("lookup down")

        monkeypatch.setattr(engine, "bounced_before", broken, raising=False)
        message = _queue(db_session, enrolled)[0]
        assert _go(db_session, message, fake_channel) == "deferred_bounce_check_unavailable"
        assert fake_channel.sent == [] and _why(message) == "check_unavailable"


# --------------------------------------------------------------------------
# A database that drops
# --------------------------------------------------------------------------


class Database:
    """Drops the connection once, the way psycopg2 and SQLAlchemy behave: the
    statement fails, and everything after it fails too until rollback()."""

    def __init__(self, session, monkeypatch):
        self.broken = False
        self._rollback = session.rollback
        for name in ("commit", "execute", "flush"):
            monkeypatch.setattr(session, name, self._guarded(getattr(session, name)))
        monkeypatch.setattr(session, "rollback", self._recover)

    def _guarded(self, call):
        def guarded(*args, **kwargs):
            if self.broken:
                raise PendingRollbackError("Can't reconnect until invalid transaction is "
                                           "rolled back.")
            return call(*args, **kwargs)
        return guarded

    def _recover(self):
        self.broken = False
        self._rollback()

    def drop(self):
        self.broken = True
        return OperationalError("SELECT 1", {}, Exception("SSL SYSCALL error: EOF detected"))


class TestDroppedConnection:
    def test_before_the_hand_over_it_is_queued_again(self, db_session, enrolled, fake_channel,
                                                     monkeypatch):
        """Live: the handler's own commit raised PendingRollbackError and the
        email stayed in `sending` for ever."""
        database = Database(db_session, monkeypatch)
        real = tasks._render_email_outbound

        def drops(*args, **kwargs):
            real(*args, **kwargs)
            raise database.drop()

        monkeypatch.setattr(tasks, "_render_email_outbound", drops)
        message = _queue(db_session, enrolled)[0]
        with pytest.raises(OperationalError):
            _go(db_session, message, fake_channel)
        db_session.expire_all()
        assert message.status is m.MessageStatus.SCHEDULED and _due(message) == NOW + HOUR
        assert fake_channel.sent == [] and _why(message) == "send_retry"

    def test_after_the_send_it_is_still_recorded_as_sent(self, db_session, enrolled,
                                                         fake_channel, monkeypatch):
        database = Database(db_session, monkeypatch)
        real = fake_channel.send

        def drops(outbound):
            result = real(outbound)
            database.drop()
            return result

        monkeypatch.setattr(fake_channel, "send", drops)
        message = _queue(db_session, enrolled)[0]
        assert _go(db_session, message, fake_channel) == "sent"
        db_session.expire_all()
        assert message.status is m.MessageStatus.SENT and message.provider_message_id == "pm1"
        assert len(fake_channel.sent) == 1
        outcomes = db_session.execute(select(m.Outcome.event).where(
            m.Outcome.message_id == message.id)).scalars().all()
        assert outcomes == [m.OutcomeEvent.SENT], "recorded once"
        steps = sorted(x.step_no for x in _queue(db_session, enrolled)
                       if x.lead_id == message.lead_id)
        assert steps == [1, 2], "and the sequence went on"


class TestNoBlindResend:
    def test_an_error_after_the_hand_over_is_never_sent_again(self, db_session, enrolled,
                                                              fake_channel, monkeypatch):
        real = fake_channel.send

        def breaks(outbound):
            real(outbound)
            raise RuntimeError("connection reset by peer")

        monkeypatch.setattr(fake_channel, "send", breaks)
        message = _queue(db_session, enrolled)[0]
        assert _go(db_session, message, fake_channel) == "failed_permanent"
        assert message.status is m.MessageStatus.FAILED and _why(message) == "send_unconfirmed"
        assert _go(db_session, message, fake_channel, now=NOW + timedelta(days=3)) \
            == "skipped_failed"
        assert str(message.id) not in _dispatched(db_session, NOW + timedelta(days=3))
        assert len(fake_channel.sent) == 1

    def test_a_service_that_was_never_reached_is_tried_again(self, db_session, enrolled,
                                                             fake_channel, monkeypatch):
        import httpx

        def unreachable(_outbound):
            raise httpx.ConnectError("no route to host")

        monkeypatch.setattr(fake_channel, "send", unreachable)
        message = _queue(db_session, enrolled)[0]
        with pytest.raises(httpx.ConnectError):
            _go(db_session, message, fake_channel)
        db_session.refresh(message)
        assert message.status is m.MessageStatus.SCHEDULED and _due(message) == NOW + HOUR
