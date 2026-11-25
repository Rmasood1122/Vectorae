"""IMAP inbox reading for custom SMTP mailboxes (docs/features/smtp-inbox-reading.md).

Offline: `imaplib.IMAP4_SSL` is tests/fixtures/smtp_inbox/fake_imap.py, which logs
every command and has no write command at all, so a write would fail the poll.
"""

from __future__ import annotations

import imaplib
import ssl
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select

from app.config import settings
from app.db import models as m
from app.integrations.outreach_base import SendResult
from app.services import sequence_engine as engine
from app.services import imap_untrusted, smtp_inbox, system_settings
from app.workers import outreach_tasks
from tests.conftest import NOW
from tests.fixtures.smtp_inbox.fake_imap import FakeImap, add_mailbox, deliver, eml

LATER = NOW + timedelta(hours=1)
PUBLIC = "93.184.216.34"            # any public address; nothing ever connects to it


def _poll(db, now=LATER, **kwargs) -> int:
    routed = smtp_inbox.poll_all(db, now=now, **kwargs)
    db.expire_all()
    return routed


def _replies(db):
    return db.execute(select(m.InboundReply).order_by(m.InboundReply.created_at)).scalars().all()


def _enrollment(db, lead):
    return db.execute(select(m.SequenceEnrollment).where(
        m.SequenceEnrollment.lead_id == lead.id)).scalar_one()


def _outcomes(db, lead, event) -> int:
    return len(db.execute(select(m.Outcome).where(
        m.Outcome.lead_id == lead.id, m.Outcome.event == event)).scalars().all())


@pytest.fixture()
def inbox(db_session, fake_claude, fake_channel, monkeypatch, email_sequence, verified_leads,
          verified_strategy):
    """Mailbox `one` has sent step 1 to three leads through the real send path."""
    FakeImap.boxes, FakeImap.log = {}, []
    connects = []
    monkeypatch.setattr(imap_untrusted, "_connect", lambda host, address, port, seconds: (
        connects.append((host, address, port)), FakeImap(host, port))[1])
    monkeypatch.setattr(imap_untrusted.socket, "getaddrinfo", lambda host, port, *a, **k: [
        (2, 1, 6, "", (FakeImap.boxes.get("dns", {}).get(host, PUBLIC), port))])
    monkeypatch.setattr(outreach_tasks, "_get_channel", lambda s, account: fake_channel)
    notified = []
    monkeypatch.setattr(outreach_tasks, "_notify_new_reply",
                        lambda s, lead, *a: notified.append(lead.id))
    user_id = db_session.get(m.Product, verified_strategy.product_id).user_id
    # The feature ships switched OFF (founder decision 2026-11-25): every test
    # that needs it reading turns it on, as an operator does in /admin/settings.
    system_settings.set(db_session, smtp_inbox.FLAG, True)
    account = add_mailbox(db_session, user_id)
    engine.enroll_leads(db_session, email_sequence, now=NOW)
    sent = {}
    for msg in db_session.query(m.Message).filter_by(step_no=1).all():
        mid = f"<{msg.id}@smtp.example.com>"
        fake_channel.result_queue.append(
            SendResult(ok=True, provider_message_id=mid, rfc_message_id=mid))
        assert outreach_tasks.send_message_impl(db_session, msg.id, now=NOW) == "sent"
        sent[msg.lead_id] = msg
    return SimpleNamespace(db=db_session, acct=account, leads=verified_leads, sent=sent,
                           connects=connects,
                           notified=notified, claude=fake_claude, user_id=user_id,
                           strategy=verified_strategy)


def test_reply_to_our_message_id_stops_the_sequence_read_only(inbox):
    db, lead = inbox.db, inbox.leads[0]
    msg = inbox.sent[lead.id]
    uid = deliver(inbox.acct, eml("reply", LEAD="colleague@elsewhere.example.com",
                                  EXTRA=f"In-Reply-To: {msg.rfc_message_id}\n"))
    assert _poll(db) == 1
    reply, = _replies(db)
    assert reply.message_id == msg.id and reply.lead_id == lead.id
    assert reply.account_ref == f"smtp:{inbox.acct.id}" and reply.thread_ref is None
    assert reply.classification == "interested" and reply.received_at is not None
    assert lead.status is m.LeadStatus.REPLIED
    assert _enrollment(db, lead).status is m.EnrollmentStatus.STOPPED
    assert _enrollment(db, lead).stop_reason == "replied_interested"
    assert _outcomes(db, lead, m.OutcomeEvent.REPLIED) == 1 and inbox.notified == [lead.id]
    assert inbox.acct.imap_last_uid == uid and inbox.acct.imap_uidvalidity == 7
    assert inbox.acct.last_read_at is not None and inbox.acct.imap_last_error is None
    # Read-only (test 9): nothing but these commands, INBOX opened read-only, PEEK only.
    assert {c[0] for c in FakeImap.log} == {"CONNECT", "LOGIN", "SELECT", "SEARCH", "FETCH",
                                            "LOGOUT"}
    assert inbox.connects == [("imap.example.com", PUBLIC, 993)], "the validated address"
    assert [c for c in FakeImap.log if c[0] == "SELECT"] == [("SELECT", "INBOX", True)]
    for spec in (c[2] for c in FakeImap.log if c[0] == "FETCH"):
        assert "BODY.PEEK[" in spec and "BODY[" not in spec.replace("BODY.PEEK[", "")


def test_opt_out_reply_suppresses_and_stops(inbox):
    db, lead = inbox.db, inbox.leads[1]
    inbox.claude.reply_verdicts["stop emailing me"] = "unsubscribe_request"
    deliver(inbox.acct, eml("reply", LEAD=lead.email, BODY="stop emailing me please"))
    _poll(db)
    assert [s.email for s in db.execute(select(m.SuppressionEntry)).scalars()] == [lead.email]
    assert _enrollment(db, lead).status is m.EnrollmentStatus.STOPPED
    assert _enrollment(db, lead).stop_reason.startswith("unsubscribed")


def test_dsn_with_our_message_id_bounces_and_pauses_the_campaign(inbox, monkeypatch):
    db, lead = inbox.db, inbox.leads[2]
    msg = inbox.sent[lead.id]
    monkeypatch.setattr(settings, "bounce_min_sends", 3)
    inbox.claude.reply_verdicts["address not found"] = "bounce"
    deliver(inbox.acct, eml("dsn", LEAD=lead.email,
                            ORIGINAL=f"Message-ID: {msg.rfc_message_id}\n"))
    assert _poll(db) == 1
    reply, = _replies(db)
    assert reply.classification == "bounce" and reply.message_id == msg.id
    assert "unsubscribe" not in reply.body.lower(), "the returned original is not classified"
    assert msg.status is m.MessageStatus.BOUNCED and lead.status is m.LeadStatus.DROPPED
    assert _outcomes(db, lead, m.OutcomeEvent.BOUNCED) == 1
    assert _enrollment(db, lead).stop_reason == "bounced"
    assert inbox.strategy.campaign_state == engine.CAMPAIGN_PAUSED_BOUNCE


def test_dsn_without_our_original_id_needs_a_send_from_this_mailbox(inbox):
    """Requirement changed by review finding A2 (2026-11-25), so this test changed with it
    (R-G2): it used to pin that a report returning a FOREIGN Message-ID was discarded. The
    spec says a bounce whose id the provider rewrote matches by the failed recipient, and a
    report is now believed only for its structure, so the foreign id falls back to that rule
    (the positive case is the next test). What is still discarded: no send from THIS
    mailbox, an id that is ours-shaped but matches no owned send, and `Action: delayed`."""
    db, (lead0, lead1, lead2) = inbox.db, inbox.leads
    inbox.claude.reply_verdicts["address not found"] = "bounce"
    two = add_mailbox(db, inbox.user_id, "two")
    _poll(db)                                           # first poll of `two`: watermark only
    deliver(two, eml("dsn", LEAD=lead0.email))        # `two` never sent to lead0
    deliver(two, eml("dsn", LEAD=lead0.email,         # ...whatever id the report returns
                     ORIGINAL="Message-ID: <abc@elsewhere.example.com>\n"))
    deliver(inbox.acct, eml("dsn", LEAD=lead1.email,  # ours-shaped, but nobody's send
                            ORIGINAL=f"Message-ID: <{uuid.uuid4()}@smtp.example.com>\n"))
    deliver(inbox.acct, eml("dsn", LEAD=lead1.email, ACTION="delayed",
                            ORIGINAL=f"Message-ID: {inbox.sent[lead1.id].rfc_message_id}\n"))
    last = deliver(inbox.acct, eml("dsn", LEAD=lead2.email))
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 1
    reply, = _replies(db)
    assert reply.message_id == inbox.sent[lead2.id].id and lead2.status is m.LeadStatus.DROPPED
    assert lead0.status is m.LeadStatus.CONTACTED and lead1.status is m.LeadStatus.CONTACTED
    assert inbox.acct.imap_last_uid == last, "a discarded DSN is judged, not retried"


def test_a2_dsn_with_a_rewritten_original_id_bounces_by_the_failed_recipient(inbox, monkeypatch):
    """Spec, "Rewritten Message-IDs": the provider replaced our Message-ID, so the
    returned original carries an id that is not ours-shaped. The structural report
    then resolves by its failed recipient: an owned lead this mailbox emailed in
    the last 14 days, the most recent send."""
    db, (lead0, lead1, _) = inbox.db, inbox.leads
    monkeypatch.setattr(outreach_tasks, "classify_reply",
                        lambda *a, **k: pytest.fail("the model must not judge a report"))
    newer = m.Message(id=uuid.uuid4(), sequence_id=inbox.sent[lead0.id].sequence_id,
                      lead_id=lead0.id, template="t", channel=m.ChannelType.EMAIL, step_no=2,
                      status=m.MessageStatus.SENT, sent_at=NOW + timedelta(minutes=10),
                      sender_ref=f"smtp:{inbox.acct.id}")
    stale = m.Message(id=uuid.uuid4(), sequence_id=inbox.sent[lead1.id].sequence_id,
                      lead_id=lead1.id, template="t", channel=m.ChannelType.EMAIL, step_no=2,
                      status=m.MessageStatus.SENT, sent_at=NOW - timedelta(days=20),
                      sender_ref=f"smtp:{inbox.acct.id}")
    db.add_all([newer, stale])
    inbox.sent[lead1.id].sent_at = NOW - timedelta(days=21)      # nothing inside 14 days
    db.commit()
    foreign = "Message-ID: <0100018f-rewritten@email.provider.example.net>\n"
    deliver(inbox.acct, eml("dsn", LEAD=lead0.email, ORIGINAL=foreign))
    last = deliver(inbox.acct, eml("dsn", LEAD=lead1.email, ORIGINAL=foreign))
    assert _poll(db) == 1
    reply, = _replies(db)
    assert reply.classification == "bounce" and reply.message_id == newer.id, "the most recent"
    assert reply.account_ref == f"smtp:{inbox.acct.id}"
    assert newer.status is m.MessageStatus.BOUNCED and lead0.status is m.LeadStatus.DROPPED
    assert _outcomes(db, lead0, m.OutcomeEvent.BOUNCED) == 1
    assert lead1.status is m.LeadStatus.CONTACTED, "no send inside the 14 days: discarded"
    assert inbox.acct.imap_last_uid == last


def test_auto_submitted_out_of_office_pauses_and_does_not_stop(inbox, monkeypatch):
    db, lead = inbox.db, inbox.leads[0]
    inbox.claude.reply_verdicts["annual leave"] = "out_of_office"
    deliver(inbox.acct, eml("reply", LEAD=lead.email, BODY="I am on annual leave",
                            EXTRA="Auto-Submitted: auto-replied\n"))
    seen = []
    real = outreach_tasks.route_inbound_impl
    monkeypatch.setattr(outreach_tasks, "route_inbound_impl", lambda s, inbound, *a, **k: (
        seen.append(inbound), real(s, inbound, *a, **k))[1])
    _poll(db)
    assert seen[0].raw == {"headers": {"auto-submitted": "auto-replied"}}
    assert seen[0].thread_ref is None and seen[0].rfc_message_id.endswith("@mail.example.com>")
    assert _enrollment(db, lead).status is m.EnrollmentStatus.PAUSED
    assert lead.status is m.LeadStatus.CONTACTED


def test_unrelated_mail_is_never_fetched_stored_or_classified(inbox, monkeypatch, caplog):
    db = inbox.db
    monkeypatch.setattr(outreach_tasks, "classify_reply",
                        lambda *a, **k: pytest.fail("classified private mail"))
    uid = deliver(inbox.acct, eml("unrelated"))
    own = deliver(inbox.acct, eml("reply", LEAD="one@mail.example.com"))   # our own mailbox
    with caplog.at_level("DEBUG"):
        assert _poll(db) == 0
    assert _replies(db) == [] and FakeImap.fetches("BODY.PEEK[]") == []
    (_, _, spec), = FakeImap.fetches("HEADER.FIELDS")
    assert "SUBJECT" not in spec
    assert inbox.acct.imap_last_uid == own > uid, "judged not ours, so never re-read"
    assert "Private matter" not in caplog.text and "news.example.com" not in caplog.text


def test_another_tenants_message_id_or_lead_changes_nothing(inbox):
    db = inbox.db
    other = m.User(email="other@leadpilot.dev", email_verified=True)
    product = m.Product(user=other, name="Other", description="x", type=m.ProductType.SKILL)
    db.add_all([other, product])
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db.add(strategy)
    db.flush()
    lead = m.Lead(strategy_id=strategy.id, source="apollo", external_id="B1",
                  email="b-only@prospect.example.com", status=m.LeadStatus.VERIFIED)
    sequence = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL, name="B")
    db.add_all([lead, sequence])
    db.flush()
    theirs = m.Message(id=uuid.uuid4(), sequence_id=sequence.id, lead_id=lead.id, template="t",
                       channel=m.ChannelType.EMAIL, status=m.MessageStatus.SENT, sent_at=NOW)
    theirs.rfc_message_id = f"<{theirs.id}@smtp.example.com>"
    db.add(theirs)
    db.commit()
    deliver(inbox.acct, eml("reply", LEAD="stranger@elsewhere.example.com",
                            EXTRA=f"In-Reply-To: {theirs.rfc_message_id}\n"))
    deliver(inbox.acct, eml("reply", LEAD=lead.email))
    deliver(inbox.acct, eml("dsn", LEAD=lead.email,
                            ORIGINAL=f"Message-ID: {theirs.rfc_message_id}\n"))
    assert _poll(db) == 0
    assert _replies(db) == [] and lead.status is m.LeadStatus.VERIFIED
    assert theirs.status is m.MessageStatus.SENT
    assert len(FakeImap.fetches("BODY.PEEK[]")) == 1, "only the DSN is opened, then discarded"


def test_first_poll_starts_at_the_first_send_or_ingests_nothing(inbox):
    db, lead = inbox.db, inbox.leads[0]
    never_sent = add_mailbox(db, inbox.user_id, "two")
    old = deliver(never_sent, eml("reply", LEAD=lead.email))
    deliver(inbox.acct, eml("reply", LEAD=lead.email), at=NOW - timedelta(days=30))
    assert _poll(db) == 0
    assert never_sent.imap_last_uid == old and never_sent.imap_uidvalidity == 7
    assert ("SEARCH", "SINCE", "10-Aug-2026") in FakeImap.log     # the day before the first send
    assert FakeImap.fetches("BODY.PEEK[]") == [] and _replies(db) == []


def test_polling_twice_routes_once_even_when_uidvalidity_changes(inbox):
    db, lead = inbox.db, inbox.leads[0]
    uid = deliver(inbox.acct, eml("reply", LEAD=lead.email))
    assert _poll(db) == 1
    logins = len([c for c in FakeImap.log if c[0] == "LOGIN"])
    assert _poll(db, now=LATER + timedelta(minutes=5)) == 0    # a fresh claim: no IMAP work
    assert len([c for c in FakeImap.log if c[0] == "LOGIN"]) == logins
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 0
    assert ("SEARCH", "UID", f"{uid + 1}:*") in FakeImap.log
    box = FakeImap.boxes[inbox.acct.smtp_username]
    box.update(validity=8, msgs={5: box["msgs"][uid]})             # the server renumbered
    assert _poll(db, now=LATER + timedelta(minutes=60)) == 0
    assert inbox.acct.imap_uidvalidity == 8 and inbox.acct.imap_last_uid == 5
    assert len(_replies(db)) == 1 and _outcomes(db, lead, m.OutcomeEvent.REPLIED) == 1
    assert inbox.notified == [lead.id]


def test_a_crash_after_the_reply_is_stored_resumes_without_duplicating(inbox, monkeypatch):
    db, lead = inbox.db, inbox.leads[0]
    from app.workers import reply_tasks

    calls = []

    def enqueue(reply_id):
        calls.append(reply_id)
        if len(calls) == 1:
            raise RuntimeError("worker died here")

    monkeypatch.setattr(reply_tasks, "enqueue", enqueue)
    uid = deliver(inbox.acct, eml("reply", LEAD=lead.email))
    assert _poll(db) == 0
    assert len(_replies(db)) == 1 and lead.status is m.LeadStatus.CONTACTED
    # Security F4 changed this from "internal_error": a routing failure is now
    # recorded against the message, with an attempt count, and retried.
    assert inbox.acct.imap_last_error == f"route_failed uid={uid} attempt=1"
    assert inbox.acct.imap_last_uid == uid - 1
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 0, "resumed, not routed anew"
    assert len(_replies(db)) == 1 and len(calls) == 1, "not re-stored, not re-enqueued"
    assert _outcomes(db, lead, m.OutcomeEvent.REPLIED) == 1 and inbox.notified == [lead.id]
    assert _enrollment(db, lead).status is m.EnrollmentStatus.STOPPED
    assert inbox.acct.imap_last_error is None


@pytest.mark.parametrize("failure, code", [
    (imaplib.IMAP4.error("LOGIN failed for broken@mail.example.com"), "auth_failed"),
    (TimeoutError("timed out"), "timeout"),
    (ssl.SSLError("certificate verify failed"), "tls_failed"),
    (ConnectionRefusedError("refused"), "connect_failed"),
])
def test_a_failing_mailbox_does_not_stop_the_next_one(inbox, caplog, failure, code):
    db, lead = inbox.db, inbox.leads[0]
    inbox.acct.last_poll_at = NOW - timedelta(days=1)   # so the broken one is polled first
    broken = add_mailbox(db, inbox.user_id, "broken")
    FakeImap.boxes[broken.smtp_username]["fail"] = failure
    deliver(inbox.acct, eml("reply", LEAD=lead.email))
    with caplog.at_level("INFO"):
        assert _poll(db) == 1
    assert [c[1] for c in FakeImap.log if c[0] == "LOGIN"][0] == broken.smtp_username
    assert broken.imap_last_error == code and broken.is_active is True
    assert broken.last_read_at is None and lead.status is m.LeadStatus.REPLIED
    assert _replies(db)[0].message_id is None, "no threading headers: matched by the address"
    assert _enrollment(db, lead).status is m.EnrollmentStatus.STOPPED
    assert _enrollment(db, inbox.leads[1]).status is m.EnrollmentStatus.ACTIVE
    assert f"smtp_inbox_poll_failed mailbox_id={broken.id} reason={code}" in caplog.text
    assert f"smtp_inbox_poll mailbox_id={inbox.acct.id} outcome=ok new=1 routed=1" in caplog.text
    assert "matched_by=address" in caplog.text
    for private in ("mail.example.com", lead.email, "Re: hello", "sounds great"):
        assert private not in caplog.text


def test_a1_it_ships_switched_off_until_an_operator_turns_it_on(inbox):
    """Founder decision 2026-11-25: OFF by default; an operator turns it on in
    /admin/settings. With no stored setting nothing connects anywhere."""
    db, lead = inbox.db, inbox.leads[0]
    assert system_settings.DEFAULTS[smtp_inbox.FLAG][0] is False
    db.execute(delete(m.SystemSetting).where(m.SystemSetting.key == smtp_inbox.FLAG))
    db.commit()                                         # a deployment nobody has configured
    deliver(inbox.acct, eml("reply", LEAD=lead.email))
    assert _poll(db) == 0 and FakeImap.log == [] and inbox.connects == []
    assert _replies(db) == [] and inbox.acct.last_poll_at is None
    system_settings.set(db, smtp_inbox.FLAG, True)
    assert _poll(db) == 1 and lead.status is m.LeadStatus.REPLIED
