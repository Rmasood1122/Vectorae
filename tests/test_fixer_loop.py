"""The loop over published findings.

What a loop gets wrong, and what these pin:

* it re-attempts the same finding for ever, so one unfixable defect becomes
  an infinite spend;
* it keeps going after the Doctor's sweep was not trusted, so it acts on
  findings nobody can stand behind;
* it forgets what it already tried when the process restarts;
* it makes an unbounded number of writes in one pass.
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine

from auditor import collect as c
from auditor import persist
from auditor import run as rn
from auditor.domains import sending
from fixer import dispatch as dp
from fixer import hands as hd
from fixer import loop as lp

NOW = "2026-12-18T19:00:00+00:00"

YOUNG = {"count": 1, "active_count": 1, "accounts": [
    {"id": "mb-1", "email_address": "a@example.com", "display_name": "A Person",
     "daily_limit": 25, "is_active": True, "sends_today": 0,
     "created_at": "2026-12-16T17:00:00+00:00"}]}
CALMED = {**YOUNG, "accounts": [{**YOUNG["accounts"][0], "daily_limit": 20}]}
QUIET = {"total": 0, "limit": 50, "offset": 0, "has_more": False, "items": []}
APPROVAL = {"status": "approved", "valid_until": "2026-12-18T23:59:59+00:00",
            "approved_channels": ["email"], "queued": {}, "queued_total": 0}


def _world(boxes):
    return {"list_smtp_accounts": boxes, "list_messages": QUIET,
            "get_send_approval_state": APPROVAL, "get_pre_auth": {"active": False}}


@pytest.fixture()
def engine():
    eng = create_engine("sqlite://")
    persist.METADATA.create_all(eng)
    return eng


def _report(boxes, engine):
    store = persist.SqlStore(engine)
    return rn.sweep(c.FixtureCollector(data=_world(boxes)), domains=[sending],
                    now=NOW, store=store)


def _context(boxes):
    return {"warmup_daily_cap": sending.WARMUP_DAILY_CAP,
            "mailboxes": boxes["accounts"]}


class TestItActsOnlyOnATrustedSweep:
    def test_an_untrusted_sweep_is_not_acted_on_at_all(self, engine):
        """The Doctor could not stand behind its own findings, so the Fixer
        must not act on them."""
        store = persist.SqlStore(engine)
        report = rn.sweep(c.FixtureCollector(data={}), domains=[sending],
                          now=NOW, store=store)
        assert not report.verdict.passed
        hands = hd.RecordingHands()
        result = lp.run(report, source=c.FixtureCollector(data=_world(YOUNG)),
                        domains=[sending], now=NOW, hands=hands, engine=engine)
        assert result.skipped_reason == "sweep_not_trusted"
        assert hands.performed == []
        assert result.outcomes == []


class TestItAttemptsEachFindingOnce:
    def test_a_fix_runs_and_is_recorded(self, engine):
        report = _report(YOUNG, engine)
        hands = hd.RecordingHands()
        result = lp.run(report, source=c.FixtureCollector(data=_world(CALMED)),
                        domains=[sending], now=NOW, hands=hands, engine=engine,
                        context=_context(YOUNG))
        assert any(o.result == dp.FIXED for o in result.outcomes), result.outcomes
        assert len(hands.performed) == 1

    def test_the_same_finding_is_not_attempted_twice(self, engine):
        """One unfixable defect must not become an infinite spend."""
        report = _report(YOUNG, engine)
        hands = hd.RecordingHands()
        # First pass: the change does not take, so it is reversed.
        lp.run(report, source=c.FixtureCollector(data=_world(YOUNG)),
               domains=[sending], now=NOW, hands=hands, engine=engine,
               context=_context(YOUNG))
        before = len(hands.performed)
        again = _report(YOUNG, engine)
        result = lp.run(again, source=c.FixtureCollector(data=_world(YOUNG)),
                        domains=[sending], now=NOW, hands=hands, engine=engine,
                        context=_context(YOUNG))
        assert len(hands.performed) == before, "it tried again"
        assert all(o.result == lp.ALREADY_ATTEMPTED for o in result.outcomes)

    def test_the_memory_survives_a_restart(self, engine):
        """Otherwise a restart re-attempts everything."""
        report = _report(YOUNG, engine)
        lp.run(report, source=c.FixtureCollector(data=_world(YOUNG)),
               domains=[sending], now=NOW, hands=hd.RecordingHands(),
               engine=engine, context=_context(YOUNG))
        fresh = hd.RecordingHands()
        again = _report(YOUNG, engine)
        lp.run(again, source=c.FixtureCollector(data=_world(YOUNG)),
               domains=[sending], now=NOW, hands=fresh, engine=engine,
               context=_context(YOUNG))
        assert fresh.performed == []

    def test_a_person_can_clear_an_attempt_to_let_it_retry(self, engine):
        report = _report(YOUNG, engine)
        lp.run(report, source=c.FixtureCollector(data=_world(YOUNG)),
               domains=[sending], now=NOW, hands=hd.RecordingHands(),
               engine=engine, context=_context(YOUNG))
        fp = report.published[0].fingerprint
        lp.clear_attempts(engine, fp)
        fresh = hd.RecordingHands()
        again = _report(YOUNG, engine)
        lp.run(again, source=c.FixtureCollector(data=_world(CALMED)),
               domains=[sending], now=NOW, hands=fresh, engine=engine,
               context=_context(YOUNG))
        assert fresh.performed


class TestTheWriteCap:
    def test_the_loop_stops_at_the_cap(self, engine):
        many = {"count": 30, "active_count": 30, "accounts": [
            {"id": f"mb-{i}", "email_address": f"a{i}@example.com",
             "display_name": "A Person", "daily_limit": 25, "is_active": True,
             "sends_today": 0, "created_at": "2026-12-16T17:00:00+00:00"}
            for i in range(30)]}
        report = _report(many, engine)
        hands = hd.RecordingHands()
        result = lp.run(report, source=c.FixtureCollector(data=_world(many)),
                        domains=[sending], now=NOW, hands=hands, engine=engine,
                        context=_context(many), max_writes=5)
        assert len(hands.performed) <= 5
        assert result.stopped_at_cap

    def test_the_default_cap_is_small(self):
        assert lp.MAX_WRITES_PER_PASS <= 20


class TestNothingWritesWithoutHands:
    def test_the_default_loop_changes_nothing(self, engine):
        report = _report(YOUNG, engine)
        result = lp.run(report, source=c.FixtureCollector(data=_world(CALMED)),
                        domains=[sending], now=NOW, engine=engine,
                        context=_context(YOUNG))
        assert all(o.result != dp.FIXED for o in result.outcomes)
        assert any("no hands" in (o.detail or "") for o in result.outcomes)


class TestTheLiveHands:
    def test_connector_hands_call_the_tool_they_are_given(self):
        calls = []
        hands = hd.ConnectorHands(caller=lambda tool, **kw: calls.append((tool, kw)) or {"ok": 1})
        hands.write("pause_sequence", sequence_id="q1")
        assert calls == [("pause_sequence", {"sequence_id": "q1"})]

    def test_connector_hands_still_obey_the_permitted_set(self):
        hands = hd.ConnectorHands(caller=lambda tool, **kw: {"ok": 1})
        with pytest.raises(hd.NotPermitted):
            hands.write("approve_message", message_id="m-1")

    def test_connector_hands_need_a_caller(self):
        """No caller means no credential means no write -- it must raise,
        not quietly succeed."""
        with pytest.raises(hd.HandsNotAttached):
            hd.ConnectorHands(caller=None).write("pause_sequence", sequence_id="q")


class TestThePlanItselfIsBounded:
    """Found by the cap test failing: the cap was checked BETWEEN findings,
    so one finding whose plan held 30 steps made 60 writes inside a budget
    of 5. A single finding could make unbounded changes.
    """

    def _many(self, n):
        return {"count": n, "active_count": n, "accounts": [
            {"id": f"mb-{i}", "email_address": f"a{i}@example.com",
             "display_name": "A Person", "daily_limit": 25, "is_active": True,
             "sends_today": 0, "created_at": "2026-12-16T17:00:00+00:00"}
            for i in range(n)]}

    def test_a_plan_bigger_than_the_remaining_budget_is_REFUSED_whole(self, engine):
        """Refused, not truncated: half a repair leaves a state nobody
        designed."""
        boxes = self._many(30)
        report = _report(boxes, engine)
        hands = hd.RecordingHands()
        result = lp.run(report, source=c.FixtureCollector(data=_world(boxes)),
                        domains=[sending], now=NOW, hands=hands, engine=engine,
                        context=_context(boxes), max_writes=5)
        assert hands.performed == []
        assert result.stopped_at_cap
        assert any("deferred whole" in (o.detail or "") for o in result.outcomes)

    def test_a_plan_that_fits_still_runs(self, engine):
        boxes = self._many(3)
        calmed = {**boxes, "accounts": [{**a, "daily_limit": 20}
                                        for a in boxes["accounts"]]}
        report = _report(boxes, engine)
        hands = hd.RecordingHands()
        lp.run(report, source=c.FixtureCollector(data=_world(calmed)),
               domains=[sending], now=NOW, hands=hands, engine=engine,
               context=_context(boxes), max_writes=5)
        assert len(hands.performed) == 3
