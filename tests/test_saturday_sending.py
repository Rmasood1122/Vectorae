"""Saturday email (founder, 2026-12-29): SEND_WINDOW_EMAIL_SATURDAY opens
Saturday for EMAIL only and leaves Sunday closed. Spec:
docs/features/saturday-sending.md."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.config import settings
from app.db import models as m
from app.services import compliance_rules, mailbox_plan, send_days, send_time
from app.services import sequence_engine as engine
from app.workers.outreach_tasks import send_message_impl
from tests.test_compliance import first_pending

SATURDAY = datetime(2026, 8, 15, 11, 0, tzinfo=timezone.utc)
SUNDAY = SATURDAY + timedelta(days=1)
MONDAY_OPEN = datetime(2026, 8, 17, 9, 0, tzinfo=timezone.utc)


@pytest.fixture()
def saturday_on(monkeypatch):
    monkeypatch.setattr(settings, "send_window_email_saturday", True)


def _window(db, channel="email"):
    return compliance_rules.resolve_for(db, None, "us", channel).window


def _rule(db, **values):
    db.add(m.ComplianceRule(scope="global", region="*", channel="*", **values))
    db.commit()


def test_off_by_default_and_then_nothing_changes(db_session):
    assert settings.send_window_email_saturday is False
    assert _window(db_session) == (9, 17, True)
    assert not engine.in_send_window(SATURDAY, "UTC", _window(db_session))


def test_email_goes_out_on_saturday_and_waits_on_sunday(db_session, saturday_on):
    window = _window(db_session)
    assert engine.in_send_window(SATURDAY, "UTC", window)
    assert engine.next_window_slot(SUNDAY, "UTC", window) == MONDAY_OPEN
    assert engine.next_window_slot(SATURDAY.replace(hour=18), "UTC", window) == MONDAY_OPEN


@pytest.mark.parametrize("channel", ["phone", "whatsapp", "linkedin", "*"])
def test_no_other_channel_opens_on_saturday(db_session, saturday_on, channel):
    assert _window(db_session, channel) == (9, 17, True)
    assert engine.next_window_slot(SATURDAY, "UTC") == MONDAY_OPEN, "no channel named"


def test_a_clients_own_weekend_rule_still_wins(db_session, saturday_on):
    _rule(db_session, skip_weekends=True)
    assert not engine.in_send_window(SATURDAY, "UTC", _window(db_session))


def test_an_invalid_rule_closes_saturday_again(db_session, saturday_on):
    _rule(db_session, send_start_hour=3)
    rules = compliance_rules.resolve_for(db_session, None, "us", "email")
    assert rules.failed_closed and rules.skip_weekends is True


def test_weekends_already_open_stay_open(db_session, saturday_on, monkeypatch):
    monkeypatch.setattr(settings, "send_window_skip_weekends", False)
    assert engine.in_send_window(SUNDAY, "UTC", _window(db_session))


@pytest.mark.parametrize("day,on,result", [
    (SATURDAY, True, "sent"), (SATURDAY, False, "deferred_window"),
    (SUNDAY, True, "deferred_window")])
def test_the_send_path_obeys_it(db_session, enrolled, fake_channel, monkeypatch, day, on, result):
    monkeypatch.setattr(settings, "send_window_email_saturday", on)
    message = first_pending(db_session, enrolled)
    message.scheduled_at = day
    db_session.commit()
    assert send_message_impl(db_session, message.id, channel=fake_channel, now=day) == result
    if result != "sent":
        assert fake_channel.sent == []
        assert message.scheduled_at.strftime("%A") == "Monday"


def test_a_step_due_on_saturday_is_queued_for_saturday(db_session, email_sequence,
                                                       verified_leads, saturday_on):
    engine.enroll_leads(db_session, email_sequence, now=SATURDAY)
    due = [row.scheduled_at for row in db_session.query(m.Message).all()]
    assert due and all(when.strftime("%A") == "Saturday" for when in due)


def test_the_planner_and_the_screens_count_six_days(saturday_on):
    assert mailbox_plan.sending_days() == 6
    assert send_days.label(send_time.permitted_window("email")[2]) == "Monday to Saturday"
    assert send_days.label(send_time.permitted_window("phone")[2]) == "Monday to Friday"
    assert send_days.label(False) == ""
