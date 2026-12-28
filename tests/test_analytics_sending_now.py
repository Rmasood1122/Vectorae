"""GET /analytics/sending-now -- which campaign is sending mail right now.

Every state is produced from seeded facts the send path itself reads
(app/workers/outreach_tasks.py, app/services/daily_send_approval.py): the
campaign state, message status / scheduled_at / sent_at / error, the
enrollment and sequence status, and today's approval row. Timestamps are
pinned (M-69, M-102). Spec: docs/features/analytics-overview.md.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.config import settings
from app.db import models as m
from app.services import analytics_overview, daily_send_approval
from tests.conftest import auth_headers
from tests.test_analytics_overview import (
    CHICAGO,
    _account,
    _campaign,
    _enroll,
    _lead,
    _message,
    _sequence,
    _statements,
)

# 18:10 UTC: six minutes after the :04 dispatch sweep. 12:10 in Chicago.
NOW = datetime(2026, 12, 2, 18, 10, tzinfo=timezone.utc)
SCHEDULED = m.MessageStatus.SCHEDULED


def _now(db, user, **kwargs):
    kwargs.setdefault("now", NOW)
    return analytics_overview.sending_now(db, user, **kwargs)


def _row(body: dict, strategy) -> dict:
    return next(c for c in body["campaigns"] if c["strategy_id"] == str(strategy.id))


@pytest.fixture()
def owner(db_session):
    return _account(db_session, "owner@leadpilot.dev", tz=CHICAGO)


@pytest.fixture()
def other(db_session):
    return _account(db_session, "other@leadpilot.dev")


@pytest.fixture()
def approval_on(monkeypatch):
    """The daily approval gate, ON as in production (conftest turns it off
    for every suite that does not test it)."""
    monkeypatch.setattr(daily_send_approval, "enabled", lambda db: True)


def _queued(db, strategy, *, when, n=1, channel=m.ChannelType.EMAIL, error=None,
            enrollment=m.EnrollmentStatus.ACTIVE, sequence=m.SequenceStatus.ACTIVE):
    seq = _sequence(db, strategy, channel=channel, status=sequence)
    for _ in range(n):
        lead = _lead(db, strategy)
        _enroll(db, seq, lead, status=enrollment)
        _message(db, seq, lead, status=SCHEDULED, scheduled_at=when, error=error)
    db.commit()
    return seq


def _sent(db, strategy, *, when, n=1, status=m.MessageStatus.SENT):
    seq = _sequence(db, strategy)
    for _ in range(n):
        lead = _lead(db, strategy)
        _enroll(db, seq, lead)
        _message(db, seq, lead, status=status, sent_at=when)
    db.commit()
    return seq


def _approve(db, user, *, channels, status="approved", until=None):
    row = m.DailySendApproval(
        user_id=user.id, local_date=NOW.date(), timezone=CHICAGO, status=status,
        channels_json=channels, decided_at=NOW - timedelta(hours=2),
        valid_until=until or NOW + timedelta(hours=6))
    db.add(row)
    db.commit()
    return row


# --------------------------------------------------------------------------
# States
# --------------------------------------------------------------------------


class TestStates:
    def test_idle_nothing_scheduled_nothing_sent(self, db_session, owner):
        s = _campaign(db_session, owner, "Idle")
        row = _row(_now(db_session, owner), s)
        assert row["state"] == "idle"
        assert row["last_sent_at"] is None
        assert row["next_send_at"] is None
        assert (row["sent_today"], row["due_now"], row["queued_next_sweep"],
                row["waiting_for_approval"]) == (0, 0, 0, 0)

    def test_sending_a_message_left_within_the_sweep_interval(self, db_session, owner):
        s = _campaign(db_session, owner, "Sending")
        _sent(db_session, s, when=NOW - timedelta(minutes=5), n=2)
        row = _row(_now(db_session, owner), s)
        assert row["state"] == "sending"
        assert row["sent_recently"] == 2
        assert row["last_sent_at"] == (NOW - timedelta(minutes=5)).isoformat()

    def test_a_send_older_than_the_sweep_interval_is_not_sending(self, db_session, owner):
        s = _campaign(db_session, owner, "Earlier")
        _sent(db_session, s, when=NOW - timedelta(minutes=settings.beat_sweep_minutes + 1))
        row = _row(_now(db_session, owner), s)
        assert row["state"] == "idle"
        assert row["sent_recently"] == 0
        assert row["last_sent_at"] is not None

    def test_the_sweep_interval_is_read_from_settings(self, db_session, owner, monkeypatch):
        s = _campaign(db_session, owner, "Sweep")
        _sent(db_session, s, when=NOW - timedelta(minutes=8))
        assert _row(_now(db_session, owner), s)["state"] == "sending"
        monkeypatch.setattr(settings, "beat_sweep_minutes", 5)
        body = _now(db_session, owner)
        assert body["sweep_minutes"] == 5
        assert _row(body, s)["state"] == "idle"

    def test_queued_due_now(self, db_session, owner):
        s = _campaign(db_session, owner, "Due")
        _queued(db_session, s, when=NOW - timedelta(minutes=1), n=3)
        row = _row(_now(db_session, owner), s)
        assert row["state"] == "queued"
        assert row["due_now"] == 3
        assert row["queued_next_sweep"] == 3
        # Changed 2026-12-28 (ROOT_CAUSES finding 19): it was the time that had
        # passed. This account has no mailbox, so nothing goes out next.
        assert row["next_send_at"] is None
        assert row["next_send_reason"]["code"] == "no_mailbox"

    def test_queued_due_before_the_next_sweep(self, db_session, owner):
        """18:10 -> the next dispatch sweep is 18:34. A message scheduled for
        18:30 is picked up by it; one for 18:40 is not."""
        s = _campaign(db_session, owner, "Soon")
        _queued(db_session, s, when=NOW + timedelta(minutes=20))
        _queued(db_session, s, when=NOW + timedelta(minutes=30))
        body = _now(db_session, owner)
        row = _row(body, s)
        assert body["next_sweep_at"] == "2026-12-02T18:34:00+00:00"
        assert row["state"] == "queued"
        assert row["due_now"] == 0
        assert row["queued_next_sweep"] == 1

    def test_scheduled_later_than_the_next_sweep(self, db_session, owner):
        s = _campaign(db_session, owner, "Tomorrow")
        _queued(db_session, s, when=NOW + timedelta(days=1), n=2)
        row = _row(_now(db_session, owner), s)
        assert row["state"] == "scheduled"
        assert row["queued_next_sweep"] == 0
        assert row["next_send_at"] == (NOW + timedelta(days=1)).isoformat()

    @pytest.mark.parametrize("state", ["paused_manual", "paused_bounce_rate", "stopped"])
    def test_paused_whatever_is_queued_or_was_just_sent(self, db_session, owner, state):
        """The send path sends nothing for a campaign whose state is not
        active, so neither a due queue nor a send five minutes ago makes it
        'sending'."""
        s = _campaign(db_session, owner, "Paused", state=state)
        _queued(db_session, s, when=NOW - timedelta(minutes=1), n=2)
        _sent(db_session, s, when=NOW - timedelta(minutes=5))
        row = _row(_now(db_session, owner), s)
        assert row["state"] == "paused"
        assert row["campaign_state"] == state
        # Changed 2026-12-28 (finding 18): still reported, as paused and not as
        # due. The next sending round will not try them.
        assert (row["due_now"], row["paused"]) == (0, 2)
        assert row["next_send_at"] is None and row["next_send_reason"]["title"]

    def test_sending_wins_over_queued(self, db_session, owner):
        s = _campaign(db_session, owner, "Both")
        _sent(db_session, s, when=NOW - timedelta(minutes=2))
        _queued(db_session, s, when=NOW - timedelta(minutes=1))
        assert _row(_now(db_session, owner), s)["state"] == "sending"


class TestApproval:
    def test_gate_off_due_messages_are_queued(self, db_session, owner):
        s = _campaign(db_session, owner, "Off")
        _queued(db_session, s, when=NOW - timedelta(minutes=1))
        body = _now(db_session, owner)
        assert body["approval"] == {"required": False, "status": "not_required",
                                    "approved_channels": []}
        assert _row(body, s)["state"] == "queued"

    def test_due_with_no_decision_today_waits_for_approval(self, db_session, owner,
                                                           approval_on):
        s = _campaign(db_session, owner, "Waiting")
        _queued(db_session, s, when=NOW - timedelta(minutes=1), n=4)
        body = _now(db_session, owner)
        row = _row(body, s)
        assert body["approval"]["required"] is True
        assert body["approval"]["status"] == "pending"
        assert row["state"] == "waiting_for_approval"
        assert row["waiting_for_approval"] == 4
        assert row["queued_next_sweep"] == 0

    def test_approved_for_the_channel_is_queued(self, db_session, owner, approval_on):
        s = _campaign(db_session, owner, "Approved")
        _queued(db_session, s, when=NOW - timedelta(minutes=1), n=2)
        _approve(db_session, owner, channels=["email"])
        body = _now(db_session, owner)
        assert body["approval"]["status"] == "approved"
        assert body["approval"]["approved_channels"] == ["email"]
        row = _row(body, s)
        assert row["state"] == "queued"
        assert row["waiting_for_approval"] == 0

    def test_approved_for_another_channel_only_still_waits(self, db_session, owner,
                                                           approval_on):
        s = _campaign(db_session, owner, "WhatsApp only")
        _queued(db_session, s, when=NOW - timedelta(minutes=1))
        _approve(db_session, owner, channels=["whatsapp"])
        assert _row(_now(db_session, owner), s)["state"] == "waiting_for_approval"

    def test_declined_waits(self, db_session, owner, approval_on):
        s = _campaign(db_session, owner, "Declined")
        _queued(db_session, s, when=NOW - timedelta(minutes=1))
        _approve(db_session, owner, channels=[], status="declined")
        body = _now(db_session, owner)
        assert body["approval"]["status"] == "declined"
        assert _row(body, s)["state"] == "waiting_for_approval"

    def test_an_expired_approval_does_not_count(self, db_session, owner, approval_on):
        s = _campaign(db_session, owner, "Expired")
        _queued(db_session, s, when=NOW - timedelta(minutes=1))
        _approve(db_session, owner, channels=["email"], until=NOW - timedelta(minutes=1))
        assert _row(_now(db_session, owner), s)["state"] == "waiting_for_approval"

    def test_a_message_the_send_path_already_parked_waits(self, db_session, owner,
                                                          approval_on):
        """The send path moves a held message to the next local midnight and
        tags its error. It is no longer 'due', and it is still waiting."""
        s = _campaign(db_session, owner, "Parked")
        _queued(db_session, s, when=NOW + timedelta(hours=12), n=3,
                error=daily_send_approval.ERROR_PREFIX + "waiting for today's approval")
        row = _row(_now(db_session, owner), s)
        assert row["state"] == "waiting_for_approval"
        assert row["waiting_for_approval"] == 3
        assert row["due_now"] == 0

    def test_a_message_a_person_approved_is_not_held(self, db_session, owner, approval_on):
        """daily_send_approval.is_automatic: a message approved one by one in
        the send review queue is not gated by the daily approval."""
        s = _campaign(db_session, owner, "Reviewed")
        seq = _queued(db_session, s, when=NOW - timedelta(minutes=1))
        message = db_session.query(m.Message).filter_by(sequence_id=seq.id).one()
        db_session.add(m.SendReview(user_id=owner.id, message_id=message.id,
                                    lead_id=message.lead_id, status="approved"))
        db_session.commit()
        row = _row(_now(db_session, owner), s)
        assert row["state"] == "queued"
        assert row["waiting_for_approval"] == 0


class TestWhatTheSendPathWouldSkip:
    def test_a_stopped_enrollment_is_not_queued(self, db_session, owner):
        s = _campaign(db_session, owner, "Stopped lead")
        _queued(db_session, s, when=NOW - timedelta(minutes=1),
                enrollment=m.EnrollmentStatus.STOPPED)
        row = _row(_now(db_session, owner), s)
        assert row["state"] == "idle"
        assert row["due_now"] == 0

    def test_a_paused_enrollment_is_not_queued(self, db_session, owner):
        s = _campaign(db_session, owner, "Out of office")
        _queued(db_session, s, when=NOW - timedelta(minutes=1),
                enrollment=m.EnrollmentStatus.PAUSED)
        assert _row(_now(db_session, owner), s)["due_now"] == 0

    @pytest.mark.parametrize("status", [m.SequenceStatus.PAUSED, m.SequenceStatus.COMPLETED])
    def test_a_stopped_sequence_is_not_queued(self, db_session, owner, status):
        s = _campaign(db_session, owner, "Ended sequence")
        _queued(db_session, s, when=NOW - timedelta(minutes=1), sequence=status)
        row = _row(_now(db_session, owner), s)
        assert row["state"] == "idle"
        assert row["due_now"] == 0

    def test_a_draft_sequence_still_sends(self, db_session, owner):
        """M-47: Autopilot enrols into a DRAFT sequence; draft is not a stop."""
        s = _campaign(db_session, owner, "Draft")
        _queued(db_session, s, when=NOW - timedelta(minutes=1),
                sequence=m.SequenceStatus.DRAFT)
        assert _row(_now(db_session, owner), s)["state"] == "queued"


class TestNoSender:
    """Queued does not mean "will be sent": the round TRIES the messages. An
    account with no usable email sender is the case where every one is held
    again (the send path's `deferred_no_sender`), so it is said out loud
    instead of promised (docs/features/analytics-overview.md section 3)."""

    def _gmail(self, db, user):
        from app.services import crypto

        db.add(m.GmailAccount(user_id=user.id, email_address="sender@leadpilot.dev",
                              token_ciphertext=crypto.encrypt_json({"refresh_token": "rt"}),
                              token_expires_at=NOW + timedelta(hours=1), scopes="send read"))
        db.commit()

    def _smtp(self, db, user, **fields):
        from app.core.crypto import encrypt

        values = {"user_id": user.id, "email_address": "desk@mail.example.com",
                  "smtp_host": "smtp.example.com", "smtp_port": 587,
                  "smtp_username": "desk@mail.example.com",
                  "smtp_password_ciphertext": encrypt("not-a-real-password"),
                  "daily_limit": 25, "is_active": True}
        values.update(fields)
        db.add(m.CustomSmtpAccount(**values))
        db.commit()

    def test_due_email_with_no_sender_is_queued_and_blocked(self, db_session, owner):
        s = _campaign(db_session, owner, "Outbound")
        _queued(db_session, s, when=NOW - timedelta(minutes=1), n=2)

        body = _now(db_session, owner)

        row = _row(body, s)
        # The state is the fact (the round will pick them up); `blocked` is
        # why none will leave.
        assert row["state"] == "queued" and row["queued_next_sweep"] == 2
        assert row["blocked"] == analytics_overview.BLOCKED_NO_SENDER == "no_sender"
        missing = body["sender_missing"]
        assert missing["code"] == "gmail_not_connected"
        assert missing["title"] == ("Gmail is not connected and there is no custom SMTP "
                                    "mailbox, so nothing can send email.")
        assert "Add a custom SMTP mailbox" in missing["fix"]
        assert missing["link"]

    def test_a_connected_gmail_is_a_sender(self, db_session, owner):
        s = _campaign(db_session, owner, "Outbound")
        _queued(db_session, s, when=NOW - timedelta(minutes=1))
        self._gmail(db_session, owner)

        body = _now(db_session, owner)

        assert _row(body, s)["state"] == "queued" and _row(body, s)["blocked"] is None
        assert body["sender_missing"] is None

    def test_an_active_smtp_mailbox_is_a_sender(self, db_session, owner):
        s = _campaign(db_session, owner, "Outbound")
        _queued(db_session, s, when=NOW - timedelta(minutes=1))
        self._smtp(db_session, owner)

        body = _now(db_session, owner)

        assert _row(body, s)["blocked"] is None and body["sender_missing"] is None

    def test_only_switched_off_mailboxes_are_no_sender(self, db_session, owner):
        s = _campaign(db_session, owner, "Outbound")
        _queued(db_session, s, when=NOW - timedelta(minutes=1))
        self._smtp(db_session, owner, is_active=False)

        body = _now(db_session, owner)

        assert _row(body, s)["blocked"] == "no_sender"
        assert body["sender_missing"]["code"] == "smtp_mailboxes_inactive"

    def test_another_accounts_sender_does_not_count_for_mine(self, db_session, owner,
                                                             other):
        s = _campaign(db_session, owner, "Outbound")
        _queued(db_session, s, when=NOW - timedelta(minutes=1))
        self._gmail(db_session, other)
        self._smtp(db_session, other)

        assert _row(_now(db_session, owner), s)["blocked"] == "no_sender"

    def test_a_campaign_with_nothing_queued_is_not_blocked(self, db_session, owner):
        idle = _campaign(db_session, owner, "Idle")
        later = _campaign(db_session, owner, "Later")
        _queued(db_session, later, when=NOW + timedelta(days=2))

        body = _now(db_session, owner)

        assert _row(body, idle)["blocked"] is None and _row(body, later)["blocked"] is None
        assert body["sender_missing"] is None, "not asked when no email is queued"

    def test_a_non_email_queue_is_not_blocked_by_a_missing_email_sender(
            self, db_session, owner):
        s = _campaign(db_session, owner, "Outbound")
        _queued(db_session, s, when=NOW - timedelta(minutes=1),
                channel=m.ChannelType.LINKEDIN)

        row = _row(_now(db_session, owner), s)

        assert row["state"] == "queued" and row["blocked"] is None

    def test_a_paused_campaign_is_paused_not_blocked(self, db_session, owner):
        s = _campaign(db_session, owner, "Outbound", state="paused_manual")
        _queued(db_session, s, when=NOW - timedelta(minutes=1))

        row = _row(_now(db_session, owner), s)

        assert row["state"] == "paused" and row["blocked"] is None


class TestCounts:
    def test_sent_today_is_the_accounts_local_day(self, db_session, owner):
        """12:10 in Chicago. Local midnight was 06:00 UTC: a send at 05:59 UTC
        was yesterday there, although it is 'today' in UTC."""
        s = _campaign(db_session, owner, "Today")
        _sent(db_session, s, when=datetime(2026, 12, 2, 5, 59, tzinfo=timezone.utc))
        _sent(db_session, s, when=datetime(2026, 12, 2, 6, 1, tzinfo=timezone.utc), n=2)
        _sent(db_session, s, when=datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc),
              status=m.MessageStatus.BOUNCED)
        body = _now(db_session, owner)
        assert body["timezone"] == CHICAGO
        assert _row(body, s)["sent_today"] == 3      # a bounce was sent

    def test_last_sent_looks_back_a_stated_number_of_days(self, db_session, owner):
        s = _campaign(db_session, owner, "Long ago")
        days = analytics_overview.LAST_SENT_LOOKBACK_DAYS
        _sent(db_session, s, when=NOW - timedelta(days=days + 1))
        body = _now(db_session, owner)
        assert body["last_sent_lookback_days"] == days
        assert _row(body, s)["last_sent_at"] is None

    def test_every_campaign_of_the_account_is_listed(self, db_session, owner):
        names = {"One", "Two", "Three"}
        for name in names:
            _campaign(db_session, owner, name)
        body = _now(db_session, owner)
        assert {c["name"] for c in body["campaigns"]} == names
        assert body["total"] == 3

    def test_the_list_is_capped_and_says_so(self, db_session, owner):
        cap = analytics_overview.CAMPAIGN_LIMIT
        for i in range(cap + 2):
            _campaign(db_session, owner, f"C{i}")
        body = _now(db_session, owner)
        assert len(body["campaigns"]) == cap
        assert body["total"] == cap + 2
        assert body["limit"] == cap


class TestTenancyAndRoute:
    def test_another_accounts_campaigns_and_messages_never_appear(self, db_session, owner,
                                                                  other):
        mine = _campaign(db_session, owner, "Mine")
        theirs = _campaign(db_session, other, "Theirs")
        _sent(db_session, theirs, when=NOW - timedelta(minutes=2), n=5)
        _queued(db_session, theirs, when=NOW - timedelta(minutes=1), n=5)
        body = _now(db_session, owner)
        assert [c["name"] for c in body["campaigns"]] == ["Mine"]
        row = _row(body, mine)
        assert row["state"] == "idle"
        assert (row["sent_today"], row["due_now"]) == (0, 0)
        assert _row(_now(db_session, other), theirs)["state"] == "sending"

    def test_another_accounts_approval_does_not_release_mine(self, db_session, owner, other,
                                                             approval_on):
        s = _campaign(db_session, owner, "Mine")
        _queued(db_session, s, when=NOW - timedelta(minutes=1))
        _approve(db_session, other, channels=["email"])
        assert _row(_now(db_session, owner), s)["state"] == "waiting_for_approval"

    def test_the_route_is_scoped_to_the_signed_in_account(self, client, db_session, other,
                                                          monkeypatch):
        monkeypatch.setattr(analytics_overview, "_now", lambda: NOW)
        _campaign(db_session, other, "Theirs")
        assert client.get("/analytics/sending-now").json()["campaigns"] == []
        as_other = client.get("/analytics/sending-now", headers=auth_headers(other)).json()
        assert [c["name"] for c in as_other["campaigns"]] == ["Theirs"]

    def test_an_account_with_nothing_is_an_empty_list(self, client):
        response = client.get("/analytics/sending-now")
        assert response.status_code == 200
        assert response.json()["campaigns"] == []
        assert response.json()["total"] == 0

    def test_no_session_is_401(self, anon_client):
        assert anon_client.get("/analytics/sending-now").status_code == 401

    def test_reading_changes_nothing(self, db_session, owner, approval_on):
        """Read only: no approval row is created, no message is moved."""
        s = _campaign(db_session, owner, "Untouched")
        seq = _queued(db_session, s, when=NOW - timedelta(minutes=1))
        _now(db_session, owner)
        db_session.expire_all()
        message = db_session.query(m.Message).filter_by(sequence_id=seq.id).one()
        assert message.status is SCHEDULED
        assert message.error is None
        assert db_session.query(m.DailySendApproval).count() == 0


class TestCost:
    def test_a_poll_is_a_fixed_small_number_of_statements(self, db_session, owner,
                                                          approval_on):
        s = _campaign(db_session, owner, "First")
        _queued(db_session, s, when=NOW - timedelta(minutes=1))
        small = _statements(db_session, lambda: _now(db_session, owner))

        for i in range(10):
            extra = _campaign(db_session, owner, f"More {i}")
            _queued(db_session, extra, when=NOW - timedelta(minutes=1), n=10)
            _sent(db_session, extra, when=NOW - timedelta(minutes=3), n=10)
        large = _statements(db_session, lambda: _now(db_session, owner))

        assert large == small, (
            f"{small} statements for 1 campaign, {large} for 11: the poll has "
            "grown a per-campaign query")
        assert large <= analytics_overview.SENDING_NOW_STATEMENT_CEILING
