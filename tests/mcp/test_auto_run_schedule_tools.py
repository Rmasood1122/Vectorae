"""The two connector tools that put the pipeline on a daily clock.

WHY THIS FILE IS SHAPED AROUND THE SUCCESS PATH (M-91)
Five SMTP connector tools once shipped crashing on SUCCESS -- a wrong context
attribute and a mis-called `audit` -- while their tests were green, because
every test exercised only a REFUSAL path (bad id, missing scope) and never
reached the code after it. Two of them committed their change BEFORE the bad
`audit` call raised, so a retrying model duplicated rows with no audit trail.
So each tool here is called for real, its RESULT is read, and its one audit
row is asserted.

The same trap has a second mouth, and this file fell into it while being
written: every call was refused for want of the write scope, so the REFUSAL
tests passed for entirely the wrong reason. `WRITE` is therefore passed
explicitly on every call, and `TestScope` asserts separately that the scope
really is required (M-89).

Also pinned, because these tools are the only way to switch the feature on
today -- there is no web UI yet (docs/features/auto-run-schedule.md):
  * "EST" is refused through the TOOL, not only through the service;
  * another account's strategy is refused (R-C4);
  * clearing is idempotent and says which case it was.
"""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import pipeline_schedule as sched
from tests.mcp.conftest import call_tool, data, error_text

NY = "America/New_York"
#: Both tools are WRITES.
WRITE = "leadpilot:read leadpilot:write"


def _set(user, strategy_id, local_time="09:00", timezone=NY):
    return call_tool(user, "set_auto_run_schedule",
                     {"strategy_id": str(strategy_id), "local_time": local_time,
                      "timezone": timezone}, scope=WRITE)


def _clear(user, strategy_id):
    return call_tool(user, "clear_auto_run_schedule",
                     {"strategy_id": str(strategy_id)}, scope=WRITE)


def _audits(db, tool: str):
    return db.execute(select(m.SecurityAuditEvent).where(
        m.SecurityAuditEvent.action == f"mcp.{tool}")).scalars().all()


def _strategy(db, world):
    strategy = world.mine.strategy
    strategy.status = m.StrategyStatus.VERIFIED
    db.commit()
    return strategy


class TestSetting:
    def test_setting_a_schedule_returns_it_and_writes_one_audit_row(
            self, world, db_session):
        strategy = _strategy(db_session, world)

        out = data(_set(world.me, strategy.id))

        # The RESULT is read, not just "it did not raise" (M-91).
        assert out["enabled"] is True
        assert out["local_time"] == "09:00"
        assert out["timezone"] == NY
        assert "09:00" in out["summary"] and NY in out["summary"]

        db_session.refresh(strategy)
        assert strategy.auto_run_local_time == dt.time(9, 0)
        assert strategy.auto_run_timezone == NY

        audits = _audits(db_session, "set_auto_run_schedule")
        assert len(audits) == 1
        assert audits[0].details_json["outcome"] == "scheduled"
        assert audits[0].details_json["actor_channel"] == "mcp"

    def test_calling_it_again_moves_the_schedule(self, world, db_session):
        strategy = _strategy(db_session, world)
        _set(world.me, strategy.id)

        out = data(_set(world.me, strategy.id, local_time="14:30",
                        timezone="Asia/Karachi"))

        assert out["local_time"] == "14:30"
        assert out["timezone"] == "Asia/Karachi"
        assert len(_audits(db_session, "set_auto_run_schedule")) == 2

    @pytest.mark.parametrize("zone", ["EST", "PST", "UTC-5", "Not/AZone"])
    def test_a_zone_that_cannot_follow_daylight_saving_is_refused(
            self, world, db_session, zone):
        # The service refuses these; this asserts the TOOL surfaces the
        # refusal as a readable error rather than a traceback, because the
        # connector is how this gets switched on today.
        strategy = _strategy(db_session, world)
        assert error_text(_set(world.me, strategy.id, timezone=zone))
        db_session.refresh(strategy)
        assert strategy.auto_run_timezone is None, "a refused zone was stored anyway"

    @pytest.mark.parametrize("bad_time", ["9am", "25:00", "09", ""])
    def test_a_time_that_is_not_hh_mm_is_refused(self, world, db_session, bad_time):
        strategy = _strategy(db_session, world)
        assert error_text(_set(world.me, strategy.id, local_time=bad_time))
        db_session.refresh(strategy)
        assert strategy.auto_run_local_time is None

    def test_another_accounts_strategy_is_refused(self, world, db_session):
        # R-C4. `theirs` belongs to the other tenant; a write tool must not
        # reach it, and must not say it exists.
        theirs = world.theirs.strategy
        assert error_text(_set(world.me, theirs.id))
        db_session.refresh(theirs)
        assert theirs.auto_run_local_time is None


class TestClearing:
    def test_clearing_a_live_schedule_reports_it_and_audits_it(
            self, world, db_session):
        strategy = _strategy(db_session, world)
        _set(world.me, strategy.id)

        out = data(_clear(world.me, strategy.id))

        assert out["enabled"] is False
        assert out["was_enabled"] is True
        db_session.refresh(strategy)
        assert sched.describe(strategy)["enabled"] is False
        audits = _audits(db_session, "clear_auto_run_schedule")
        assert len(audits) == 1
        assert audits[0].details_json["outcome"] == "cleared"

    def test_clearing_an_unscheduled_strategy_succeeds_and_says_so(
            self, world, db_session):
        # Idempotent on purpose: a model that retries must not get an error
        # that reads like a failure when the end state is already correct.
        strategy = _strategy(db_session, world)
        out = data(_clear(world.me, strategy.id))
        assert out["enabled"] is False
        assert out["was_enabled"] is False
        assert _audits(db_session, "clear_auto_run_schedule")[0] \
            .details_json["outcome"] == "already_off"


class TestScope:
    def test_both_tools_need_the_write_scope(self, world, db_session):
        """A read-scoped token must not reach either.

        M-89's defect was exactly this: a write tool a read token could call,
        because its module was missing from server.py's hand-written scope
        union. These two live in `campaigns.WRITE_TOOLS`, which IS in that
        union -- and this is what proves it, rather than the union being
        recomputed, which would only re-derive the bug.
        """
        strategy = _strategy(db_session, world)
        for name, args in (
            ("set_auto_run_schedule",
             {"strategy_id": str(strategy.id), "local_time": "09:00", "timezone": NY}),
            ("clear_auto_run_schedule", {"strategy_id": str(strategy.id)}),
        ):
            refused = call_tool(world.me, name, args)  # read scope only
            assert refused.is_error, f"{name} ran without leadpilot:write"
        db_session.refresh(strategy)
        assert strategy.auto_run_local_time is None


class TestSchedulingDoesNotAuthoriseSending:
    """GAP-LV-09's second mouth: a STOP must not be undone by an unrelated act.

    `cancel()` revokes the standing daily approvals the beat minted and the
    beat refuses to approve again while the owner's latest decision since
    pre-authorizing is a DECLINE -- so a stop survives the day boundary. But
    `set_auto_run_schedule` used to call `send_approval_pre_auth.create_or_replace`
    as a silent side effect, and `create_or_replace` DELETES the old row and
    inserts a new one. Two things followed, neither mentioned in the tool's
    description or its summary:

      1. a 30-day send authorization appeared from an act that only asked for
         a CLOCK, so the owner's cancel was reversed by scheduling a run; and
      2. the new row carries a new `created_at`, which is the anchor
         `_declined_since_authorizing` measures declines from -- so an earlier
         DECLINE stopped counting and the next morning's beat approved again.

    The REST route `PUT /strategies/{id}/auto-run` never did this, so route
    and tool disagreed about whether scheduling grants authority to send
    (M-93's shape). Scheduling is a clock; authorizing a send is a decision a
    person makes. The tool must take no send authority of its own.
    """

    @staticmethod
    def _enable_pre_auth(monkeypatch):
        """Pre-auth is OFF by default, and while it is off `create_or_replace`
        raises PreAuthError, which the side effect swallowed -- so the defect
        is invisible unless the gate is ON, as it is on this deployment."""
        import app.services.system_settings as ss
        real = ss.get

        def _patched(db, key):
            from app.services import send_approval_pre_auth as svc
            if key == svc.SETTING_KEY:
                return True
            return real(db, key)

        monkeypatch.setattr(ss, "get", _patched)

    def test_scheduling_does_not_create_a_send_pre_authorization(
            self, world, db_session, monkeypatch):
        self._enable_pre_auth(monkeypatch)
        strategy = _strategy(db_session, world)
        from app.services import send_approval_pre_auth as svc
        assert svc.get_active(db_session, world.me.id) is None, "precondition"

        out = data(_set(world.me, strategy.id))
        assert out["enabled"] is True, "the schedule itself must still be set"

        db_session.expire_all()
        assert svc.get_active(db_session, world.me.id) is None, (
            "set_auto_run_schedule granted a 30-day send pre-authorization that "
            "nobody asked for: scheduling a pipeline run is a clock, not consent "
            "to send unattended mail for a month"
        )

    def test_scheduling_does_not_reverse_a_cancelled_pre_authorization(
            self, world, db_session, monkeypatch):
        """The owner's stop, then a scheduling call. The stop must hold."""
        self._enable_pre_auth(monkeypatch)
        strategy = _strategy(db_session, world)
        from app.services import send_approval_pre_auth as svc

        svc.create_or_replace(db_session, world.me.id,
                              actor_id=world.me.id, days=30)
        db_session.commit()
        assert svc.get_active(db_session, world.me.id) is not None

        svc.cancel(db_session, world.me.id)          # the owner presses stop
        db_session.commit()
        assert svc.get_active(db_session, world.me.id) is None, "precondition"

        data(_set(world.me, strategy.id))

        db_session.expire_all()
        assert svc.get_active(db_session, world.me.id) is None, (
            "a cancelled send pre-authorization came back because the owner "
            "scheduled a pipeline run -- 'stop' did not stop"
        )
