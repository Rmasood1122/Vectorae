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
    an account with no active SMTP mailbox, a paused Autopilot) are listed as
    LINKS,
  * approving through a descriptor really RELEASES the message: the last
    section drives real messages through `send_message_impl`.

WHICH STATES COME FROM THE REAL WRITER, AND WHICH ARE HAND-WRITTEN ROWS.
Produced by the code that writes them in production: the three guard holds
(bounce_shield.block_message, champion_tracker.hold_message,
plan_holds.hold_message), the Autopilot channel hold (autopilot.send_hold),
and -- in TestApprovingReallyReleases, through send_message_impl -- the daily
approval hold, the send review, the three copy-guard holds (attachment,
research, placeholder sign-off), the refusal and the forbidden phrase; and, in
TestNoSendingAccount, the no-sender and daily-limit deferrals. HAND-WRITTEN
rows, with the stored spelling copied from the
writer rather than produced by it: a NEEDS_TEMPLATE message, an Autopilot row
at PAUSED, every custom SMTP mailbox, the copy-guard / refusal / forbidden-
phrase / `autopilot: held -- ` / daily-approval messages built with `_message`
outside TestApprovingReallyReleases, and every flagged lead, reply, draft,
LinkedIn task and pending sequence.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event, select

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
        (generated_copy_guard.SIGNOFF_ERROR_PREFIX, "placeholder"),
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
    prefix are the real ones (MEMORY M-74: never assume a stored spelling).
    Only the three guard holds have a writer callable from here; see the
    module docstring for the states that are hand-written rows instead."""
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
    # Hand-written: the account's ONLY mailbox, inactive.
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
    """Requirement changed (second verification, MAJOR 1): one item per
    switched-off mailbox was wrong -- DELETE /smtp-accounts/{id} is a soft
    delete to is_active False and the row does not say which it was. Now: at
    most ONE item, only when the account has mailbox rows and none of them is
    active. (The settings page has since learned to list switched-off
    mailboxes; see the test on the item's text below.)"""

    def _box(self, db_session, user, address="out@example.com", **kwargs) -> m.CustomSmtpAccount:
        box = m.CustomSmtpAccount(user_id=user.id, email_address=address,
                                  smtp_host="smtp.example.com", smtp_username="out",
                                  smtp_password_ciphertext="x", **kwargs)
        db_session.add(box)
        db_session.commit()
        return box

    def test_no_active_mailbox_is_one_item_with_a_count_and_no_address(
            self, client, db_session, test_user):
        self._box(db_session, test_user, is_active=False)
        self._box(db_session, test_user, "second@example.com", is_active=False)
        payload = _get(client)
        (item,) = _of(payload, pending_items.MAILBOX_INACTIVE)
        _assert_shape(item)
        assert item["id"] == "mailbox_inactive:none_active"
        assert item["count"] == 2
        assert "2 custom SMTP mailboxes" in item["detail"]
        assert item["action_url"] == "/settings?tab=integrations"
        assert item["approve"] is None
        assert payload["summary"]["by_category"][pending_items.MAILBOX_INACTIVE] == 1
        # No address, host, username or credential is part of the item.
        text = str(item)
        for secret in ("out@example.com", "second@example.com", "smtp.example.com",
                       "ciphertext"):
            assert secret not in text

    def test_the_item_points_at_the_settings_group_that_lists_switched_off_mailboxes(
            self, client, db_session, test_user):
        """Requirement changed (docs/features/inactive-mailboxes.md, 572f7e7):
        the settings card now reads GET /smtp-accounts?include_inactive=true
        and lists switched-off mailboxes under "Not sending", where one can be
        tested and switched back on. This test used to pin the opposite
        sentence ("not shown on the settings page"), true before that change.
        The premise, against the real route, then the text."""
        box = self._box(db_session, test_user, is_active=False)
        assert client.get("/smtp-accounts").json() == []          # the default, unchanged
        listed = client.get("/smtp-accounts?include_inactive=true").json()
        assert [(row["id"], row["is_active"]) for row in listed] == [(str(box.id), False)]
        (item,) = _of(_get(client), pending_items.MAILBOX_INACTIVE)
        assert "Settings > Integrations" in item["detail"]
        assert "Not sending" in item["detail"]
        assert "switched back on" in item["detail"]
        assert "not shown on the settings page" not in item["detail"]
        assert "through the API or the connector" not in item["detail"]

    def test_one_inactive_mailbox_beside_an_active_one_is_not_listed(
            self, client, db_session, test_user):
        """A mailbox removed on purpose looks exactly like this, and the
        account can still send."""
        self._box(db_session, test_user, is_active=False)
        self._box(db_session, test_user, "live@example.com", is_active=True)
        assert _of(_get(client), pending_items.MAILBOX_INACTIVE) == []

    def test_an_account_with_no_mailbox_rows_is_not_listed(self, client):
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
        ("Hi Sara,\n\nQuick question about your evening coverage.\n\nBest,\n[Your Name]",
         "held_copy_signoff_placeholder", generated_copy_guard.SIGNOFF_ERROR_PREFIX),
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

    def test_a_signoff_placeholder_hold_says_what_to_check(
            self, client, db_session, enrolled, verified_leads, fake_channel, monkeypatch):
        """Held by the REAL guard (generated_copy_guard.check_signoff, through
        send_message_impl). Its remedy is not only the brief: the sender name
        on the mailbox or the account is the usual cause."""
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound", _render(
            "Evening coverage", "Hi Sara,\n\nQuick question.\n\nBest,\n[Your Name]"))
        message = _step_one(db_session, verified_leads[0])
        assert outreach_tasks.send_message_impl(
            db_session, message.id, channel=fake_channel,
            now=SEND_NOW) == "held_copy_signoff_placeholder"
        (item,) = _of(_get(client), pending_items.COPY_GUARD_HOLD)
        assert item["id"] == f"copy_guard_hold:{message.id}"
        assert "placeholder" in item["reason_label"].lower()
        assert "sender name" in item["detail"]
        assert "mailbox" in item["detail"] and "step" in item["detail"]
        # The guard's prefix is machinery; the placeholder it found is the reason.
        assert generated_copy_guard.SIGNOFF_ERROR_PREFIX not in item["detail"]
        assert "[your name]" in item["detail"]
        assert item["approve"] is None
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
    later = datetime.now(timezone.utc) + timedelta(days=3)
    # Hand-written with the stored spelling of autopilot.send_hold: a message
    # waiting for channel confirmation. Not due today, so the daily forecast
    # does not count it.
    channel_hold = _message(
        db_session, sequence, lead, step_no=4, scheduled_at=later,
        error=f"{pending_items.AUTOPILOT_CHANNEL_HOLD}Autopilot runs on email only")
    # Parked by the daily gate, THEN its enrollment was paused: counted by
    # parked_outside_queue only (queued_counts leaves a paused enrollment out).
    paused_lead = m.Lead(strategy_id=strategy.id, source="apollo",
                         external_id=f"ISO-P-{name}", full_name=f"{name} Paused",
                         title="Operations Manager", company=f"{name} Co",
                         email=f"paused@{name.lower()}.example.com",
                         status=m.LeadStatus.VERIFIED)
    db_session.add(paused_lead)
    db_session.flush()
    db_session.add(m.SequenceEnrollment(sequence_id=sequence.id, lead_id=paused_lead.id,
                                        status=m.EnrollmentStatus.PAUSED))
    parked = _message(db_session, sequence, paused_lead, scheduled_at=later,
                      error=f"{dsa.ERROR_PREFIX}waiting for today's approval")
    rows = [user, product, strategy, sequence, waiting, lead, reviewed, review, guarded,
            reply, draft, task, due, extra["held"], extra["mailbox"], *extra["flagged"],
            channel_hold, paused_lead, parked]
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
        # The due step, the copy-guard hold, and this account's ONE message
        # parked before its enrollment was paused (parked_outside_queue): the
        # other account's parked message would make it 4.
        assert daily["queued"] == 3
        assert pending_items.parked_outside_queue(db_session, user.id) == {"email": 1}
        # One Autopilot item (its paused launch) holding this account's ONE
        # channel-held message: the other account's would make the count 2.
        (auto,) = _of(payload, pending_items.AUTOPILOT_HOLD)
        assert auto["count"] == 1
        assert auto["id"] == f"autopilot_hold:{own['strategy'].id}"
        # The service, with no HTTP layer in between, agrees.
        assert pending_items.collect(db_session, user.id)["summary"] == payload["summary"]
    assert seen["Alpha"]["items"] != seen["Beta"]["items"]


def test_a_personal_api_key_is_never_offered_the_daily_approval():
    """app/api/send_approval.py _require_person: a key is not a person."""
    daily = {"method": "POST", "path": pending_items.SEND_APPROVAL_APPROVE_PATH, "body": {}}
    assert pending_items.approve_refusal(daily, "owner", is_person=False) == (
        pending_items.APPROVE_NEEDS_PERSON)
    assert pending_items.approve_refusal(daily, "owner", is_person=True) is None


# --------------------------------------------------------------------------
# Terminal failures are bounded: nothing retries or cancels them
# --------------------------------------------------------------------------

#: The stored text of the two terminal FAILED writers, copied from
#: app/workers/outreach_tasks.py (hand-written rows; the real writer is
#: exercised in TestApprovingReallyReleases).
NOT_AN_EMAIL = f"{pending_items.NOT_AN_EMAIL_PREFIX} (operator note or refusal): hold"
FORBIDDEN = f"{pending_items.FORBIDDEN_PHRASE_PREFIX}guaranteed results"
T0 = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)


def _failed(db_session, sequence, lead, *, error=NOT_AN_EMAIL, age_days=1, **kwargs) -> m.Message:
    """A terminal failure whose every timestamp is PINNED (MEMORY M-69)."""
    at = T0 - timedelta(days=age_days)
    values = dict(status=m.MessageStatus.FAILED, error=error, created_at=at, updated_at=at)
    values.update(kwargs)
    return _message(db_session, sequence, lead, **values)


def _held_at_t0(db_session, user) -> list[dict]:
    return _of(pending_items.collect(db_session, user.id, T0), pending_items.HELD_MESSAGE)


class TestTerminalFailuresAreBounded:
    @pytest.mark.parametrize("error, kind", [(NOT_AN_EMAIL, "not_an_email"),
                                             (FORBIDDEN, "forbidden_phrase")])
    def test_a_failure_older_than_the_window_is_not_listed(
            self, db_session, test_user, email_sequence, lead, error, kind):
        days = pending_items.HELD_FAILURE_MAX_AGE_DAYS
        assert days == 14
        _failed(db_session, email_sequence, lead, error=error, age_days=days + 1)
        assert _held_at_t0(db_session, test_user) == []
        _failed(db_session, email_sequence, lead, error=error, age_days=days - 1, step_no=2)
        (item,) = _held_at_t0(db_session, test_user)
        assert (item["kind"], item["count"]) == (kind, 1)

    def test_an_old_whatsapp_needs_template_message_is_not_listed(
            self, db_session, test_user, email_sequence, lead):
        """Nothing retries a NEEDS_TEMPLATE message either."""
        old = T0 - timedelta(days=pending_items.HELD_FAILURE_MAX_AGE_DAYS + 1)
        _message(db_session, email_sequence, lead, channel=m.ChannelType.WHATSAPP,
                 status=m.MessageStatus.NEEDS_TEMPLATE, created_at=old, updated_at=old)
        assert _held_at_t0(db_session, test_user) == []

    def test_an_old_guard_hold_stays_listed_because_it_can_still_be_released(
            self, db_session, test_user, email_sequence, lead):
        """Bounce Shield, Champion Tracker and plan-limit holds have a
        releaser (send_holds.release), so they are pending however old."""
        message = _held(db_session, _message(db_session, email_sequence, lead),
                        _bounce_shield(db_session))
        message.created_at = message.updated_at = T0 - timedelta(days=90)
        db_session.commit()
        (item,) = _held_at_t0(db_session, test_user)
        assert item["kind"] == "bounce_shield"
        assert send_holds.release(db_session, lead.id, send_holds.BOUNCE_SHIELD_PREFIX) == 1

    @pytest.mark.parametrize("status", [m.MessageStatus.SCHEDULED, m.MessageStatus.SENT])
    def test_a_failure_with_a_later_step_scheduled_or_sent_is_not_listed(
            self, db_session, test_user, email_sequence, lead, status):
        _failed(db_session, email_sequence, lead, step_no=2)
        (item,) = _held_at_t0(db_session, test_user)
        assert item["count"] == 1
        _message(db_session, email_sequence, lead, step_no=3, status=status)
        assert _held_at_t0(db_session, test_user) == []

    def test_a_newer_message_for_the_same_step_supersedes_the_failure(
            self, db_session, test_user, email_sequence, lead):
        _failed(db_session, email_sequence, lead, step_no=2, age_days=3)
        _message(db_session, email_sequence, lead, step_no=2,
                 created_at=T0 - timedelta(days=2))
        assert _held_at_t0(db_session, test_user) == []

    def test_what_does_not_supersede_a_failure(self, db_session, test_user, email_sequence,
                                               lead, verified_strategy):
        """An EARLIER step, a later step that was cancelled, an older message
        for the same step, and another lead's later step all leave it listed."""
        _failed(db_session, email_sequence, lead, step_no=2, age_days=3)
        _message(db_session, email_sequence, lead, step_no=1, status=m.MessageStatus.SENT)
        _message(db_session, email_sequence, lead, step_no=3,
                 status=m.MessageStatus.CANCELLED)
        _message(db_session, email_sequence, lead, step_no=2,
                 created_at=T0 - timedelta(days=5))
        other = m.Lead(strategy_id=verified_strategy.id, source="apollo", external_id="PI2",
                       full_name="Omar Aziz", email="omar@example.com",
                       status=m.LeadStatus.VERIFIED)
        db_session.add(other)
        db_session.commit()
        _message(db_session, email_sequence, other, step_no=3)
        (item,) = _held_at_t0(db_session, test_user)
        assert (item["kind"], item["count"], item["leads"]) == ("not_an_email", 1, 1)

    @pytest.mark.parametrize("error", [NOT_AN_EMAIL, FORBIDDEN])
    def test_the_advice_does_not_say_a_brief_edit_clears_the_item(
            self, db_session, test_user, email_sequence, lead, error):
        _failed(db_session, email_sequence, lead, error=error)
        (item,) = _held_at_t0(db_session, test_user)
        assert "is not retried" in item["detail"]
        assert "14 days" in item["detail"]
        assert not item["detail"].rstrip().endswith("Edit the step brief.")


# --------------------------------------------------------------------------
# parked_outside_queue, branch by branch
# --------------------------------------------------------------------------


class TestParkedOutsideQueue:
    def _parked(self, db_session, sequence, lead, enrollment_status=None, **kwargs):
        if enrollment_status is not None:
            db_session.add(m.SequenceEnrollment(sequence_id=sequence.id, lead_id=lead.id,
                                                status=enrollment_status))
        return _message(db_session, sequence, lead,
                        scheduled_at=datetime.now(timezone.utc) + timedelta(days=1),
                        error=f"{dsa.ERROR_PREFIX}waiting for today's approval", **kwargs)

    def test_an_active_enrollment_in_an_active_campaign_is_left_to_the_forecast(
            self, db_session, test_user, email_sequence, lead):
        self._parked(db_session, email_sequence, lead, m.EnrollmentStatus.ACTIVE)
        assert pending_items.parked_outside_queue(db_session, test_user.id) == {}
        assert dsa.queued_counts(db_session, test_user.id)["email"] == 1

    def test_a_paused_enrollment_is_counted(self, db_session, test_user, email_sequence, lead):
        self._parked(db_session, email_sequence, lead, m.EnrollmentStatus.PAUSED)
        assert pending_items.parked_outside_queue(db_session, test_user.id) == {"email": 1}

    def test_a_campaign_that_is_not_active_is_counted(
            self, db_session, test_user, email_sequence, lead, verified_strategy):
        """The send path answers `campaign_paused` and LEAVES the message."""
        self._parked(db_session, email_sequence, lead, m.EnrollmentStatus.ACTIVE)
        verified_strategy.campaign_state = "paused_manual"
        db_session.commit()
        assert dsa.queued_counts(db_session, test_user.id)["email"] == 0
        assert pending_items.parked_outside_queue(db_session, test_user.id) == {"email": 1}

    @pytest.mark.parametrize("campaign_state", ["active", "paused_manual"])
    def test_a_stopped_enrollment_is_not_counted(
            self, db_session, test_user, email_sequence, lead, verified_strategy,
            campaign_state):
        """The send path CANCELS it once released (`cancelled_stopped`), so
        approving the channel would send nothing."""
        self._parked(db_session, email_sequence, lead, m.EnrollmentStatus.STOPPED)
        verified_strategy.campaign_state = campaign_state
        db_session.commit()
        assert pending_items.parked_outside_queue(db_session, test_user.id) == {}

    def test_a_message_with_no_enrollment_is_not_counted(
            self, db_session, test_user, email_sequence, lead):
        """`enrollment is None` takes the same `cancelled_stopped` branch."""
        self._parked(db_session, email_sequence, lead)
        assert pending_items.parked_outside_queue(db_session, test_user.id) == {}

    def test_the_send_path_really_cancels_a_released_message_on_a_stopped_enrollment(
            self, db_session, test_user, email_sequence, lead):
        """The premise of the two exclusions above, against the real send path."""
        message = self._parked(db_session, email_sequence, lead, m.EnrollmentStatus.STOPPED)
        assert outreach_tasks.send_message_impl(
            db_session, message.id, now=SEND_NOW) == "cancelled_stopped"

    def test_a_channel_with_only_a_stopped_enrollments_parked_message_is_not_listed(
            self, client, db_session, email_sequence, lead, monkeypatch):
        monkeypatch.setattr(dsa, "enabled", _REAL_ENABLED)
        self._parked(db_session, email_sequence, lead, m.EnrollmentStatus.STOPPED)
        assert _of(_get(client), pending_items.SEND_APPROVAL) == []


# --------------------------------------------------------------------------
# The cap and the total, for the grouped (summary) categories
# --------------------------------------------------------------------------


def _strategies(db_session, user, n: int) -> list[tuple[m.Strategy, m.Sequence, m.Lead]]:
    """`n` strategies, each with a sequence and one verified lead."""
    out = []
    for i in range(n):
        product = m.Product(user=user, name=f"Product {i}", description="d",
                            type=m.ProductType.SKILL)
        db_session.add(product)
        db_session.flush()
        strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                              status=m.StrategyStatus.VERIFIED)
        db_session.add(strategy)
        db_session.flush()
        sequence = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL,
                              name=f"Sequence {i}", status=m.SequenceStatus.ACTIVE)
        lead = m.Lead(strategy_id=strategy.id, source="apollo", external_id=f"CAP-{i}",
                      full_name=f"Lead {i}", email=f"lead{i}@example.com",
                      status=m.LeadStatus.VERIFIED)
        db_session.add_all([sequence, lead])
        db_session.commit()
        out.append((strategy, sequence, lead))
    return out


def _grouped_rows(db_session, strategy, sequence, lead, i: int) -> None:
    """One held_message, flagged_lead and autopilot_hold item for a strategy."""
    _held(db_session, _message(db_session, sequence, lead), _bounce_shield(db_session))
    db_session.add_all([
        m.Lead(strategy_id=strategy.id, source="apollo", external_id=f"CAPF-{i}",
               full_name=f"Flagged {i}", email=f"capf{i}@example.com",
               status=m.LeadStatus.FLAGGED),
        m.AutopilotLaunch(strategy_id=strategy.id, enabled=True, state=autopilot.PAUSED,
                          state_reason="The Autopilot confirmation text has changed."),
    ])
    db_session.commit()


GROUPED = (pending_items.HELD_MESSAGE, pending_items.FLAGGED_LEAD,
           pending_items.AUTOPILOT_HOLD)


def test_grouped_categories_are_capped_and_still_report_the_total(
        client, db_session, test_user, monkeypatch):
    monkeypatch.setattr(pending_items, "MAX_ITEMS_PER_CATEGORY", 2)
    for i, (strategy, sequence, lead) in enumerate(_strategies(db_session, test_user, 3)):
        _grouped_rows(db_session, strategy, sequence, lead, i)
    payload = _get(client)
    for category in GROUPED:
        items = _of(payload, category)
        assert len(items) == 2, category
        assert len({item["id"] for item in items}) == 2, category
        assert payload["summary"]["by_category"][category] == 3, category


def test_the_default_cap_on_a_grouped_category_is_fifty():
    assert pending_items.MAX_ITEMS_PER_CATEGORY == 50


# --------------------------------------------------------------------------
# Query count: pinned, and it does not grow with the number of items
# --------------------------------------------------------------------------

#: SQL statements one `pending_items.collect` may run for a populated account.
#: Measured 32 for the account below before this bound existed, and one more
#: for every single-lead held_message item (28 -> 33 for five more). The
#: number after the rewrite is in docs/features/needs-approval-tab.md
#: section 9. Raise it only with a reason.
MAX_STATEMENTS = 20


def _statements(db_session, user) -> list[str]:
    seen: list[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    bind = db_session.get_bind()
    db_session.commit()                 # the count starts from a clean session
    event.listen(bind, "before_cursor_execute", _record)
    try:
        pending_items.collect(db_session, user.id)
    finally:
        event.remove(bind, "before_cursor_execute", _record)
    return seen


def test_a_populated_account_is_read_in_a_bounded_number_of_statements(
        db_session, test_user, monkeypatch):
    monkeypatch.setattr(reply_copilot, "enabled", lambda session: True)
    monkeypatch.setattr(dsa, "enabled", _REAL_ENABLED)
    _account(db_session, test_user, "Alpha", flagged=2)
    payload = pending_items.collect(db_session, test_user.id)
    assert {item["category"] for item in payload["items"]} == set(pending_items.CATEGORIES)
    seen = _statements(db_session, test_user)
    assert len(seen) <= MAX_STATEMENTS, f"{len(seen)} statements:\n" + "\n---\n".join(seen)


def test_the_statement_count_does_not_grow_with_the_number_of_items(
        db_session, test_user):
    """One strategy or six, each with a single-lead hold, a flagged lead and a
    paused Autopilot: the same number of statements (no per-item lookup)."""
    rows = _strategies(db_session, test_user, 6)
    _grouped_rows(db_session, *rows[0], 0)
    one = len(_statements(db_session, test_user))
    for i, row in enumerate(rows[1:], start=1):
        _grouped_rows(db_session, *row, i)
    payload = pending_items.collect(db_session, test_user.id)
    assert payload["summary"]["by_category"][pending_items.HELD_MESSAGE] == 6
    # Each single-lead item still links to its own lead.
    assert {item["action_url"] for item in _of(payload, pending_items.HELD_MESSAGE)} == {
        f"/leads/detail?id={lead.id}" for _s, _q, lead in rows}
    assert len(_statements(db_session, test_user)) == one


def test_the_inbox_category_does_not_load_whole_reply_bodies(db_session, test_user, lead):
    reply = _reply(db_session, lead)
    reply.body = "Can you send pricing? " + "x" * 50_000
    db_session.commit()
    seen = [s for s in _statements(db_session, test_user) if "inbound_replies" in s]
    assert seen
    for statement in seen:
        # The body is read only as a prefix (substr), never as a whole column.
        assert "substr(inbound_replies.body" in statement
        assert not re.search(r"(?<!substr\()inbound_replies\.body", statement)
        assert "rfc_references" not in statement and "ai_draft_response" not in statement
    (item,) = _of(pending_items.collect(db_session, test_user.id), pending_items.INBOX_REPLY)
    assert "Can you send pricing?" in item["detail"]


# --------------------------------------------------------------------------
# Sender deferrals: "no sending account" needs a person; the daily limit does not
# --------------------------------------------------------------------------


def _smtp_box(db_session, user, address="out@example.com", **kwargs) -> m.CustomSmtpAccount:
    from app.core.crypto import encrypt

    box = m.CustomSmtpAccount(
        user_id=user.id, email_address=address, smtp_port=587, smtp_username=address,
        **{"smtp_password_ciphertext": encrypt("not-a-real-password"),
           "smtp_host": "smtp.example.com", "daily_limit": 25, "is_active": True, **kwargs})
    db_session.add(box)
    db_session.commit()
    return box


class TestNoSendingAccount:
    """The deferral is written by the REAL send path (send_message_impl ->
    _defer_no_sender): no hand-written rows. Every clock is SEND_NOW or a
    time read back from the row (R-G6, M-69)."""

    @pytest.fixture()
    def wired(self, monkeypatch, fake_channel):
        monkeypatch.setattr(outreach_tasks, "_get_channel", lambda s, a: fake_channel)
        return fake_channel

    def _deferred(self, db_session, sequence, n: int = 2) -> list[m.Message]:
        from app.services import sequence_engine

        sequence_engine.enroll_leads(db_session, sequence, now=SEND_NOW)
        rows = (db_session.query(m.Message)
                .filter_by(status=m.MessageStatus.SCHEDULED, step_no=1)
                .order_by(m.Message.created_at, m.Message.id).all())[:n]
        for message in rows:
            assert outreach_tasks.send_message_impl(
                db_session, message.id, now=SEND_NOW) == "deferred_no_sender"
            db_session.refresh(message)
            assert message.error.startswith(send_holds.NO_SENDER_PREFIX)
        return rows

    def test_it_is_one_held_item_per_strategy_with_a_count_and_the_settings_link(
            self, client, db_session, fake_claude, wired, email_sequence, verified_leads):
        self._deferred(db_session, email_sequence, 2)
        payload = _get(client)
        (item,) = _of(payload, pending_items.HELD_MESSAGE)
        _assert_shape(item)
        assert item["id"] == f"held_message:{email_sequence.strategy_id}:no_sender"
        assert item["kind"] == "no_sender"
        assert (item["count"], item["leads"]) == (2, 2)
        assert item["reason_label"] in item["title"]
        assert item["action_url"] == "/settings?tab=integrations"
        assert item["approve"] is None
        assert "Gmail" in item["detail"] and "SMTP" in item["detail"]
        # Kept, not lost: the item must not say these will never send.
        assert "will not send" not in item["detail"]
        assert send_holds.NO_SENDER_PREFIX not in item["detail"]
        assert payload["summary"]["by_category"][pending_items.HELD_MESSAGE] == 1
        assert _of(payload, pending_items.COPY_GUARD_HOLD) == []

    def test_one_cause_is_one_item_when_every_smtp_mailbox_is_inactive(
            self, client, db_session, test_user, fake_claude, wired, email_sequence,
            verified_leads):
        """Inactive SMTP rows and no Gmail: the mailbox item's condition holds
        too, but its text hedges ("from Gmail if there is one", "nothing needs
        doing if you removed them on purpose") while mail IS waiting. The
        no-sender item states the fact, so it alone is shown."""
        _smtp_box(db_session, test_user, is_active=False)
        # The premise: without a deferral the mailbox item IS what is shown.
        before = _get(client)
        assert len(_of(before, pending_items.MAILBOX_INACTIVE)) == 1
        assert _of(before, pending_items.HELD_MESSAGE) == []

        self._deferred(db_session, email_sequence, 1)
        payload = _get(client)
        (item,) = _of(payload, pending_items.HELD_MESSAGE)
        assert item["kind"] == "no_sender"
        assert _of(payload, pending_items.MAILBOX_INACTIVE) == []
        assert payload["summary"]["by_category"][pending_items.MAILBOX_INACTIVE] == 0
        assert payload["summary"]["total"] == 1
        # What the mailbox item alone knew is not lost: where a switched-off
        # mailbox is found and switched back on (Settings, "Not sending").
        assert "Settings > Integrations" in item["detail"]
        assert "Not sending" in item["detail"] and "switched back on" in item["detail"]
        assert "is not shown there" not in item["detail"]
        assert "through the API or the connector" not in item["detail"]

    def test_the_item_clears_once_a_mailbox_is_connected_and_the_message_goes_out(
            self, client, db_session, test_user, fake_claude, wired, email_sequence,
            verified_leads):
        (message,) = self._deferred(db_session, email_sequence, 1)
        assert len(_of(_get(client), pending_items.HELD_MESSAGE)) == 1
        later = _utc(message.scheduled_at)

        _smtp_box(db_session, test_user)
        assert outreach_tasks.send_message_impl(db_session, message.id, now=later) == "sent"
        assert len(wired.sent) == 1
        assert _of(_get(client), pending_items.HELD_MESSAGE) == []

    def test_a_daily_limit_deferral_is_not_listed_because_it_clears_by_itself(
            self, client, db_session, enrolled, verified_leads, wired, monkeypatch):
        """Also written by the real send path (deferred_cap)."""
        from app.services import sequence_engine

        monkeypatch.setattr(sequence_engine, "allowance_left", lambda *a, **k: 0)
        message = _step_one(db_session, verified_leads[0])
        assert outreach_tasks.send_message_impl(
            db_session, message.id, now=SEND_NOW) == "deferred_cap"
        db_session.refresh(message)
        assert message.error.startswith(send_holds.DAILY_CAP_PREFIX)
        payload = _get(client)
        assert payload["items"] == []
        assert payload["summary"]["total"] == 0

    def test_the_statement_count_is_still_bounded_with_a_deferral_listed(
            self, db_session, test_user, fake_claude, wired, email_sequence, verified_leads):
        _smtp_box(db_session, test_user, is_active=False)
        self._deferred(db_session, email_sequence, 2)
        seen = _statements(db_session, test_user)
        assert len(seen) <= MAX_STATEMENTS, f"{len(seen)} statements"
        # The mailbox category still costs ONE statement, deferral check included.
        assert len([s for s in seen if "FROM custom_smtp_accounts" in s]) == 1


def test_two_accounts_each_see_only_their_own_signoff_hold_and_no_sender_deferral(
        client, db_session, test_user):
    """R-C4 for the two reasons added last: the stored text is the writers'
    own (generated_copy_guard.SIGNOFF_ERROR_PREFIX, send_holds.NO_SENDER_REASON)."""
    other = m.User(email="other@leadpilot.dev", email_verified=True)
    db_session.add(other)
    db_session.commit()
    built = {}
    for user in (test_user, other):
        ((strategy, sequence, lead),) = _strategies(db_session, user, 1)
        signoff = _message(
            db_session, sequence, lead,
            error=f"{generated_copy_guard.SIGNOFF_ERROR_PREFIX}signed with a placeholder")
        waiting = _message(db_session, sequence, lead, step_no=2,
                           error=send_holds.NO_SENDER_REASON)
        # Inactive mailbox rows for BOTH: one account's deferral must not hide
        # (or be hidden by) the other account's mailbox item.
        _smtp_box(db_session, user, f"box-{user.id}@example.com", is_active=False)
        built[user.id] = (strategy, signoff, waiting, lead)
    # A third account: inactive mailbox, NO deferral of its own.
    third = m.User(email="third@leadpilot.dev", email_verified=True)
    db_session.add(third)
    db_session.commit()
    _smtp_box(db_session, third, "third@example.com", is_active=False)

    for user, foreign in ((test_user, other), (other, test_user)):
        strategy, signoff, waiting, lead = built[user.id]
        resp = client.get("/pending", headers=auth_headers(user))
        assert resp.status_code == 200, resp.text
        payload = resp.json()
        (hold,) = _of(payload, pending_items.COPY_GUARD_HOLD)
        assert hold["id"] == f"copy_guard_hold:{signoff.id}"
        (held,) = _of(payload, pending_items.HELD_MESSAGE)
        assert held["id"] == f"held_message:{strategy.id}:no_sender"
        assert (held["count"], held["leads"]) == (1, 1)
        assert payload["summary"]["total"] == 2
        text = str(payload)
        for row in built[foreign.id]:
            assert str(row.id) not in text
        assert pending_items.collect(db_session, user.id)["summary"] == payload["summary"]
    # The other accounts' deferrals do not suppress the third's mailbox item.
    theirs = client.get("/pending", headers=auth_headers(third)).json()
    assert [item["category"] for item in theirs["items"]] == [pending_items.MAILBOX_INACTIVE]
