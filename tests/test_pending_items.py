"""The "Needs approval" tab -- GET /pending (docs/features/needs-approval-tab.md).

The properties that matter:
  * every category is built from its real model and can be read back with a
    stable id, a category from ONE fixed set, and a page to handle it on,
  * an item carries an `approve` descriptor only where an EXISTING approve
    route applies, and that descriptor works when called unchanged,
  * a copy-guard hold is shown with its reason and is never approvable,
  * another account's rows never appear (R-C4),
  * an account with nothing waiting gets an empty list, not placeholders,
  * holds a person must clear (flagged leads, guard-held and failed messages,
    a switched-off mailbox, a paused Autopilot) are listed as LINKS,
  * approving through a descriptor really RELEASES the message: the last
    section drives real messages through `send_message_impl`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from app.integrations.outreach_base import OutboundMessage
from app.services import (
    autopilot,
    bounce_shield,
    champion_tracker,
    generated_copy_guard,
    guardrails,
    pending_items,
    plan_holds,
    reply_copilot,
    send_holds,
    send_review,
    system_settings,
)
from app.services import daily_send_approval as dsa
from app.workers import outreach_tasks
from tests.conftest import NOW as SEND_NOW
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
        # /team opens on Members; the approvals are on their own tab.
        assert item["action_url"] == "/team?tab=approvals"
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
    _link_only_rows(db_session, test_user, email_sequence, lead)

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


# --------------------------------------------------------------------------
# Holds a person must clear -- listed as links, never approvable
# --------------------------------------------------------------------------


def _held(db_session, message, how) -> m.Message:
    """Hold `message` with the guard's OWN writer, so the stored status and
    prefix are the real ones (MEMORY M-74: never assume a stored spelling)."""
    how(message)
    db_session.commit()
    return message


def _bounce_shield(db_session):
    return lambda message: bounce_shield.block_message(
        db_session, message, bounce_shield.Decision(allowed=False, reason="not verified"))


def _link_only_rows(db_session, user, sequence, lead, *, flagged: int = 1,
                    step_no: int = 7) -> dict:
    """One row of each LINK-ONLY category for `user`. Returns the rows."""
    held = _held(db_session, _message(db_session, sequence, lead, step_no=step_no),
                 _bounce_shield(db_session))
    flagged_rows = [m.Lead(strategy_id=sequence.strategy_id, source="apollo",
                           external_id=f"FL-{user.id}-{i}", full_name=f"Flagged {i}",
                           company="Held Co", email=f"flagged{i}@example.com",
                           status=m.LeadStatus.FLAGGED) for i in range(flagged)]
    mailbox = m.CustomSmtpAccount(user_id=user.id, email_address=f"box-{user.id}@example.com",
                                  smtp_host="smtp.example.com", smtp_username="box",
                                  smtp_password_ciphertext="x", is_active=False)
    launch = m.AutopilotLaunch(strategy_id=sequence.strategy_id, enabled=True,
                               state=autopilot.PAUSED,
                               state_reason="The Autopilot confirmation text has changed.")
    db_session.add_all([*flagged_rows, mailbox, launch])
    db_session.commit()
    return {"held": held, "flagged": flagged_rows, "mailbox": mailbox, "launch": launch}


class TestFlaggedLeads:
    def test_flagged_leads_are_one_summary_item_per_strategy(self, client, db_session,
                                                             email_sequence, lead):
        for i in range(3):
            db_session.add(m.Lead(strategy_id=lead.strategy_id, source="apollo",
                                  external_id=f"F{i}", full_name=f"Flagged {i}",
                                  email=f"f{i}@example.com", status=m.LeadStatus.FLAGGED))
        db_session.commit()
        payload = _get(client)
        (item,) = _of(payload, pending_items.FLAGGED_LEAD)
        _assert_shape(item)
        assert item["id"] == f"flagged_lead:{lead.strategy_id}"
        assert item["count"] == 3
        assert "3 flagged leads" in item["title"]
        assert "SEO System X" in item["title"]
        assert item["action_url"] == f"/leads?strategy={lead.strategy_id}&status=flagged"
        # A person decides lead by lead: a link, never a one-click approve.
        assert item["approve"] is None
        # One ITEM (the strategy), not three.
        assert payload["summary"]["by_category"][pending_items.FLAGGED_LEAD] == 1

    def test_a_verified_lead_is_not_listed(self, client, lead):
        assert _of(_get(client), pending_items.FLAGGED_LEAD) == []


class TestHeldMessages:
    def _one(self, client) -> dict:
        (item,) = _of(_get(client), pending_items.HELD_MESSAGE)
        _assert_shape(item)
        assert item["approve"] is None
        return item

    @pytest.mark.parametrize("kind, label, writer", [
        ("bounce_shield", "Bounce Shield",
         lambda db: _bounce_shield(db)),
        ("champion_tracker", "Champion Tracker",
         lambda db: lambda message: champion_tracker.hold_message(message, "role is stale")),
        ("plan_limit", "Plan limit",
         lambda db: lambda message: plan_holds.hold_message(message, "no LinkedIn on this plan")),
    ])
    def test_a_guard_hold_is_grouped_by_reason_with_its_label(
            self, client, db_session, email_sequence, lead, kind, label, writer):
        for step_no in (1, 2):
            _held(db_session, _message(db_session, email_sequence, lead, step_no=step_no),
                  writer(db_session))
        item = self._one(client)
        assert item["id"] == f"held_message:{lead.strategy_id}:{kind}"
        assert item["kind"] == kind
        assert item["reason_label"] == label
        assert label in item["title"]
        assert item["count"] == 2
        assert BODY not in str(item)

    def test_the_label_is_the_one_the_hold_badge_shows(self, db_session, email_sequence, lead):
        """Built on send_holds: a hold kind added there cannot be missed here."""
        assert {prefix for prefix, *_ in pending_items.HELD_FAILED_PREFIXES} >= set(
            send_holds.HOLD_PREFIXES)

    def test_a_hold_on_one_lead_links_to_that_lead(self, client, db_session,
                                                   email_sequence, lead):
        _held(db_session, _message(db_session, email_sequence, lead),
              _bounce_shield(db_session))
        assert self._one(client)["action_url"] == f"/leads/detail?id={lead.id}"

    def test_a_whatsapp_message_that_needs_a_template_is_listed(
            self, client, db_session, email_sequence, lead):
        _message(db_session, email_sequence, lead, channel=m.ChannelType.WHATSAPP,
                 status=m.MessageStatus.NEEDS_TEMPLATE,
                 error="ComplianceError: the 24h window is closed")
        item = self._one(client)
        assert item["kind"] == "needs_template"
        assert item["action_url"] == f"/campaigns?strategy={lead.strategy_id}&tab=templates"

    def test_an_ordinary_failure_and_a_copy_guard_hold_are_not_held_messages(
            self, client, db_session, email_sequence, lead):
        """A copy-guard hold has its own category; it is never listed twice."""
        _message(db_session, email_sequence, lead, status=m.MessageStatus.FAILED,
                 error="SMTPServerDisconnected: connection lost")
        _message(db_session, email_sequence, lead, step_no=2,
                 error=f"{generated_copy_guard.ATTACHMENT_ERROR_PREFIX}claim")
        payload = _get(client)
        assert _of(payload, pending_items.HELD_MESSAGE) == []
        assert len(_of(payload, pending_items.COPY_GUARD_HOLD)) == 1

    def test_a_released_hold_is_not_listed(self, client, db_session, email_sequence, lead):
        _held(db_session, _message(db_session, email_sequence, lead),
              _bounce_shield(db_session))
        send_holds.release(db_session, lead.id, send_holds.BOUNCE_SHIELD_PREFIX)
        assert _of(_get(client), pending_items.HELD_MESSAGE) == []


class TestMailboxInactive:
    def _box(self, db_session, user, **kwargs) -> m.CustomSmtpAccount:
        box = m.CustomSmtpAccount(user_id=user.id, email_address="out@example.com",
                                  smtp_host="smtp.example.com", smtp_username="out",
                                  smtp_password_ciphertext="x", **kwargs)
        db_session.add(box)
        db_session.commit()
        return box

    def test_a_switched_off_mailbox_is_listed_with_a_link_to_its_settings(
            self, client, db_session, test_user):
        box = self._box(db_session, test_user, is_active=False)
        (item,) = _of(_get(client), pending_items.MAILBOX_INACTIVE)
        _assert_shape(item)
        assert item["id"] == f"mailbox_inactive:{box.id}"
        assert "out@example.com" in item["title"]
        assert item["action_url"] == "/settings?tab=integrations"
        assert item["approve"] is None
        # The credentials are never part of an item.
        assert "smtp.example.com" not in str(item) and "ciphertext" not in str(item)

    def test_an_active_mailbox_is_not_listed(self, client, db_session, test_user):
        self._box(db_session, test_user, is_active=True)
        assert _of(_get(client), pending_items.MAILBOX_INACTIVE) == []


class TestAutopilotHold:
    def _launch(self, db_session, strategy_id, **kwargs) -> m.AutopilotLaunch:
        row = m.AutopilotLaunch(strategy_id=strategy_id, **kwargs)
        db_session.add(row)
        db_session.commit()
        return row

    def test_a_paused_autopilot_is_listed_with_its_reason(self, client, db_session, lead):
        self._launch(db_session, lead.strategy_id, enabled=True, state=autopilot.PAUSED,
                     state_reason="The Autopilot confirmation text has changed.")
        (item,) = _of(_get(client), pending_items.AUTOPILOT_HOLD)
        _assert_shape(item)
        assert item["id"] == f"autopilot_hold:{lead.strategy_id}"
        assert "confirmation text has changed" in item["detail"]
        assert item["action_url"] == f"/strategies/detail?id={lead.strategy_id}"
        assert item["approve"] is None

    def test_a_message_waiting_for_channel_confirmation_is_listed(
            self, client, db_session, email_sequence, lead):
        """The hold text is the one autopilot.send_hold itself writes."""
        self._launch(db_session, lead.strategy_id, enabled=True, state=autopilot.LAUNCHED,
                     channel_mode="email",
                     sequences_json={"linkedin": str(email_sequence.id)})
        message = _message(db_session, email_sequence, lead, channel=m.ChannelType.LINKEDIN)
        until, error = autopilot.send_hold(db_session, message,
                                           db_session.get(m.Strategy, lead.strategy_id))
        message.scheduled_at, message.error = until, error
        db_session.commit()

        (item,) = _of(_get(client), pending_items.AUTOPILOT_HOLD)
        assert item["id"] == f"autopilot_hold:{lead.strategy_id}"
        assert item["count"] == 1
        assert "confirm" in item["detail"].lower()

    def test_a_running_or_switched_off_autopilot_is_not_listed(self, client, db_session, lead):
        self._launch(db_session, lead.strategy_id, enabled=False, state=autopilot.PAUSED)
        assert _of(_get(client), pending_items.AUTOPILOT_HOLD) == []


# --------------------------------------------------------------------------
# A send-review card shows what is being approved
# --------------------------------------------------------------------------


def test_a_send_review_item_carries_the_subject_and_an_excerpt_of_the_body(
        client, db_session, test_user, email_sequence, lead):
    long_body = "Hi Sara, " + "the reviewer reads these words before approving. " * 20
    message = _message(db_session, email_sequence, lead, body=long_body,
                       status=m.MessageStatus.AWAITING_REVIEW)
    _review(db_session, test_user, message, lead)
    (item,) = _of(_get(client), pending_items.SEND_REVIEW)
    assert item["subject"] == "Quick question"
    assert item["body_excerpt"].startswith("Hi Sara, the reviewer reads these words")
    assert len(item["body_excerpt"]) <= pending_items.BODY_EXCERPT_CHARS
    # Truncated, and it says so: the full copy is on the review page.
    assert item["body_truncated"] is True


def test_a_reviewers_edit_is_what_the_card_shows(client, db_session, test_user,
                                                 email_sequence, lead):
    """The words that would send, exactly as send_review.review_out reports."""
    message = _message(db_session, email_sequence, lead,
                       status=m.MessageStatus.AWAITING_REVIEW)
    review = _review(db_session, test_user, message, lead)
    review.edited_subject, review.edited_body = "Edited subject", "Edited body."
    db_session.commit()
    (item,) = _of(_get(client), pending_items.SEND_REVIEW)
    assert (item["subject"], item["body_excerpt"]) == ("Edited subject", "Edited body.")
    assert item["body_truncated"] is False


# --------------------------------------------------------------------------
# The inline Approve is offered only to a caller the route would accept
# --------------------------------------------------------------------------


class TestWhoMayApproveInline:
    @pytest.fixture(autouse=True)
    def approval_on(self, monkeypatch):
        monkeypatch.setattr(dsa, "enabled", _REAL_ENABLED)

    def _member(self, db_session, owner, role) -> dict:
        from app.services import workspaces

        ws = workspaces.personal_workspace(db_session, owner)
        member = m.User(email=f"{role}@leadpilot.dev", email_verified=True)
        db_session.add(member)
        db_session.flush()
        db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=member.id, role=role))
        db_session.commit()
        return {**auth_headers(member), "X-Workspace-Id": str(ws.id)}

    def _both(self, client, db_session, test_user, email_sequence, lead, role):
        db_session.add(m.SequenceEnrollment(sequence_id=email_sequence.id, lead_id=lead.id))
        _message(db_session, email_sequence, lead,
                 scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=5))
        held = _message(db_session, email_sequence, lead, step_no=2,
                        status=m.MessageStatus.AWAITING_REVIEW)
        _review(db_session, test_user, held, lead)
        headers = self._member(db_session, test_user, role)
        resp = client.get("/pending", headers=headers)
        assert resp.status_code == 200, resp.text
        payload = resp.json()
        (daily,) = _of(payload, pending_items.SEND_APPROVAL)
        (review,) = _of(payload, pending_items.SEND_REVIEW)
        return headers, daily, review

    def test_an_sdr_gets_a_link_for_todays_sending_not_a_button_that_403s(
            self, client, db_session, test_user, email_sequence, lead):
        headers, daily, review = self._both(client, db_session, test_user,
                                            email_sequence, lead, "sdr")
        assert daily["approve"] is None
        assert "owner or manager" in daily["approve_blocked"]
        assert daily["action_url"] == "/send-approval"
        # The premise, against the real route: it does refuse this caller.
        assert client.post("/send-approval/approve", json={"channels": ["email"]},
                           headers=headers).status_code == 403
        # A send review is different: its route accepts an SDR.
        assert review["approve"] is not None
        assert client.post(review["approve"]["path"], json={},
                           headers=headers).status_code == 200

    def test_a_viewer_gets_no_inline_approve_at_all(
            self, client, db_session, test_user, email_sequence, lead):
        headers, daily, review = self._both(client, db_session, test_user,
                                            email_sequence, lead, "viewer")
        assert daily["approve"] is None and review["approve"] is None
        assert review["approve_blocked"]
        assert client.post(f"/send-reviews/{review['review_id']}/approve", json={},
                           headers=headers).status_code == 403

    def test_a_manager_keeps_the_inline_approve(
            self, client, db_session, test_user, email_sequence, lead):
        _headers, daily, review = self._both(client, db_session, test_user,
                                             email_sequence, lead, "manager")
        assert daily["approve"] is not None and review["approve"] is not None
        assert daily.get("approve_blocked") is None


# --------------------------------------------------------------------------
# RELEASE, not shape: real messages through the real send path
# --------------------------------------------------------------------------


def _render(subject, body):
    """Stand-in renderer (the model call), keyword-tolerant like the real one."""
    def _inner(session, strategy, lead, sequence, message, **_kwargs):
        message.subject, message.body = subject, body
        return OutboundMessage(message_id=str(message.id), lead_id=str(lead.id),
                               to_address=lead.email, subject=subject, body=body)
    return _inner


def _step_one(db_session, lead) -> m.Message:
    return db_session.execute(
        select(m.Message).where(m.Message.lead_id == lead.id)).scalar_one()


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _call(client, item) -> dict:
    """Approve exactly as the page does: the descriptor, unchanged."""
    approve = item["approve"]
    resp = client.request(approve["method"], approve["path"], json=approve["body"])
    assert resp.status_code == 200, resp.text
    return resp.json()


class TestApprovingReallyReleases:
    @pytest.fixture()
    def wired(self, monkeypatch, fake_channel):
        monkeypatch.setattr(outreach_tasks, "_get_channel", lambda s, a: fake_channel)
        return fake_channel

    def test_daily_approval_missing_then_approved_from_the_tab(
            self, client, db_session, enrolled, verified_leads, wired, monkeypatch):
        monkeypatch.setattr(dsa, "enabled", _REAL_ENABLED)
        for row in verified_leads:
            row.title = "Operations Manager"
        db_session.commit()
        message = _step_one(db_session, verified_leads[0])

        # The send path holds it: nobody approved automatic sending.
        assert outreach_tasks.send_message_impl(
            db_session, message.id, now=SEND_NOW) == dsa.SEND_RESULT_AWAITING
        db_session.refresh(message)
        assert message.status is m.MessageStatus.SCHEDULED
        assert message.error.startswith(dsa.ERROR_PREFIX)
        parked_until = _utc(message.scheduled_at)
        assert wired.sent == []

        (item,) = _of(_get(client), pending_items.SEND_APPROVAL)
        assert item["channel"] == "email"
        before = datetime.now(timezone.utc)
        out = _call(client, item)
        after = datetime.now(timezone.utc)
        assert out["released"] >= 1

        db_session.refresh(message)
        # Released: its hold is gone and it is due NOW, not at the parked time.
        assert message.status is m.MessageStatus.SCHEDULED
        assert message.error is None
        assert before <= _utc(message.scheduled_at) <= after
        assert _utc(message.scheduled_at) != parked_until
        assert _of(_get(client), pending_items.SEND_APPROVAL) == []
        # ...and the send path now lets it through (today's approval is in force).
        assert outreach_tasks.send_message_impl(db_session, message.id, now=SEND_NOW) == "sent"
        assert len(wired.sent) == 1

    def test_a_held_message_is_listed_even_when_nothing_else_is_queued(
            self, client, db_session, enrolled, verified_leads, wired, monkeypatch):
        """The item must not be narrower than the hold. A message the gate has
        ALREADY parked stays parked -- and approval would release it -- after
        its enrollment is paused or its campaign stops, though
        daily_send_approval.queued_counts no longer counts it."""
        monkeypatch.setattr(dsa, "enabled", _REAL_ENABLED)
        message = _step_one(db_session, verified_leads[0])
        assert outreach_tasks.send_message_impl(
            db_session, message.id, now=SEND_NOW) == dsa.SEND_RESULT_AWAITING
        for enrollment in db_session.query(m.SequenceEnrollment).all():
            enrollment.status = m.EnrollmentStatus.PAUSED
        db_session.commit()
        assert dsa.queued_counts(db_session, enrolled.strategy.product.user_id)["email"] == 0

        (item,) = _of(_get(client), pending_items.SEND_APPROVAL)
        assert item["queued"] == 1
        _call(client, item)
        db_session.refresh(message)
        assert message.error is None
        assert _of(_get(client), pending_items.SEND_APPROVAL) == []

    def test_a_send_review_approved_from_the_tab_returns_to_the_queue(
            self, client, db_session, enrolled, verified_leads, gmail_account, wired,
            monkeypatch):
        monkeypatch.setattr(send_review, "enabled", lambda db, code=None: True)
        for row in verified_leads:
            row.title = "CEO"                      # the VIP trigger
        db_session.commit()
        message = _step_one(db_session, verified_leads[0])

        assert outreach_tasks.send_message_impl(
            db_session, message.id, now=SEND_NOW) == "held_for_review"
        db_session.refresh(message)
        assert message.status is m.MessageStatus.AWAITING_REVIEW
        assert wired.sent == []

        (item,) = _of(_get(client), pending_items.SEND_REVIEW)
        # The card shows the words the send path actually rendered and held.
        assert item["subject"] == message.subject
        assert item["body_excerpt"] and item["body_excerpt"][:40] in " ".join(
            message.body.split())
        before = datetime.now(timezone.utc)
        assert _call(client, item)["status"] == "approved"
        after = datetime.now(timezone.utc)

        db_session.refresh(message)
        assert message.status is m.MessageStatus.SCHEDULED
        assert before <= _utc(message.scheduled_at) <= after
        assert message.error is None
        assert _of(_get(client), pending_items.SEND_REVIEW) == []
        assert outreach_tasks.send_message_impl(db_session, message.id, now=SEND_NOW) == "sent"
        assert len(wired.sent) == 1

    @pytest.mark.parametrize("body, result, prefix", [
        ("The audit and screenshot are attached.", "held_copy_claims_attachment",
         generated_copy_guard.ATTACHMENT_ERROR_PREFIX),
        ("I searched that moment for your service area and kept the screenshots.",
         "held_copy_claims_research", generated_copy_guard.RESEARCH_ERROR_PREFIX),
    ])
    def test_a_hold_placed_by_the_real_copy_guard_is_listed_and_not_approvable(
            self, client, db_session, enrolled, verified_leads, fake_channel, monkeypatch,
            body, result, prefix):
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Your 9 p.m. results", body))
        message = _step_one(db_session, verified_leads[0])
        assert outreach_tasks.send_message_impl(
            db_session, message.id, channel=fake_channel, now=SEND_NOW) == result
        db_session.refresh(message)
        assert message.error.startswith(prefix)

        payload = _get(client)
        (item,) = _of(payload, pending_items.COPY_GUARD_HOLD)
        assert item["id"] == f"copy_guard_hold:{message.id}"
        assert item["approve"] is None
        assert _of(payload, pending_items.HELD_MESSAGE) == []
        assert fake_channel.sent == []

    def test_a_refusal_written_instead_of_an_email_is_a_held_message(
            self, client, db_session, enrolled, verified_leads, fake_channel, monkeypatch):
        """Failed by the real guard, so the stored text is the real one."""
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("HOLD - DO NOT SEND", "I can't write this email."))
        message = _step_one(db_session, verified_leads[0])
        assert outreach_tasks.send_message_impl(
            db_session, message.id, channel=fake_channel,
            now=SEND_NOW) == "blocked_copy_not_an_email"
        payload = _get(client)
        (item,) = _of(payload, pending_items.HELD_MESSAGE)
        assert item["kind"] == "not_an_email"
        assert item["approve"] is None
        assert item["action_url"] == f"/leads/detail?id={verified_leads[0].id}"
        assert _of(payload, pending_items.COPY_GUARD_HOLD) == []

    def test_a_forbidden_phrase_failure_is_a_held_message(
            self, client, db_session, test_user, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        system_settings.set(db_session, "guardrails_enabled", True)
        guardrails.add_library_entry(db_session, test_user.id, "forbidden_phrase",
                                     "guaranteed results",
                                     product_id=verified_strategy.product_id)
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Hi", "We deliver guaranteed results."))
        message = _step_one(db_session, verified_leads[0])
        assert outreach_tasks.send_message_impl(
            db_session, message.id, channel=fake_channel,
            now=SEND_NOW) == "blocked_forbidden_phrase"
        (item,) = _of(_get(client), pending_items.HELD_MESSAGE)
        assert item["kind"] == "forbidden_phrase"
        assert item["approve"] is None


# --------------------------------------------------------------------------
# Two POPULATED accounts: each sees only its own rows, in every category
# --------------------------------------------------------------------------


def _account(db_session, user, name: str, *, flagged: int) -> dict:
    """A product, a campaign and one row of EVERY category for `user`."""
    product = m.Product(user=user, name=name, description="d", type=m.ProductType.SKILL)
    db_session.add(product)
    db_session.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                          status=m.StrategyStatus.VERIFIED)
    db_session.add(strategy)
    db_session.flush()
    sequence = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL,
                          name=f"{name} sequence", status=m.SequenceStatus.ACTIVE)
    waiting = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL,
                         name=f"{name} awaiting manager",
                         status=m.SequenceStatus.PENDING_APPROVAL)
    lead = m.Lead(strategy_id=strategy.id, source="apollo", external_id=f"ISO-{name}",
                  full_name=f"{name} Prospect", title="Operations Manager",
                  company=f"{name} Co", email=f"prospect@{name.lower()}.example.com",
                  status=m.LeadStatus.VERIFIED)
    db_session.add_all([sequence, waiting, lead])
    db_session.commit()

    reviewed = _message(db_session, sequence, lead, status=m.MessageStatus.AWAITING_REVIEW,
                        subject=f"{name} subject")
    review = _review(db_session, user, reviewed, lead)
    guarded = _message(db_session, sequence, lead, step_no=2,
                       error=f"{generated_copy_guard.RESEARCH_ERROR_PREFIX}claims research")
    reply = _reply(db_session, lead)
    draft = m.ReplyDraft(user_id=user.id, reply_id=reply.id, lead_id=lead.id, channel="email",
                         intent="question", status="pending", draft_body="draft")
    task = m.LinkedInTask(user_id=user.id, source="network", kind="message",
                          profile_url=f"https://www.linkedin.com/in/{name.lower()}",
                          profile_key=name.lower(), text=f"{name} hello", status="pending")
    db_session.add_all([draft, task,
                        m.SequenceEnrollment(sequence_id=sequence.id, lead_id=lead.id)])
    db_session.commit()
    due = _message(db_session, sequence, lead, step_no=3,
                   scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=5))
    extra = _link_only_rows(db_session, user, sequence, lead, flagged=flagged)
    rows = [user, product, strategy, sequence, waiting, lead, reviewed, review, guarded,
            reply, draft, task, due, extra["held"], extra["mailbox"], *extra["flagged"]]
    return {"ids": {str(row.id) for row in rows}, "strategy": strategy, "flagged": flagged,
            "name": name}


def test_two_populated_accounts_each_see_only_their_own_rows(client, db_session, test_user,
                                                             monkeypatch):
    monkeypatch.setattr(reply_copilot, "enabled", lambda session: True)
    monkeypatch.setattr(dsa, "enabled", _REAL_ENABLED)
    other = m.User(email="other@leadpilot.dev", email_verified=True)
    db_session.add(other)
    db_session.commit()
    mine = _account(db_session, test_user, "Alpha", flagged=1)
    theirs = _account(db_session, other, "Beta", flagged=2)
    assert not mine["ids"] & theirs["ids"]

    seen = {}
    for user, own, foreign in ((test_user, mine, theirs), (other, theirs, mine)):
        resp = client.get("/pending", headers=auth_headers(user))
        assert resp.status_code == 200, resp.text
        payload = seen[own["name"]] = resp.json()
        # EVERY category is populated for this account...
        assert {item["category"] for item in payload["items"]} == set(pending_items.CATEGORIES)
        # ...with exactly its own one item each: a leak from the other account
        # would make a count 2 (or add a second strategy's summary item).
        assert payload["summary"]["by_category"] == {c: 1 for c in pending_items.CATEGORIES}
        assert payload["summary"]["total"] == len(pending_items.CATEGORIES)
        assert len(payload["items"]) == len(pending_items.CATEGORIES)
        text = str(payload)
        assert not [value for value in foreign["ids"] if value in text]
        assert foreign["name"] not in text
        # The summary items count this account's rows only.
        (flagged,) = _of(payload, pending_items.FLAGGED_LEAD)
        assert flagged["count"] == own["flagged"]
        assert flagged["id"] == f"flagged_lead:{own['strategy'].id}"
        (held,) = _of(payload, pending_items.HELD_MESSAGE)
        assert held["count"] == 1
        (daily,) = _of(payload, pending_items.SEND_APPROVAL)
        assert daily["queued"] == 2          # the due step and the copy-guard hold
        # The service, with no HTTP layer in between, agrees.
        assert pending_items.collect(db_session, user.id)["summary"] == payload["summary"]
    assert seen["Alpha"]["items"] != seen["Beta"]["items"]


def test_a_personal_api_key_is_never_offered_the_daily_approval():
    """app/api/send_approval.py _require_person: a key is not a person."""
    daily = {"method": "POST", "path": pending_items.SEND_APPROVAL_APPROVE_PATH, "body": {}}
    assert pending_items.approve_refusal(daily, "owner", is_person=False) == (
        pending_items.APPROVE_NEEDS_PERSON)
    assert pending_items.approve_refusal(daily, "owner", is_person=True) is None
