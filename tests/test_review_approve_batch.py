"""'Approve all' for the send-review queue (docs/features/review-approve-all.md).

The properties that matter:
  * an EXPLICIT list of at most 50 review ids, never a filter; owner-scoped
    (another account's id and an unknown id are the same `not_found`, R-C4),
  * every item goes through the `send_review.approve` a single approval uses,
  * NOT atomic: a failure on one item leaves the others approved,
  * approving is not sending: the daily cap still decides how many go out,
  * it never overrides the owner's "no" for today, and needs a manager or above,
  * every approved item has an audit row with the ACTOR and one batch id.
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
    _tenant,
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


def _hold(db, user, message) -> m.SendReview:
    message.status, message.sent_at = m.MessageStatus.AWAITING_REVIEW, None
    review = m.SendReview(user_id=user.id, message_id=message.id, lead_id=message.lead_id,
                          status=send_review.PENDING, subject_snapshot="Quick question",
                          body_snapshot="Who owns inspections?")
    db.add(review)
    db.commit()
    return review


def _queue(db, user, n: int, tag: str) -> list[m.SendReview]:
    """`n` messages of `user` held in the review queue (pending)."""
    return [_hold(db, user, msg) for msg in _tenant(db, user, tag, leads=n).messages]


def _member(db, owner, role: str):
    """A member of `owner`'s workspace and the headers that select it."""
    from app.services import workspaces

    member = m.User(email=f"{role}-batch@leadpilot.dev", email_verified=True)
    db.add(member)
    db.flush()
    workspace = workspaces.personal_workspace(db, owner)
    db.add(m.WorkspaceMember(workspace_id=workspace.id, user_id=member.id, role=role))
    db.commit()
    return member, {**auth_headers(member), workspaces.HEADER: str(workspace.id)}


def _decide_today(db, owner, decision, monkeypatch, now=None) -> None:
    """Switch the real daily gate on and record the owner's decision, if any."""
    monkeypatch.setattr(dsa, "enabled", _REAL_DSA)
    if decision == "declined":
        dsa.decline(db, owner.id, actor_id=owner.id, note="no sends today", now=now)
    elif decision == "approved":
        dsa.approve(db, owner.id, actor_id=owner.id, channels=["email"], now=now)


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
        assert out["counts"] == {"approved": 50, "approved_not_released": 0,
                                 "already_decided": 0, "not_found": 0, "failed": 0}
        assert [i["review_id"] for i in out["items"]] == _ids(reviews)   # input order
        assert {i["result"] for i in out["items"]} == {"approved"}
        uuid.UUID(out["batch_id"])
        db_session.expire_all()
        assert {r.status for r in db_session.query(m.SendReview)} == {send_review.APPROVED}
        messages = db_session.query(m.Message).all()
        # Returned to the ordinary queue. The approval itself transmits nothing.
        assert {msg.status for msg in messages} == {m.MessageStatus.SCHEDULED}
        assert all(msg.sent_at is None for msg in messages)

    def test_fifty_one_ids_or_none_are_refused_and_nothing_changes(
            self, client, db_session, test_user):
        reviews = _queue(db_session, test_user, 2, "a")
        too_many = _ids(reviews) + [str(uuid.uuid4()) for _ in range(49)]
        for body in ({"review_ids": too_many}, {"review_ids": []}, {}):
            assert client.post(URL, json=body).status_code == 422
        db_session.expire_all()
        assert {r.status for r in db_session.query(m.SendReview)} == {send_review.PENDING}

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
        other = m.User(email="other-batch@leadpilot.dev", email_verified=True)
        db_session.add(other)
        db_session.commit()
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
        assert out["counts"] == {"approved": 1, "approved_not_released": 0,
                                 "already_decided": 2, "not_found": 1, "failed": 0}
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

    def test_an_sdr_is_refused_and_a_manager_is_recorded_as_the_actor(
            self, client, db_session, test_user):
        """In a workspace `current_user` is the OWNER; the audit trail must
        name the member who decided, and the lowest roles may not batch."""
        reviews = _queue(db_session, test_user, 2, "a")
        for role in ("viewer", "sdr"):
            _member_, headers = _member(db_session, test_user, role)
            assert client.post(URL, json={"review_ids": _ids(reviews)},
                               headers=headers).status_code == 403
        db_session.expire_all()
        assert {r.status for r in db_session.query(m.SendReview)} == {send_review.PENDING}
        manager, headers = _member(db_session, test_user, "manager")
        response = client.post(URL, json={"review_ids": _ids(reviews)}, headers=headers)
        assert response.status_code == 200 and response.json()["counts"]["approved"] == 2
        rows = _audit(db_session, API_ACTION)
        assert {e.user_id for e in rows} == {manager.id}          # who decided
        assert {e.owner_user_id for e in rows} == {test_user.id}  # whose account
        assert {r.decided_by_user_id for r in db_session.query(m.SendReview)} == {manager.id}

    @pytest.mark.parametrize("decision,status", [("declined", 409), ("approved", 200),
                                                 (None, 200)])
    def test_a_declined_day_refuses_the_whole_batch_at_no_cost(
            self, client, db_session, test_user, limited, monkeypatch, decision, status):
        reviews = _queue(db_session, test_user, 2, "a")
        _decide_today(db_session, test_user, decision, monkeypatch)
        response = client.post(URL, json={"review_ids": _ids(reviews)})
        assert response.status_code == status, response.text
        db_session.expire_all()
        statuses = {r.status for r in db_session.query(m.SendReview)}
        if status == 200:
            assert statuses == {send_review.APPROVED}
            return
        assert response.json()["detail"]["error"] == "send_approval_declined_today"
        assert statuses == {send_review.PENDING}
        assert {x.status for x in db_session.query(m.Message)} == {
            m.MessageStatus.AWAITING_REVIEW}
        assert _audit(db_session, API_ACTION) == []
        assert not limited.keys("rate:*")          # the refusal cost no slot

    def test_a_review_whose_message_is_not_waiting_is_not_reported_as_released(
            self, client, db_session, test_user):
        waiting, gone = _queue(db_session, test_user, 2, "a")
        db_session.get(m.Message, gone.message_id).status = m.MessageStatus.CANCELLED
        db_session.commit()
        out = client.post(URL, json={"review_ids": _ids([waiting, gone])}).json()
        assert [i["result"] for i in out["items"]] == ["approved", "approved_not_released"]
        assert (out["counts"]["approved"], out["counts"]["approved_not_released"]) == (1, 1)
        assert _message(db_session, gone).status is m.MessageStatus.CANCELLED
        assert {e.details_json["outcome"] for e in _audit(db_session, API_ACTION)} == {
            "approved", "approved_not_released"}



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

    @pytest.mark.parametrize("count", [0, 51])
    def test_the_service_itself_refuses_a_list_outside_one_to_fifty(
            self, db_session, test_user, count):
        with pytest.raises(ValueError):
            send_review.approve_batch(db_session, test_user,
                                      [uuid.uuid4() for _ in range(count)],
                                      actor_user_id=test_user.id)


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

    def test_OPEN_on_a_day_with_no_decision_a_batch_approved_message_still_sends(
            self, db_session, enrolled, wired, fake_channel, test_user, review_on,
            monkeypatch):
        """A CHARACTERISATION of what remains, not a decision (spec: Legal
        note). `is_automatic` reads the review's status only, so a batch
        approval is still the 'approved one by one' exemption on a day the
        owner has neither approved nor declined."""
        first, second = db_session.query(m.Message).filter_by(
            status=m.MessageStatus.SCHEDULED).limit(2).all()
        assert wired.send_message_impl(db_session, first.id, now=NOW) == "held_for_review"
        _decide_today(db_session, test_user, None, monkeypatch)
        monkeypatch.setattr(send_review, "_now", lambda: NOW)
        send_review.approve_batch(db_session, test_user,
                                  [send_review.review_for(db_session, first.id).id],
                                  actor_user_id=test_user.id)
        assert dsa.is_automatic(db_session, db_session.get(m.Message, first.id)) is False
        # An ordinary message waits for today's approval; the batch-approved one does not.
        assert wired.send_message_impl(db_session, second.id, now=NOW) == \
            dsa.SEND_RESULT_AWAITING
        assert wired.send_message_impl(db_session, first.id, now=NOW) == "sent"
        assert len(fake_channel.sent) == 1


@pytest.fixture()
def held(db_session, world):
    """Three of my messages and one of theirs, all pending in the review queue."""
    mine = [_hold(db_session, world.me, msg) for msg in world.mine.messages]
    return mine, _hold(db_session, world.other, world.theirs.messages[0])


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
        # An approved review is EXEMPT from daily send approval: say so, and
        # never claim the message "still passes" it.
        assert "NOT held by daily send approval" in text
        for check in ("send window", "per-mailbox daily cap", "suppression",
                      "campaign state"):
            assert check in text, check
        assert tool.annotations.destructive_hint is True
        assert tool.annotations.read_only_hint is False
        props = tool.input_schema["properties"]
        assert props["review_ids"]["maxItems"] == 50 and "limit" not in props

    def test_approve_messages_is_refused_on_a_declined_day(
            self, world, held, db_session, monkeypatch):
        mine, _theirs = held
        _decide_today(db_session, world.me, "declined", monkeypatch)
        text = error_text(call_tool(world.me, "approve_messages",
                                    {"review_ids": _ids(mine)}, scope=WRITE))
        assert "declined for today" in text
        db_session.expire_all()
        assert {r.status for r in db_session.query(m.SendReview)} == {send_review.PENDING}
        rows = _audit(db_session, "mcp.approve_messages")
        assert [e.details_json["outcome"] for e in rows] == ["refused_409"]
