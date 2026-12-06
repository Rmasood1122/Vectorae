"""Closing the first-touch race STRUCTURALLY (docs/features/first-touch-suppression.md).

WHAT WAS LEFT OPEN. `first_touch_guard` decides correctly, but
`send_message_impl` claims a message by moving it to SENDING ~400 lines AFTER
that gate runs. Two step-1 rows for one lead dispatched CONCURRENTLY could
therefore both pass the gate before either claimed, and both send. Counting
SENDING narrowed the window to one worker's own check-to-claim span; it did not
close it. `CELERY_CONCURRENCY` is 1 today, so sends serialise -- that is
CONFIGURATION, not structure, and raising concurrency silently re-opened it.
Concurrent dispatch is the NORMAL case here, not a rare one: `send_time`
spreads by `spread_key=lead.id`, so every sequence picks the same minute for
the same lead (142 leads were armed with 2-5 openers at an identical
timestamp).

THE TWO HALVES PINNED HERE
1. A partial UNIQUE INDEX makes the DATABASE arbitrate the claim: at most one
   message per (lead_id, channel) may sit in SENDING as a live first touch, so
   of two simultaneous claims exactly one can win. The loser's claim raises
   IntegrityError and is cancelled exactly as the gate cancels.
2. A tight RE-CHECK immediately before the claim catches the sibling that
   completed (reached SENT) between the gate and the claim, where no row is
   SENDING for the index to collide with.

WHY THE PREDICATE IS `status = 'sending'` AND NOT `IN ('sent', 'sending')`
Measured, not assumed. A predicate including SENT makes the index forbid two
live step-1 rows for one lead on one channel in the SAME sequence as well --
a shape `first_touch_guard.earlier_first_touch` deliberately PERMITS (a
resend, a re-enrolment, a repaired send) and one that existing fixtures build.
Probed on this branch, it turned 9 cases red across 3 files, 6 of them in
`tests/test_compliance.py` and `tests/test_deliverability_autopilot.py` --
both SEALED by `evals/compliance_testset.yaml`, so a feature task may neither
edit them (R-G1) nor weaken them (R-G2). It would also have made the migration
undeployable against any account already holding two SENT openers, failing
`alembic upgrade head` in the API entrypoint and crash-looping it (M-35,
M-67). SENDING-only is what the race actually needs: 160 cases pass with it.
The test below pins that choice in both directions, so restoring SENT to the
predicate fails here rather than in a sealed file.

Offline and deterministic; every clock value is pinned (M-69). The constraint
tests assert on the SQLAlchemy `IntegrityError` TYPE, never on vendor message
text, because SQLite and PostgreSQL word it differently (M-27, M-100).
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.db import models as m
from app.services import first_touch_guard as guard
from app.services import sequence_completion
from app.workers import outreach_tasks as tasks
from tests.conftest import NOW


def _second_sequence(db, strategy, channel=m.ChannelType.EMAIL, name="Second cadence"):
    seq = m.Sequence(strategy_id=strategy.id, channel=channel, name=name,
                     status=m.SequenceStatus.ACTIVE,
                     booking_url="https://calendly.com/founder/intro")
    db.add(seq)
    db.flush()
    for step_no, delay in [(1, 0), (2, 3)]:
        db.add(m.SequenceStep(sequence_id=seq.id, step_no=step_no,
                              template=f"Step {step_no} brief", delay_days=delay))
    db.commit()
    return seq


def _step(db, sequence, lead, step_no=1, status=m.MessageStatus.SCHEDULED):
    return db.execute(select(m.Message).where(
        m.Message.sequence_id == sequence.id, m.Message.lead_id == lead.id,
        m.Message.step_no == step_no, m.Message.status == status,
    )).scalars().first()


def _enrollment(db, sequence, lead):
    return db.execute(select(m.SequenceEnrollment).where(
        m.SequenceEnrollment.sequence_id == sequence.id,
        m.SequenceEnrollment.lead_id == lead.id)).scalar_one()


def _row(lead, sequence_id, **kw):
    """A bare message row, so a constraint can be probed without the engine."""
    fields = dict(sequence_id=sequence_id, lead_id=lead.id,
                  channel=m.ChannelType.EMAIL, step_no=1, template="t",
                  status=m.MessageStatus.SENDING, origin=None)
    fields.update(kw)
    return m.Message(**fields)


# --------------------------------------------------------------------------
# The index itself: what the database will and will not hold
# --------------------------------------------------------------------------


class TestTheIndexIsDeclared:
    def test_it_exists_on_the_model_with_the_columns_that_arbitrate(self):
        """Structural: a later edit to `Message.__table_args__` that drops or
        renames this index fails here rather than silently re-opening the
        race, which no behavioural test could see while CELERY_CONCURRENCY=1."""
        index = next((i for i in m.Message.__table__.indexes
                      if i.name == guard.INDEX_NAME), None)
        assert index is not None, (
            f"{guard.INDEX_NAME} is gone from Message.__table_args__")
        assert index.unique is True, "a non-unique index arbitrates nothing"
        assert [c.name for c in index.columns] == ["lead_id", "channel", "step_no"]

    def test_the_predicate_is_sending_only_on_both_dialects(self):
        """Pins the measured choice. Adding SENT turns 6 SEALED cases red
        (R-G1/R-G2) and makes the migration fail on any account already
        holding two SENT openers (M-35, M-67). See this module's docstring."""
        index = next(i for i in m.Message.__table__.indexes
                     if i.name == guard.INDEX_NAME)
        for dialect in ("sqlite", "postgresql"):
            clause = str(index.dialect_options[dialect]["where"])
            assert "'sending'" in clause, (dialect, clause)
            assert "'sent'" not in clause, (
                f"{dialect}: SENT in the predicate forbids a same-sequence "
                f"resend and breaks sealed tests -- {clause}")
            assert "origin IS NULL" in clause, (dialect, clause)
            assert "step_no = 1" in clause, (dialect, clause)


class TestTheDatabaseRefusesASecondLiveOpener:
    def test_two_sequences_cannot_both_hold_this_person_in_sending(
            self, db_session, enrolled, verified_leads):
        """The race, arbitrated by the database rather than by timing. Asserts
        the IntegrityError TYPE, not its text: SQLite and PostgreSQL word a
        unique violation differently (M-27)."""
        lead = verified_leads[0]
        other = _second_sequence(db_session, db_session.get(m.Strategy, enrolled.strategy_id))
        db_session.add(_row(lead, enrolled.id))
        db_session.commit()

        db_session.add(_row(lead, other.id))
        with pytest.raises(IntegrityError):
            db_session.commit()
        db_session.rollback()

    def test_a_claim_that_would_be_the_second_sending_row_is_refused(
            self, db_session, enrolled, verified_leads):
        """The real shape: the loser's row is SCHEDULED and its claim UPDATEs
        it to SENDING. The index must fire on the UPDATE, not only on INSERT."""
        lead = verified_leads[0]
        other = _second_sequence(db_session, db_session.get(m.Strategy, enrolled.strategy_id))
        db_session.add(_row(lead, enrolled.id))
        loser = _row(lead, other.id, status=m.MessageStatus.SCHEDULED)
        db_session.add(loser)
        db_session.commit()

        loser.status = m.MessageStatus.SENDING
        with pytest.raises(IntegrityError):
            db_session.commit()
        db_session.rollback()


class TestTheIndexLeavesEverythingElseAlone:
    """Each of these is a shape the product permits. A predicate that forbids
    one of them is too wide, and these fail before a sealed test does."""

    def test_two_sent_openers_are_held_so_history_and_sealed_fixtures_survive(
            self, db_session, enrolled, verified_leads):
        """The deciding constraint on the predicate. `_history()` in
        tests/test_conversion_probability.py builds 5-6 SENT step-1 rows for
        one lead in one sequence, and the sealed test_compliance.py and
        test_deliverability_autopilot.py build the same shape."""
        lead = verified_leads[0]
        db_session.add(_row(lead, enrolled.id, status=m.MessageStatus.SENT, sent_at=NOW))
        db_session.add(_row(lead, enrolled.id, status=m.MessageStatus.SENT, sent_at=NOW))
        db_session.commit()   # must not raise

    def test_a_reply_or_re_engagement_touch_is_not_a_cold_opener(
            self, db_session, enrolled, verified_leads):
        lead = verified_leads[0]
        db_session.add(_row(lead, enrolled.id))
        db_session.add(_row(lead, enrolled.id, origin="re_engagement"))
        db_session.commit()   # must not raise

    def test_a_second_channel_is_deliberate_multi_channel(
            self, db_session, enrolled, verified_leads):
        lead = verified_leads[0]
        db_session.add(_row(lead, enrolled.id))
        db_session.add(_row(lead, enrolled.id, channel=m.ChannelType.LINKEDIN))
        db_session.commit()   # must not raise

    def test_a_follow_up_is_supposed_to_arrive_after_an_earlier_message(
            self, db_session, enrolled, verified_leads):
        lead = verified_leads[0]
        db_session.add(_row(lead, enrolled.id))
        db_session.add(_row(lead, enrolled.id, step_no=2))
        db_session.commit()   # must not raise

    def test_another_person_is_unaffected(self, db_session, enrolled, verified_leads):
        db_session.add(_row(verified_leads[0], enrolled.id))
        db_session.add(_row(verified_leads[1], enrolled.id))
        db_session.commit()   # must not raise


# --------------------------------------------------------------------------
# The send path: the race window, injected
# --------------------------------------------------------------------------


class TestTheSendPathClosesTheWindow:
    @pytest.fixture()
    def two_cadences(self, db_session, enrolled, verified_leads, fake_channel, fake_claude):
        from app.services.sequence_engine import enroll_leads

        other = _second_sequence(db_session, db_session.get(m.Strategy, enrolled.strategy_id))
        enroll_leads(db_session, other, now=NOW)
        return enrolled, other

    @staticmethod
    def _blind_the_gate(monkeypatch):
        """Let the FIRST lookup (the gate, ~400 lines up) see nothing, and
        every later one tell the truth. That IS the race window: the sibling
        went out after this worker's gate ran and before it claimed. Without
        it the gate cancels first and the claim is never reached, so the
        structural half would never be exercised."""
        real = guard.earlier_first_touch
        calls = {"n": 0}

        def blinded(db, lead, message):
            calls["n"] += 1
            return None if calls["n"] == 1 else real(db, lead, message)

        monkeypatch.setattr(guard, "earlier_first_touch", blinded)
        return calls

    def test_a_sibling_that_completed_mid_flight_is_caught_at_the_claim(
            self, db_session, two_cadences, verified_leads, fake_channel, monkeypatch):
        """The half the index cannot cover: the sibling reached SENT, so no row
        is in SENDING to collide with. The tight re-check is what catches it."""
        first_seq, second_seq = two_cadences
        lead = verified_leads[0]
        assert tasks.send_message_impl(db_session, _step(db_session, first_seq, lead).id,
                                       channel=fake_channel, now=NOW) == "sent"
        assert len(fake_channel.sent) == 1

        calls = self._blind_the_gate(monkeypatch)
        second = _step(db_session, second_seq, lead)
        result = tasks.send_message_impl(db_session, second.id, channel=fake_channel, now=NOW)

        assert calls["n"] >= 2, "the claim never re-checked -- the window is still open"
        assert result == guard.SEND_RESULT_RACE
        assert len(fake_channel.sent) == 1, "a second opener left the system"
        db_session.refresh(second)
        assert second.status is m.MessageStatus.CANCELLED
        assert second.sent_at is None

    def test_a_simultaneous_claim_is_refused_by_the_index_not_by_timing(
            self, db_session, two_cadences, verified_leads, fake_channel, monkeypatch):
        """Both halves blinded: the sibling sits in SENDING (a worker mid-send)
        and this worker's every lookup sees nothing, so only the database can
        stop it. Proves the IntegrityError is handled, not raised to Celery."""
        first_seq, second_seq = two_cadences
        lead = verified_leads[0]
        sibling = _step(db_session, first_seq, lead)
        sibling.status = m.MessageStatus.SENDING
        db_session.commit()
        monkeypatch.setattr(guard, "earlier_first_touch", lambda *a, **k: None)

        second = _step(db_session, second_seq, lead)
        result = tasks.send_message_impl(db_session, second.id, channel=fake_channel, now=NOW)

        assert result == guard.SEND_RESULT_RACE
        assert fake_channel.sent == [], "the loser of the race transmitted"
        db_session.refresh(second)
        assert second.status is m.MessageStatus.CANCELLED
        assert second.error.startswith(guard.ERROR_PREFIX)

    def test_the_loser_is_not_reported_as_an_ordinary_lost_claim(
            self, db_session, two_cadences, verified_leads, fake_channel, monkeypatch):
        """`lost_claim_race` leaves the enrollment RUNNING -- correct when
        another worker took the same row and will send it, wrong here: nothing
        will ever send this sequence's opener, so step 2 would go out as a
        follow-up to a conversation that never happened (the defect already
        fixed for rejected first touches)."""
        first_seq, second_seq = two_cadences
        lead = verified_leads[0]
        sibling = _step(db_session, first_seq, lead)
        sibling.status = m.MessageStatus.SENDING
        db_session.commit()
        monkeypatch.setattr(guard, "earlier_first_touch", lambda *a, **k: None)

        second = _step(db_session, second_seq, lead)
        result = tasks.send_message_impl(db_session, second.id, channel=fake_channel, now=NOW)
        assert result != "lost_claim_race"

        enrollment = _enrollment(db_session, second_seq, lead)
        db_session.refresh(enrollment)
        assert enrollment.status is m.EnrollmentStatus.STOPPED
        assert enrollment.stop_reason == guard.STOP_REASON
        assert _step(db_session, second_seq, lead, step_no=2) is None

    def test_the_race_stop_reads_as_a_decision_not_an_unauthorised_drop(self):
        category = sequence_completion.categorize(guard.STOP_REASON)
        assert category == sequence_completion.SUPPRESSED
        assert category in sequence_completion.AUTHORISED

    def test_the_race_audit_decision_fits_its_column(self):
        """M-100: compliance_audit_log.decision is String(30) and SQLite does
        not enforce the length, so a longer value passes the whole offline
        suite and fails on PostgreSQL at the first insert."""
        length = m.ComplianceAuditLog.__table__.c.decision.type.length
        assert len(guard.AUDIT_RACE) <= length, (guard.AUDIT_RACE, length)

    def test_an_uncontested_opener_still_sends(self, db_session, two_cadences,
                                               verified_leads, fake_channel):
        """The gate and the index must cost a normal send nothing."""
        first_seq, _ = two_cadences
        assert tasks.send_message_impl(db_session,
                                       _step(db_session, first_seq, verified_leads[0]).id,
                                       channel=fake_channel, now=NOW) == "sent"
        assert len(fake_channel.sent) == 1
