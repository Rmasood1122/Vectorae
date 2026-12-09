"""auto-run-schedule: a daily Run Pipeline at a local time the owner chooses.

WHY THIS EXISTS
    Everything the pipeline does already ran server-side without anyone's
    device -- sourcing at 03:15 UTC, hourly standing enrolment, dispatch every
    burst -- but the WHOLE pipeline, the thing the "Run Pipeline" button
    calls, was on no schedule at all. A daily run meant a person pressing it.

WHAT IS ACTUALLY AT RISK HERE, and therefore what this file pins
  1. DAYLIGHT SAVING. "9am EST" is not a fixed instant: America/New_York is
     UTC-5 in winter and UTC-4 in summer, so a beat entry pinned to a UTC hour
     is an hour wrong for half the year. The headline test runs ONE stored
     schedule across both halves and asserts the local hour, not the UTC one.
  2. FIRING TWICE. Beat lives in the API container (M-37) and Render's
     zero-downtime deploy runs two API containers side by side, so during a
     deploy two beats fire every entry. A once-a-day run that pays a lead
     provider must not pay twice, so the day is claimed with one conditional
     UPDATE and the loser does nothing.
  3. FIRING AT THE WRONG HOUR AFTER AN OUTAGE. A run meant for 09:00 must not
     go out at 23:00 because the worker was down all day.
  4. TENANT ISOLATION (R-C4): another account's strategy answers 404.

Offline and deterministic (R-G6): SQLite session, no network, and every check
passes an explicit instant -- never the wall clock (M-69).
"""

from __future__ import annotations

import datetime as dt
import uuid

import pytest

from app.db import models as m
from app.services import pipeline_schedule as sched

NY = "America/New_York"

#: Two instants chosen so the SAME stored 09:00 local schedule sits at two
#: DIFFERENT UTC hours. January is EST (UTC-5), July is EDT (UTC-4).
WINTER_0900_NY = dt.datetime(2027, 1, 20, 14, 0, tzinfo=dt.timezone.utc)
SUMMER_0900_NY = dt.datetime(2027, 7, 21, 13, 0, tzinfo=dt.timezone.utc)

NINE_AM = dt.time(9, 0)


def _local(moment: dt.datetime, zone: str = NY) -> dt.datetime:
    return sched.local_now(zone, moment)


class TestTimezoneValidation:
    """An IANA NAME, and nothing that cannot express daylight saving."""

    def test_a_region_name_is_accepted(self):
        assert sched.validate_timezone(NY) == NY
        assert sched.validate_timezone("  Asia/Karachi  ") == "Asia/Karachi"

    @pytest.mark.parametrize("bad", ["EST", "PST", "UTC-5", "GMT+5", "",
                                     "   ", "Not/AZone"])
    def test_anything_that_is_not_an_iana_name_is_refused(self, bad):
        # "EST" is the one that matters: it is what a person types, it looks
        # right, and it silently means "never observe daylight saving".
        with pytest.raises(sched.InvalidSchedule):
            sched.validate_timezone(bad)

    def test_loading_the_zone_is_not_on_its_own_a_check(self):
        """The premise behind the Area/Location rule, pinned.

        `zoneinfo.ZoneInfo("EST")` SUCCEEDS: tzdata ships EST, MST and HST as
        legacy fixed-offset zones. So a validator that only tries to load the
        name accepts "EST", stores a zone permanently at UTC-5, and sends an
        hour late every summer -- while passing every test written in winter.
        If this assertion ever fails because tzdata dropped the legacy zones,
        the shape check is still correct and this test should be deleted, not
        the check.
        """
        import zoneinfo as zi
        assert zi.ZoneInfo("EST").utcoffset(dt.datetime(2027, 7, 21)) == \
            dt.timedelta(hours=-5), "EST loaded and stayed on the winter offset in July"
        with pytest.raises(sched.InvalidSchedule):
            sched.validate_timezone("EST")

    def test_an_over_long_name_is_refused_before_the_database_sees_it(self):
        # The column is String(64) and SQLite would not complain, so the
        # offline suite would pass and PostgreSQL would fail on insert (M-100).
        with pytest.raises(sched.InvalidSchedule):
            sched.validate_timezone("A/" + "x" * sched.MAX_TIMEZONE_CHARS)


class TestDaylightSaving:
    """The whole reason a zone name is stored instead of a UTC hour."""

    def test_one_stored_schedule_is_9am_local_in_both_halves_of_the_year(self):
        # Same schedule, two instants five months apart, two different UTC
        # hours -- and 09:00 local on both days. A UTC crontab cannot do this.
        assert WINTER_0900_NY.hour == 14
        assert SUMMER_0900_NY.hour == 13
        for moment in (WINTER_0900_NY, SUMMER_0900_NY):
            local = _local(moment)
            assert (local.hour, local.minute) == (9, 0), moment
            assert sched.due_state(local, NINE_AM, None) == sched.FIRED

    def test_a_fixed_utc_hour_would_have_been_wrong_in_summer(self):
        # Pins the premise, so nobody "simplifies" this back to a UTC crontab:
        # 14:00 UTC is 9am in January and 10am in July.
        assert _local(SUMMER_0900_NY.replace(hour=14)).hour == 10


class TestDueState:
    def test_before_the_time_it_is_not_due(self):
        local = _local(WINTER_0900_NY - dt.timedelta(hours=2))
        assert sched.due_state(local, NINE_AM, None) == sched.NOT_DUE

    def test_at_and_after_the_time_it_fires(self):
        for delta in (dt.timedelta(0), dt.timedelta(minutes=45),
                      dt.timedelta(hours=5)):
            local = _local(WINTER_0900_NY + delta)
            assert sched.due_state(local, NINE_AM, None) == sched.FIRED, delta

    def test_once_today_has_fired_it_is_not_due_again(self):
        local = _local(WINTER_0900_NY + dt.timedelta(hours=3))
        assert sched.due_state(local, NINE_AM, local.date()) == sched.NOT_DUE

    def test_past_the_catch_up_window_the_day_is_skipped(self):
        # The worker was down all morning. 09:00 + 6h = 15:00 is the last
        # moment it may still go out; 23:00 is not a working hour for the
        # recipient and the point of the chosen time was the recipient.
        late = _local(WINTER_0900_NY + sched.CATCH_UP_WINDOW + dt.timedelta(minutes=1))
        assert sched.due_state(late, NINE_AM, None) == sched.MISSED

    def test_yesterdays_fire_does_not_block_today(self):
        local = _local(WINTER_0900_NY)
        assert sched.due_state(local, NINE_AM,
                               local.date() - dt.timedelta(days=1)) == sched.FIRED


class TestOffByDefault:
    def test_an_existing_strategy_has_no_schedule_and_is_not_swept(
            self, db_session, verified_strategy):
        # NULL = off. No deployment-wide default turns this on for anybody
        # (contrast GAP-RT-09, where daily sourcing is default-on with no flag).
        assert verified_strategy.auto_run_local_time is None
        assert verified_strategy.auto_run_timezone is None
        assert sched.describe(verified_strategy)["enabled"] is False
        assert sched.scheduled_strategies(db_session) == []


class TestSetAndClear:
    def test_setting_a_schedule_makes_it_visible_to_the_sweep(
            self, db_session, verified_strategy):
        sched.set_schedule(db_session, verified_strategy,
                           local_time=NINE_AM, timezone_name=NY)
        db_session.commit()
        found = sched.scheduled_strategies(db_session)
        assert [s.id for s in found] == [verified_strategy.id]
        described = sched.describe(verified_strategy)
        assert described["enabled"] is True
        assert described["local_time"] == "09:00"
        assert described["timezone"] == NY

    def test_seconds_are_dropped_rather_than_implying_a_precision(
            self, db_session, verified_strategy):
        sched.set_schedule(db_session, verified_strategy,
                           local_time=dt.time(9, 0, 37), timezone_name=NY)
        assert verified_strategy.auto_run_local_time == dt.time(9, 0)

    def test_moving_the_schedule_earlier_clears_todays_record(
            self, db_session, verified_strategy):
        # Otherwise a schedule moved from 15:00 to 09:00 could not fire today:
        # this morning's record would read as "already run".
        verified_strategy.auto_run_last_fired_on = dt.date(2027, 1, 20)
        sched.set_schedule(db_session, verified_strategy,
                           local_time=NINE_AM, timezone_name=NY)
        assert verified_strategy.auto_run_last_fired_on is None

    def test_an_aware_time_is_refused(self, db_session, verified_strategy):
        # A time carrying its own offset would contradict the stored zone.
        with pytest.raises(sched.InvalidSchedule):
            sched.set_schedule(db_session, verified_strategy,
                               local_time=dt.time(9, 0, tzinfo=dt.timezone.utc),
                               timezone_name=NY)

    def test_clearing_returns_all_three_columns_to_null(
            self, db_session, verified_strategy):
        sched.set_schedule(db_session, verified_strategy,
                           local_time=NINE_AM, timezone_name=NY)
        verified_strategy.auto_run_last_fired_on = dt.date(2027, 1, 20)
        db_session.commit()
        sched.clear_schedule(db_session, verified_strategy)
        db_session.commit()
        assert verified_strategy.auto_run_local_time is None
        assert verified_strategy.auto_run_timezone is None
        assert verified_strategy.auto_run_last_fired_on is None
        assert sched.scheduled_strategies(db_session) == []


class TestTheClaim:
    """M-37's deploy overlap: two beats, one run."""

    def test_only_the_first_claimer_of_a_day_wins(
            self, db_session, verified_strategy):
        sched.set_schedule(db_session, verified_strategy,
                           local_time=NINE_AM, timezone_name=NY)
        db_session.commit()
        day = dt.date(2027, 1, 20)

        first = sched.claim(db_session, verified_strategy.id,
                            local_date=day, previous=None)
        # The SECOND beat read the row before the first wrote it, so it still
        # believes `previous` is None -- which is exactly the race.
        second = sched.claim(db_session, verified_strategy.id,
                             local_date=day, previous=None)

        assert first is True
        assert second is False, "two beats both claimed one day"
        db_session.refresh(verified_strategy)
        assert verified_strategy.auto_run_last_fired_on == day

    def test_the_next_day_can_be_claimed_again(
            self, db_session, verified_strategy):
        sched.set_schedule(db_session, verified_strategy,
                           local_time=NINE_AM, timezone_name=NY)
        db_session.commit()
        day = dt.date(2027, 1, 20)
        assert sched.claim(db_session, verified_strategy.id,
                           local_date=day, previous=None) is True
        assert sched.claim(db_session, verified_strategy.id,
                           local_date=day + dt.timedelta(days=1),
                           previous=day) is True


class TestRoutes:
    def _url(self, strategy) -> str:
        return f"/strategies/{strategy.id}/auto-run"

    def test_put_then_get_reports_the_schedule(self, client, verified_strategy):
        put = client.put(self._url(verified_strategy),
                         json={"local_time": "09:00", "timezone": NY})
        assert put.status_code == 200, put.text
        assert put.json()["enabled"] is True
        assert put.json()["local_time"] == "09:00"

        got = client.get(self._url(verified_strategy))
        assert got.status_code == 200
        assert got.json()["timezone"] == NY

    def test_delete_switches_it_off_and_is_idempotent(
            self, client, verified_strategy):
        client.put(self._url(verified_strategy),
                   json={"local_time": "09:00", "timezone": NY})
        first = client.delete(self._url(verified_strategy))
        second = client.delete(self._url(verified_strategy))
        assert first.status_code == 200
        assert second.status_code == 200, "clearing an unset schedule should not fail"
        assert second.json()["enabled"] is False

    @pytest.mark.parametrize("body", [
        {"local_time": "9am", "timezone": NY},
        {"local_time": "25:00", "timezone": NY},
        # "EST" LOADS as a zone -- tzdata keeps it as a legacy fixed offset --
        # so it has to be refused by name shape, not by a failed load.
        {"local_time": "09:00", "timezone": "EST"},
        {"local_time": "09:00", "timezone": "UTC-5"},
    ])
    def test_a_bad_time_or_zone_is_422_invalid_schedule(
            self, client, verified_strategy, body):
        r = client.put(self._url(verified_strategy), json=body)
        assert r.status_code == 422, r.text
        # The envelope is the registered one (ERRORS.md), not free text.
        assert r.json()["detail"]["error"] == "invalid_schedule"

    def test_another_accounts_strategy_is_404_not_403(self, client):
        # R-C4: a strategy that is not yours must be indistinguishable from
        # one that does not exist.
        r = client.put(f"/strategies/{uuid.uuid4()}/auto-run",
                       json={"local_time": "09:00", "timezone": NY})
        assert r.status_code == 404


class TestTheSweep:
    """The task itself: what it calls, and what it refuses to call."""

    @pytest.fixture()
    def ran(self, monkeypatch) -> list[dict]:
        """Every pipeline_run.run the sweep made, with its arguments."""
        calls: list[dict] = []
        from app.services import pipeline_run

        def _fake(db, strategy, user, *, now=None, verified_leads_first=False,
                  source_requested=None):
            calls.append({"strategy_id": strategy.id, "user_id": user.id,
                          "verified_leads_first": verified_leads_first})
            return {"ok": True}

        monkeypatch.setattr(pipeline_run, "run", _fake)
        return calls

    def _sweep(self, db, now):
        """`now` is passed, never read from the wall clock (M-69)."""
        from app.workers.pipeline_schedule_tasks import pipeline_schedule_run_due
        return pipeline_schedule_run_due(db, sched, now=now)

    def test_a_due_strategy_runs_with_verified_leads_first(
            self, db_session, verified_strategy, ran):
        sched.set_schedule(db_session, verified_strategy,
                           local_time=NINE_AM, timezone_name=NY)
        db_session.commit()

        counts = self._sweep(db_session, WINTER_0900_NY)

        assert counts[sched.FIRED] == 1
        assert [c["strategy_id"] for c in ran] == [verified_strategy.id]
        # The point of an UNATTENDED run: never pay for new leads while
        # verified leads already in hand sit uncontacted. Nobody is watching
        # this one to read the banner and decide.
        assert ran[0]["verified_leads_first"] is True

    def test_a_second_sweep_in_the_same_local_day_runs_nothing(
            self, db_session, verified_strategy, ran):
        sched.set_schedule(db_session, verified_strategy,
                           local_time=NINE_AM, timezone_name=NY)
        db_session.commit()
        self._sweep(db_session, WINTER_0900_NY)

        counts = self._sweep(db_session, WINTER_0900_NY + dt.timedelta(hours=2))

        assert counts[sched.NOT_DUE] == 1
        assert len(ran) == 1, "the hourly tick ran the pipeline more than once a day"

    def test_a_paused_campaign_is_refused_without_burning_the_day(
            self, db_session, verified_strategy, ran):
        sched.set_schedule(db_session, verified_strategy,
                           local_time=NINE_AM, timezone_name=NY)
        verified_strategy.campaign_state = "paused_manual"
        db_session.commit()

        counts = self._sweep(db_session, WINTER_0900_NY)

        assert counts[sched.REFUSED] == 1
        assert ran == []
        db_session.refresh(verified_strategy)
        # Not claimed: resuming the campaign inside the window must still let
        # today run, rather than the pause silently costing the day.
        assert verified_strategy.auto_run_last_fired_on is None

    def test_an_unscheduled_strategy_is_never_touched(
            self, db_session, verified_strategy, ran):
        counts = self._sweep(db_session, WINTER_0900_NY)
        assert ran == []
        assert sum(v for v in counts.values()) == 0

    def test_a_run_that_raises_is_counted_and_keeps_the_day_claimed(
            self, db_session, verified_strategy, monkeypatch):
        # Re-running a pipeline that failed part-way is how a provider gets
        # paid twice for one day, so the claim deliberately stands.
        sched.set_schedule(db_session, verified_strategy,
                           local_time=NINE_AM, timezone_name=NY)
        db_session.commit()
        from app.services import pipeline_run

        def _boom(*a, **k):
            raise RuntimeError("provider down")

        monkeypatch.setattr(pipeline_run, "run", _boom)

        counts = self._sweep(db_session, WINTER_0900_NY)

        assert counts["errors"] == 1
        db_session.refresh(verified_strategy)
        assert verified_strategy.auto_run_last_fired_on == dt.date(2027, 1, 20)
