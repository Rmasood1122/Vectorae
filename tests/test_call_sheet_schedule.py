"""When the daily call sheet is due (docs/features/daily-call-sheet.md, "When it
is sent").

Founder decision 2026-12-06: 8 a.m. New York time all year. A fixed UTC hour
is 8 a.m. in winter and 9 a.m. in summer. Every clock here is pinned (R-G6,
M-69): `due_date` takes the time as an argument and the task's clock is
replaced. Names, numbers and addresses are made up (R-S5).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.config import Settings, settings
from app.db import models as m
from app.services import call_sheet
from tests.test_call_sheet_selection import make_lead

NY = "America/New_York"


def utc(year, month, day, hour, minute=4):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


def due_hours(day: date, hour=8, zone=NY):
    """Every UTC hour of `day` and the next at which a sheet is due."""
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    hits = []
    for offset in range(48):
        now = start + timedelta(hours=offset, minutes=4)
        got = call_sheet.due_date(now, hour, zone)
        if got is not None:
            hits.append((now.day, now.hour, got))
    return hits


# -- winter and summer --------------------------------------------------------

def test_in_winter_eight_in_new_york_is_thirteen_utc():
    assert call_sheet.due_date(utc(2027, 1, 15, 13), 8, NY) == date(2027, 1, 15)
    assert call_sheet.due_date(utc(2027, 1, 15, 12), 8, NY) is None
    assert call_sheet.due_date(utc(2027, 1, 15, 14), 8, NY) is None


def test_in_summer_eight_in_new_york_is_twelve_utc():
    assert call_sheet.due_date(utc(2027, 7, 15, 12), 8, NY) == date(2027, 7, 15)
    assert call_sheet.due_date(utc(2027, 7, 15, 13), 8, NY) is None
    assert call_sheet.due_date(utc(2027, 7, 15, 11), 8, NY) is None


@pytest.mark.parametrize("day", [date(2027, 1, 15), date(2027, 7, 15),
                                 date(2027, 3, 13), date(2027, 3, 14), date(2027, 3, 15),
                                 date(2027, 11, 6), date(2027, 11, 7), date(2027, 11, 8)])
def test_it_is_due_in_exactly_one_hour_of_each_day(day):
    hits = [hit for hit in due_hours(day) if hit[2] == day]
    assert len(hits) == 1


# -- the two changeover days --------------------------------------------------

def test_the_day_the_clocks_go_forward():
    # 2027-03-14: 2 a.m. becomes 3 a.m. in New York. 8 a.m. is 12:00 UTC.
    assert call_sheet.due_date(utc(2027, 3, 13, 13), 8, NY) == date(2027, 3, 13)
    assert call_sheet.due_date(utc(2027, 3, 14, 12), 8, NY) == date(2027, 3, 14)
    assert call_sheet.due_date(utc(2027, 3, 14, 13), 8, NY) is None


def test_the_day_the_clocks_go_back():
    # 2027-11-07: 2 a.m. becomes 1 a.m. in New York. 8 a.m. is 13:00 UTC.
    assert call_sheet.due_date(utc(2027, 11, 6, 12), 8, NY) == date(2027, 11, 6)
    assert call_sheet.due_date(utc(2027, 11, 7, 13), 8, NY) == date(2027, 11, 7)
    assert call_sheet.due_date(utc(2027, 11, 7, 12), 8, NY) is None


def test_an_hour_the_clocks_skip_is_sent_in_the_next_hour():
    # 2 a.m. does not exist on 2027-03-14; the day still gets one sheet.
    hits = [hit for hit in due_hours(date(2027, 3, 14), hour=2) if hit[2] == date(2027, 3, 14)]
    assert hits == [(14, 7, date(2027, 3, 14))]      # 07:04 UTC is 03:04 in New York


def test_an_hour_the_clocks_repeat_is_due_twice_for_the_same_date():
    # 1 a.m. happens twice on 2027-11-07. Both name the same date, so the
    # run row lets only the first one send (the delivery test below).
    hits = [hit for hit in due_hours(date(2027, 11, 7), hour=1) if hit[2] == date(2027, 11, 7)]
    assert hits == [(7, 5, date(2027, 11, 7)), (7, 6, date(2027, 11, 7))]


def test_the_date_is_the_local_date_not_the_utc_date():
    # 23:00 in New York on 14 January is 04:00 UTC on 15 January.
    assert call_sheet.due_date(utc(2027, 1, 15, 4), 23, NY) == date(2027, 1, 14)


def test_a_zone_half_an_hour_off_utc_still_gets_one_run_a_day():
    hits = [hit for hit in due_hours(date(2027, 1, 15), zone="Asia/Kolkata")
            if hit[2] == date(2027, 1, 15)]
    assert len(hits) == 1


def test_a_time_with_no_zone_is_refused():
    with pytest.raises(ValueError):
        call_sheet.due_date(datetime(2027, 1, 15, 13, 4), 8, NY)


# -- settings ----------------------------------------------------------------

def test_the_defaults_are_eight_in_new_york():
    fields = Settings.model_fields
    assert fields["call_sheet_hour_local"].default == 8
    assert fields["call_sheet_timezone"].default == "America/New_York"
    assert "call_sheet_hour_utc" not in fields


@pytest.mark.parametrize("value, hour", [(0, 0), (23, 23), (8, 8), (24, 8), (-1, 8),
                                         ("x", 8), (None, 8), (True, 8)])
def test_an_unusable_hour_falls_back_to_eight(value, hour):
    assert call_sheet.local_hour(value) == hour


@pytest.mark.parametrize("value", ["", "   ", None, "Not/AZone", "../etc/passwd", 5])
def test_an_unusable_zone_falls_back_to_new_york(value):
    assert call_sheet.zone(value).key == "America/New_York"
    assert call_sheet.due_date(utc(2027, 1, 15, 13), 8, value) == date(2027, 1, 15)


def test_a_named_zone_is_used():
    assert call_sheet.zone(" America/Chicago ").key == "America/Chicago"
    assert call_sheet.due_date(utc(2027, 1, 15, 14), 8, "America/Chicago") == date(2027, 1, 15)


@pytest.mark.parametrize("env, expected", [("", 8), ("abc", 8), ("8.5", 8), (" 9 ", 9)])
def test_a_mistyped_hour_does_not_stop_the_process(monkeypatch, env, expected):
    monkeypatch.setenv("CALL_SHEET_HOUR_LOCAL", env)
    assert Settings(_env_file=None).call_sheet_hour_local == expected


# -- the task -----------------------------------------------------------------

@pytest.fixture()
def strategy(verified_strategy):
    return verified_strategy


@pytest.fixture()
def task(db_session, monkeypatch, test_user):
    """The Celery task with the feature on, one recipient, the test database
    and a clock the test sets with `at(...)`."""
    import app.db.base as base
    from app.workers import call_sheet_tasks

    class _Session:
        def __enter__(self):
            return db_session

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(base, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(settings, "call_sheet_enabled", True)
    monkeypatch.setattr(settings, "call_sheet_recipients", "caller1@example.com")
    monkeypatch.setattr(settings, "call_sheet_owner_email", test_user.email)
    monkeypatch.setattr(settings, "call_sheet_states_cleared", "")
    monkeypatch.setattr(settings, "call_sheet_score_threshold", 77)
    monkeypatch.setattr(settings, "call_sheet_hour_local", 8)
    monkeypatch.setattr(settings, "call_sheet_timezone", NY)

    def at(moment):
        monkeypatch.setattr(call_sheet_tasks, "_now", lambda: moment)
        return call_sheet_tasks.send_daily_call_sheet.run()

    return at


def run_dates(db):
    db.expire_all()
    return [row.run_date for row in db.execute(
        select(m.CallSheetRun).order_by(m.CallSheetRun.run_date)).scalars()]


def test_the_task_sends_at_eight_new_york_in_winter_and_in_summer(db_session, strategy,
                                                                   task, mailbox):
    make_lead(db_session, strategy)

    assert task(utc(2027, 1, 15, 12)) == {"skipped": "not_the_hour"}
    assert mailbox == [] and run_dates(db_session) == []
    assert task(utc(2027, 1, 15, 13))["sent"] == 1
    # Requirement changed 2026-12-07: an hour after the wanted one is no
    # longer `not_the_hour`. It asks whether the date has its run; it has.
    assert task(utc(2027, 1, 15, 14)) == {"skipped": "already_run"}

    assert task(utc(2027, 7, 15, 11)) == {"skipped": "not_the_hour"}
    assert task(utc(2027, 7, 15, 12))["sent"] == 1
    assert task(utc(2027, 7, 15, 13)) == {"skipped": "already_run"}
    assert run_dates(db_session) == [date(2027, 1, 15), date(2027, 7, 15)]
    assert len(mailbox) == 2


def test_an_hour_that_is_not_due_makes_no_query(db_session, task, monkeypatch):
    import app.db.base as base

    def refuse():
        raise AssertionError("no session may be opened outside the due hour")

    monkeypatch.setattr(base, "SessionLocal", refuse)
    assert task(utc(2027, 1, 15, 9)) == {"skipped": "not_the_hour"}


def test_a_second_firing_in_the_due_hour_sends_nothing(db_session, strategy, task, mailbox):
    # two beats overlap during a deploy (M-37)
    make_lead(db_session, strategy)

    assert task(utc(2027, 1, 15, 13))["sent"] == 1
    assert task(utc(2027, 1, 15, 13, 5)) == {"skipped": "already_run"}
    assert len(mailbox) == 1


def test_a_repeated_local_hour_sends_once(db_session, strategy, task, mailbox, monkeypatch):
    make_lead(db_session, strategy)
    monkeypatch.setattr(settings, "call_sheet_hour_local", 1)

    assert task(utc(2027, 11, 7, 5))["sent"] == 1          # the first 1 a.m.
    assert task(utc(2027, 11, 7, 6)) == {"skipped": "already_run"}   # the second
    assert run_dates(db_session) == [date(2027, 11, 7)]
    assert len(mailbox) == 1


def test_each_changeover_day_gets_one_sheet(db_session, strategy, task, mailbox):
    make_lead(db_session, strategy)
    sent = []
    # Each loop starts at 05:00 UTC, which is local midnight or 1 a.m.: since
    # 2026-12-07 a start after the wanted hour sends a date that has no run,
    # so starting at 00:00 UTC would send the evening before as a late run.
    for day in (13, 14, 15):                       # clocks go forward on the 14th
        for hour in range(5, 24):
            if "sent" in task(utc(2027, 3, day, hour)):
                sent.append((3, day, hour))
    for day in (6, 7, 8):                          # clocks go back on the 7th
        for hour in range(5, 24):
            if "sent" in task(utc(2027, 11, day, hour)):
                sent.append((11, day, hour))

    assert sent == [(3, 13, 13), (3, 14, 12), (3, 15, 12),
                    (11, 6, 12), (11, 7, 13), (11, 8, 13)]
    assert run_dates(db_session) == [date(2027, 3, 13), date(2027, 3, 14), date(2027, 3, 15),
                                     date(2027, 11, 6), date(2027, 11, 7), date(2027, 11, 8)]


def test_the_beat_entry_fires_every_hour_in_the_burst():
    from app.workers.celery_app import celery_app

    name = "app.workers.call_sheet_tasks.send_daily_call_sheet"
    entries = [e for e in celery_app.conf.beat_schedule.values() if e["task"] == name]
    assert len(entries) == 1
    schedule = entries[0]["schedule"]
    assert len(schedule.hour) == 24 and schedule.minute == {4}
