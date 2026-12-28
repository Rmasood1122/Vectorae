"""What the Doctor says about mail that is stuck, unread or sent by mistake,
and the one notice a day about an overdue queue.

Spec: docs/features/doctor-mail-health.md. Offline and deterministic (R-G6).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import fakeredis
import pytest

from app.core import redis_client
from app.core.crypto import encrypt
from app.db import models as m
from app.services import doctor, mailbox_unreadable, ms365_inbox, queue_overdue, smtp_inbox
from app.workers.celery_app import celery_app
from tests.test_doctor_pipeline_health import FINDING_KEYS, _strategy, _user

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def store(monkeypatch):
    fake = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(redis_client, "get_sync_redis", lambda: fake)
    monkeypatch.setattr(mailbox_unreadable, "_local", {})
    monkeypatch.setattr(queue_overdue, "_local", {})
    return fake


def _campaign(db, email="owner@example.com", *, name="Roofers", state="active", waiting=(-300,),
              enrollment=m.EnrollmentStatus.ACTIVE):
    """One campaign with an email due `waiting` minutes from NOW for each entry."""
    user = db.query(m.User).filter_by(email=email).one_or_none() or _user(db, email)
    strategy = _strategy(db, user)
    strategy.campaign_state = state
    seq = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL, name=name,
                     status=m.SequenceStatus.ACTIVE)
    db.add(seq)
    db.flush()
    db.add(m.SequenceStep(sequence_id=seq.id, step_no=1, template="t", delay_days=0))
    for minutes in waiting:
        lead = m.Lead(strategy_id=strategy.id, source="dataset", full_name="Sam Sample",
                      company="Co", email=f"{uuid.uuid4().hex[:8]}@example.com",
                      status=m.LeadStatus.CONTACTED)
        db.add(lead)
        db.flush()
        db.add(m.SequenceEnrollment(sequence_id=seq.id, lead_id=lead.id, planned_steps=1,
                                    status=enrollment))
        db.add(m.Message(sequence_id=seq.id, lead_id=lead.id, step_no=1, template="t",
                         channel=m.ChannelType.EMAIL, status=m.MessageStatus.SCHEDULED,
                         scheduled_at=NOW + timedelta(minutes=minutes)))
    db.commit()
    return user, strategy, seq


def _found(db, user, code):
    findings = doctor.examine_account(db, user.id, now=NOW)["findings"]
    assert all(set(f) == FINDING_KEYS for f in findings)
    return [f for f in findings if f["code"] == code]


class TestOverdueQueue:
    def test_the_doctor_says_how_many_and_how_old(self, db_session):
        user, strategy, _seq = _campaign(db_session, waiting=(-26 * 60, -300, -5, 600))
        found, = _found(db_session, user, "queue_overdue")
        assert found["count"] == 2                       # five minutes late is not overdue
        assert "2026-12-27 10:00 UTC" in found["detail"]
        assert found["strategy_id"] == str(strategy.id)

    @pytest.mark.parametrize("state", ["paused_manual", "paused_bounce_rate"])
    def test_a_paused_campaign_is_not_overdue(self, db_session, queued_jobs, state):
        user, *_ = _campaign(db_session, state=state)
        assert _found(db_session, user, "queue_overdue") == []
        assert queue_overdue.tell_owners(db_session, now=NOW) == 0

    def test_each_owner_is_told_once_a_day(self, db_session, queued_jobs):
        first, *_ = _campaign(db_session, waiting=(-300, -200))
        _campaign(db_session, waiting=(-26 * 60,))       # the same owner's second campaign
        second, *_ = _campaign(db_session, "other@example.com")
        _campaign(db_session, "fine@example.com", waiting=(600, -5))
        for hours in range(24):
            queue_overdue.tell_owners(db_session, now=NOW + timedelta(hours=hours))
        told = [(who, kw) for who, event, kw in queued_jobs["events"]
                if event == "deliverability_warning"]
        ours = [kw for who, kw in told if who == str(first.id)]
        assert len(ours) == 1 and "3 emails" in ours[0]["body"]
        assert "2026-12-27 10:00 UTC" in ours[0]["body"]
        assert [who for who, _kw in told].count(str(second.id)) == 1
        assert ours[0]["webhook_payload"] is None

    def test_a_day_later_the_owner_hears_again(self, db_session, queued_jobs, store):
        user, *_ = _campaign(db_session)
        assert queue_overdue.tell_owners(db_session, now=NOW) == 1
        ttl = store.ttl(f"{queue_overdue.KEY}:{user.id}")
        assert 23 * 3600 < ttl <= 24 * 3600
        store.flushall()                                 # the day has passed
        assert queue_overdue.tell_owners(db_session, now=NOW + timedelta(days=1)) == 1

    def test_without_redis_it_is_still_once_a_day(self, db_session, queued_jobs, monkeypatch):
        def down():
            raise ConnectionError("redis is down")
        monkeypatch.setattr(redis_client, "get_sync_redis", down)
        _campaign(db_session)
        told = [queue_overdue.tell_owners(db_session, now=NOW + timedelta(hours=h))
                for h in (0, 1, 23, 25)]
        assert told == [1, 0, 0, 1]

    def test_the_job_is_scheduled_and_registered(self):
        entry = celery_app.conf.beat_schedule["queue-overdue-notices"]
        import app.workers.health_tasks  # noqa: F401, PLC0415

        assert entry["task"] in celery_app.tasks


class TestMailboxNotRead:
    def _smtp(self, db, user, error, **extra):
        row = m.CustomSmtpAccount(
            user_id=user.id, email_address="box@example.com", smtp_host="smtp.example.com",
            smtp_port=587, smtp_username="box@example.com", is_active=True,
            smtp_password_ciphertext=encrypt("synthetic"), imap_last_error=error, **extra)
        db.add(row)
        db.commit()
        return row

    def test_a_refused_login_is_reported_with_the_repair(self, db_session):
        user = _user(db_session, "owner@example.com")
        self._smtp(db_session, user, smtp_inbox.ERROR_LOGIN)
        found, = _found(db_session, user, "mailbox_unreadable")
        assert "box@example.com" in found["title"]
        assert "Replies and stop requests here are being missed" in found["title"]
        assert "IMAP" in found["fix"] and found["link"].startswith("/settings")
        assert found["severity"] == doctor.CRITICAL

    def test_one_finding_for_each_mailbox(self, db_session):
        user = _user(db_session, "owner@example.com")
        self._smtp(db_session, user, smtp_inbox.ERROR_LOGIN)
        db_session.add(m.Microsoft365Account(
            user_id=user.id, email_address="ms@example.com", token_ciphertext=encrypt("{}"),
            scopes="https://graph.microsoft.com/Mail.Send"))
        gmail = m.GmailAccount(user_id=user.id, email_address="g@example.com",
                               token_ciphertext=encrypt("{}"), scopes="")
        db_session.add(gmail)
        db_session.commit()
        mailbox_unreadable.failed("gmail", gmail, mailbox_unreadable.GMAIL_REFUSED)
        titles = " ".join(f["title"] for f in _found(db_session, user, "mailbox_unreadable"))
        assert all(a in titles for a in ("box@example.com", "ms@example.com", "g@example.com"))
        mailbox_unreadable.recovered("gmail", gmail.id)
        titles = " ".join(f["title"] for f in _found(db_session, user, "mailbox_unreadable"))
        assert "g@example.com" not in titles

    def test_a_mailbox_that_reads_is_not_reported(self, db_session):
        user = _user(db_session, "owner@example.com")
        self._smtp(db_session, user, None)
        assert _found(db_session, user, "mailbox_unreadable") == []

    def test_a_mailbox_that_is_switched_off_or_removed_is_not_reported(self, db_session):
        user = _user(db_session, "owner@example.com")
        self._smtp(db_session, user, smtp_inbox.ERROR_LOGIN, removed_at=NOW)
        off = self._smtp(db_session, user, smtp_inbox.ERROR_LOGIN)
        off.is_active = False
        db_session.commit()
        assert _found(db_session, user, "mailbox_unreadable") == []

    def test_one_missed_read_is_not_an_outage(self, db_session):
        user = _user(db_session, "owner@example.com")
        row = self._smtp(db_session, user, smtp_inbox.ERROR_CONNECT)
        mailbox_unreadable.failed("smtp", row, smtp_inbox.ERROR_CONNECT)
        assert _found(db_session, user, "mailbox_unreadable") == []
        for _ in range(mailbox_unreadable.PATIENCE):
            mailbox_unreadable.failed("smtp", row, smtp_inbox.ERROR_CONNECT)
        assert len(_found(db_session, user, "mailbox_unreadable")) == 1

    def test_another_accounts_mailbox_is_never_shown(self, db_session):
        user = _user(db_session, "owner@example.com")
        self._smtp(db_session, _user(db_session, "other@example.com"), smtp_inbox.ERROR_LOGIN)
        assert _found(db_session, user, "mailbox_unreadable") == []


class TestBounceRateAfterResume:
    def _sent(self, db, *, sent, bounced, state="active"):
        user, strategy, seq = _campaign(db, state=state, waiting=())
        for i in range(sent):
            lead = m.Lead(strategy_id=strategy.id, source="dataset", full_name="Sam Sample",
                          email=f"s{i}@example.com", status=m.LeadStatus.CONTACTED)
            db.add(lead)
            db.flush()
            back = i < bounced
            message = m.Message(
                sequence_id=seq.id, lead_id=lead.id, step_no=1, template="t",
                channel=m.ChannelType.EMAIL, sent_at=NOW - timedelta(days=2),
                status=m.MessageStatus.BOUNCED if back else m.MessageStatus.SENT)
            db.add(message)
            db.flush()
            if back:
                db.add(m.Outcome(lead_id=lead.id, message_id=message.id, channel="email",
                                 event=m.OutcomeEvent.BOUNCED))
        db.commit()
        return user, strategy

    def test_a_running_campaign_over_the_limit_is_reported(self, db_session):
        user, strategy = self._sent(db_session, sent=60, bounced=5)
        found, = _found(db_session, user, "bounce_rate_over_limit")
        assert found["strategy_id"] == str(strategy.id)
        assert "8.3%" in found["title"] and "3.0%" in found["title"]
        assert "5 of 60" in found["detail"]

    @pytest.mark.parametrize("sent,bounced,state", [
        (60, 1, "active"),                     # under the limit
        (9, 5, "active"),                      # too few to judge, as the monitor says
        (60, 5, "paused_bounce_rate"),         # already paused: another finding
    ])
    def test_these_are_not(self, db_session, sent, bounced, state):
        user, _strategy = self._sent(db_session, sent=sent, bounced=bounced, state=state)
        assert _found(db_session, user, "bounce_rate_over_limit") == []


class TestSequenceNamedLikeATest:
    @pytest.mark.parametrize("name", [
        "Test", "test 2", "TEST sequence", "Demo", "diagnostic test", "Dummy campaign #3",
        "email testing"])
    def test_a_test_name_with_people_in_it_is_a_warning(self, db_session, name):
        user, strategy, _seq = _campaign(db_session, name=name, waiting=(600, 700))
        found, = _found(db_session, user, "sequence_named_test")
        assert (found["severity"], found["count"]) == (doctor.WARNING, 2)
        assert name in found["title"] and found["strategy_id"] == str(strategy.id)

    @pytest.mark.parametrize("name", [
        "Free backflow test offer", "Demo request follow-up", "Testing labs in Texas",
        "Roofers", "2026", "Contest winners"])
    def test_a_name_that_only_contains_the_word_is_not(self, db_session, name):
        user, *_ = _campaign(db_session, name=name, waiting=(600,))
        assert _found(db_session, user, "sequence_named_test") == []

    def test_nobody_enrolled_or_stopped_is_not_worth_a_warning(self, db_session):
        user, *_ = _campaign(db_session, name="Test", waiting=())
        _campaign(db_session, name="Test", waiting=(600,),
                  enrollment=m.EnrollmentStatus.STOPPED)
        _u, _s, seq = _campaign(db_session, name="Test", waiting=(600,))
        seq.status = m.SequenceStatus.PAUSED
        db_session.commit()
        assert _found(db_session, user, "sequence_named_test") == []


def test_a_microsoft_mailbox_that_may_not_be_read_says_how_to_allow_it(db_session):
    user = _user(db_session, "owner@example.com")
    db_session.add(m.Microsoft365Account(
        user_id=user.id, email_address="ms@example.com", token_ciphertext=encrypt("{}"),
        scopes="https://graph.microsoft.com/Mail.Send"))
    db_session.commit()
    found, = _found(db_session, user, "mailbox_unreadable")
    assert "Reconnect next to Microsoft 365" in found["fix"]
    assert ms365_inbox.ERROR_NO_CONSENT not in found["title"]      # plain words, not the code
