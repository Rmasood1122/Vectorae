"""The seam the IMAP poller routes through (docs/features/smtp-inbox-reading.md):
`route_inbound_impl` accepting a CustomSmtpAccount, a send resolved by the caller
(`matched_message`), an already stored reply (`stored`) and a classification the
caller decided (`forced_classification`). The Gmail path is pinned by
tests/test_replies.py, which this does not touch; migration 0117 and the model
columns by tests/test_smtp_inbox_migration.py."""

from __future__ import annotations

from sqlalchemy import select

from app.db import models as m
from app.integrations.outreach_base import InboundMessage
from app.workers import outreach_tasks
from app.workers.outreach_tasks import route_inbound_impl, send_message_impl
from tests.conftest import NOW


def _smtp_account(db, user_id):
    account = m.CustomSmtpAccount(
        user_id=user_id, email_address="one@mail.example.com", smtp_host="smtp.example.com",
        smtp_port=587, smtp_username="one@mail.example.com", smtp_password_ciphertext="x")
    db.add(account)
    db.commit()
    return account


def _sent(db, lead, channel):
    msg = db.execute(select(m.Message).where(m.Message.lead_id == lead.id)).scalar_one()
    assert send_message_impl(db, msg.id, channel=channel, now=NOW) == "sent"
    return msg


def _inbound(address="colleague@elsewhere.example.com"):
    return InboundMessage(provider_message_id="imap:1", thread_ref=None, from_address=address,
                          to_address="one@mail.example.com", subject="Re: hello",
                          body="sounds great", received_at=NOW,
                          rfc_message_id="<reply-1@mail.example.com>")


def _count(db, model, **where):
    return len(db.execute(select(model).filter_by(**where)).scalars().all())


def test_smtp_mailbox_reply_uses_the_callers_match_and_an_smtp_account_ref(
        db_session, enrolled, verified_leads, fake_channel, fake_claude, gmail_account):
    lead = verified_leads[0]
    msg = _sent(db_session, lead, fake_channel)
    account = _smtp_account(db_session, gmail_account.user_id)
    assert route_inbound_impl(db_session, _inbound(), account,
                              matched_message=msg) == "interested"
    reply = db_session.execute(select(m.InboundReply)).scalar_one()
    assert reply.account_ref == f"smtp:{account.id}" and reply.message_id == msg.id
    assert reply.lead_id == lead.id and lead.status is m.LeadStatus.REPLIED
    route_inbound_impl(db_session, _inbound(verified_leads[1].email), gmail_account)
    assert _count(db_session, m.InboundReply, account_ref=str(gmail_account.id)) == 1


def test_a_matched_message_of_another_tenant_is_ignored(
        db_session, enrolled, verified_leads, fake_channel, fake_claude, gmail_account):
    lead = verified_leads[0]
    msg = _sent(db_session, lead, fake_channel)
    stranger = m.User(email="other@leadpilot.dev", email_verified=True)
    db_session.add(stranger)
    db_session.commit()
    account = _smtp_account(db_session, stranger.id)
    out = route_inbound_impl(db_session, _inbound(), account, matched_message=msg)
    assert out == "unmatched_interested" and lead.status is m.LeadStatus.CONTACTED
    reply = db_session.execute(select(m.InboundReply)).scalar_one()
    assert reply.lead_id is None and reply.message_id is None


def test_a_stored_reply_is_resumed_not_repeated(
        db_session, enrolled, verified_leads, fake_channel, fake_claude, gmail_account,
        monkeypatch):
    from app.workers import reply_tasks

    lead = verified_leads[0]
    msg = _sent(db_session, lead, fake_channel)
    account = _smtp_account(db_session, gmail_account.user_id)
    stored = m.InboundReply(lead_id=lead.id, message_id=msg.id, account_ref=f"smtp:{account.id}",
                            from_address="colleague@elsewhere.example.com", body="sounds great",
                            classification="interested")
    db_session.add(stored)             # committed by a run that died before routing
    db_session.commit()
    notified = []
    monkeypatch.setattr(outreach_tasks, "_notify_new_reply",
                        lambda s, lead, *a: notified.append(lead.id))
    for hook in ("classify_reply", "enqueue"):
        monkeypatch.setattr(outreach_tasks if hook == "classify_reply" else reply_tasks, hook,
                            lambda *a, **k: (_ for _ in ()).throw(AssertionError(hook)))
    for _ in range(2):                 # the second pass finds the outcome and does nothing
        assert route_inbound_impl(db_session, _inbound(), account, matched_message=msg,
                                  stored=stored) == "interested"
    assert _count(db_session, m.InboundReply) == 1 and notified == [lead.id]
    assert _count(db_session, m.Outcome, lead_id=lead.id, event=m.OutcomeEvent.REPLIED) == 1
    assert lead.status is m.LeadStatus.REPLIED
    enrollment = db_session.execute(select(m.SequenceEnrollment).where(
        m.SequenceEnrollment.lead_id == lead.id)).scalar_one()
    assert enrollment.status is m.EnrollmentStatus.STOPPED


def test_a_forced_classification_bypasses_the_model_and_cannot_opt_out(
        db_session, enrolled, verified_leads, fake_channel, fake_claude, gmail_account,
        monkeypatch):
    """A structural delivery report is a bounce whatever its text says: the
    model is not asked, so the text cannot turn it into an opt-out or a reply."""
    lead = verified_leads[0]
    msg = _sent(db_session, lead, fake_channel)
    account = _smtp_account(db_session, gmail_account.user_id)
    monkeypatch.setattr(outreach_tasks, "classify_reply",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("model asked")))
    report = _inbound("MAILER-DAEMON@mx.example.com")
    report.body = "stop emailing me, unsubscribe, sounds great"
    assert route_inbound_impl(db_session, report, account, matched_message=msg,
                              forced_classification="bounce") == "bounce"
    assert msg.status is m.MessageStatus.BOUNCED and lead.status is m.LeadStatus.DROPPED
    assert _count(db_session, m.SuppressionEntry) == 0
    assert _count(db_session, m.Outcome, lead_id=lead.id, event=m.OutcomeEvent.REPLIED) == 0
    assert db_session.execute(select(m.InboundReply)).scalar_one().classification == "bounce"


def test_a_forced_verdict_is_never_replaced_by_a_stored_row_with_another(
        db_session, enrolled, verified_leads, fake_channel, fake_claude, gmail_account):
    """Re-audit N2: a stored opt-out whose Message-ID a forged report reuses must not be
    "resumed" as that report -- that turned a bounce into a GLOBAL suppression."""
    lead = verified_leads[0]
    msg = _sent(db_session, lead, fake_channel)
    account = _smtp_account(db_session, gmail_account.user_id)
    stored = m.InboundReply(lead_id=lead.id, account_ref=f"smtp:{account.id}",
                            from_address="x@elsewhere.example.com", body="stop emailing me",
                            classification="unsubscribe_request")
    db_session.add(stored)
    db_session.commit()
    assert route_inbound_impl(db_session, _inbound("MAILER-DAEMON@mx.example.com"), account,
                              matched_message=msg, stored=stored,
                              forced_classification="bounce") == "bounce"
    assert _count(db_session, m.SuppressionEntry) == 0
    assert _count(db_session, m.InboundReply, classification="bounce") == 1
    assert _count(db_session, m.Outcome, lead_id=lead.id, event=m.OutcomeEvent.BOUNCED) == 1
    assert _count(db_session, m.Outcome, lead_id=lead.id, event=m.OutcomeEvent.UNSUBSCRIBED) == 0


def test_an_unproven_bounce_drops_its_lead_and_never_counts_toward_the_pause(
        db_session, enrolled, verified_leads, verified_strategy, fake_channel, fake_claude,
        gmail_account, monkeypatch):
    """Re-audit N1: a report tied to a send only by its failed recipient."""
    from app.config import settings
    from app.services import sequence_engine as engine

    monkeypatch.setattr(settings, "bounce_min_sends", 1)
    lead, other = verified_leads[0], verified_leads[1]
    msg, proven = _sent(db_session, lead, fake_channel), _sent(db_session, other, fake_channel)
    account = _smtp_account(db_session, gmail_account.user_id)
    report = _inbound("MAILER-DAEMON@mx.example.com")
    assert route_inbound_impl(db_session, report, account, matched_message=msg,
                              forced_classification="bounce", unproven_bounce=True) == "bounce"
    assert lead.status is m.LeadStatus.DROPPED and msg.status is m.MessageStatus.BOUNCED
    outcome = db_session.execute(select(m.Outcome).where(
        m.Outcome.lead_id == lead.id, m.Outcome.event == m.OutcomeEvent.BOUNCED)).scalar_one()
    assert outcome.meta_json["evidence"] == engine.UNPROVEN_BOUNCE
    assert verified_strategy.campaign_state != engine.CAMPAIGN_PAUSED_BOUNCE
    assert engine.check_bounce_rate(db_session, verified_strategy) is False, "not counted later"
    report.rfc_message_id = "<reply-2@mail.example.com>"
    route_inbound_impl(db_session, report, account, matched_message=proven,
                       forced_classification="bounce")
    assert verified_strategy.campaign_state == engine.CAMPAIGN_PAUSED_BOUNCE
    assert "(1/2)" in verified_strategy.campaign_pause_reason
