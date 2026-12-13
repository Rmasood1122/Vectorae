"""An account with NO sender at all defers its mail, with the reason on the row.

Before: `_account_for_strategy` raised a bare RuntimeError, only
`SenderPoolUnavailable` was caught, so the task rolled back and retried three
times, the message stayed SCHEDULED with `error` NULL, and every sweep did it
again -- for ever, and nothing anywhere said why.

Now (docs/features/sender-account-priority.md, the 2026-11-24 rule): deferred,
never failed, never dropped. `message.error` carries a stable prefix
(`send_holds.NO_SENDER_PREFIX`), the message stays SCHEDULED at a later time,
and the send returns instead of raising, so Celery does not retry.

Also here: the daily-cap deferral used to move a message to tomorrow with no
explanation; it now writes `send_holds.DAILY_CAP_PREFIX` + why.

Driven through the real send path; offline (R-G6); synthetic data (R-S5).
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.db import models as m
from app.services import send_holds
from app.services import sequence_engine as engine
from tests.conftest import NOW


def _smtp(db, strategy, name="one", **kwargs):
    from app.core.crypto import encrypt

    product = db.get(m.Product, strategy.product_id)
    address = f"{name}@mail.example.com"
    account = m.CustomSmtpAccount(
        user_id=product.user_id, email_address=address, smtp_port=587,
        smtp_username=address,
        **{"smtp_password_ciphertext": encrypt("not-a-real-password"),
           "smtp_host": "smtp.example.com", "daily_limit": 25, "is_active": True,
           **kwargs})
    db.add(account)
    db.commit()
    return account


def _enroll(db, sequence):
    engine.enroll_leads(db, sequence, now=NOW)
    return (db.query(m.Message).filter_by(status=m.MessageStatus.SCHEDULED, step_no=1)
            .order_by(m.Message.created_at, m.Message.id).all())


def _utc(value):
    return value if value.tzinfo else value.replace(tzinfo=NOW.tzinfo)


@pytest.fixture()
def wired(monkeypatch, fake_channel):
    from app.workers import outreach_tasks

    monkeypatch.setattr(outreach_tasks, "_get_channel", lambda s, a: fake_channel)
    return outreach_tasks


class TestNoSenderAtAll:
    def test_it_is_deferred_with_the_reason_on_the_row(
            self, db_session, fake_claude, wired, fake_channel, email_sequence,
            verified_leads):
        msg = _enroll(db_session, email_sequence)[0]

        out = wired.send_message_impl(db_session, msg.id, now=NOW)

        assert out == "deferred_no_sender"
        db_session.refresh(msg)
        assert msg.status is m.MessageStatus.SCHEDULED, "never failed, never dropped"
        assert (msg.error or "").startswith(send_holds.NO_SENDER_PREFIX)
        assert "SMTP" in msg.error and "Gmail" in msg.error, "the row must name the remedy"
        assert _utc(msg.scheduled_at) > NOW, "it must not be re-dispatched on the next sweep"
        assert fake_channel.sent == []

    def test_nothing_was_rendered_and_no_model_was_called(
            self, db_session, fake_claude, wired, email_sequence, verified_leads):
        msg = _enroll(db_session, email_sequence)[0]
        before = len(fake_claude.personalization_calls)

        wired.send_message_impl(db_session, msg.id, now=NOW)

        assert len(fake_claude.personalization_calls) == before
        assert msg.body is None and msg.sender_ref is None

    def test_a_second_sweep_does_not_raise_and_does_not_redispatch_it(
            self, db_session, fake_claude, wired, email_sequence, verified_leads):
        msg = _enroll(db_session, email_sequence)[0]
        wired.send_message_impl(db_session, msg.id, now=NOW)

        # The beat's next sweep, a minute later: the deferred row is not due.
        sent_to_queue: list = []
        due = wired.dispatch_due_messages_impl(
            db_session, now=NOW + timedelta(minutes=1),
            enqueue=lambda mid, countdown: sent_to_queue.append(mid))
        assert str(msg.id) not in due and str(msg.id) not in sent_to_queue
        assert len(due) == 2, "the two messages that were not deferred are still due"

        # And when it IS due again with still no sender: deferred again, no raise.
        db_session.refresh(msg)
        again = _utc(msg.scheduled_at)
        assert wired.send_message_impl(db_session, msg.id, now=again) == "deferred_no_sender"
        db_session.refresh(msg)
        assert msg.status is m.MessageStatus.SCHEDULED
        assert _utc(msg.scheduled_at) > again

    def test_the_celery_task_returns_instead_of_retrying(
            self, db_session, fake_claude, wired, email_sequence, verified_leads,
            monkeypatch):
        """The old path: exception -> rollback -> self.retry three times."""
        msg = _enroll(db_session, email_sequence)[0]
        monkeypatch.setattr(wired, "SessionLocal", lambda: db_session)
        monkeypatch.setattr(wired, "_now", lambda: NOW)      # no wall clock (R-G6)
        monkeypatch.setattr(db_session, "close", lambda: None)
        retried: list = []
        monkeypatch.setattr(wired.send_message, "retry",
                            lambda *a, **k: retried.append(k) or RuntimeError("retry"))

        out = wired.send_message.run(str(msg.id))

        assert out == "deferred_no_sender"
        assert retried == [], "a missing sender burned a Celery retry"

    def test_only_switched_off_smtp_mailboxes_is_also_no_sender(
            self, db_session, fake_claude, wired, email_sequence, verified_leads,
            verified_strategy):
        """An inactive mailbox is not a sender (custom_smtp_service.list_accounts)."""
        _smtp(db_session, verified_strategy, is_active=False)
        msg = _enroll(db_session, email_sequence)[0]
        assert wired.send_message_impl(db_session, msg.id, now=NOW) == "deferred_no_sender"

    def test_it_sends_once_a_mailbox_is_connected_and_the_reason_is_cleared(
            self, db_session, fake_claude, wired, fake_channel, email_sequence,
            verified_leads, verified_strategy):
        msg = _enroll(db_session, email_sequence)[0]
        wired.send_message_impl(db_session, msg.id, now=NOW)
        db_session.refresh(msg)
        later = _utc(msg.scheduled_at)

        _smtp(db_session, verified_strategy)
        assert wired.send_message_impl(db_session, msg.id, now=later) == "sent"

        assert len(fake_channel.sent) == 1
        assert msg.error is None, "the stale no-sender reason stayed on a sent row"

    def test_the_account_lookup_still_raises_for_other_callers(
            self, db_session, fake_claude, wired, email_sequence, verified_leads,
            verified_strategy):
        """Unchanged contract: `_account_for_strategy` raises a RuntimeError
        naming the fix. The send path is what stopped letting it escape."""
        with pytest.raises(RuntimeError, match="no sending account"):
            wired._account_for_strategy(db_session, verified_strategy)
        with pytest.raises(send_holds.NoSenderAccount):
            wired._account_for_strategy(db_session, verified_strategy)

    def test_a_pool_that_cannot_send_now_is_still_the_pool_deferral(
            self, db_session, fake_claude, wired, email_sequence, verified_leads,
            verified_strategy, gmail_account):
        """Control: the existing deferral keeps its own result, prefix and
        timing -- this change added a case, it did not fold two into one."""
        _smtp(db_session, verified_strategy, daily_limit=0)
        msg = _enroll(db_session, email_sequence)[0]
        assert wired.send_message_impl(db_session, msg.id, now=NOW) == "deferred_cap"
        assert (msg.error or "").startswith("sending deferred: ")


class TestTheDailyCapDeferralSaysWhy:
    def test_a_cap_deferral_writes_a_reason_with_a_stable_prefix(
            self, db_session, enrolled, wired, monkeypatch):
        msg = (db_session.query(m.Message).filter_by(status=m.MessageStatus.SCHEDULED)
               .order_by(m.Message.created_at, m.Message.id).first())
        before = _utc(msg.scheduled_at)
        monkeypatch.setattr(engine, "allowance_left", lambda *a, **k: 0)

        assert wired.send_message_impl(db_session, msg.id, now=NOW) == "deferred_cap"

        db_session.refresh(msg)
        assert msg.status is m.MessageStatus.SCHEDULED
        assert (msg.error or "").startswith(send_holds.DAILY_CAP_PREFIX)
        assert _utc(msg.scheduled_at) > before

    def test_when_it_moves_is_unchanged(self, db_session, enrolled, wired, monkeypatch):
        """Only a reason was added: the slot is still the next day's window."""
        msg = (db_session.query(m.Message).filter_by(status=m.MessageStatus.SCHEDULED)
               .order_by(m.Message.created_at, m.Message.id).first())
        monkeypatch.setattr(engine, "allowance_left", lambda *a, **k: 0)
        wired.send_message_impl(db_session, msg.id, now=NOW)
        db_session.refresh(msg)
        moved = _utc(msg.scheduled_at)
        assert moved.date() == (NOW + timedelta(days=1)).date()

    def test_the_reason_is_cleared_when_the_message_goes_out(
            self, db_session, enrolled, wired, fake_channel, monkeypatch):
        msg = (db_session.query(m.Message).filter_by(status=m.MessageStatus.SCHEDULED)
               .order_by(m.Message.created_at, m.Message.id).first())
        real = engine.allowance_left
        monkeypatch.setattr(engine, "allowance_left", lambda *a, **k: 0)
        wired.send_message_impl(db_session, msg.id, now=NOW)
        db_session.refresh(msg)
        later = _utc(msg.scheduled_at)

        monkeypatch.setattr(engine, "allowance_left", real)
        assert wired.send_message_impl(db_session, msg.id, now=later) == "sent"
        assert msg.error is None


class TestThePrefixesAreRegistered:
    def test_the_send_path_clears_every_sender_deferral(self):
        from app.workers import outreach_tasks

        # SENDER_AUTH_PREFIX joined this set on 2026-12-12 (GAP-DELIV-01): a
        # message held because the mailbox's domain does not authorise the
        # channel is a sender deferral like the other two, so the send path
        # must clear its reason once it no longer applies. The requirement did
        # not loosen -- the set gained a third member and the subset assertion
        # below still proves every member is cleared.
        assert set(send_holds.SENDER_DEFERRAL_PREFIXES) == {
            send_holds.NO_SENDER_PREFIX, send_holds.DAILY_CAP_PREFIX,
            send_holds.SENDER_AUTH_PREFIX}
        assert set(send_holds.SENDER_DEFERRAL_PREFIXES) < set(outreach_tasks._SENDER_DEFERRALS)
        assert outreach_tasks._POOL_DEFERRED in outreach_tasks._SENDER_DEFERRALS

    def test_they_do_not_collide_with_any_other_marker(self):
        """A deferral must never read as a guard hold, a transient SMTP
        failure (M-72 ranks mailboxes on those) or a daily-approval hold."""
        from app.services.custom_smtp_service import SEND_FAILED_PREFIX

        others = send_holds.HOLD_PREFIXES + (send_holds.DAILY_APPROVAL_PREFIX,
                                             SEND_FAILED_PREFIX, "sending deferred: ")
        for prefix in send_holds.SENDER_DEFERRAL_PREFIXES:
            for other in others:
                assert not prefix.startswith(other) and not other.startswith(prefix)
            assert send_holds.hold_of(m.MessageStatus.SCHEDULED, f"{prefix}x") is None
