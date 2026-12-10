"""Bulk approval for the human review queue.

Why this exists: the queue's only decision route is
`POST /send-reviews/{review_id}/approve`, one message per call. When the ICP
IS executives (`send_review_vip_titles` matches owner/founder/CEO/VP), every
message queues, and a real account reached 354 held messages -- a queue nobody
can finish one click at a time.

The properties that matter:
  * approving in bulk does EXACTLY what approving one at a time does, because
    both go through one writer of the transition (a rule enforced in one
    caller only is enforced for one caller only -- MEMORY.md M-93),
  * another account's review is never touched and never confirmed to exist,
  * an already-decided review is REPORTED, not silently re-approved, and one
    bad id never aborts the rest,
  * it is idempotent: running it twice approves nothing twice,
  * it is capped, so one call cannot do unbounded work.

Bulk approval deliberately takes NO edit (subject/body): editing is a per
message act. It approves the copy as the reviewer read it in the queue.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.db import models as m
from app.services import send_review
from tests.conftest import auth_headers

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


def _naive(value: datetime) -> datetime:
    """SQLite hands back a naive datetime after a refresh, so a test that pins
    a clock must normalise both sides before comparing (MEMORY.md M-69)."""
    return value.replace(tzinfo=None) if value.tzinfo else value


def _sequence(db_session, strategy) -> m.Sequence:
    row = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL, name="Outreach")
    db_session.add(row)
    db_session.commit()
    return row


def _lead(db_session, strategy, ref: str, title: str = "Owner") -> m.Lead:
    row = m.Lead(strategy_id=strategy.id, source="apollo", external_id=ref,
                 full_name=f"Lead {ref}", title=title, company=f"Co {ref}",
                 email=f"{ref}@example.com", status=m.LeadStatus.VERIFIED)
    db_session.add(row)
    db_session.commit()
    return row


def _held(db_session, sequence, lead, owner_id, *, subject="Quick question",
          body="Hi -- who owns inspections?") -> tuple[m.Message, m.SendReview]:
    """A message held in the queue, exactly as `send_review.gate` leaves it."""
    message = m.Message(sequence_id=sequence.id, lead_id=lead.id,
                        channel=m.ChannelType.EMAIL, step_no=1, template="t",
                        subject=subject, body=body,
                        status=m.MessageStatus.AWAITING_REVIEW)
    db_session.add(message)
    db_session.commit()
    review = m.SendReview(
        message_id=message.id, lead_id=lead.id, user_id=owner_id,
        status=send_review.PENDING,
        triggers_json=[{"code": send_review.VIP_TITLE, "detail": "Owner"}],
        subject_snapshot=subject, body_snapshot=body,
        content_hash=send_review.content_hash(subject, body))
    db_session.add(review)
    db_session.commit()
    return message, review


@pytest.fixture()
def held_three(db_session, verified_strategy, test_user):
    seq = _sequence(db_session, verified_strategy)
    out = []
    for i in range(3):
        lead = _lead(db_session, verified_strategy, f"BA{i}")
        out.append(_held(db_session, seq, lead, test_user.id))
    return out


@pytest.fixture()
def other_accounts_held(db_session):
    """A second account with its own held message — the isolation control."""
    other = m.User(email="rival@example.com", full_name="Rival")
    db_session.add(other)
    db_session.commit()
    product = m.Product(user_id=other.id, name="P", description="d", type="saas")
    db_session.add(product)
    db_session.commit()
    strategy = m.Strategy(product_id=product.id, flow_type="flow2")
    db_session.add(strategy)
    db_session.commit()
    seq = _sequence(db_session, strategy)
    lead = _lead(db_session, strategy, "RIVAL")
    return _held(db_session, seq, lead, other.id)


class TestService:
    def test_it_returns_every_held_message_to_the_send_queue(self, db_session,
                                                             held_three, test_user):
        ids = [r.id for _, r in held_three]
        result = send_review.approve_many(db_session, test_user.id, ids,
                                          actor_user_id=test_user.id, now=NOW)

        assert result["approved"] == 3
        assert {o["outcome"] for o in result["items"]} == {"approved"}
        for message, review in held_three:
            db_session.refresh(message)
            db_session.refresh(review)
            assert review.status == send_review.APPROVED
            assert review.decided_by_user_id == test_user.id
            assert message.status is m.MessageStatus.SCHEDULED
            assert message.error is None

    def test_another_accounts_review_is_not_found_and_is_left_alone(
            self, db_session, held_three, other_accounts_held, test_user):
        rival_message, rival_review = other_accounts_held
        ids = [r.id for _, r in held_three] + [rival_review.id]

        result = send_review.approve_many(db_session, test_user.id, ids,
                                          actor_user_id=test_user.id, now=NOW)

        assert result["approved"] == 3
        assert result["not_found"] == 1
        db_session.refresh(rival_review)
        db_session.refresh(rival_message)
        assert rival_review.status == send_review.PENDING
        assert rival_message.status is m.MessageStatus.AWAITING_REVIEW

    def test_an_already_decided_review_is_reported_not_re_approved(
            self, db_session, held_three, test_user):
        (_, first), *rest = held_three
        send_review.approve(db_session, first, actor_user_id=test_user.id, now=NOW)
        decided_at = first.decided_at

        later = NOW + timedelta(hours=1)
        result = send_review.approve_many(
            db_session, test_user.id, [r.id for _, r in held_three],
            actor_user_id=test_user.id, now=later)

        assert result["approved"] == 2
        assert result["already_decided"] == 1
        db_session.refresh(first)
        # unchanged: not re-stamped to `later`, which is the actual property
        assert _naive(first.decided_at) == _naive(decided_at)
        assert _naive(first.decided_at) != _naive(later)

    def test_running_it_twice_approves_nothing_twice(self, db_session, held_three,
                                                     test_user):
        ids = [r.id for _, r in held_three]
        send_review.approve_many(db_session, test_user.id, ids,
                                 actor_user_id=test_user.id, now=NOW)
        again = send_review.approve_many(db_session, test_user.id, ids,
                                         actor_user_id=test_user.id, now=NOW)
        assert again["approved"] == 0
        assert again["already_decided"] == 3

    def test_a_missing_id_does_not_abort_the_rest(self, db_session, held_three,
                                                  test_user):
        ids = [uuid.uuid4()] + [r.id for _, r in held_three]
        result = send_review.approve_many(db_session, test_user.id, ids,
                                          actor_user_id=test_user.id, now=NOW)
        assert result["approved"] == 3
        assert result["not_found"] == 1

    def test_the_single_approve_route_still_behaves_identically(self, db_session,
                                                                held_three, test_user):
        """The refactor that gave bulk its writer must not change one-at-a-time."""
        message, review = held_three[0]
        send_review.approve(db_session, review, actor_user_id=test_user.id,
                            note="looks fine", now=NOW)
        db_session.refresh(message)
        assert review.status == send_review.APPROVED
        assert review.decision_note == "looks fine"
        assert message.status is m.MessageStatus.SCHEDULED


class TestRoute:
    def test_it_approves_the_queue_in_one_call(self, client, db_session, held_three,
                                               test_user):
        ids = [str(r.id) for _, r in held_three]
        res = client.post("/send-reviews/bulk-approve", json={"review_ids": ids},
                          headers=auth_headers(test_user))
        assert res.status_code == 200, res.text
        assert res.json()["approved"] == 3

    def test_it_refuses_more_ids_than_it_will_approve(self, client, test_user):
        too_many = [str(uuid.uuid4()) for _ in range(send_review.BULK_APPROVE_MAX + 1)]
        res = client.post("/send-reviews/bulk-approve", json={"review_ids": too_many},
                          headers=auth_headers(test_user))
        assert res.status_code == 422, res.text

    def test_it_refuses_an_empty_list(self, client, test_user):
        res = client.post("/send-reviews/bulk-approve", json={"review_ids": []},
                          headers=auth_headers(test_user))
        assert res.status_code == 422, res.text

    def test_another_accounts_review_is_reported_not_found(
            self, client, db_session, other_accounts_held, test_user):
        _, rival_review = other_accounts_held
        res = client.post("/send-reviews/bulk-approve",
                          json={"review_ids": [str(rival_review.id)]},
                          headers=auth_headers(test_user))
        assert res.status_code == 200, res.text
        assert res.json()["not_found"] == 1
        assert res.json()["approved"] == 0
