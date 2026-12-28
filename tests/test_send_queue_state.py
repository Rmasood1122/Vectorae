"""One definition of due, put off, held, overdue and next send, on both panels.

The "Sending now" table, the Analytics "Overdue" tile and the campaign's
sending diagnosis each worked these out for themselves: the tile counted paused
campaigns, a held or overdue email showed a "next send" in the past, and mail
that was put off had no number and no reason anywhere. Now they read
app/services/send_queue_state.py. Timestamps are pinned (M-69, M-102).
Spec: docs/features/dashboard-queue-truth.md.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.db import models as m
from app.services import (
    analytics_overview,
    daily_send_approval,
    send_diagnostics,
    send_holds,
    send_queue_state,
)
from tests.test_analytics_overview import (
    _account,
    _campaign,
    _enroll,
    _lead,
    _message,
    _sequence,
    _statements,
)

# 18:10 UTC: six minutes after the :04 sweep, so the next one is 18:34.
NOW = datetime(2026, 12, 2, 18, 10, tzinfo=timezone.utc)
NEXT_SWEEP = "2026-12-02T18:34:00+00:00"
WINDOW = "send window: outside this person's sending hours"
GAP = "contact gap: another sequence wrote to this person"
COUNTRY = "other country: the website belongs to another country"
LATER = NOW + timedelta(hours=20)


@pytest.fixture()
def owner(db_session):
    user = _account(db_session, "owner@leadpilot.dev", tz="UTC")
    _mailbox(db_session, user)
    return user


@pytest.fixture()
def campaign(db_session, owner):
    strategy = _campaign(db_session, owner, "Outbound")
    strategy.status = m.StrategyStatus.VERIFIED
    db_session.commit()
    return strategy


def _mailbox(db, user):
    from app.core.crypto import encrypt

    db.add(m.CustomSmtpAccount(
        user_id=user.id, email_address="desk@mail.example.com", smtp_host="smtp.example.com",
        smtp_port=587, smtp_username="desk@mail.example.com", daily_limit=25, is_active=True,
        smtp_password_ciphertext=encrypt("not-a-real-password")))
    db.commit()


def _queue(db, strategy, *, at, n=1, error=None, enrollment=m.EnrollmentStatus.ACTIVE,
           sequence=m.SequenceStatus.ACTIVE):
    seq = _sequence(db, strategy, status=sequence)
    for _ in range(n):
        lead = _lead(db, strategy)
        _enroll(db, seq, lead, status=enrollment)
        _message(db, seq, lead, status=m.MessageStatus.SCHEDULED, scheduled_at=at, error=error)
    db.commit()
    return seq


def _table(db, owner, strategy) -> dict:
    body = analytics_overview.sending_now(db, owner, now=NOW)
    return next(c for c in body["campaigns"] if c["strategy_id"] == str(strategy.id))


def _panel(db, strategy) -> dict:
    out = send_diagnostics.diagnose(db, strategy, now=NOW)
    return next(c for c in out["channels"] if c["channel"] == "email")


def _tile(db, owner) -> int:
    return analytics_overview.overview(db, owner, now=NOW)["metrics"]["overdue_scheduled"]


SHARED = ("due_now", "overdue", "oldest_overdue_at", "put_off", "put_off_reasons", "held",
          "held_reasons", "paused", "next_send_at", "next_send_reason")


def _both(db, owner, strategy) -> dict:
    """The campaign's row, after checking that the diagnosis says the same."""
    table, panel = _table(db, owner, strategy), _panel(db, strategy)
    assert {k: table[k] for k in SHARED} == {k: panel[k] for k in SHARED}
    return table


class TestNextSend:
    def test_a_future_email_is_the_next_send(self, db_session, owner, campaign):
        _queue(db_session, campaign, at=NOW + timedelta(days=2))
        _queue(db_session, campaign, at=NOW + timedelta(days=1))
        row = _both(db_session, owner, campaign)
        assert row["next_send_at"] == (NOW + timedelta(days=1)).isoformat()
        assert row["next_send_reason"] is None

    def test_overdue_mail_shows_the_next_round_and_how_long_it_waited(
            self, db_session, owner, campaign):
        oldest = NOW - timedelta(hours=30)
        _queue(db_session, campaign, at=oldest)
        _queue(db_session, campaign, at=NOW - timedelta(hours=5), n=2)
        _queue(db_session, campaign, at=NOW - timedelta(minutes=5))
        _queue(db_session, campaign, at=LATER)
        row = _both(db_session, owner, campaign)
        assert row["due_now"] == 4
        assert row["overdue"] == 3, "five minutes late is only waiting for its round"
        assert row["oldest_overdue_at"] == oldest.isoformat()
        assert row["next_send_at"] == NEXT_SWEEP

    @pytest.mark.parametrize("state,code", [
        ("paused_manual", "campaign_paused_manual"),
        ("paused_bounce_rate", "campaign_paused_bounces"),
        ("stopped", "campaign_stopped")])
    def test_a_paused_campaign_says_why_and_shows_no_date(self, db_session, owner, campaign,
                                                          state, code):
        campaign.campaign_state = state
        _queue(db_session, campaign, at=NOW - timedelta(days=3), n=2)
        _queue(db_session, campaign, at=LATER)
        row = _both(db_session, owner, campaign)
        assert row["next_send_at"] is None
        assert row["next_send_reason"]["code"] == code
        assert row["next_send_reason"]["title"] and row["next_send_reason"]["fix"] is not None \
            or code == "campaign_stopped"
        assert (row["due_now"], row["overdue"], row["paused"]) == (0, 0, 3)

    def test_mail_waiting_for_approval_shows_that_and_no_date(self, db_session, owner,
                                                              campaign):
        _queue(db_session, campaign, at=NOW + timedelta(hours=6), n=2,
               error=daily_send_approval.ERROR_PREFIX + "waiting for today's approval")
        row = _both(db_session, owner, campaign)
        assert row["next_send_at"] is None
        assert row["next_send_reason"]["code"] == "daily_approval"
        assert row["held"] == 2 and row["put_off"] == 0

    def test_due_mail_the_approval_gate_holds_is_held_not_due(self, db_session, owner,
                                                              campaign, monkeypatch):
        monkeypatch.setattr(daily_send_approval, "enabled", lambda db: True)
        _queue(db_session, campaign, at=NOW - timedelta(hours=30), n=3)
        row = _both(db_session, owner, campaign)
        assert (row["due_now"], row["overdue"], row["held"]) == (0, 0, 3)
        assert row["next_send_at"] is None
        assert row["next_send_reason"]["code"] == "daily_approval"
        assert _tile(db_session, owner) == 0

    def test_only_mail_that_needs_a_person_is_on_hold(self, db_session, owner, campaign):
        _queue(db_session, campaign, at=LATER, error=COUNTRY)
        row = _both(db_session, owner, campaign)
        assert (row["held"], row["put_off"], row["next_send_at"]) == (1, 0, None)
        assert row["next_send_reason"]["code"] == "other_country"
        assert row["state"] == "held"

    def test_nothing_waiting_has_no_date_and_no_reason(self, db_session, owner, campaign):
        row = _table(db_session, owner, campaign)
        assert row["next_send_at"] is None and row["next_send_reason"] is None

    def test_due_email_with_no_sender_promises_no_round(self, db_session):
        user = _account(db_session, "bare@leadpilot.dev", tz="UTC")
        strategy = _campaign(db_session, user, "No mailbox")
        _queue(db_session, strategy, at=NOW - timedelta(minutes=1))
        row = _table(db_session, user, strategy)
        assert row["blocked"] == "no_sender"
        assert row["next_send_at"] is None
        assert row["next_send_reason"]["code"] == "no_mailbox"

    @pytest.mark.parametrize("minutes", [-3000, -61, -1, 0, 1, 59, 3000])
    @pytest.mark.parametrize("error", [None, WINDOW, COUNTRY,
                                       daily_send_approval.ERROR_PREFIX + "waiting"])
    def test_it_is_never_in_the_past(self, db_session, owner, campaign, minutes, error):
        _queue(db_session, campaign, at=NOW + timedelta(minutes=minutes), error=error)
        row = _both(db_session, owner, campaign)
        assert row["next_send_at"] is not None or row["next_send_reason"] is not None
        if row["next_send_at"] is not None:
            assert datetime.fromisoformat(row["next_send_at"]) > NOW


class TestPutOff:
    def test_put_off_mail_is_counted_by_reason_in_plain_words(self, db_session, owner,
                                                              campaign):
        _queue(db_session, campaign, at=LATER, n=3, error=WINDOW)
        _queue(db_session, campaign, at=LATER, n=1, error=GAP)
        _queue(db_session, campaign, at=LATER, n=2, error=send_holds.DAILY_CAP_REASON)
        _queue(db_session, campaign, at=LATER, n=5)          # simply planned
        row = _both(db_session, owner, campaign)
        assert row["put_off"] == 6
        assert [(r["code"], r["count"]) for r in row["put_off_reasons"]] == [
            ("send_window", 3), ("mailbox_limit", 2), ("contact_gap", 1)]
        assert row["put_off_reasons"][0]["title"] == "Outside the sending hours"
        assert row["next_send_at"] == LATER.isoformat(), "it goes out by itself then"

    def test_an_unknown_reason_is_still_counted(self, db_session, owner, campaign):
        _queue(db_session, campaign, at=LATER, error="something new")
        row = _both(db_session, owner, campaign)
        assert [(r["code"], r["count"]) for r in row["put_off_reasons"]] == [("other", 1)]

    def test_a_put_off_email_whose_time_came_is_due(self, db_session, owner, campaign):
        _queue(db_session, campaign, at=NOW - timedelta(hours=3), error=WINDOW)
        row = _both(db_session, owner, campaign)
        assert (row["due_now"], row["overdue"], row["put_off"]) == (1, 1, 0)


class TestOverdueIsOneNumber:
    def test_the_tile_the_table_and_the_diagnosis_agree(self, db_session, owner, campaign):
        old = NOW - timedelta(hours=30)
        _queue(db_session, campaign, at=old, n=2)
        # None of these can go out, so none of them is overdue.
        _queue(db_session, campaign, at=old, enrollment=m.EnrollmentStatus.PAUSED)
        _queue(db_session, campaign, at=old, enrollment=m.EnrollmentStatus.STOPPED)
        _queue(db_session, campaign, at=old, sequence=m.SequenceStatus.PAUSED)
        paused = _campaign(db_session, owner, "Paused", state="paused_manual")
        _queue(db_session, paused, at=old, n=4)
        assert _tile(db_session, owner) == 2
        assert _both(db_session, owner, campaign)["overdue"] == 2
        assert _table(db_session, owner, paused)["overdue"] == 0

    def test_a_draft_sequence_is_overdue_too(self, db_session, owner, campaign):
        """M-47: a draft sequence sends, so its late mail is late."""
        _queue(db_session, campaign, at=NOW - timedelta(hours=30),
               sequence=m.SequenceStatus.DRAFT)
        assert _tile(db_session, owner) == 1

    def test_another_accounts_mail_is_in_no_number(self, db_session, owner, campaign):
        other = _account(db_session, "other@leadpilot.dev", tz="UTC")
        theirs = _campaign(db_session, other, "Theirs")
        _queue(db_session, theirs, at=NOW - timedelta(hours=30), n=5)
        assert _tile(db_session, owner) == 0
        assert send_queue_state.read(db_session, owner.id, NOW) == {}
        assert _table(db_session, other, theirs)["overdue"] == 5

    def test_every_waiting_email_is_in_exactly_one_group(self, db_session, owner, campaign):
        for at in (NOW - timedelta(hours=9), NOW, LATER):
            for error in (None, WINDOW, COUNTRY):
                _queue(db_session, campaign, at=at, error=error)
        _queue(db_session, campaign, at=LATER, enrollment=m.EnrollmentStatus.PAUSED)
        panel = _panel(db_session, campaign)
        assert panel["scheduled"] == 10
        assert sum(panel[k] for k in ("due_now", "put_off", "held", "paused",
                                      "planned")) == 10


class TestCost:
    def test_one_statement_whatever_the_size(self, db_session, owner, campaign):
        _queue(db_session, campaign, at=NOW, n=30)
        assert _statements(db_session, lambda: send_queue_state.read(
            db_session, owner.id, NOW)) <= 3
