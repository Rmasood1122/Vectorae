"""Sends inside one dispatch burst are spaced, not simultaneous.

WHY: on 2026-11-24 the first real batch left in a single burst. `send_time.place`
had assigned 15 different minutes (17:04, 17:06, 17:08 ... 17:29) but
`dispatch-due-messages` only runs twice an hour (`_sweep(4)` with
`beat_sweep_minutes=30` -> minutes "4,34"), so one message went at 17:04 and the
other fourteen all became due before the 17:34 sweep and were enqueued together.
Fifteen first-touch emails arriving from one domain in the same second is the
pattern a receiving provider reads as bulk.

The burst cadence itself cannot simply be raised: reply polling runs at
`_sweep(0)` and dispatch at `_sweep(4)` deliberately, so a reply that arrived
since the last burst -- "stop" included -- is on record before the next step is
sent (`app/workers/celery_app.py`). The spacing therefore has to happen INSIDE
the burst, which is what `send_stagger_seconds` does.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.config import settings
from app.db import models as m
from app.services import sequence_engine as engine
from app.workers import outreach_tasks
from app.workers.outreach_tasks import dispatch_due_messages_impl
from tests.conftest import NOW


@pytest.fixture
def recorder():
    """Captures (message_id, countdown) in enqueue order."""
    calls: list[tuple[str, int]] = []

    def enqueue(mid, countdown):
        calls.append((mid, countdown))

    enqueue.calls = calls
    return enqueue


def _due(db, leads, count, base=None):
    """Make `count` messages all due, each a minute apart like place() does."""
    base = base or (NOW - timedelta(minutes=30))
    out = []
    for i in range(count):
        msg = db.execute(
            m.Message.__table__.select().where(m.Message.lead_id == leads[i % len(leads)].id)
        ).first()
        assert msg is not None, "fixture did not enrol enough leads"
        row = db.get(m.Message, msg.id)
        row.scheduled_at = base + timedelta(minutes=i)
        row.status = m.MessageStatus.SCHEDULED
        out.append(row)
    db.commit()
    return out


class TestTheBurstIsSpaced:
    def test_each_send_is_one_stagger_further_out(
            self, db_session, enrolled, verified_leads, verified_strategy, recorder,
            monkeypatch):
        monkeypatch.setattr(settings, "send_stagger_seconds", 60)
        _due(db_session, verified_leads, min(3, len(verified_leads)))

        out = dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        countdowns = [c for _mid, c in recorder.calls]
        assert countdowns == [i * 60 for i in range(len(out))], (
            "the burst did not space its sends")

    def test_the_first_one_is_not_delayed(
            self, db_session, enrolled, verified_leads, verified_strategy, recorder,
            monkeypatch):
        """Spacing must not cost latency on the first message of a burst."""
        monkeypatch.setattr(settings, "send_stagger_seconds", 120)
        _due(db_session, verified_leads, 1)

        dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        assert recorder.calls[0][1] == 0

    def test_zero_restores_the_old_simultaneous_burst(
            self, db_session, enrolled, verified_leads, verified_strategy, recorder,
            monkeypatch):
        """0 is the documented escape hatch, and it must mean "no countdown",
        not "countdown 0 on the first and spacing after"."""
        monkeypatch.setattr(settings, "send_stagger_seconds", 0)
        _due(db_session, verified_leads, min(3, len(verified_leads)))

        dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        assert {c for _mid, c in recorder.calls} == {0}


class TestItNeverOutlivesItsOwnSweep:
    def test_a_burst_that_would_overrun_the_sweep_defers_the_rest(
            self, db_session, enrolled, verified_leads, verified_strategy, recorder,
            monkeypatch):
        """The subtle failure this guards: a message still SCHEDULED when the
        NEXT sweep runs is enqueued again with countdown 0, and that copy
        transmits immediately. The claim makes the duplicate harmless but not
        the ordering, so the spacing would collapse precisely when the queue is
        longest. Anything that does not fit must wait instead.

        Numbers chosen so three messages genuinely overrun: window is
        5*60-60 = 240s, stagger 150s, so 0 and 150 fit and 300 does not. The
        first version of this test asked for four messages when the fixture
        only enrols three, so the cap never fired and it passed with the cap
        deleted.
        """
        # Pin the window directly. Deriving it from NOW's minute would make
        # this test's outcome depend on where the fixed clock happens to sit
        # relative to the sweep marks -- the M-69 trap.
        monkeypatch.setattr(outreach_tasks, "_stagger_window_seconds",
                            lambda now: 240)
        monkeypatch.setattr(settings, "send_stagger_seconds", 150)
        assert len(verified_leads) == 3, "this test needs exactly three due messages"
        _due(db_session, verified_leads, 3)

        out = dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        assert [c for _mid, c in recorder.calls] == [0, 150], (
            "a send was scheduled past the next sweep, where it would be "
            "re-enqueued with countdown 0 and lose its spacing")
        assert len(out) == 2, "the third message should wait for the next burst"

    def test_a_paused_campaign_does_not_consume_a_slot(
            self, db_session, enrolled, verified_leads, verified_strategy, recorder,
            monkeypatch):
        """The countdown counts ENQUEUED messages, not rows examined. If a
        skipped row advanced the position, a paused campaign would punch gaps
        into everyone else's spacing and shrink the burst."""
        monkeypatch.setattr(settings, "send_stagger_seconds", 60)
        verified_strategy.campaign_state = engine.CAMPAIGN_PAUSED_BOUNCE
        db_session.commit()
        _due(db_session, verified_leads, min(2, len(verified_leads)))

        out = dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        assert out == [] and recorder.calls == []


class TestFollowUpsAreNotStaggered:
    """The advisory review on #302 caught this, and it is the reason the
    stagger is safe at all.

    Reply polling runs at `_sweep(0)` and dispatch at `_sweep(4)` so a reply
    that arrived before the burst -- "stop" included -- is on record before the
    next step is sent. Delaying a send inside the burst stretches the gap
    between that poll and the send from ~4 minutes to the whole window (29 at
    the defaults). For a FOLLOW-UP that is a real regression: a lead could
    reply "stop" at :05, their step-2 could be dispatched at :04 with a
    1,200 s countdown, reach them at :24, and `EnrollmentStatus.STOPPED` could
    not fire because nothing polls until :30.

    A step-1 message cannot race a reply -- the lead has not been written to in
    this sequence -- so only first touch is spaced.
    """

    def test_a_follow_up_is_sent_with_no_countdown(
            self, db_session, enrolled, verified_leads, verified_strategy, recorder,
            monkeypatch):
        monkeypatch.setattr(settings, "send_stagger_seconds", 60)
        msgs = _due(db_session, verified_leads, 3)
        for row in msgs:
            row.step_no = 2
        db_session.commit()

        out = dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        assert len(out) == 3, "follow-ups must still all be dispatched"
        assert [c for _mid, c in recorder.calls] == [0, 0, 0], (
            "a follow-up was delayed, which widens the reply-to-send gap from "
            "~4 min to the whole sweep window")

    def test_a_follow_up_does_not_consume_a_first_touch_slot(
            self, db_session, enrolled, verified_leads, verified_strategy, recorder,
            monkeypatch):
        """The countdown counts staggered FIRST-TOUCH sends. If a follow-up
        advanced that counter it would punch a gap into the first-touch
        spacing and shrink the burst for no reason."""
        monkeypatch.setattr(settings, "send_stagger_seconds", 60)
        msgs = _due(db_session, verified_leads, 3)
        msgs[1].step_no = 2          # a follow-up in the middle of the queue
        db_session.commit()

        dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        countdowns = [c for _mid, c in recorder.calls]
        assert countdowns == [0, 0, 60], (
            f"first touch should be 0 then 60 with the follow-up at 0; got {countdowns}")


class TestTheWindowIsMeasuredNotAssumed:
    """`dispatch_due_messages_impl` is also called by hand -- POST
    /strategies/{id}/run-outbound (the "Run Pipeline" button) and the
    `run_outbound` connector tool. The advisory review on #302 caught that the
    window was computed as if a sweep had just started, so a manual run at :30
    would schedule sends out to :59 and the :34 sweep would re-enqueue every
    one of them with countdown 0 -- collapsing exactly what the cap exists to
    protect.
    """

    @pytest.mark.parametrize("minute,second,sweep,expect", [
        # Beat's own case: dispatch fires at :04, next sweep :34 -> 30 min.
        (4, 0, 30, 30 * 60 - 60),
        # A manual run four minutes before the next sweep gets four minutes.
        (30, 0, 30, 4 * 60 - 60),
        # Seconds count: the same run 30s later gets 30s less.
        (30, 30, 30, 4 * 60 - 30 - 60),
        # Past the last mark of the hour, it wraps to :04 next hour.
        (50, 0, 30, 14 * 60 - 60),
        # A manual run inside the final minute never returns a negative.
        (33, 30, 30, 0),
    ])
    def test_window_is_time_until_the_next_sweep(
            self, minute, second, sweep, expect, monkeypatch):
        monkeypatch.setattr(settings, "beat_sweep_minutes", sweep)
        at = NOW.replace(minute=minute, second=second)
        assert outreach_tasks._stagger_window_seconds(at) == expect

    def test_a_manual_run_just_before_a_sweep_staggers_almost_nothing(
            self, db_session, enrolled, verified_leads, verified_strategy, recorder,
            monkeypatch):
        """The reviewer's scenario, end to end: a run at :33:30 has 0s of
        window, so only the first message goes and the rest wait for the
        sweep. Better a short burst than silently collapsed spacing."""
        monkeypatch.setattr(settings, "send_stagger_seconds", 60)
        _due(db_session, verified_leads, 3)

        out = dispatch_due_messages_impl(
            db_session, now=NOW.replace(minute=33, second=30), enqueue=recorder)

        assert [c for _mid, c in recorder.calls] == [0]
        assert len(out) == 1, "a send was scheduled past the next sweep"
