"""The hourly catch-up for the one-time onboarding email.

The normal path is /auth/verify -> a Celery task. If the broker was down at
that moment, or the worker was, or the task ran out of retries, the account
keeps a NULL onboarding_email_sent_at and nothing sent the email afterwards.
The catch-up sweep (docs/features/onboarding-email.md) sends it, through the
same once-only claim.

The clock is pinned (NOW) and every timestamp compared against it is set
explicitly (M-69). Mail is read from the in-process `mailbox`.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import pytest

from app.db import models as m
from app.services import onboarding_email as ob
from app.services.email_sender import EmailSendError
from app.workers import notification_tasks
from app.workers.celery_app import celery_app

# Captured at import, before the autouse `queued_jobs` fixture replaces it.
_REAL_ENQUEUE = notification_tasks.enqueue_onboarding_email

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
TASK = "app.workers.notification_tasks.onboarding_email_catch_up"


def _user(db, email, *, verified_ago=timedelta(hours=2), **fields):
    values = {"email": email, "password_hash": "x", "email_verified": True,
              "email_verified_at": NOW - verified_ago}
    values.update(fields)
    user = m.User(**values)
    db.add(user)
    db.commit()
    return user


def _naive(value):
    """SQLite hands a stored timestamp back without its zone."""
    return value.replace(tzinfo=None) if value else None


def _recipients(mailbox):
    return sorted(msg["to"] for msg in mailbox)


class TestWhoIsSent:
    def test_a_recently_verified_account_gets_it_exactly_once_across_two_runs(
            self, db_session, mailbox):
        user = _user(db_session, "recent@example.com")

        first = ob.catch_up(db_session, now=NOW)
        second = ob.catch_up(db_session, now=NOW)

        assert first["sent"] == 1 and first["failed"] == 0
        assert second["candidates"] == 0 and second["sent"] == 0
        assert _recipients(mailbox) == ["recent@example.com"]
        db_session.refresh(user)
        assert user.onboarding_email_sent_at is not None

    @pytest.mark.parametrize("fields", [
        {"email_verified": False, "email_verified_at": None},
        {"is_suspended": True},
        {"password_hash": None},
        {"onboarding_email_sent_at": NOW - timedelta(hours=1)},
        {"verified_ago": timedelta(days=7, minutes=1)},
        # Backfilled as verified by migration 0015, with no time on record.
        {"email_verified_at": None},
    ], ids=["unverified", "suspended", "no-password", "already-sent",
            "verified-before-the-window", "verified-with-no-time-on-record"])
    def test_everyone_else_is_skipped(self, db_session, mailbox, fields):
        user = _user(db_session, "skipped@example.com", **fields)
        before = _naive(user.onboarding_email_sent_at)

        result = ob.catch_up(db_session, now=NOW)

        assert result["candidates"] == 0 and result["sent"] == 0
        assert mailbox == []
        db_session.refresh(user)
        assert _naive(user.onboarding_email_sent_at) == before

    def test_the_window_is_seven_days_and_its_edge_is_inside(self, db_session, mailbox):
        assert ob.CATCH_UP_WINDOW == timedelta(days=7)
        _user(db_session, "edge@example.com", verified_ago=ob.CATCH_UP_WINDOW)

        assert ob.catch_up(db_session, now=NOW)["sent"] == 1


class TestFailuresAndTheCap:
    def test_one_transport_failure_does_not_stop_the_rest_and_releases_its_claim(
            self, db_session, mailbox, monkeypatch):
        bad = _user(db_session, "bad@example.com", verified_ago=timedelta(hours=3))
        _user(db_session, "good-1@example.com", verified_ago=timedelta(hours=2))
        _user(db_session, "good-2@example.com", verified_ago=timedelta(hours=1))
        real_send = ob.send_email

        def flaky(*, to, **kw):
            if to == "bad@example.com":
                raise EmailSendError("relay refused the recipient")
            return real_send(to=to, **kw)

        monkeypatch.setattr(ob, "send_email", flaky)
        result = ob.catch_up(db_session, now=NOW)

        assert (result["candidates"], result["sent"], result["failed"]) == (3, 2, 1)
        assert _recipients(mailbox) == ["good-1@example.com", "good-2@example.com"]
        db_session.refresh(bad)
        assert bad.onboarding_email_sent_at is None, "marked sent but nothing went out"

        monkeypatch.undo()
        assert ob.catch_up(db_session, now=NOW)["sent"] == 1  # the next run retries it
        assert len(mailbox) == 3

    def test_a_run_sends_no_more_than_its_cap_oldest_verification_first(
            self, db_session, mailbox):
        for i in range(5):
            _user(db_session, f"u{i}@example.com", verified_ago=timedelta(hours=5 - i))

        result = ob.catch_up(db_session, now=NOW, limit=2)

        assert result["sent"] == 2 and result["more"] is True
        assert _recipients(mailbox) == ["u0@example.com", "u1@example.com"]
        rest = ob.catch_up(db_session, now=NOW, limit=10)
        assert rest["sent"] == 3 and rest["more"] is False
        assert len(mailbox) == 5

    def test_addresses_that_always_fail_do_not_starve_newer_sign_ups(
            self, db_session, mailbox, monkeypatch):
        """The cap is on emails SENT. It used to be on accounts tried, so
        `limit` permanently failing addresses -- always the oldest -- filled
        every run for the whole seven-day window."""
        for i in range(3):
            _user(db_session, f"dead-{i}@example.com", verified_ago=timedelta(hours=9 - i))
        for i in range(3):
            _user(db_session, f"new-{i}@example.com", verified_ago=timedelta(hours=3 - i))
        real_send = ob.send_email

        def flaky(*, to, **kw):
            if to.startswith("dead-"):
                raise EmailSendError("relay refused the recipient")
            return real_send(to=to, **kw)

        monkeypatch.setattr(ob, "send_email", flaky)

        first = ob.catch_up(db_session, now=NOW, limit=2)

        assert (first["sent"], first["failed"], first["candidates"]) == (2, 3, 5)
        assert first["more"] is True
        assert _recipients(mailbox) == ["new-0@example.com", "new-1@example.com"]
        second = ob.catch_up(db_session, now=NOW, limit=2)
        assert second["sent"] == 1 and second["failed"] == 3
        assert _recipients(mailbox)[-1] == "new-2@example.com"

    def test_a_run_with_only_failures_is_still_bounded(self, db_session, mailbox,
                                                       monkeypatch):
        for i in range(12):
            _user(db_session, f"dead-{i}@example.com", verified_ago=timedelta(hours=20 - i))
        tried: list[str] = []

        def refuse(*, to, **kw):
            tried.append(to)
            raise EmailSendError("relay refused the recipient")

        monkeypatch.setattr(ob, "send_email", refuse)

        result = ob.catch_up(db_session, now=NOW, limit=2)

        assert len(tried) == 2 * ob.CATCH_UP_SCAN_FACTOR == result["candidates"]
        assert result["sent"] == 0 and result["more"] is True and mailbox == []

    def test_an_email_that_cannot_be_built_releases_its_claim(
            self, db_session, mailbox, monkeypatch):
        """`render` ran outside the try: a failure there kept
        onboarding_email_sent_at set for ever with nothing sent."""
        user = _user(db_session, "new@example.com")

        def broken(*args, **kwargs):
            raise RuntimeError("template failed")

        monkeypatch.setattr(ob, "render", broken)
        with pytest.raises(RuntimeError, match="template failed"):
            ob.send_once(db_session, user.id)

        db_session.refresh(user)
        assert user.onboarding_email_sent_at is None, "claim kept with nothing sent"
        assert mailbox == []

        monkeypatch.undo()
        assert ob.send_once(db_session, user.id) == ob.SENT
        assert _recipients(mailbox) == ["new@example.com"]

    def test_a_steps_lookup_that_fails_releases_its_claim(self, db_session, mailbox,
                                                          monkeypatch):
        user = _user(db_session, "new@example.com")

        def broken(*args, **kwargs):
            raise RuntimeError("lookup failed")

        monkeypatch.setattr(ob, "steps_for", broken)
        result = ob.catch_up(db_session, now=NOW)

        assert result["failed"] == 1 and result["sent"] == 0
        db_session.refresh(user)
        assert user.onboarding_email_sent_at is None

    def test_the_default_cap_is_a_named_constant(self, db_session):
        assert 0 < ob.CATCH_UP_LIMIT <= 100
        assert ob.catch_up(db_session, now=NOW)["limit"] == ob.CATCH_UP_LIMIT


class TestLogsCarryNoAddress:
    def test_no_email_address_in_any_record_of_the_sweep(
            self, db_session, mailbox, monkeypatch, caplog):
        _user(db_session, "fails@example.com", verified_ago=timedelta(hours=2))
        ok = _user(db_session, "works@example.com", verified_ago=timedelta(hours=1))
        real_send = ob.send_email

        def flaky(*, to, **kw):
            if to == "fails@example.com":
                raise EmailSendError("550 fails@example.com rejected")
            return real_send(to=to, **kw)

        monkeypatch.setattr(ob, "send_email", flaky)
        with caplog.at_level(logging.DEBUG):
            ob.catch_up(db_session, now=NOW)

        # Every record, the mail transport's included: its "email sent" line
        # used to carry `to=<address>` and was filtered out here as "reported
        # separately"; it now logs a keyed reference (email_sender.recipient_ref),
        # so the filter is gone and the assertion covers the whole sweep.
        ours = [r.getMessage() for r in caplog.records]
        assert any("onboarding_email_catch_up" in line for line in ours)
        assert any(str(ok.id) in line for line in ours)
        assert not [line for line in ours if "example.com" in line or "@" in line]


class TestScheduling:
    def test_the_beat_entry_is_registered_exactly_once_and_hourly(self):
        entries = {name: entry for name, entry in celery_app.conf.beat_schedule.items()
                   if entry["task"] == TASK}
        assert list(entries) == ["onboarding-email-catch-up"]
        schedule = entries["onboarding-email-catch-up"]["schedule"]
        assert len(schedule.hour) == 24 and len(schedule.minute) == 1

    def test_it_runs_on_the_queue_the_onboarding_task_uses(self):
        route = celery_app.amqp.router.route
        assert TASK in celery_app.tasks
        queue = route({}, TASK)["queue"].name
        assert queue == route({}, notification_tasks.onboarding_email.name)["queue"].name
        assert queue == "notifications"

    def test_the_task_runs_the_sweep_and_returns_its_counts(
            self, db_session, mailbox, monkeypatch):
        user = _user(db_session, "task@example.com",
                     email_verified_at=datetime.now(timezone.utc) - timedelta(hours=1))
        monkeypatch.setattr(notification_tasks, "SessionLocal", lambda: db_session)

        result = notification_tasks.onboarding_email_catch_up()

        assert result["sent"] == 1
        assert _recipients(mailbox) == ["task@example.com"]
        # The task closes its session, as it does in the worker: read the row again.
        assert db_session.get(m.User, user.id).onboarding_email_sent_at is not None

    def test_the_enqueue_docstring_names_the_catch_up_that_exists(self):
        doc = _REAL_ENQUEUE.__doc__
        assert "onboarding_email_catch_up" in doc
        assert "onboarding-email-catch-up" in doc
