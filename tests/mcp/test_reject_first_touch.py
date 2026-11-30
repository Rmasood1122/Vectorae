"""reject_message must say truthfully what the rejection did.

It used to answer "sequence advancing" whatever happened. For a rejected FIRST
touch the enrollment is now stopped (tests/test_first_touch_reject.py), and
the summary, the result and the audit row all have to say so -- a model that
reads "sequence advancing" writes exactly that into its note.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import send_review
from tests.mcp.conftest import call_tool, data

WRITE = "leadpilot:read leadpilot:write"
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


def _audit_rows(db, action):
    db.expire_all()
    return db.execute(
        select(m.SecurityAuditEvent).where(m.SecurityAuditEvent.action == action)
    ).scalars().all()


@pytest.fixture()
def steps(db_session, world):
    for step_no in (1, 2, 3):
        db_session.add(m.SequenceStep(sequence_id=world.mine.sequence.id, step_no=step_no,
                                      template=f"Step {step_no} brief", delay_days=2))
    db_session.commit()


def _held(db, world, lead, step_no, user):
    message = m.Message(sequence_id=world.mine.sequence.id, lead_id=lead.id,
                        channel=m.ChannelType.EMAIL, step_no=step_no, template="brief",
                        subject="s", body="b", status=m.MessageStatus.AWAITING_REVIEW,
                        scheduled_at=NOW - timedelta(hours=1))
    db.add(message)
    db.flush()
    review = m.SendReview(user_id=user.id, message_id=message.id, lead_id=lead.id,
                          status="pending", subject_snapshot="s", body_snapshot="b")
    db.add(review)
    db.commit()
    return review


def _enrol(db, world, lead, current_step):
    row = m.SequenceEnrollment(sequence_id=world.mine.sequence.id, lead_id=lead.id,
                               status=m.EnrollmentStatus.ACTIVE, current_step=current_step,
                               planned_steps=3, steps_sent=current_step)
    db.add(row)
    db.commit()
    return row


def test_rejecting_a_first_touch_reports_the_stop(world, steps, db_session):
    lead = world.mine.leads[0]
    earlier = world.mine.messages[0]         # the fixture's step 1 is SENT;
    earlier.status = m.MessageStatus.FAILED  # here it never went out
    earlier.sent_at = None
    db_session.commit()
    enrollment = _enrol(db_session, world, lead, current_step=0)
    review = _held(db_session, world, lead, 1, world.me)

    out = data(call_tool(world.me, "reject_message",
                         {"review_id": str(review.id), "note": "a refusal, not an email"},
                         scope=WRITE))

    assert out["outcome"] == send_review.OUTCOME_STOPPED_NO_FIRST_TOUCH
    assert "enrollment stopped: no first touch was sent" in out["summary"]
    assert "advancing" not in out["summary"]
    db_session.expire_all()
    assert db_session.get(m.SequenceEnrollment, enrollment.id).status is \
        m.EnrollmentStatus.STOPPED
    rows = _audit_rows(db_session, "mcp.reject_message")
    assert len(rows) == 1
    assert rows[0].details_json["outcome"] == "rejected"
    assert send_review.OUTCOME_STOPPED_NO_FIRST_TOUCH in rows[0].details_json["detail"]


def test_rejecting_a_later_step_still_reports_advancing(world, steps, db_session):
    lead = world.mine.leads[0]               # the fixture's step 1 is SENT
    enrollment = _enrol(db_session, world, lead, current_step=1)
    review = _held(db_session, world, lead, 2, world.me)

    out = data(call_tool(world.me, "reject_message",
                         {"review_id": str(review.id), "note": "wrong moment"},
                         scope=WRITE))

    assert out["outcome"] == send_review.OUTCOME_ADVANCING
    assert "sequence advancing" in out["summary"]
    db_session.expire_all()
    assert db_session.get(m.SequenceEnrollment, enrollment.id).status is \
        m.EnrollmentStatus.ACTIVE
    step3 = db_session.execute(select(m.Message).where(
        m.Message.lead_id == lead.id, m.Message.step_no == 3)).scalar_one()
    assert step3.status is m.MessageStatus.SCHEDULED
    rows = _audit_rows(db_session, "mcp.reject_message")
    assert send_review.OUTCOME_ADVANCING in rows[0].details_json["detail"]
    assert "wrong moment" in rows[0].details_json["detail"]
