"""GET /analytics/email-quality: spam, automatic-reply and human-reply rates."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest


from app.db import models as m
from app.services import reply_patterns
from app.services import email_quality, reply_intent


@pytest.fixture()
def now():
    return datetime.now(timezone.utc)


def _sent(db, sequence, lead, at, **fields):
    row = m.Message(sequence_id=sequence.id, lead_id=lead.id, channel=m.ChannelType.EMAIL,
                    step_no=1, template="t", subject="s", body="b",
                    status=fields.pop("status", m.MessageStatus.SENT), sent_at=at, **fields)
    db.add(row)
    db.commit()
    return row


def _reply(db, lead, at, classification=None, kind=None):
    db.add(m.InboundReply(lead_id=lead.id, from_address="a@example.com", body="x",
                          channel="email", received_at=at, classification=classification,
                          authenticity_kind=kind))
    db.commit()


def _get(client, **params):
    response = client.get("/analytics/email-quality", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_people_not_messages_are_counted(client, db_session, email_sequence, verified_leads, now):
    a, b, c = verified_leads
    for lead in verified_leads:
        _sent(db_session, email_sequence, lead, now - timedelta(days=3))
    for _ in range(3):
        _reply(db_session, a, now - timedelta(days=2), "interested")
    _reply(db_session, b, now - timedelta(days=2), "out_of_office")
    _reply(db_session, c, now - timedelta(days=2), "bounce")
    assert _get(client)["replies"] == {
        "people_emailed": 3, "human_replies": 1, "human_reply_rate": 0.3333,
        "auto_replies": 1, "auto_reply_rate": 0.3333}


def test_a_reply_before_the_email_is_not_an_answer_to_it(
        client, db_session, email_sequence, verified_leads, now):
    _reply(db_session, verified_leads[0], now - timedelta(days=5), "interested")
    _sent(db_session, email_sequence, verified_leads[0], now - timedelta(days=3))
    assert _get(client)["replies"]["human_replies"] == 0


def test_nothing_sent_is_unknown_not_zero(client, product_with_strategy):
    body = _get(client)
    assert body["replies"]["human_reply_rate"] is None
    assert body["spam"]["tagged_rate"] is None and body["spam"]["gmail_reported"] is None
    assert body["patterns"]["status"] == "not_run"


def test_the_spam_rate_counts_first_checks(client, db_session, email_sequence,
                                           verified_leads, now):
    a, b, c = verified_leads
    at = now - timedelta(days=1)
    _sent(db_session, email_sequence, a, at, spam_checked_at=at, spam_tagged=False,
          spam_verdict="clean")
    _sent(db_session, email_sequence, b, at, spam_checked_at=at, spam_tagged=True,
          spam_verdict="fixed", spam_reasons_json=["phrase:act now"])
    _sent(db_session, email_sequence, c, None, spam_checked_at=at, spam_tagged=True,
          spam_verdict="tagged", spam_reasons_json=["phrase:act now", "shouting"],
          status=m.MessageStatus.AWAITING_REVIEW)
    spam = _get(client)["spam"]
    assert (spam["checked"], spam["tagged"], spam["fixed"], spam["held"]) == (3, 2, 1, 1)
    assert spam["tagged_rate"] == 0.6667
    assert spam["top_reasons"][0] == {"code": "phrase:act now", "count": 2}


def test_gmails_own_rate_is_shown_when_there_is_a_fresh_reading(
        client, db_session, test_user, product_with_strategy, now):
    db_session.add(m.CustomSmtpAccount(
        user_id=test_user.id, email_address="sam@mail.example.com", smtp_host="smtp.example.com",
        smtp_port=587, smtp_username="sam"))
    db_session.add(m.DeliverabilityCheck(
        user_id=test_user.id, domain="mail.example.com", kind="postmaster", source="postmaster",
        ok=True, checked_at=now,
        details_json={"day": (now - timedelta(days=1)).date().isoformat(), "spam_rate": 0.002}))
    db_session.commit()
    assert _get(client)["spam"]["gmail_reported"]["rate"] == 0.002


def test_another_accounts_strategy_is_not_found(client, db_session, email_sequence,
                                                verified_leads, now):
    _sent(db_session, email_sequence, verified_leads[0], now - timedelta(days=1))
    assert client.get("/analytics/email-quality",
                      params={"strategy_id": str(uuid.uuid4())}).status_code == 404
    other = SimpleNamespace(id=uuid.uuid4(), plan="scale")
    assert email_quality.report(db_session, other)["replies"]["people_emailed"] == 0


@pytest.mark.parametrize("routing", [None, "interested", "out_of_office", "automated_response",
                                     "bounce", "unsubscribe_request"])
@pytest.mark.parametrize("kind", [None, "genuine", "out_of_office", "auto_responder", "bot",
                                  "bounce"])
def test_the_human_rule_is_reply_intents(client, db_session, email_sequence, verified_leads,
                                         now, routing, kind):
    """The SQL spelling and reply_intent.machine_reply may not drift apart."""
    lead = verified_leads[0]
    _sent(db_session, email_sequence, lead, now - timedelta(days=3))
    _reply(db_session, lead, now - timedelta(days=2), routing, kind)
    machine = reply_intent.machine_reply(
        SimpleNamespace(classification=routing, authenticity_kind=kind))
    replies = _get(client)["replies"]
    assert replies["human_replies"] == (0 if machine else 1)
    assert replies["auto_replies"] == (1 if machine and "bounce" not in (routing, kind) else 0)


@pytest.mark.parametrize("days_ago, switched_on, status, applied", [
    (1, True, "applied", True), (1, False, "applied", False), (30, True, "stale", False)])
def test_a_pattern_is_called_applied_only_while_new_emails_follow_it(
        client, db_session, test_user, now, monkeypatch, days_ago, switched_on, status, applied):
    monkeypatch.setattr(reply_patterns, "enabled", lambda _db: switched_on)
    db_session.add(m.ReplyPatternRun(
        user_id=test_user.id, emails=600, replies=50, status="applied",
        created_at=now - timedelta(days=days_ago),
        findings_json=[{"key": "asks_question", "action": "prefer", "with_sent": 300,
                        "with_replied": 40, "without_sent": 300, "without_replied": 10,
                        "p_value": 0.001}]))
    db_session.commit()
    patterns = _get(client)["patterns"]
    assert (patterns["status"], patterns["items"][0]["applied"]) == (status, applied)
