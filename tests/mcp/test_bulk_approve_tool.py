"""`bulk_approve_messages` must clear a review queue in one call, and must not
become a second writer of the approved transition.

Why this tool exists: `approve_message` decides ONE review, so a queue of 291
-- the real backlog on this account on 2026-12-11 -- is 291 round trips, which
is why the connector could not clear it at all and the work fell to a human
clicking. The REST route `POST /send-reviews/bulk-approve` already existed;
only the tool was missing.

Why it delegates: `send_review.approve_many` is the one bulk writer and it
goes through `_apply_approval`, the single writer of the transition. M-93 is
exactly what happens when a tool re-implements what a route does -- the
connector decided reviews the routes refused. So these tests assert the tool
reports what the service decided, never that it re-derived it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import send_review
from tests.mcp.conftest import call_tool, data, error_text

WRITE = "leadpilot:read leadpilot:write"
READ_ONLY = "leadpilot:read"
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def _audit_rows(db, action):
    db.expire_all()
    return db.execute(
        select(m.SecurityAuditEvent).where(m.SecurityAuditEvent.action == action)
    ).scalars().all()


def _held(db, sequence, lead, user, step_no, *, review_status="pending"):
    message = m.Message(sequence_id=sequence.id, lead_id=lead.id,
                        channel=m.ChannelType.EMAIL, step_no=step_no, template="brief",
                        subject="s", body="b", status=m.MessageStatus.AWAITING_REVIEW,
                        scheduled_at=NOW - timedelta(hours=1))
    db.add(message)
    db.flush()
    review = m.SendReview(user_id=user.id, message_id=message.id, lead_id=lead.id,
                          status=review_status, subject_snapshot="s", body_snapshot="b")
    db.add(review)
    db.commit()
    return review


@pytest.fixture()
def mine(db_session, world):
    """Three pending reviews of my own, on three different leads."""
    return [_held(db_session, world.mine.sequence, lead, world.me, 1)
            for lead in world.mine.leads]


def test_the_success_path_approves_every_pending_review(world, mine, db_session):
    """M-91: a tool whose only tests are refusals crashes on success in
    production while its suite stays green."""
    out = data(call_tool(world.me, "bulk_approve_messages",
                         {"review_ids": [str(r.id) for r in mine]}, scope=WRITE))

    assert out["counts"] == {"approved": 3, "already_decided": 0, "not_found": 0,
                             "tagged_as_spam": 0}
    assert len(out["items"]) == 3
    assert {i["outcome"] for i in out["items"]} == {"approved"}
    assert "3" in out["summary"]

    db_session.expire_all()
    for review in mine:
        assert db_session.get(m.SendReview, review.id).status == "approved"
        # back into the ordinary queue -- the send path still gates it (R-L1)
        assert db_session.get(m.Message, review.message_id).status is m.MessageStatus.SCHEDULED


def test_one_audit_row_records_the_whole_call(world, mine, db_session):
    """One call is one decision by one actor, so it is one audit row carrying
    the counts -- not three rows, which would make a 200-id call unreadable."""
    data(call_tool(world.me, "bulk_approve_messages",
                   {"review_ids": [str(r.id) for r in mine]}, scope=WRITE))

    rows = _audit_rows(db_session, "mcp.bulk_approve_messages")
    assert len(rows) == 1
    assert rows[0].details_json["outcome"] == "approved"
    assert "approved=3" in rows[0].details_json["detail"]


def test_another_accounts_review_reads_as_not_found(world, mine, db_session):
    """R-C4. `not_found` is never distinguished from "does not exist", so a
    caller cannot probe another account's review ids."""
    theirs = _held(db_session, world.theirs.sequence, world.theirs.leads[0],
                   world.other, 1)

    out = data(call_tool(world.me, "bulk_approve_messages",
                         {"review_ids": [str(mine[0].id), str(theirs.id)]}, scope=WRITE))

    assert out["counts"] == {"approved": 1, "already_decided": 0, "not_found": 1,
                             "tagged_as_spam": 0}
    by_id = {i["review_id"]: i["outcome"] for i in out["items"]}
    assert by_id[str(theirs.id)] == "not_found"
    db_session.expire_all()
    assert db_session.get(m.SendReview, theirs.id).status == "pending"


def test_an_already_decided_review_is_reported_not_re_approved(world, mine, db_session):
    """M-93: the routes answered 409 for a decided review while the tools did
    not. In bulk one bad id must not abort the rest, so it is REPORTED."""
    send_review.approve(db_session, mine[0], actor_user_id=world.me.id)

    out = data(call_tool(world.me, "bulk_approve_messages",
                         {"review_ids": [str(r.id) for r in mine]}, scope=WRITE))

    assert out["counts"] == {"approved": 2, "already_decided": 1, "not_found": 0,
                             "tagged_as_spam": 0}
    by_id = {i["review_id"]: i["outcome"] for i in out["items"]}
    assert by_id[str(mine[0].id)] == "already_decided"


def test_a_duplicate_id_is_counted_once(world, mine):
    """`approve_many` de-duplicates, so the same id twice must not read as an
    approval and an already_decided."""
    out = data(call_tool(world.me, "bulk_approve_messages",
                         {"review_ids": [str(mine[0].id), str(mine[0].id)]}, scope=WRITE))

    assert out["counts"] == {"approved": 1, "already_decided": 0, "not_found": 0,
                             "tagged_as_spam": 0}
    assert len(out["items"]) == 1


def test_more_than_the_cap_is_refused_naming_the_cap(world, mine):
    """A cap so one call cannot do unbounded work. It must say the number, or
    a model retries the same oversized call."""
    too_many = [str(mine[0].id)] * (send_review.BULK_APPROVE_MAX + 1)
    text = error_text(call_tool(world.me, "bulk_approve_messages",
                                {"review_ids": too_many}, scope=WRITE))
    assert str(send_review.BULK_APPROVE_MAX) in text


def test_an_empty_list_is_refused(world):
    text = error_text(call_tool(world.me, "bulk_approve_messages",
                                {"review_ids": []}, scope=WRITE))
    assert "review_ids" in text or "empty" in text.lower()


def test_a_read_scoped_token_cannot_bulk_approve(world, mine):
    """M-89: a write tool missing from the write set takes a read token. This
    moves a send queue, so it is a write."""
    text = error_text(call_tool(world.me, "bulk_approve_messages",
                                {"review_ids": [str(mine[0].id)]}, scope=READ_ONLY))
    assert "scope" in text.lower() or "write" in text.lower()


def test_a_malformed_id_is_refused_before_anything_is_approved(world, mine, db_session):
    """One bad id never aborts the rest -- but a value that is not a uuid at
    all is the caller's mistake, and approving part of the call first would
    leave the caller unable to tell what happened."""
    text = error_text(call_tool(world.me, "bulk_approve_messages",
                                {"review_ids": [str(mine[0].id), "not-a-uuid"]}, scope=WRITE))
    assert "review_ids" in text
    db_session.expire_all()
    assert db_session.get(m.SendReview, mine[0].id).status == "pending"
