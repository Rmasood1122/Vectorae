"""Rejecting an enrollment's FIRST touch in the send review queue must not
schedule a follow-up (docs/features/send-review-queue.md, "Rejecting").

THE DEFECT. `send_review.reject` advanced every rejected sequence step to the
next one. For step 1 that scheduled step 2 -- a "follow-up" -- to a person who
had never received a first email; its body opened "I still haven't pulled
yours". Now: when nothing in that sequence has been SENT to the lead, the
enrollment is stopped with a recognised reason instead. A rejection of a later
step, after a first touch was sent, advances exactly as before (controls).

Offline and deterministic. Every clock value is pinned (M-69).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import send_review, sequence_completion
from app.workers import outreach_tasks as tasks
from tests.conftest import auth_headers

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def lead(db_session, verified_strategy):
    row = m.Lead(strategy_id=verified_strategy.id, source="manual", full_name="Omar Ali",
                 company="Beta", email="omar@beta.example", status=m.LeadStatus.VERIFIED)
    db_session.add(row)
    db_session.commit()
    return row


def _msg(db, sequence, lead, step_no, status, **kwargs):
    row = m.Message(sequence_id=sequence.id, lead_id=lead.id, channel=sequence.channel,
                    step_no=step_no, template=f"Step {step_no} brief", status=status,
                    sent_at=NOW - timedelta(days=3) if status is m.MessageStatus.SENT else None,
                    scheduled_at=NOW - timedelta(hours=1), body="hello", subject="hi",
                    **kwargs)
    db.add(row)
    db.commit()
    return row


def _enrol(db, sequence, lead, current_step=0):
    row = m.SequenceEnrollment(sequence_id=sequence.id, lead_id=lead.id,
                               status=m.EnrollmentStatus.ACTIVE, current_step=current_step,
                               planned_steps=3, steps_sent=current_step)
    db.add(row)
    db.commit()
    return row


def _review(db, message, lead, user):
    row = m.SendReview(message_id=message.id, lead_id=lead.id, user_id=user.id,
                       status=send_review.PENDING, triggers_json=[])
    db.add(row)
    db.commit()
    return row


def _messages(db, sequence, lead):
    return db.execute(select(m.Message).where(
        m.Message.sequence_id == sequence.id, m.Message.lead_id == lead.id,
    ).order_by(m.Message.step_no)).scalars().all()


@pytest.fixture()
def first_touch(db_session, email_sequence, lead, test_user):
    """Step 1 held in review; nothing has ever been sent in this sequence."""
    enrollment = _enrol(db_session, email_sequence, lead)
    held = _msg(db_session, email_sequence, lead, 1, m.MessageStatus.AWAITING_REVIEW)
    return enrollment, held, _review(db_session, held, lead, test_user)


class TestRejectingTheFirstTouch:
    def test_no_follow_up_is_scheduled_to_someone_never_written_to(
            self, db_session, email_sequence, lead, first_touch):
        _enrollment, _held, review = first_touch
        send_review.reject(db_session, review, note="A refusal stored as the email", now=NOW)
        rows = _messages(db_session, email_sequence, lead)
        assert [(r.step_no, r.status) for r in rows] == [(1, m.MessageStatus.CANCELLED)], \
            "step 2 was scheduled although step 1 never went out"

    def test_the_enrollment_is_stopped_with_a_recognised_reason(
            self, db_session, first_touch, caplog):
        enrollment, _held, review = first_touch
        with caplog.at_level(logging.WARNING):
            send_review.reject(db_session, review, note="A refusal stored as the email",
                               now=NOW)
        db_session.refresh(enrollment)
        assert enrollment.status is m.EnrollmentStatus.STOPPED
        assert enrollment.stop_reason == send_review.FIRST_TOUCH_REJECTED_REASON
        assert enrollment.stop_category == sequence_completion.REVIEW_REJECTED
        assert enrollment.stopped_at is not None
        assert enrollment.steps_sent == 0
        assert "unrecognised sequence stop reason" not in caplog.text

    def test_the_reason_fits_the_columns_postgres_enforces(self):
        """stop_reason is VARCHAR(100) and stop_category VARCHAR(30); SQLite
        would not notice an overflow."""
        assert len(send_review.FIRST_TOUCH_REJECTED_REASON) <= \
            m.SequenceEnrollment.stop_reason.type.length
        assert len(sequence_completion.REVIEW_REJECTED) <= \
            m.SequenceEnrollment.stop_category.type.length

    def test_a_reviewers_rejection_is_an_authorised_stop_with_a_label(self):
        category = sequence_completion.categorize(send_review.FIRST_TOUCH_REJECTED_REASON)
        assert category == sequence_completion.REVIEW_REJECTED
        assert sequence_completion.is_authorised(category) is True
        assert sequence_completion.LABELS[category]

    def test_the_follow_up_sweep_does_not_revive_it(
            self, db_session, first_touch):
        enrollment, _held, review = first_touch
        send_review.reject(db_session, review, note="A refusal stored as the email", now=NOW)
        queued = []
        tasks.check_followup_due_impl(db_session, enqueue=lambda e, s: queued.append((e, s)))
        assert queued == []
        assert tasks.send_followup_impl(db_session, enrollment.id, 2, now=NOW) == \
            "skipped_stopped"

    def test_rejecting_twice_changes_nothing(self, db_session, email_sequence, lead,
                                             first_touch):
        enrollment, _held, review = first_touch
        send_review.reject(db_session, review, note="A refusal stored as the email", now=NOW)
        db_session.refresh(enrollment)
        stopped_at = enrollment.stopped_at
        send_review.reject(db_session, review, note="A refusal stored as the email",
                           now=NOW + timedelta(hours=1))
        db_session.refresh(enrollment)
        assert enrollment.status is m.EnrollmentStatus.STOPPED
        assert enrollment.stop_reason == send_review.FIRST_TOUCH_REJECTED_REASON
        assert enrollment.stopped_at == stopped_at
        assert len(_messages(db_session, email_sequence, lead)) == 1
        assert send_review.reject_outcome(db_session, review) == \
            send_review.OUTCOME_STOPPED_NO_FIRST_TOUCH

    def test_a_skipped_step_one_is_not_a_first_touch(
            self, db_session, email_sequence, lead, test_user):
        """Step 1 skipped (never received), step 2 rejected: still nobody has
        been written to, so step 3 would be a follow-up to nothing."""
        enrollment = _enrol(db_session, email_sequence, lead, current_step=1)
        enrollment.steps_sent = 0
        _msg(db_session, email_sequence, lead, 1, m.MessageStatus.SKIPPED)
        held = _msg(db_session, email_sequence, lead, 2, m.MessageStatus.AWAITING_REVIEW)
        review = _review(db_session, held, lead, test_user)
        send_review.reject(db_session, review, note="Not this one either", now=NOW)
        db_session.refresh(enrollment)
        assert enrollment.status is m.EnrollmentStatus.STOPPED
        assert [r.step_no for r in _messages(db_session, email_sequence, lead)] == [1, 2]

    def test_the_send_chokepoint_shares_the_rule(self, db_session, email_sequence, lead,
                                                 first_touch):
        """outreach_tasks calls advance_after_reject when the gate answers
        'cancel'; it must stop there too, not only in reject()."""
        enrollment, held, _review_row = first_touch
        held.status = m.MessageStatus.CANCELLED
        held.error = f"{send_review.REJECTED_ERROR_PREFIX}no"
        db_session.commit()
        assert send_review.advance_after_reject(db_session, held, NOW) is False
        db_session.refresh(enrollment)
        assert enrollment.status is m.EnrollmentStatus.STOPPED
        assert len(_messages(db_session, email_sequence, lead)) == 1


class TestItIsPerSequenceNotPerLead:
    def test_contact_through_another_sequence_does_not_make_this_a_follow_up(
            self, db_session, verified_strategy, email_sequence, lead, first_touch):
        """A LinkedIn sequence already reached the lead. This sequence's step
        2 is still written as a follow-up to THIS sequence's step 1."""
        other = m.Sequence(strategy_id=verified_strategy.id, channel=m.ChannelType.LINKEDIN,
                           name="LinkedIn", status=m.SequenceStatus.ACTIVE)
        db_session.add(other)
        db_session.flush()
        db_session.add(m.SequenceStep(sequence_id=other.id, step_no=1, template="t"))
        db_session.add(m.SequenceStep(sequence_id=other.id, step_no=2, template="t",
                                      delay_days=3))
        db_session.commit()
        other_enrollment = _enrol(db_session, other, lead, current_step=1)
        _msg(db_session, other, lead, 1, m.MessageStatus.SENT)
        other_next = _msg(db_session, other, lead, 2, m.MessageStatus.SCHEDULED)

        enrollment, _held, review = first_touch
        send_review.reject(db_session, review, note="A refusal stored as the email", now=NOW)

        db_session.refresh(enrollment)
        db_session.refresh(other_enrollment)
        db_session.refresh(other_next)
        assert enrollment.status is m.EnrollmentStatus.STOPPED
        assert len(_messages(db_session, email_sequence, lead)) == 1
        assert other_enrollment.status is m.EnrollmentStatus.ACTIVE
        assert other_next.status is m.MessageStatus.SCHEDULED


class TestALaterStepKeepsTodaysBehaviour:
    """Controls: these pass before and after the fix."""

    def test_rejecting_step_two_after_a_sent_step_one_advances(
            self, db_session, email_sequence, lead, test_user):
        enrollment = _enrol(db_session, email_sequence, lead, current_step=1)
        _msg(db_session, email_sequence, lead, 1, m.MessageStatus.SENT)
        held = _msg(db_session, email_sequence, lead, 2, m.MessageStatus.AWAITING_REVIEW)
        review = _review(db_session, held, lead, test_user)
        send_review.reject(db_session, review, note="Wrong moment for this one", now=NOW)
        db_session.refresh(enrollment)
        rows = _messages(db_session, email_sequence, lead)
        assert [(r.step_no, r.status) for r in rows] == [
            (1, m.MessageStatus.SENT), (2, m.MessageStatus.CANCELLED),
            (3, m.MessageStatus.SCHEDULED)]
        assert enrollment.status is m.EnrollmentStatus.ACTIVE
        assert enrollment.stop_reason is None
        assert (enrollment.current_step, enrollment.steps_sent) == (2, 1)

    def test_a_message_that_is_not_a_sequence_step_touches_no_enrollment(
            self, db_session, email_sequence, lead, test_user):
        enrollment = _enrol(db_session, email_sequence, lead)
        held = _msg(db_session, email_sequence, lead, 1, m.MessageStatus.AWAITING_REVIEW,
                    origin="reply_copilot")
        review = _review(db_session, held, lead, test_user)
        send_review.reject(db_session, review, note="Not this answer", now=NOW)
        db_session.refresh(enrollment)
        assert enrollment.status is m.EnrollmentStatus.ACTIVE
        assert send_review.reject_outcome(db_session, review) == \
            send_review.OUTCOME_MESSAGE_ONLY


class TestTheOutcomeIsVisible:
    def test_the_reject_route_says_the_enrollment_stopped(
            self, client, db_session, first_touch, test_user, product_with_strategy):
        _enrollment, _held, review = first_touch
        response = client.post(f"/send-reviews/{review.id}/reject",
                               json={"note": "A refusal stored as the email"},
                               headers=auth_headers(test_user))
        assert response.status_code == 200
        body = response.json()
        assert body["reject_outcome"] == send_review.OUTCOME_STOPPED_NO_FIRST_TOUCH
        assert "no first touch was sent" in body["reject_outcome_detail"]
        assert "advanc" not in body["reject_outcome_detail"]

    def test_the_reject_route_says_a_later_step_advances(
            self, client, db_session, email_sequence, lead, test_user,
            product_with_strategy):
        _enrol(db_session, email_sequence, lead, current_step=1)
        _msg(db_session, email_sequence, lead, 1, m.MessageStatus.SENT)
        held = _msg(db_session, email_sequence, lead, 2, m.MessageStatus.AWAITING_REVIEW)
        review = _review(db_session, held, lead, test_user)
        body = client.post(f"/send-reviews/{review.id}/reject",
                           json={"note": "Wrong moment for this one"},
                           headers=auth_headers(test_user)).json()
        assert body["reject_outcome"] == send_review.OUTCOME_ADVANCING
        assert "advancing" in body["reject_outcome_detail"]

    def test_an_undecided_review_claims_no_outcome(self, db_session, first_touch):
        _enrollment, _held, review = first_touch
        out = send_review.review_out(db_session, review)
        assert out["reject_outcome"] is None
        assert out["reject_outcome_detail"] is None
