"""MCP tools v3: review_queue (list_review_queue, approve_message, reject_message)
and sequence_ops (list_sequences, enroll_leads_in_sequence, update_step_brief,
unenroll_lead).

What must hold:
  - Every write tool needs leadpilot:write (scope challenge otherwise)
  - Every write tool writes a security_audit_events row
  - Tenant isolation: another account's review / sequence is "not found"
  - approve_message releases message to send queue; reject_message cancels it
  - enroll_leads_in_sequence is idempotent
  - unenroll_lead stops all live enrollments, returns count
  - update_step_brief updates SequenceStep.template directly
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db import models as m
from tests.mcp.conftest import call_tool, data, error_text, list_tools

WRITE = "leadpilot:read leadpilot:write"

V3_WRITE_TOOLS = {
    "approve_message", "reject_message",
    "enroll_leads_in_sequence", "unenroll_lead", "update_step_brief",
}
V3_READ_TOOLS = {"list_review_queue", "list_sequences"}


def _audit_rows(db, action):
    db.expire_all()
    return db.execute(
        select(m.SecurityAuditEvent).where(m.SecurityAuditEvent.action == action)
    ).scalars().all()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def sequence_with_step(db_session, world):
    """Add a SequenceStep to world.mine.sequence so list_sequences / update_step_brief work."""
    step = m.SequenceStep(
        sequence_id=world.mine.sequence.id,
        step_no=1,
        template="Original brief: introduce ourselves.",
    )
    db_session.add(step)
    db_session.commit()
    return step


@pytest.fixture()
def pending_review(db_session, world):
    """A SendReview row in PENDING state tied to world.mine.messages[0]."""
    msg = world.mine.messages[0]
    msg.status = m.MessageStatus.AWAITING_REVIEW
    db_session.flush()
    review = m.SendReview(
        user_id=world.me.id,
        message_id=msg.id,
        status="pending",
        subject_snapshot="Hello from review",
        body_snapshot="Review body text",
    )
    db_session.add(review)
    db_session.commit()
    return review


@pytest.fixture()
def enrollment(db_session, world):
    """An active SequenceEnrollment for world.mine.leads[0]."""
    enr = m.SequenceEnrollment(
        sequence_id=world.mine.sequence.id,
        lead_id=world.mine.leads[0].id,
        status=m.EnrollmentStatus.ACTIVE,
        current_step=1,
    )
    db_session.add(enr)
    db_session.commit()
    return enr


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------


def test_v3_write_tools_are_destructive(world):
    tools = {t.name: t for t in list_tools(world.me).tools}
    for name in V3_WRITE_TOOLS:
        assert name in tools, f"tool {name} not registered"
        a = tools[name].annotations
        assert a.destructive_hint is True, name
        assert a.read_only_hint is False, name


def test_v3_read_tools_are_read_only(world):
    tools = {t.name: t for t in list_tools(world.me).tools}
    for name in V3_READ_TOOLS:
        assert name in tools, f"tool {name} not registered"
        assert tools[name].annotations.read_only_hint is True, name


def test_v3_write_tools_need_write_scope(world):
    for name in V3_WRITE_TOOLS:
        result = call_tool(world.me, name, {})
        assert result.is_error, f"{name} should fail without write scope"


# ---------------------------------------------------------------------------
# list_review_queue
# ---------------------------------------------------------------------------


def test_list_review_queue_empty_by_default(world):
    out = data(call_tool(world.me, "list_review_queue"))
    assert out["total"] == 0
    assert out["items"] == []
    assert out["status"] == "pending"


def test_list_review_queue_shows_pending_review(world, pending_review):
    out = data(call_tool(world.me, "list_review_queue"))
    assert out["total"] == 1
    item = out["items"][0]
    assert item["id"] == str(pending_review.id)
    assert "untrusted_content" in item
    assert "subject" in item["untrusted_content"]
    assert "body" in item["untrusted_content"]
    # Subject/body must NOT appear outside untrusted_content
    import json
    outside = {k: v for k, v in item.items() if k != "untrusted_content"}
    assert "Hello from review" not in json.dumps(outside)


def test_list_review_queue_does_not_show_another_accounts_reviews(world, pending_review):
    out = data(call_tool(world.other, "list_review_queue"))
    assert out["total"] == 0


# ---------------------------------------------------------------------------
# approve_message
# ---------------------------------------------------------------------------


def test_approve_message_releases_to_send_queue(world, pending_review, db_session):
    out = data(call_tool(world.me, "approve_message",
                         {"review_id": str(pending_review.id)},
                         scope=WRITE))
    assert out["review_id"] == str(pending_review.id)
    assert out["edited"] is False
    db_session.expire_all()
    msg = db_session.get(m.Message, pending_review.message_id)
    assert msg.status == m.MessageStatus.SCHEDULED
    rows = _audit_rows(db_session, "mcp.approve_message")
    assert len(rows) == 1
    assert rows[0].details_json["outcome"] == "approved"


def test_approve_message_with_edit(world, pending_review, db_session):
    out = data(call_tool(world.me, "approve_message",
                         {"review_id": str(pending_review.id),
                          "subject": "Edited subject",
                          "body": "Edited body"},
                         scope=WRITE))
    assert out["edited"] is True


def test_approve_message_another_account_is_not_found(world, pending_review, db_session):
    text = error_text(call_tool(world.other, "approve_message",
                                {"review_id": str(pending_review.id)},
                                scope=WRITE))
    assert "review not found" in text
    # Message must remain in REVIEW status
    db_session.expire_all()
    msg = db_session.get(m.Message, pending_review.message_id)
    assert msg.status == m.MessageStatus.AWAITING_REVIEW


def test_approve_message_bad_id(world):
    text = error_text(call_tool(world.me, "approve_message",
                                {"review_id": "not-a-uuid"},
                                scope=WRITE))
    assert "review_id must be a Vectorae id" in text


def test_approve_message_without_write_scope(world, pending_review):
    result = call_tool(world.me, "approve_message",
                       {"review_id": str(pending_review.id)})
    assert result.is_error
    assert "leadpilot:write" in error_text(result)


# ---------------------------------------------------------------------------
# reject_message
# ---------------------------------------------------------------------------


def test_reject_message_cancels_message(world, pending_review, db_session):
    out = data(call_tool(world.me, "reject_message",
                         {"review_id": str(pending_review.id), "note": "tone off"},
                         scope=WRITE))
    assert out["review_id"] == str(pending_review.id)
    db_session.expire_all()
    msg = db_session.get(m.Message, pending_review.message_id)
    assert msg.status == m.MessageStatus.CANCELLED
    rows = _audit_rows(db_session, "mcp.reject_message")
    assert len(rows) == 1
    assert rows[0].details_json["outcome"] == "rejected"


def test_reject_message_another_account_is_not_found(world, pending_review, db_session):
    text = error_text(call_tool(world.other, "reject_message",
                                {"review_id": str(pending_review.id)},
                                scope=WRITE))
    assert "review not found" in text


# ---------------------------------------------------------------------------
# list_sequences
# ---------------------------------------------------------------------------


def test_list_sequences_returns_mine(world, sequence_with_step):
    out = data(call_tool(world.me, "list_sequences",
                         {"strategy_id": str(world.mine.strategy.id)}))
    assert out["total"] == 1
    assert out["items"][0]["id"] == str(world.mine.sequence.id)
    assert out["items"][0]["step_count"] == 1


def test_list_sequences_another_account_strategy_not_found(world):
    text = error_text(call_tool(world.me, "list_sequences",
                                {"strategy_id": str(world.theirs.strategy.id)}))
    assert "strategy not found" in text


def test_list_sequences_bad_id(world):
    text = error_text(call_tool(world.me, "list_sequences", {"strategy_id": "x"}))
    assert "strategy_id must be a Vectorae id" in text


# ---------------------------------------------------------------------------
# update_step_brief
# ---------------------------------------------------------------------------


def test_update_step_brief_updates_template(world, sequence_with_step, db_session):
    new_brief = "New brief: mention our ROI data upfront, keep it under 100 words."
    out = data(call_tool(world.me, "update_step_brief",
                         {"sequence_id": str(world.mine.sequence.id),
                          "step_no": 1,
                          "brief": new_brief},
                         scope=WRITE))
    assert out["step_no"] == 1
    assert out["brief_length"] == len(new_brief)
    db_session.expire_all()
    step = db_session.get(m.SequenceStep, sequence_with_step.id)
    assert step.template == new_brief
    rows = _audit_rows(db_session, "mcp.update_step_brief")
    assert len(rows) == 1
    assert rows[0].details_json["outcome"] == "updated"


def test_update_step_brief_another_account_not_found(world, sequence_with_step):
    text = error_text(call_tool(world.other, "update_step_brief",
                                {"sequence_id": str(world.mine.sequence.id),
                                 "step_no": 1,
                                 "brief": "New brief text for a different account."},
                                scope=WRITE))
    # _owned_sequence re-raises either "sequence not found" or "strategy not found"
    assert "not found" in text


def test_update_step_brief_missing_step(world, sequence_with_step):
    text = error_text(call_tool(world.me, "update_step_brief",
                                {"sequence_id": str(world.mine.sequence.id),
                                 "step_no": 99,
                                 "brief": "New brief text that is long enough."},
                                scope=WRITE))
    assert "99" in text or "not found" in text


def test_update_step_brief_too_short(world, sequence_with_step):
    text = error_text(call_tool(world.me, "update_step_brief",
                                {"sequence_id": str(world.mine.sequence.id),
                                 "step_no": 1,
                                 "brief": "short"},
                                scope=WRITE))
    assert "brief" in text.lower()


# ---------------------------------------------------------------------------
# enroll_leads_in_sequence
# ---------------------------------------------------------------------------


def test_enroll_leads_in_sequence_enrolls_verified_leads(world, sequence_with_step, db_session):
    out = data(call_tool(world.me, "enroll_leads_in_sequence",
                         {"sequence_id": str(world.mine.sequence.id)},
                         scope=WRITE))
    assert out["sequence_id"] == str(world.mine.sequence.id)
    assert isinstance(out["enrolled"], int)
    rows = _audit_rows(db_session, "mcp.enroll_leads_in_sequence")
    assert len(rows) == 1
    assert rows[0].details_json["outcome"] == "enrolled"


def test_enroll_leads_another_account_sequence_not_found(world):
    text = error_text(call_tool(world.other, "enroll_leads_in_sequence",
                                {"sequence_id": str(world.mine.sequence.id)},
                                scope=WRITE))
    assert "not found" in text


def test_enroll_leads_bad_id(world):
    text = error_text(call_tool(world.me, "enroll_leads_in_sequence",
                                {"sequence_id": "nope"},
                                scope=WRITE))
    assert "sequence_id must be a Vectorae id" in text


# ---------------------------------------------------------------------------
# unenroll_lead
# ---------------------------------------------------------------------------


def test_unenroll_lead_stops_active_enrollment(world, enrollment, db_session):
    out = data(call_tool(world.me, "unenroll_lead",
                         {"lead_id": str(world.mine.leads[0].id),
                          "reason": "not interested"},
                         scope=WRITE))
    assert out["stopped"] == 1
    db_session.expire_all()
    enr = db_session.get(m.SequenceEnrollment, enrollment.id)
    assert enr.status == m.EnrollmentStatus.STOPPED
    rows = _audit_rows(db_session, "mcp.unenroll_lead")
    assert len(rows) == 1
    assert rows[0].details_json["outcome"] == "unenrolled"


def test_unenroll_lead_idempotent_when_no_enrollments(world):
    out = data(call_tool(world.me, "unenroll_lead",
                         {"lead_id": str(world.mine.leads[1].id)},
                         scope=WRITE))
    assert out["stopped"] == 0


def test_unenroll_lead_another_account_is_not_found(world, enrollment):
    text = error_text(call_tool(world.other, "unenroll_lead",
                                {"lead_id": str(world.mine.leads[0].id)},
                                scope=WRITE))
    assert "lead not found" in text


def test_unenroll_lead_bad_id(world):
    text = error_text(call_tool(world.me, "unenroll_lead",
                                {"lead_id": "x"},
                                scope=WRITE))
    assert "lead_id must be a Vectorae id" in text


# ---------------------------------------------------------------------------
# A decided review is final; a rejection needs a reason (the REST routes' rules)
# ---------------------------------------------------------------------------


def _decided(db, review, status, message_status):
    review.status = status
    review.decision_note = "Decided earlier by a person"
    db.get(m.Message, review.message_id).status = message_status
    db.commit()


def _unchanged(db, review, status, message_status):
    db.expire_all()
    row = db.get(m.SendReview, review.id)
    assert (row.status, row.decision_note, row.edited_body) == (
        status, "Decided earlier by a person", None)
    assert db.get(m.Message, review.message_id).status is message_status


@pytest.mark.parametrize("status,message_status", [
    ("rejected", m.MessageStatus.CANCELLED), ("approved", m.MessageStatus.SENT)])
def test_approve_message_refuses_a_review_that_is_not_pending(
        world, pending_review, db_session, status, message_status):
    """POST /send-reviews/{id}/approve answers 409 here; the tool used to flip
    a rejected review to approved."""
    _decided(db_session, pending_review, status, message_status)
    text = error_text(call_tool(world.me, "approve_message",
                                {"review_id": str(pending_review.id), "body": "New words"},
                                scope=WRITE))
    assert f"this review was already {status}" in text
    _unchanged(db_session, pending_review, status, message_status)


@pytest.mark.parametrize("status,message_status", [
    ("approved", m.MessageStatus.SCHEDULED),   # would cancel a released message
    ("approved", m.MessageStatus.SENT),        # would rewrite history for sent mail
    ("rejected", m.MessageStatus.CANCELLED)])
def test_reject_message_refuses_a_review_that_is_not_pending(
        world, pending_review, db_session, status, message_status):
    """POST /send-reviews/{id}/reject answers 409 here; the tool used to flip
    an approved review to rejected and cancel its scheduled message."""
    _decided(db_session, pending_review, status, message_status)
    text = error_text(call_tool(world.me, "reject_message",
                                {"review_id": str(pending_review.id),
                                 "note": "changed my mind"}, scope=WRITE))
    assert f"this review was already {status}" in text
    _unchanged(db_session, pending_review, status, message_status)


@pytest.mark.parametrize("arguments", [{}, {"note": "no"}, {"note": "    "}])
def test_reject_message_requires_a_real_reason(world, pending_review, db_session, arguments):
    """POST /send-reviews/{id}/reject requires a note of 5+ characters; the
    tool used to accept none."""
    result = call_tool(world.me, "reject_message",
                       {"review_id": str(pending_review.id), **arguments}, scope=WRITE)
    assert result.is_error
    db_session.expire_all()
    assert db_session.get(m.SendReview, pending_review.id).status == "pending"
    assert db_session.get(m.Message, pending_review.message_id).status is \
        m.MessageStatus.AWAITING_REVIEW
