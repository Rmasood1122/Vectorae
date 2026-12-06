"""One cold opener per person per channel (docs/features/first-touch-suppression.md).

THE INCIDENT. A lead enrolled in more than one sequence on the same strategy
held one independently-eligible step-1 message per sequence, and the send path
had no gate that asked whether the person had already been cold-opened:
`already_sent` and the SENDING claim are per MESSAGE ROW, and
`recipient_guards.person_block` asks only whether the person may be contacted
at all. On 2026-12-01 one lead received two different openers two minutes
apart. A later audit found 142 leads armed with 2-5 pending first touches at
an identical timestamp, because `send_time` spreads by `spread_key=lead.id`,
so every sequence placed the same lead in the same minute.

Pinned here: the second opener is CANCELLED, not sent; its enrollment is
STOPPED so step 2 is never written as a follow-up to a conversation that never
happened; the stop reason categorises as an AUTHORISED decision, not an
unauthorised drop; and the four things that must NOT be blocked -- a
follow-up, another channel, a reply or re-engagement touch, and a different
person -- still send.

Offline and deterministic; every clock value is pinned (M-69).
"""

from __future__ import annotations

from datetime import timezone

import pytest
from sqlalchemy import select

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


def _enrol_same_leads(db, sequence, fake_claude):
    from app.services.sequence_engine import enroll_leads

    return enroll_leads(db, sequence, now=NOW)


def _step(db, sequence, lead, step_no=1, status=m.MessageStatus.SCHEDULED):
    return db.execute(select(m.Message).where(
        m.Message.sequence_id == sequence.id, m.Message.lead_id == lead.id,
        m.Message.step_no == step_no, m.Message.status == status,
    )).scalars().first()


def _enrollment(db, sequence, lead):
    return db.execute(select(m.SequenceEnrollment).where(
        m.SequenceEnrollment.sequence_id == sequence.id,
        m.SequenceEnrollment.lead_id == lead.id)).scalar_one()


# --------------------------------------------------------------------------
# The decision, in isolation
# --------------------------------------------------------------------------


class TestTheLookup:
    def test_nothing_earlier_means_nothing_to_report(self, db_session, enrolled, verified_leads):
        lead = verified_leads[0]
        message = _step(db_session, enrolled, lead)
        assert guard.earlier_first_touch(db_session, lead, message) is None

    def test_a_sent_opener_on_another_sequence_is_found(self, db_session, enrolled,
                                                       verified_leads, fake_claude):
        lead = verified_leads[0]
        first = _step(db_session, enrolled, lead)
        first.status = m.MessageStatus.SENT
        first.sent_at = NOW
        db_session.commit()
        other = _second_sequence(db_session, enrolled.strategy_id and
                                 db_session.get(m.Strategy, enrolled.strategy_id))
        _enrol_same_leads(db_session, other, fake_claude)
        second = _step(db_session, other, lead)
        assert guard.earlier_first_touch(db_session, lead, second) == first.id

    def test_a_sibling_already_claimed_for_sending_counts(self, db_session, enrolled,
                                                          verified_leads, fake_claude):
        """SENDING counts, or two openers dispatched together both pass."""
        lead = verified_leads[0]
        first = _step(db_session, enrolled, lead)
        first.status = m.MessageStatus.SENDING
        db_session.commit()
        other = _second_sequence(db_session, db_session.get(m.Strategy, enrolled.strategy_id))
        _enrol_same_leads(db_session, other, fake_claude)
        assert guard.earlier_first_touch(
            db_session, lead, _step(db_session, other, lead)) == first.id

    @pytest.mark.parametrize("status", [m.MessageStatus.SCHEDULED, m.MessageStatus.CANCELLED,
                                        m.MessageStatus.FAILED])
    def test_an_opener_that_never_went_out_does_not_count(self, db_session, enrolled,
                                                          verified_leads, fake_claude, status):
        lead = verified_leads[0]
        first = _step(db_session, enrolled, lead)
        first.status = status
        db_session.commit()
        other = _second_sequence(db_session, db_session.get(m.Strategy, enrolled.strategy_id))
        _enrol_same_leads(db_session, other, fake_claude)
        second = _step(db_session, other, lead)
        assert guard.earlier_first_touch(db_session, lead, second) is None

    def test_an_earlier_step_1_in_the_SAME_sequence_is_not_a_duplicate(self, db_session,
                                                                       enrolled, verified_leads):
        """CROSS-SEQUENCE only, and the bound is deliberate.

        A campaign's own history legitimately holds step-1 rows for one lead (a
        resend, a re-enrolment, a repaired send), and several of this repo's
        send-path tests build exactly that shape. The first scope written here
        matched within a sequence and turned six of them red. A duplicate
        enrolment inside ONE sequence is a real but different defect, reported
        and not fixed here (R-C1).
        """
        lead = verified_leads[0]
        pending = _step(db_session, enrolled, lead)
        history = m.Message(sequence_id=enrolled.id, lead_id=lead.id,
                            channel=m.ChannelType.EMAIL, step_no=1, template="t",
                            body="b", status=m.MessageStatus.SENT, sent_at=NOW)
        db_session.add(history)
        db_session.commit()
        assert guard.earlier_first_touch(db_session, lead, pending) is None

    def test_a_follow_up_is_never_a_first_touch(self, db_session, enrolled, verified_leads):
        lead = verified_leads[0]
        message = _step(db_session, enrolled, lead)
        message.step_no = 2
        assert guard.is_first_touch(message) is False
        assert guard.earlier_first_touch(db_session, lead, message) is None

    def test_a_reply_or_reengagement_touch_is_never_a_first_touch(self, db_session, enrolled,
                                                                  verified_leads):
        lead = verified_leads[0]
        message = _step(db_session, enrolled, lead)
        message.origin = "reply_copilot"
        assert guard.is_first_touch(message) is False

    def test_another_channel_is_a_different_approach(self, db_session, enrolled, verified_leads,
                                                     fake_claude):
        lead = verified_leads[0]
        first = _step(db_session, enrolled, lead)
        first.status = m.MessageStatus.SENT
        first.sent_at = NOW
        db_session.commit()
        li = _second_sequence(db_session, db_session.get(m.Strategy, enrolled.strategy_id),
                              channel=m.ChannelType.LINKEDIN, name="LinkedIn touch")
        row = m.Message(sequence_id=li.id, lead_id=lead.id, channel=m.ChannelType.LINKEDIN,
                        step_no=1, template="t", status=m.MessageStatus.SCHEDULED)
        db_session.add(row)
        db_session.commit()
        assert guard.earlier_first_touch(db_session, lead, row) is None

    def test_another_person_is_unaffected(self, db_session, enrolled, verified_leads,
                                          fake_claude):
        sent_to = verified_leads[0]
        first = _step(db_session, enrolled, sent_to)
        first.status = m.MessageStatus.SENT
        first.sent_at = NOW
        db_session.commit()
        other = _second_sequence(db_session, db_session.get(m.Strategy, enrolled.strategy_id))
        _enrol_same_leads(db_session, other, fake_claude)
        untouched = _step(db_session, other, verified_leads[1])
        assert guard.earlier_first_touch(db_session, verified_leads[1], untouched) is None


# --------------------------------------------------------------------------
# The send path
# --------------------------------------------------------------------------


class TestTheSendPath:
    @pytest.fixture()
    def two_cadences(self, db_session, enrolled, verified_leads, fake_channel, fake_claude):
        """The incident: the same lead armed with step 1 in two sequences."""
        other = _second_sequence(db_session, db_session.get(m.Strategy, enrolled.strategy_id))
        _enrol_same_leads(db_session, other, fake_claude)
        return enrolled, other

    def test_the_second_opener_is_cancelled_not_sent(self, db_session, two_cadences,
                                                     verified_leads, fake_channel):
        first_seq, second_seq = two_cadences
        lead = verified_leads[0]

        assert tasks.send_message_impl(db_session, _step(db_session, first_seq, lead).id,
                                       channel=fake_channel, now=NOW) == "sent"
        assert len(fake_channel.sent) == 1

        second = _step(db_session, second_seq, lead)
        assert tasks.send_message_impl(db_session, second.id, channel=fake_channel,
                                       now=NOW) == guard.SEND_RESULT
        assert len(fake_channel.sent) == 1, "nothing more left the system"

        db_session.refresh(second)
        assert second.status is m.MessageStatus.CANCELLED
        assert second.error.startswith(guard.ERROR_PREFIX)
        assert second.sent_at is None

    def test_the_second_enrollment_is_stopped_so_step_2_is_never_a_follow_up(
            self, db_session, two_cadences, verified_leads, fake_channel):
        first_seq, second_seq = two_cadences
        lead = verified_leads[0]
        tasks.send_message_impl(db_session, _step(db_session, first_seq, lead).id,
                                channel=fake_channel, now=NOW)
        tasks.send_message_impl(db_session, _step(db_session, second_seq, lead).id,
                                channel=fake_channel, now=NOW)

        enrollment = _enrollment(db_session, second_seq, lead)
        db_session.refresh(enrollment)
        assert enrollment.status is m.EnrollmentStatus.STOPPED
        assert enrollment.stop_reason == guard.STOP_REASON
        assert _step(db_session, second_seq, lead, step_no=2) is None

    def test_the_audit_decision_fits_its_column(self):
        """M-100: compliance_audit_log.decision is String(30) and SQLite does
        not enforce it, so a longer value passes the whole offline suite and
        fails on PostgreSQL at the first insert. 29 of 30 used."""
        column = m.ComplianceAuditLog.__table__.c.decision.type.length
        assert len(guard.AUDIT_BLOCKED) <= column, (guard.AUDIT_BLOCKED, column)
        stop = m.SequenceEnrollment.__table__.c.stop_reason.type.length
        assert len(guard.STOP_REASON) <= stop, (guard.STOP_REASON, stop)

    def test_the_stop_reads_as_a_decision_not_an_unauthorised_drop(self):
        category = sequence_completion.categorize(guard.STOP_REASON)
        assert category == sequence_completion.SUPPRESSED
        assert category in sequence_completion.AUTHORISED

    def test_it_is_audited(self, db_session, two_cadences, verified_leads, fake_channel):
        first_seq, second_seq = two_cadences
        lead = verified_leads[0]
        tasks.send_message_impl(db_session, _step(db_session, first_seq, lead).id,
                                channel=fake_channel, now=NOW)
        tasks.send_message_impl(db_session, _step(db_session, second_seq, lead).id,
                                channel=fake_channel, now=NOW)
        rows = db_session.execute(select(m.ComplianceAuditLog).where(
            m.ComplianceAuditLog.decision == guard.AUDIT_BLOCKED)).scalars().all()
        assert len(rows) == 1 and rows[0].lead_id == lead.id

    def test_the_first_sequence_keeps_running(self, db_session, two_cadences, verified_leads,
                                              fake_channel):
        first_seq, second_seq = two_cadences
        lead = verified_leads[0]
        tasks.send_message_impl(db_session, _step(db_session, first_seq, lead).id,
                                channel=fake_channel, now=NOW)
        tasks.send_message_impl(db_session, _step(db_session, second_seq, lead).id,
                                channel=fake_channel, now=NOW)
        kept = _enrollment(db_session, first_seq, lead)
        db_session.refresh(kept)
        assert kept.status is m.EnrollmentStatus.ACTIVE
        assert _step(db_session, first_seq, lead, step_no=2) is not None, \
            "the surviving cadence still writes its own follow-up"

    def test_a_lookup_failure_defers_and_sends_nothing(self, db_session, two_cadences,
                                                       verified_leads, fake_channel,
                                                       monkeypatch):
        """Fails CLOSED. An opener that could not be checked is never sent."""
        _first_seq, second_seq = two_cadences
        lead = verified_leads[0]
        message = _step(db_session, second_seq, lead)

        def boom(*_a, **_k):
            raise RuntimeError("lookup down")

        monkeypatch.setattr(guard, "earlier_first_touch", boom)
        assert tasks.send_message_impl(db_session, message.id, channel=fake_channel,
                                       now=NOW) == guard.SEND_RESULT_DEFERRED
        assert fake_channel.sent == []
        db_session.refresh(message)
        assert message.status is m.MessageStatus.SCHEDULED, "kept, not lost"
        # SQLite hands back a naive datetime; compare on the same footing.
        assert message.scheduled_at.replace(tzinfo=timezone.utc) > NOW

    def test_a_lead_opened_only_once_still_sends(self, db_session, two_cadences,
                                                 verified_leads, fake_channel):
        """The guard must not stop the only opener a person gets."""
        _first_seq, second_seq = two_cadences
        lead = verified_leads[2]
        assert tasks.send_message_impl(db_session, _step(db_session, second_seq, lead).id,
                                       channel=fake_channel, now=NOW) == "sent"
