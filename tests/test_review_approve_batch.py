"""'Approve all' for the send-review queue (docs/features/review-approve-all.md).

The properties that matter:
  * the batch is an EXPLICIT list of at most 50 review ids, never a filter,
  * every item goes through the same `send_review.approve` a single approval
    uses, and is owner-scoped: another account's id and an unknown id are the
    same `not_found`, with nothing changed (R-C4),
  * it is NOT atomic: a failure on one item leaves the others approved,
  * approving only returns messages to SCHEDULED -- nothing is sent by the
    approval, and the daily cap still decides how many go out,
  * every approved item has an audit row carrying the actor and one batch id.

Also pins two defects fixed in the connector's single-message tools:
  REQ-4a `approve_message` refuses a review that is no longer pending (the API
         answered 409; the tool flipped a rejected review to approved),
  REQ-4b `reject_message` requires a reason of at least 5 characters (the API
         did; the tool accepted none).
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.config import settings
from app.db import models as m
from app.services import daily_send_approval as dsa
from app.services import send_review
from tests.conftest import NOW, auth_headers
from tests.mcp.conftest import (  # noqa: F401 -- fixtures, used by name
    call_tool,
    data,
    error_text,
    mcp_sessions,
    mcp_settings,
    world,
)

_REAL_DSA = dsa.enabled      # conftest switches the daily gate off; one test needs it
WRITE = "leadpilot:read leadpilot:write"
URL = "/send-reviews/approve-batch"
API_ACTION = "send_review.batch_approved"


def _queue(db, user, n: int, tag: str) -> list[m.SendReview]:
    """`n` messages of `user` held in the review queue (pending)."""
    product = m.Product(user_id=user.id, name=f"Product {tag}", description="d",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                          budget_micros=15_000_000)
    db.add(strategy)
    db.flush()
    sequence = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL,
                          name=f"Sequence {tag}")
    db.add(sequence)
    db.flush()
    return [_hold(db, user, sequence, strategy, f"{tag}{i}") for i in range(n)]


def _hold(db, user, sequence, strategy, tag: str) -> m.SendReview:
    lead = m.Lead(strategy_id=strategy.id, source="apollo", full_name=f"Lead {tag}",
                  company=f"Company {tag}", email=f"lead-{tag}@example.com",
                  status=m.LeadStatus.VERIFIED)
    db.add(lead)
    db.flush()
    message = m.Message(sequence_id=sequence.id, lead_id=lead.id,
                        channel=m.ChannelType.EMAIL, step_no=1, template="t",
                        subject="Quick question", body="Who owns inspections?",
                        status=m.MessageStatus.AWAITING_REVIEW)
    db.add(message)
    db.flush()
    review = m.SendReview(user_id=user.id, message_id=message.id, lead_id=lead.id,
                          status=send_review.PENDING, subject_snapshot="Quick question",
                          body_snapshot="Who owns inspections?")
    db.add(review)
    db.commit()
    return review


def _other_user(db) -> m.User:
    other = m.User(email="other-batch@leadpilot.dev", email_verified=True)
    db.add(other)
    db.commit()
    return other


def _ids(reviews) -> list[str]:
    return [str(r.id) for r in reviews]


def _message(db, review) -> m.Message:
    db.expire_all()
    return db.get(m.Message, review.message_id)


def _audit(db, action: str) -> list[m.SecurityAuditEvent]:
    db.expire_all()
    return db.execute(select(m.SecurityAuditEvent)
                      .where(m.SecurityAuditEvent.action == action)).scalars().all()


@pytest.fixture()
def wired(monkeypatch, fake_channel):
    from app.workers import outreach_tasks

    monkeypatch.setattr(outreach_tasks, "_get_channel", lambda s, a: fake_channel)
    return outreach_tasks


@pytest.fixture()
def limited(monkeypatch, fake_redis):
    """Route the limiter at fakeredis and pin the batch limit at 2 an hour."""
    monkeypatch.setattr("app.core.redis_client.get_sync_redis", lambda: fake_redis)
    monkeypatch.setattr(settings, "RATE_LIMIT_REVIEW_APPROVE_BATCH", 2)
    return fake_redis



class TestApi:
    def test_fifty_pending_are_all_approved_scheduled_and_nothing_is_sent(
            self, client, db_session, test_user):
        reviews = _queue(db_session, test_user, 50, "a")
        response = client.post(URL, json={"review_ids": _ids(reviews)})
        assert response.status_code == 200, response.text
        out = response.json()
        assert out["requested"] == 50
        assert out["counts"] == {"approved": 50, "already_decided": 0,
                                 "not_found": 0, "failed": 0}
        assert [i["review_id"] for i in out["items"]] == _ids(reviews)   # input order
        assert {i["result"] for i in out["items"]} == {"approved"}
        uuid.UUID(out["batch_id"])
        db_session.expire_all()
        assert {r.status for r in db_session.query(m.SendReview)} == {send_review.APPROVED}
        messages = db_session.query(m.Message).all()
        # Returned to the ordinary queue. The approval itself transmits nothing.
        assert {msg.status for msg in messages} == {m.MessageStatus.SCHEDULED}
        assert all(msg.sent_at is None for msg in messages)

    def test_fifty_one_ids_are_refused_and_nothing_changes(
            self, client, db_session, test_user):
        reviews = _queue(db_session, test_user, 2, "a")
        ids = _ids(reviews) + [str(uuid.uuid4()) for _ in range(49)]
        assert client.post(URL, json={"review_ids": ids}).status_code == 422
        db_session.expire_all()
        assert {r.status for r in db_session.query(m.SendReview)} == {send_review.PENDING}

    def test_an_empty_list_is_refused(self, client):
        assert client.post(URL, json={"review_ids": []}).status_code == 422
        assert client.post(URL, json={}).status_code == 422

    def test_a_duplicate_id_is_handled_once(self, client, db_session, test_user):
        a, b = _queue(db_session, test_user, 2, "a")
        out = client.post(URL, json={"review_ids": _ids([a, a, b, a])}).json()
        assert out["requested"] == 2
        assert out["items"] == [{"review_id": str(a.id), "result": "approved"},
                                {"review_id": str(b.id), "result": "approved"}]
        assert len(_audit(db_session, API_ACTION)) == 2

    def test_another_accounts_id_is_not_found_and_their_review_is_untouched(
            self, client, db_session, test_user):
        mine = _queue(db_session, test_user, 1, "a")[0]
        other = _other_user(db_session)
        theirs = _queue(db_session, other, 1, "b")[0]
        unknown = uuid.uuid4()
        out = client.post(URL, json={"review_ids": [str(theirs.id), str(unknown),
                                                    str(mine.id)]}).json()
        # A foreign id and an id that does not exist are indistinguishable.
        assert out["items"][0] == {"review_id": str(theirs.id), "result": "not_found"}
        assert out["items"][1] == {"review_id": str(unknown), "result": "not_found"}
        assert out["items"][2]["result"] == "approved"
        row = db_session.get(m.SendReview, theirs.id)
        db_session.refresh(row)
        assert (row.status, row.decided_at, row.decided_by_user_id) == (
            send_review.PENDING, None, None)
        assert _message(db_session, theirs).status is m.MessageStatus.AWAITING_REVIEW
        assert [e.target_id for e in _audit(db_session, API_ACTION)] == [str(mine.id)]

    def test_a_mixed_list_reports_each_item_and_the_counts(
            self, client, db_session, test_user):
        pending, approved, rejected = _queue(db_session, test_user, 3, "a")
        approved.status = send_review.APPROVED
        rejected.status = send_review.REJECTED
        rejected.decision_note = "Wrong moment for this account"
        db_session.get(m.Message, rejected.message_id).status = m.MessageStatus.CANCELLED
        db_session.commit()
        unknown = uuid.uuid4()
        out = client.post(URL, json={"review_ids": [
            str(pending.id), str(approved.id), str(rejected.id), str(unknown)]}).json()
        assert [i["result"] for i in out["items"]] == [
            "approved", "already_decided", "already_decided", "not_found"]
        assert out["counts"] == {"approved": 1, "already_decided": 2,
                                 "not_found": 1, "failed": 0}
        db_session.expire_all()
        # A rejected review is never flipped, and its message stays cancelled.
        assert db_session.get(m.SendReview, rejected.id).status == send_review.REJECTED
        assert _message(db_session, rejected).status is m.MessageStatus.CANCELLED

    def test_audit_rows_carry_the_actor_and_one_shared_batch_id(
            self, client, db_session, test_user):
        reviews = _queue(db_session, test_user, 3, "a")
        out = client.post(URL, json={"review_ids": _ids(reviews),
                                     "note": "read all three"}).json()
        rows = _audit(db_session, API_ACTION)
        assert sorted(e.target_id for e in rows) == sorted(_ids(reviews))
        assert {e.user_id for e in rows} == {test_user.id}
        assert {e.owner_user_id for e in rows} == {test_user.id}
        assert {e.target_type for e in rows} == {"send_review"}
        assert {e.details_json["batch_id"] for e in rows} == {out["batch_id"]}
        assert {e.details_json["batch_size"] for e in rows} == {3}
        db_session.expire_all()
        for review in db_session.query(m.SendReview):
            assert review.decided_by_user_id == test_user.id
            assert review.decision_note == "read all three"

    def test_the_rate_limit_is_enforced_and_a_422_costs_nothing(
            self, client, db_session, test_user, limited):
        reviews = _queue(db_session, test_user, 3, "a")
        assert client.post(URL, json={"review_ids": []}).status_code == 422
        assert not limited.keys("rate:*")
        for review in reviews[:2]:
            assert client.post(URL, json={"review_ids": [str(review.id)]}).status_code == 200
        third = client.post(URL, json={"review_ids": [str(reviews[2].id)]})
        assert third.status_code == 429
        assert third.json()["detail"]["error"] == "rate_limit_exceeded"
        db_session.expire_all()
        assert db_session.get(m.SendReview, reviews[2].id).status == send_review.PENDING

    def test_the_route_needs_a_signed_in_user(self, anon_client):
        assert anon_client.post(URL, json={"review_ids": [str(uuid.uuid4())]}
                                ).status_code == 401



class TestService:
    def test_a_failure_on_one_item_leaves_the_earlier_and_later_ones_approved(
            self, db_session, test_user, monkeypatch):
        reviews = _queue(db_session, test_user, 5, "a")
        bad = reviews[2].id
        real = send_review.approve

        def flaky(db, review, **kwargs):
            if review.id == bad:
                review.status = send_review.APPROVED     # half-done, then it breaks
                raise RuntimeError("boom")
            return real(db, review, **kwargs)

        monkeypatch.setattr(send_review, "approve", flaky)
        out = send_review.approve_batch(db_session, test_user, [r.id for r in reviews],
                                        actor_user_id=test_user.id)
        assert [i["result"] for i in out["items"]] == [
            "approved", "approved", "failed", "approved", "approved"]
        assert out["counts"]["approved"] == 4 and out["counts"]["failed"] == 1
        db_session.expire_all()
        statuses = [db_session.get(m.SendReview, r.id).status for r in reviews]
        assert statuses == ["approved", "approved", "pending", "approved", "approved"]
        assert _message(db_session, reviews[2]).status is m.MessageStatus.AWAITING_REVIEW
        # No audit row claims an approval that did not happen.
        assert str(bad) not in {e.target_id for e in _audit(db_session, API_ACTION)}
        assert len(_audit(db_session, API_ACTION)) == 4

    def test_more_than_fifty_distinct_ids_is_refused_by_the_service_itself(
            self, db_session, test_user):
        with pytest.raises(ValueError):
            send_review.approve_batch(db_session, test_user,
                                      [uuid.uuid4() for _ in range(51)],
                                      actor_user_id=test_user.id)
        with pytest.raises(ValueError):
            send_review.approve_batch(db_session, test_user, [], actor_user_id=test_user.id)



class TestSendPath:
    @pytest.fixture()
    def review_on(self, monkeypatch):
        monkeypatch.setattr(send_review, "enabled", lambda db, code=None: True)

    def test_a_batch_approval_sends_nothing_and_the_daily_cap_still_applies(
            self, db_session, enrolled, wired, fake_channel, test_user, review_on,
            monkeypatch):
        monkeypatch.setattr(settings, "gmail_daily_cap", 1)
        messages = db_session.query(m.Message).filter_by(
            status=m.MessageStatus.SCHEDULED).all()
        assert len(messages) == 3
        for message in messages:      # every lead is an "Owner": all three are held
            assert wired.send_message_impl(db_session, message.id, now=NOW) == "held_for_review"
        ids = [send_review.review_for(db_session, msg.id).id for msg in messages]

        out = send_review.approve_batch(db_session, test_user, ids,
                                        actor_user_id=test_user.id)
        assert out["counts"]["approved"] == 3
        assert fake_channel.sent == []
        db_session.expire_all()
        assert {db_session.get(m.Message, msg.id).status for msg in messages} == {
            m.MessageStatus.SCHEDULED}

        # Each message re-enters the send path and meets every gate again.
        results = [wired.send_message_impl(db_session, msg.id, now=NOW) for msg in messages]
        assert results == ["sent", "deferred_cap", "deferred_cap"]
        assert len(fake_channel.sent) == 1

    def test_TODAY_a_batch_approved_message_is_not_held_by_daily_send_approval(
            self, db_session, enrolled, wired, fake_channel, test_user, review_on,
            monkeypatch):
        """A CHARACTERISATION of today's behaviour, not a decision. Whether a
        batch approval is the 'approved one by one' human decision the privacy
        policy describes is open (spec: Legal note). `is_automatic` reads the
        review's status only, so today it cannot tell the two apart."""
        first, second = db_session.query(m.Message).filter_by(
            status=m.MessageStatus.SCHEDULED).limit(2).all()
        assert wired.send_message_impl(db_session, first.id, now=NOW) == "held_for_review"
        review = send_review.review_for(db_session, first.id)
        send_review.approve_batch(db_session, test_user, [review.id],
                                  actor_user_id=test_user.id)

        monkeypatch.setattr(dsa, "enabled", _REAL_DSA)     # the daily gate, for real
        assert dsa.is_automatic(db_session, db_session.get(m.Message, first.id)) is False
        # No daily approval exists: an ordinary message waits for one ...
        assert wired.send_message_impl(db_session, second.id, now=NOW) == \
            dsa.SEND_RESULT_AWAITING
        # ... and the batch-approved one goes out without it.
        assert wired.send_message_impl(db_session, first.id, now=NOW) == "sent"
        assert len(fake_channel.sent) == 1



@pytest.fixture()
def held(db_session, world):
    """Three of my messages and one of theirs, all pending in the review queue."""
    def hold(owner, tenant, index):
        message = tenant.messages[index]
        message.status, message.sent_at = m.MessageStatus.AWAITING_REVIEW, None
        review = m.SendReview(user_id=owner.id, message_id=message.id,
                              status=send_review.PENDING, subject_snapshot="Hello",
                              body_snapshot="Review body text")
        db_session.add(review)
        db_session.commit()
        return review

    mine = [hold(world.me, world.mine, i) for i in range(3)]
    return mine, hold(world.other, world.theirs, 0)


class TestConnector:
    def test_approve_messages_releases_each_and_audits_the_batch(
            self, world, held, db_session):
        mine, _theirs = held
        out = data(call_tool(world.me, "approve_messages",
                             {"review_ids": _ids(mine), "note": "all read"}, scope=WRITE))
        assert out["counts"]["approved"] == 3
        assert [i["result"] for i in out["items"]] == ["approved"] * 3
        for review in mine:
            assert _message(db_session, review).status is m.MessageStatus.SCHEDULED
        rows = _audit(db_session, "mcp.approve_messages")
        per_item = [e for e in rows if e.target_type == "send_review"]
        assert sorted(e.target_id for e in per_item) == sorted(_ids(mine))
        assert {e.details_json["batch_id"] for e in per_item} == {out["batch_id"]}
        assert {e.details_json["actor_channel"] for e in per_item} == {"mcp"}
        assert {e.user_id for e in per_item} == {world.me.id}
        summary = [e for e in rows if e.target_type == "send_review_batch"]
        assert [e.target_id for e in summary] == [out["batch_id"]]

    def test_approve_messages_caps_the_list_at_fifty(self, world, held, db_session):
        mine, _theirs = held
        ids = _ids(mine) + [str(uuid.uuid4()) for _ in range(48)]
        for refused in (ids, []):
            text = error_text(call_tool(world.me, "approve_messages",
                                        {"review_ids": refused}, scope=WRITE))
            assert "review_ids" in text and "Unknown tool" not in text
        db_session.expire_all()
        assert {r.status for r in db_session.query(m.SendReview)} == {send_review.PENDING}

    def test_approve_messages_reports_another_accounts_id_as_not_found(
            self, world, held, db_session):
        mine, theirs = held
        out = data(call_tool(world.me, "approve_messages",
                             {"review_ids": [str(theirs.id), str(mine[0].id)]},
                             scope=WRITE))
        assert out["items"] == [{"review_id": str(theirs.id), "result": "not_found"},
                                {"review_id": str(mine[0].id), "result": "approved"}]
        db_session.expire_all()
        assert db_session.get(m.SendReview, theirs.id).status == send_review.PENDING
        assert _message(db_session, theirs).status is m.MessageStatus.AWAITING_REVIEW

    def test_approve_messages_needs_the_write_scope_and_real_ids(self, world, held):
        mine, _theirs = held
        assert "leadpilot:write" in error_text(
            call_tool(world.me, "approve_messages", {"review_ids": _ids(mine)}))
        assert "must be a Vectorae id" in error_text(
            call_tool(world.me, "approve_messages", {"review_ids": ["not-a-uuid"]},
                      scope=WRITE))

    def test_approve_messages_says_it_releases_real_email(self, world):
        from tests.mcp.conftest import list_tools

        tool = {t.name: t for t in list_tools(world.me).tools}["approve_messages"]
        text = " ".join(tool.description.split())
        assert "REAL emails to real people" in text
        for check in ("send window", "daily cap", "daily send approval", "suppression"):
            assert check in text, check
        assert tool.annotations.destructive_hint is True
        assert tool.annotations.read_only_hint is False
        props = tool.input_schema["properties"]
        assert props["review_ids"]["maxItems"] == 50 and "limit" not in props

    @pytest.mark.parametrize("status", ["rejected", "approved"])
    def test_req_4a_approve_message_refuses_a_review_that_is_not_pending(
            self, world, held, db_session, status):
        """The API answers 409 here; the tool flipped a rejected review to
        approved."""
        review = held[0][0]
        review.status = status
        review.decision_note = "Wrong moment for this account"
        db_session.get(m.Message, review.message_id).status = m.MessageStatus.CANCELLED
        db_session.commit()
        text = error_text(call_tool(world.me, "approve_message",
                                    {"review_id": str(review.id), "body": "New words"},
                                    scope=WRITE))
        assert f"this review was already {status}" in text
        db_session.expire_all()
        row = db_session.get(m.SendReview, review.id)
        assert (row.status, row.edited_body) == (status, None)
        assert row.decision_note == "Wrong moment for this account"
        assert _message(db_session, review).status is m.MessageStatus.CANCELLED

    @pytest.mark.parametrize("arguments", [{}, {"note": "no"}, {"note": "    "}])
    def test_req_4b_reject_message_requires_a_real_reason(
            self, world, held, db_session, arguments):
        """The API requires a note of at least 5 characters; the tool took none."""
        review = held[0][0]
        result = call_tool(world.me, "reject_message",
                           {"review_id": str(review.id), **arguments}, scope=WRITE)
        assert result.is_error
        db_session.expire_all()
        assert db_session.get(m.SendReview, review.id).status == send_review.PENDING
        assert _message(db_session, review).status is m.MessageStatus.AWAITING_REVIEW
