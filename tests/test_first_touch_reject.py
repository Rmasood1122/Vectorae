"""Rejecting an enrollment's FIRST touch in the send review queue must not
schedule a follow-up (docs/features/send-review-queue.md, "Rejecting").

THE DEFECT. `send_review.reject` advanced every rejected step, so rejecting
step 1 scheduled step 2 -- a "follow-up" opening "I still haven't pulled
yours" -- to a person never written to. Now the enrollment is stopped instead;
a later step, after a first touch was sent, advances as before (controls).
Offline and deterministic; every clock value is pinned (M-69).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import event, select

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

    def test_a_second_rejection_is_refused_and_changes_nothing(
            self, db_session, email_sequence, lead, first_touch):
        """Requirement changed (security S-4): the service refuses a decided
        review with 409 where this was a silent no-op; the rest still holds."""
        enrollment, _held, review = first_touch
        assert send_review.reject(db_session, review, note="A refusal stored as the email",
                                  now=NOW) == send_review.OUTCOME_STOPPED_NO_FIRST_TOUCH
        db_session.refresh(enrollment)
        stopped_at = enrollment.stopped_at
        with pytest.raises(HTTPException) as refusal:
            send_review.reject(db_session, review, note="A refusal stored as the email",
                               now=NOW + timedelta(hours=1))
        assert refusal.value.status_code == 409
        assert refusal.value.detail["error"] == "review_already_decided"
        with pytest.raises(HTTPException):
            send_review.approve(db_session, review, now=NOW)
        assert review.status == send_review.REJECTED
        db_session.refresh(enrollment)
        assert enrollment.status is m.EnrollmentStatus.STOPPED
        assert enrollment.stop_reason == send_review.FIRST_TOUCH_REJECTED_REASON
        assert enrollment.stopped_at == stopped_at
        assert len(_messages(db_session, email_sequence, lead)) == 1

    def test_a_paused_enrollment_is_stopped_too(self, db_session, first_touch):
        """An out-of-office hold: left PAUSED it resumes to ACTIVE with
        nothing scheduled and the follow-up sweep skips it for ever."""
        enrollment, _held, review = first_touch
        enrollment.status = m.EnrollmentStatus.PAUSED
        enrollment.paused_until = NOW + timedelta(days=5)
        db_session.commit()
        assert send_review.reject(db_session, review, note="A refusal, not an email",
                                  now=NOW) == send_review.OUTCOME_STOPPED_NO_FIRST_TOUCH
        db_session.refresh(enrollment)
        assert enrollment.status is m.EnrollmentStatus.STOPPED
        assert enrollment.stop_reason == send_review.FIRST_TOUCH_REJECTED_REASON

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
        assert send_review.advance_after_reject(db_session, held, NOW) == \
            send_review.OUTCOME_STOPPED_NO_FIRST_TOUCH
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
        assert send_review.reject(db_session, review, note="Not this answer", now=NOW) == \
            send_review.OUTCOME_MESSAGE_ONLY
        db_session.refresh(enrollment)
        assert enrollment.status is m.EnrollmentStatus.ACTIVE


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


class TestTheOutcomeIsRecordedNotInferred:
    """It was re-derived from the rows on every read (code review Minor 4)."""

    def test_a_message_already_being_sent_is_not_reported_cancelled(
            self, db_session, email_sequence, lead, test_user):
        enrollment = _enrol(db_session, email_sequence, lead, current_step=1)
        _msg(db_session, email_sequence, lead, 1, m.MessageStatus.SENT)
        held = _msg(db_session, email_sequence, lead, 2, m.MessageStatus.SENDING)
        review = _review(db_session, held, lead, test_user)
        outcome = send_review.reject(db_session, review, note="Too late for this", now=NOW)
        db_session.refresh(held)
        assert held.status is m.MessageStatus.SENDING
        assert outcome == send_review.OUTCOME_NOT_CANCELLED
        assert "cancelled nothing" in send_review.OUTCOME_TEXT[outcome]
        assert enrollment.current_step == 1

    @pytest.mark.parametrize("status, reason, expected", [
        (m.EnrollmentStatus.STOPPED, "replied", "enrollment_unchanged"),
        (m.EnrollmentStatus.PAUSED, None, "enrollment_paused"),
    ])
    def test_an_enrollment_the_rejection_did_not_touch_is_reported_as_such(
            self, db_session, email_sequence, lead, test_user, status, reason, expected):
        enrollment = _enrol(db_session, email_sequence, lead, current_step=1)
        enrollment.status, enrollment.stop_reason = status, reason
        _msg(db_session, email_sequence, lead, 1, m.MessageStatus.SENT)
        held = _msg(db_session, email_sequence, lead, 2, m.MessageStatus.AWAITING_REVIEW)
        review = _review(db_session, held, lead, test_user)
        assert send_review.reject(db_session, review, note="Wrong moment", now=NOW) == expected
        db_session.refresh(enrollment)
        assert (enrollment.status, enrollment.stop_reason) == (status, reason)
        assert len(_messages(db_session, email_sequence, lead)) == 2

    def test_listing_the_queue_reads_no_enrollment(self, db_session, first_touch,
                                                   test_user):
        _enrollment, _held, review = first_touch
        send_review.reject(db_session, review, note="A refusal stored as the email", now=NOW)
        db_session.expire_all()
        seen, bind = [], db_session.get_bind()

        def record(_conn, _cursor, statement, *_rest):
            seen.append(statement)
        event.listen(bind, "before_cursor_execute", record)
        try:
            page = send_review.queue(db_session, test_user.id, status="rejected")
        finally:
            event.remove(bind, "before_cursor_execute", record)
        assert page["items"][0]["reject_outcome"] is None, "set by the reject call only"
        assert seen and not [s for s in seen if "sequence_enrollments" in s]
