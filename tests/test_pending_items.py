"""The "Needs approval" tab -- GET /pending (docs/features/needs-approval-tab.md).

The properties that matter:
  * every category is built from its real model and can be read back with a
    stable id, a category from ONE fixed set, and a page to handle it on,
  * an item carries an `approve` descriptor only where an EXISTING approve
    route applies, and that descriptor works when called unchanged,
  * a copy-guard hold is shown with its reason and is never approvable,
  * another account's rows never appear (R-C4),
  * an account with nothing waiting gets an empty list, not placeholders.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.db import models as m
from app.services import daily_send_approval as dsa
from app.services import generated_copy_guard, pending_items, reply_copilot
from tests.conftest import auth_headers

#: Captured at import, before conftest's autouse `daily_send_approval_off`
#: replaces it (the same pattern as tests/test_daily_send_approval.py).
_REAL_ENABLED = dsa.enabled

BODY = "Hi Sara, the confidential body text that must stay out of a held item."


@pytest.fixture()
def lead(db_session, verified_strategy):
    row = m.Lead(strategy_id=verified_strategy.id, source="apollo", external_id="PI1",
                 full_name="Sara Khan", title="Operations Manager",
                 company="Blaze Safety", email="sara@example.com",
                 status=m.LeadStatus.VERIFIED)
    db_session.add(row)
    db_session.commit()
    return row


def _message(db_session, sequence, lead, **kwargs) -> m.Message:
    values = dict(sequence_id=sequence.id, lead_id=lead.id, channel=m.ChannelType.EMAIL,
                  step_no=1, template="t", subject="Quick question", body=BODY,
                  status=m.MessageStatus.SCHEDULED)
    values.update(kwargs)
    message = m.Message(**values)
    db_session.add(message)
    db_session.commit()
    return message


def _review(db_session, user, message, lead) -> m.SendReview:
    review = m.SendReview(message_id=message.id, lead_id=lead.id, user_id=user.id,
                          status="pending", subject_snapshot=message.subject,
                          body_snapshot=message.body,
                          triggers_json=[{"code": "vip_title",
                                          "label": "Executive / VIP contact",
                                          "detail": "a VP"}])
    db_session.add(review)
    db_session.commit()
    return review


def _reply(db_session, lead) -> m.InboundReply:
    reply = m.InboundReply(lead_id=lead.id, channel="email", from_address=lead.email,
                           body="Can you send pricing?")
    db_session.add(reply)
    db_session.commit()
    return reply


def _get(client) -> dict:
    resp = client.get("/pending")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _of(payload: dict, category: str) -> list[dict]:
    return [item for item in payload["items"] if item["category"] == category]


def _assert_shape(item: dict) -> None:
    assert item["category"] in pending_items.CATEGORIES
    assert item["id"].startswith(item["category"] + ":")
    assert item["title"]
    assert isinstance(item["detail"], str)
    assert item["action_url"].startswith("/")
    assert "created_at" in item
    assert "approve" in item


# --------------------------------------------------------------------------
# Empty account
# --------------------------------------------------------------------------


def test_an_account_with_nothing_waiting_gets_an_empty_list(client):
    payload = _get(client)
    assert payload["items"] == []
    assert payload["summary"]["total"] == 0
    # Every category is named, at zero -- the UI never guesses a key.
    assert payload["summary"]["by_category"] == {c: 0 for c in pending_items.CATEGORIES}
    assert payload["categories"] == list(pending_items.CATEGORIES)


def test_the_route_needs_a_signed_in_user(client):
    client.headers.pop("Authorization")
    assert client.get("/pending").status_code == 401


# --------------------------------------------------------------------------
# One success path per category, read back
# --------------------------------------------------------------------------


class TestSendReview:
    def test_a_pending_review_is_listed_with_its_approve_route(
            self, client, db_session, test_user, email_sequence, lead):
        message = _message(db_session, email_sequence, lead,
                           status=m.MessageStatus.AWAITING_REVIEW)
        review = _review(db_session, test_user, message, lead)

        payload = _get(client)
        (item,) = _of(payload, pending_items.SEND_REVIEW)
        _assert_shape(item)
        assert item["id"] == f"send_review:{review.id}"
        assert "Sara Khan" in item["title"]
        assert "Executive / VIP contact" in item["detail"]
        assert item["action_url"] == "/campaigns?tab=review"
        assert item["approve"] == {"method": "POST",
                                   "path": f"/send-reviews/{review.id}/approve",
                                   "body": {}}
        assert payload["summary"]["by_category"][pending_items.SEND_REVIEW] == 1

    def test_the_descriptor_is_the_existing_route_and_clears_the_item(
            self, client, db_session, test_user, email_sequence, lead):
        message = _message(db_session, email_sequence, lead,
                           status=m.MessageStatus.AWAITING_REVIEW)
        _review(db_session, test_user, message, lead)
        (item,) = _of(_get(client), pending_items.SEND_REVIEW)

        approve = item["approve"]
        resp = client.request(approve["method"], approve["path"], json=approve["body"])
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "approved"
        assert _of(_get(client), pending_items.SEND_REVIEW) == []

    def test_a_decided_review_is_not_listed(self, client, db_session, test_user,
                                            email_sequence, lead):
        message = _message(db_session, email_sequence, lead)
        review = _review(db_session, test_user, message, lead)
        review.status = "rejected"
        db_session.commit()
        assert _of(_get(client), pending_items.SEND_REVIEW) == []


class TestCopyGuardHold:
    @pytest.mark.parametrize("prefix, label", [
        (generated_copy_guard.ATTACHMENT_ERROR_PREFIX, "attach"),
        (generated_copy_guard.RESEARCH_ERROR_PREFIX, "research"),
    ])
    def test_a_held_message_is_listed_with_its_reason_and_no_approve(
            self, client, db_session, email_sequence, lead, prefix, label):
        message = _message(db_session, email_sequence, lead,
                           error=f"{prefix}the copy makes a claim (is attached). "
                                 "Edit the step brief.")
        payload = _get(client)
        (item,) = _of(payload, pending_items.COPY_GUARD_HOLD)
        _assert_shape(item)
        assert item["id"] == f"copy_guard_hold:{message.id}"
        assert label in item["reason_label"].lower()
        assert item["reason_label"] in item["detail"]
        # Not approvable: the fix is a brief edit, so it is a link only.
        assert item["approve"] is None
        assert item["action_url"] == (
            f"/campaigns?strategy={email_sequence.strategy_id}&tab=sequences")
        # The guard's prefix is machinery, and the body is not the reason.
        assert prefix not in item["detail"]
        assert BODY not in str(item)

    def test_an_ordinary_scheduled_message_is_not_a_hold(self, client, db_session,
                                                         email_sequence, lead):
        _message(db_session, email_sequence, lead)
        _message(db_session, email_sequence, lead, step_no=2,
                 error=f"{dsa.ERROR_PREFIX}waiting for today's approval")
        assert _of(_get(client), pending_items.COPY_GUARD_HOLD) == []

    def test_a_hold_that_already_left_the_queue_is_not_listed(self, client, db_session,
                                                              email_sequence, lead):
        _message(db_session, email_sequence, lead, status=m.MessageStatus.CANCELLED,
                 error=f"{generated_copy_guard.ATTACHMENT_ERROR_PREFIX}old")
        assert _of(_get(client), pending_items.COPY_GUARD_HOLD) == []


class TestReplyDraft:
    @pytest.fixture(autouse=True)
    def copilot_on(self, monkeypatch):
        monkeypatch.setattr(reply_copilot, "enabled", lambda session: True)

    def _draft(self, db_session, user, lead, **kwargs) -> m.ReplyDraft:
        reply = _reply(db_session, lead)
        values = dict(user_id=user.id, reply_id=reply.id, lead_id=lead.id,
                      strategy_id=lead.strategy_id, channel="email", intent="question",
                      status="pending", draft_subject="Re: pricing", draft_body=BODY)
        values.update(kwargs)
        draft = m.ReplyDraft(**values)
        db_session.add(draft)
        db_session.commit()
        return draft

    def test_a_pending_draft_is_listed_with_a_link_to_the_conversation(
            self, client, db_session, test_user, lead):
        draft = self._draft(db_session, test_user, lead)
        (item,) = _of(_get(client), pending_items.REPLY_DRAFT)
        _assert_shape(item)
        assert item["id"] == f"reply_draft:{draft.id}"
        assert "Sara Khan" in item["title"]
        assert item["action_url"] == f"/inbox?lead={lead.id}"
        # Read before it is sent: a link, never a one-click approve.
        assert item["approve"] is None

    def test_a_decided_draft_is_not_listed(self, client, db_session, test_user, lead):
        self._draft(db_session, test_user, lead, status="discarded")
        assert _of(_get(client), pending_items.REPLY_DRAFT) == []

    def test_drafts_are_hidden_while_the_feature_is_off(self, client, db_session,
                                                        test_user, lead, monkeypatch):
        """The drafts routes answer 404 while the flag is off, so a link to
        one would lead nowhere."""
        self._draft(db_session, test_user, lead)
        monkeypatch.setattr(reply_copilot, "enabled", lambda session: False)
        assert _of(_get(client), pending_items.REPLY_DRAFT) == []


class TestSequenceApproval:
    def test_a_sequence_awaiting_a_manager_is_listed(self, client, db_session,
                                                     email_sequence):
        email_sequence.status = m.SequenceStatus.PENDING_APPROVAL
        email_sequence.approval_requested_at = datetime(2026, 9, 1, 9, 0,
                                                        tzinfo=timezone.utc)
        db_session.commit()
        (item,) = _of(_get(client), pending_items.SEQUENCE_APPROVAL)
        _assert_shape(item)
        assert item["id"] == f"sequence_approval:{email_sequence.id}"
        assert "Intro sequence" in item["title"]
        assert item["action_url"] == "/team"
        assert item["created_at"].startswith("2026-09-01T09:00:00")
        # Approving a launch can need a lawful-basis confirmation: link only.
        assert item["approve"] is None

    def test_an_active_sequence_is_not_listed(self, client, email_sequence):
        assert _of(_get(client), pending_items.SEQUENCE_APPROVAL) == []


class TestSendApproval:
    @pytest.fixture(autouse=True)
    def approval_on(self, monkeypatch):
        monkeypatch.setattr(dsa, "enabled", _REAL_ENABLED)

    def _due(self, db_session, sequence, lead, channel=m.ChannelType.EMAIL):
        db_session.add(m.SequenceEnrollment(sequence_id=sequence.id, lead_id=lead.id))
        return _message(db_session, sequence, lead, channel=channel,
                        scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=5))

    def test_an_undecided_channel_with_mail_waiting_is_listed_and_approvable(
            self, client, db_session, email_sequence, lead):
        self._due(db_session, email_sequence, lead)
        payload = _get(client)
        (item,) = _of(payload, pending_items.SEND_APPROVAL)
        _assert_shape(item)
        today = dsa.state(db_session, lead.strategy.product.user_id)["date"]
        assert item["id"] == f"send_approval:{today}:email"
        assert "Email" in item["title"]
        assert "1 " in item["detail"]
        assert item["action_url"] == "/send-approval"
        assert item["approve"] == {"method": "POST", "path": "/send-approval/approve",
                                   "body": {"channels": ["email"]}}

    def test_the_descriptor_is_the_existing_route_and_clears_the_item(
            self, client, db_session, email_sequence, lead):
        self._due(db_session, email_sequence, lead)
        (item,) = _of(_get(client), pending_items.SEND_APPROVAL)
        approve = item["approve"]
        resp = client.request(approve["method"], approve["path"], json=approve["body"])
        assert resp.status_code == 200, resp.text
        assert resp.json()["approved_channels"] == ["email"]
        assert _of(_get(client), pending_items.SEND_APPROVAL) == []

    def test_linkedin_is_a_link_because_it_needs_the_risk_acknowledgement(
            self, client, db_session, email_sequence, lead):
        self._due(db_session, email_sequence, lead, channel=m.ChannelType.LINKEDIN)
        (item,) = _of(_get(client), pending_items.SEND_APPROVAL)
        assert item["id"].endswith(":linkedin")
        assert item["approve"] is None
        assert item["action_url"] == "/send-approval"

    def test_a_channel_with_nothing_due_today_is_not_listed(self, client, db_session,
                                                            email_sequence, lead):
        assert _of(_get(client), pending_items.SEND_APPROVAL) == []

    def test_a_declined_day_is_a_decision_and_is_not_listed(
            self, client, db_session, test_user, email_sequence, lead):
        self._due(db_session, email_sequence, lead)
        dsa.decline(db_session, test_user.id, actor_id=test_user.id)
        assert _of(_get(client), pending_items.SEND_APPROVAL) == []

    def test_nothing_is_listed_while_the_gate_is_off(self, client, db_session,
                                                     email_sequence, lead, monkeypatch):
        self._due(db_session, email_sequence, lead)
        monkeypatch.setattr(dsa, "enabled", lambda db: False)
        assert _of(_get(client), pending_items.SEND_APPROVAL) == []


class TestInboxReplyAndLinkedInTask:
    """The two categories the tab already had, now keyed like the rest."""

    def test_an_unhandled_reply_is_listed(self, client, db_session, lead):
        reply = _reply(db_session, lead)
        (item,) = _of(_get(client), pending_items.INBOX_REPLY)
        _assert_shape(item)
        assert item["id"] == f"inbox_reply:{reply.id}"
        assert item["action_url"] == f"/inbox?lead={lead.id}"
        assert item["approve"] is None

    def test_a_pending_linkedin_task_is_listed(self, client, db_session, test_user):
        task = m.LinkedInTask(user_id=test_user.id, source="network", kind="message",
                              profile_url="https://www.linkedin.com/in/example",
                              profile_key="example", text="Hello there", status="pending")
        db_session.add(task)
        db_session.commit()
        (item,) = _of(_get(client), pending_items.LINKEDIN_TASK)
        _assert_shape(item)
        assert item["id"] == f"linkedin_task:{task.id}"
        assert item["action_url"] == "/network"
        assert item["approve"] is None


# --------------------------------------------------------------------------
# Tenant isolation (R-C4)
# --------------------------------------------------------------------------


def test_another_accounts_rows_never_appear(client, db_session, test_user,
                                            email_sequence, lead, monkeypatch):
    """One row of EVERY category under the signed-in account; a second
    account then sees none of them, and the first still sees all of them."""
    monkeypatch.setattr(reply_copilot, "enabled", lambda session: True)
    monkeypatch.setattr(dsa, "enabled", _REAL_ENABLED)

    held = _message(db_session, email_sequence, lead,
                    status=m.MessageStatus.AWAITING_REVIEW)
    _review(db_session, test_user, held, lead)
    _message(db_session, email_sequence, lead, step_no=2,
             error=f"{generated_copy_guard.RESEARCH_ERROR_PREFIX}claims research")
    reply = _reply(db_session, lead)
    db_session.add(m.ReplyDraft(user_id=test_user.id, reply_id=reply.id, lead_id=lead.id,
                                channel="email", intent="question", status="pending",
                                draft_body="draft"))
    db_session.add(m.LinkedInTask(user_id=test_user.id, source="network", kind="message",
                                  profile_url="https://www.linkedin.com/in/example",
                                  profile_key="example", text="Hello", status="pending"))
    waiting = m.Sequence(strategy_id=email_sequence.strategy_id,
                         channel=m.ChannelType.EMAIL, name="Awaiting manager",
                         status=m.SequenceStatus.PENDING_APPROVAL)
    db_session.add(waiting)
    db_session.add(m.SequenceEnrollment(sequence_id=email_sequence.id, lead_id=lead.id))
    db_session.commit()
    _message(db_session, email_sequence, lead, step_no=3,
             scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=5))

    mine = _get(client)
    assert {item["category"] for item in mine["items"]} == set(pending_items.CATEGORIES)

    other = m.User(email="other@leadpilot.dev", email_verified=True)
    db_session.add(other)
    db_session.commit()
    resp = client.get("/pending", headers=auth_headers(other))
    assert resp.status_code == 200, resp.text
    theirs = resp.json()
    assert theirs["items"] == []
    assert theirs["summary"]["total"] == 0

    # ...and the service itself, with no HTTP layer in between.
    assert pending_items.collect(db_session, other.id)["items"] == []
    assert len(pending_items.collect(db_session, test_user.id)["items"]) == len(mine["items"])


def test_a_review_row_attributed_to_another_account_is_not_shown_to_the_lead_owner(
        client, db_session, test_user, email_sequence, lead):
    """The owner column on the row decides, exactly as GET /send-reviews does:
    the approve route would answer 404 for it, so the tab must not offer it."""
    other = m.User(email="other@leadpilot.dev", email_verified=True)
    db_session.add(other)
    db_session.commit()
    message = _message(db_session, email_sequence, lead,
                       status=m.MessageStatus.AWAITING_REVIEW)
    _review(db_session, other, message, lead)
    assert _of(_get(client), pending_items.SEND_REVIEW) == []


# --------------------------------------------------------------------------
# Counts are totals, not page sizes (M-97)
# --------------------------------------------------------------------------


def test_the_count_is_the_total_even_when_the_list_is_capped(
        client, db_session, test_user, email_sequence, lead, monkeypatch):
    monkeypatch.setattr(pending_items, "MAX_ITEMS_PER_CATEGORY", 2)
    for step_no in (1, 2, 3):
        _message(db_session, email_sequence, lead, step_no=step_no,
                 error=f"{generated_copy_guard.ATTACHMENT_ERROR_PREFIX}claim")
    payload = _get(client)
    assert len(_of(payload, pending_items.COPY_GUARD_HOLD)) == 2
    assert payload["summary"]["by_category"][pending_items.COPY_GUARD_HOLD] == 3
    assert payload["summary"]["total"] == 3
