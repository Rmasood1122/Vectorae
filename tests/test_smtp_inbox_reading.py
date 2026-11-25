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
from sqlalchemy import select

from app.config import settings
from app.db import models as m
from app.integrations.outreach_base import SendResult
from app.services import sequence_engine as engine
from app.services import smtp_inbox, system_settings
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
    monkeypatch.setattr(smtp_inbox, "_connect", lambda host, address, port, seconds: (
        connects.append((host, address, port)), FakeImap(host, port))[1])
    monkeypatch.setattr(smtp_inbox.socket, "getaddrinfo", lambda host, port, *a, **k: [
        (2, 1, 6, "", (FakeImap.boxes.get("dns", {}).get(host, PUBLIC), port))])
    monkeypatch.setattr(outreach_tasks, "_get_channel", lambda s, account: fake_channel)
    notified = []
    monkeypatch.setattr(outreach_tasks, "_notify_new_reply",
                        lambda s, lead, *a: notified.append(lead.id))
    user_id = db_session.get(m.Product, verified_strategy.product_id).user_id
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


def test_dsn_without_an_original_id_needs_a_send_from_thisadd_mailbox(inbox):
    db, (lead0, lead1, lead2) = inbox.db, inbox.leads
    inbox.claude.reply_verdicts["address not found"] = "bounce"
    two = add_mailbox(db, inbox.user_id, "two")
    _poll(db)                                           # first poll of `two`: watermark only
    deliver(two, eml("dsn", LEAD=lead0.email))        # `two` never sent to lead0
    deliver(inbox.acct, eml("dsn", LEAD=lead1.email,  # somebody else's message bounced
                            ORIGINAL="Message-ID: <abc@elsewhere.example.com>\n"))
    deliver(inbox.acct, eml("dsn", LEAD=lead1.email, ACTION="delayed",
                            ORIGINAL=f"Message-ID: {inbox.sent[lead1.id].rfc_message_id}\n"))
    last = deliver(inbox.acct, eml("dsn", LEAD=lead2.email))
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 1
    reply, = _replies(db)
    assert reply.message_id == inbox.sent[lead2.id].id and lead2.status is m.LeadStatus.DROPPED
    assert lead0.status is m.LeadStatus.CONTACTED and lead1.status is m.LeadStatus.CONTACTED
    assert inbox.acct.imap_last_uid == last, "a discarded DSN is judged, not retried"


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


def test_hostile_messages_do_not_raise_and_are_capped(inbox):
    db, (lead0, lead1, lead2) = inbox.db, inbox.leads
    deliver(inbox.acct, eml("reply", LEAD=lead0.email, BODY=b"caf\xe9 \xff\x00 sounds great"))
    deliver(inbox.acct, eml("malformed", LEAD=lead1.email))
    deliver(inbox.acct, eml("reply", LEAD=lead2.email, BODY=b"y" * 5_000_000).replace(
        b"Subject: Re: hello", b"Subject: " + b"s" * 2000))
    assert _poll(db) == 3 and inbox.acct.imap_last_error is None
    replies = {r.lead_id: r for r in _replies(db)}
    assert "sounds great" in replies[lead0.id].body and "\x00" not in replies[lead0.id].body
    assert replies[lead1.id].body == "Happy to talk", "HTML to text, script dropped"
    assert ["<0.262144>" in c[2] for c in FakeImap.fetches("BODY.PEEK[]")] == [True] * 3
    for reply in replies.values():
        assert len(reply.subject) <= 500 and len(reply.from_address) <= 320
        assert len(reply.body) <= 262144


def test_the_run_stops_at_its_deadline_and_the_unpolled_go_first_next_time(inbox):
    db = inbox.db
    inbox.acct.last_poll_at = NOW - timedelta(days=2)
    second = add_mailbox(db, inbox.user_id, "two", last_poll_at=NOW - timedelta(days=1))
    _poll(db, clock=lambda: 1000 if ("LOGOUT",) in FakeImap.log else 0)
    assert [c[1] for c in FakeImap.log if c[0] == "LOGIN"] == [inbox.acct.smtp_username]
    _poll(db, now=LATER + timedelta(minutes=30))
    assert [c[1] for c in FakeImap.log if c[0] == "LOGIN"][1] == second.smtp_username


def test_the_kill_switch_and_inactive_mailboxes_are_respected(inbox):
    db = inbox.db
    assert system_settings.DEFAULTS[smtp_inbox.FLAG][0] is True
    inbox.acct.is_active = False
    db.commit()
    assert _poll(db) == 0
    inbox.acct.is_active = True
    system_settings.set(db, smtp_inbox.FLAG, False)
    db.commit()
    assert _poll(db) == 0 and FakeImap.log == []
    assert "poll-smtp-inboxes" in outreach_tasks.celery_app.conf.beat_schedule
    box = SimpleNamespace(imap_host=None, imap_port=None, smtp_host="smtp.office365.com")
    assert smtp_inbox.imap_endpoint(box) == ("outlook.office365.com", 993)
    box.imap_host = "in.example.com"
    assert smtp_inbox.imap_endpoint(box)[0] == "in.example.com"


# --- Security review (F1-F5): the server and every message are hostile ------------


def _forged(lead_email: str, body: str) -> bytes:
    """A stranger's ordinary mail with one header that claims a delivery failure."""
    return (f"From: Someone <attacker@elsewhere.example.net>\nTo: one@mail.example.com\n"
            f"Subject: hi\nMessage-ID: <{uuid.uuid4().hex}@elsewhere.example.net>\n"
            f"X-Failed-Recipients: {lead_email}\nContent-Type: text/plain\n\n{body}\n").encode()


def test_f1_one_header_cannot_forge_a_bounce_an_opt_out_or_a_reply(inbox, monkeypatch):
    db, (lead0, lead1, lead2) = inbox.db, inbox.leads
    monkeypatch.setattr(settings, "bounce_min_sends", 3)
    inbox.claude.reply_verdicts.update({"address not found": "bounce",
                                        "stop emailing me": "unsubscribe_request"})
    deliver(inbox.acct, _forged(lead0.email, "address not found"))
    deliver(inbox.acct, _forged(lead1.email, "please stop emailing me"))
    deliver(inbox.acct, _forged(lead2.email, "sounds great, call me"))
    # multipart/report from somebody who is not a mail system is not a report either
    last = deliver(inbox.acct, eml("dsn", LEAD=lead0.email).replace(
        b"Mail Delivery Subsystem <MAILER-DAEMON@mx.example.com>", b"a@elsewhere.example.net"))
    assert _poll(db) == 0
    assert _replies(db) == [] and FakeImap.fetches("BODY.PEEK[]") == []
    assert [lead.status for lead in inbox.leads] == [m.LeadStatus.CONTACTED] * 3
    assert db.execute(select(m.SuppressionEntry)).scalars().all() == []
    assert inbox.strategy.campaign_state != engine.CAMPAIGN_PAUSED_BOUNCE
    assert inbox.acct.imap_last_uid == last and inbox.notified == []


def test_f1_a_real_report_is_a_bounce_whatever_its_text_says(inbox, monkeypatch):
    db, lead = inbox.db, inbox.leads[0]
    monkeypatch.setattr(outreach_tasks, "classify_reply",
                        lambda *a, **k: pytest.fail("the model must not judge a report"))
    deliver(inbox.acct, eml("dsn", LEAD=lead.email).replace(
        b"address not found.", b"stop emailing me, unsubscribe me. Sounds great, call me."))
    assert _poll(db) == 1
    assert _replies(db)[0].classification == "bounce" and lead.status is m.LeadStatus.DROPPED
    assert db.execute(select(m.SuppressionEntry)).scalars().all() == []
    assert _outcomes(db, lead, m.OutcomeEvent.REPLIED) == 0 and inbox.notified == []


def test_f3_report_shaped_junk_cannot_starve_a_real_opt_out(inbox):
    db, lead = inbox.db, inbox.leads[0]
    inbox.claude.reply_verdicts["stop emailing me"] = "unsubscribe_request"
    for _ in range(smtp_inbox.MAX_DSN_FETCHES + 10):       # structural, but about nobody's send
        deliver(inbox.acct, eml("dsn", LEAD="nobody@nowhere.example.org"))
    last = deliver(inbox.acct, eml("reply", LEAD=lead.email, BODY="stop emailing me"))
    assert _poll(db) == 1
    assert _outcomes(db, lead, m.OutcomeEvent.UNSUBSCRIBED) == 1
    bodies = FakeImap.fetches("BODY.PEEK[]")
    assert bodies[0][1] == str(last), "the reply is opened before any report"
    assert len(bodies) == 1 + smtp_inbox.MAX_DSN_FETCHES, "report bodies have their own bound"
    assert inbox.acct.imap_last_uid == last and inbox.acct.imap_last_error is None


def test_f2_a_server_that_ignores_the_size_asked_for_is_not_believed(inbox, monkeypatch):
    db, lead = inbox.db, inbox.leads[0]
    real, parsed = FakeImap.uid, []

    def uid(self, command, *args):                  # answers BODY.PEEK[]<0.262144> with it all
        if command == "FETCH" and "BODY.PEEK[]" in args[1]:
            raw, _ = self.box["msgs"][int(args[0])]
            self.log.append((command, *args))
            return "OK", [(b"1 (UID %d BODY[] {%d}" % (int(args[0]), len(raw)), raw), b")"]
        return real(self, command, *args)

    monkeypatch.setattr(FakeImap, "uid", uid)
    parse = smtp_inbox.email.message_from_bytes
    monkeypatch.setattr(smtp_inbox.email, "message_from_bytes",
                        lambda raw, **k: (parsed.append(len(raw)), parse(raw, **k))[1])
    big = deliver(inbox.acct, eml("reply", LEAD=lead.email, BODY=b"y" * 2_000_000))
    assert _poll(db) == 0 and _replies(db) == []
    assert max(parsed) <= smtp_inbox.HEADER_CAP, "the oversized body was never parsed"
    assert inbox.acct.imap_last_error == f"response_too_large uid={big} attempt=1"
    monkeypatch.setattr(smtp_inbox, "MAX_MESSAGE_BYTES", 1_000_000)    # RFC822.SIZE says 2 MB
    FakeImap.log.clear()
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 0
    assert FakeImap.fetches("BODY.PEEK[]") == [] and inbox.acct.imap_last_uid == big
    assert inbox.acct.imap_last_error == "message_skipped"


def test_f2_the_guard_refuses_a_literal_before_reading_it_and_caps_the_connection():
    import io

    class Plain(smtp_inbox._Guard, imaplib.IMAP4):   # the same mixin, without a socket
        def __init__(self, data: bytes) -> None:
            self.file = io.BytesIO(data)

    conn = Plain(b"x" * 100)
    conn.max_literal = 10
    with pytest.raises(smtp_inbox._Failed, match="response_too_large"):
        conn.read(200 * 1024 * 1024)                 # what the server ANNOUNCED
    assert conn.file.tell() == 0, "nothing was read, so nothing was allocated"
    assert conn.read(10) == b"x" * 10
    conn = Plain(b"line\r\n" * 4)
    conn._left = 13                                   # the whole connection's allowance
    assert conn.readline() == b"line\r\n" and conn.readline() == b"line\r\n"
    with pytest.raises(smtp_inbox._Failed, match="response_too_large"):
        conn.readline()


def test_f2_the_watchdog_cuts_a_socket_that_is_still_open():
    import socket

    ours, theirs = socket.socketpair()               # no network: a pair inside this process
    holder = SimpleNamespace(timed_out=False)
    timer = smtp_inbox._watchdog(holder, ours, 0)
    timer.join()
    assert holder.timed_out is True and ours.recv(1) == b"", "a blocked read now returns"
    ours.close()
    theirs.close()


def _nested(lead_email: str, levels: int = 3000) -> bytes:
    parts = [f"From: {lead_email}\nTo: one@mail.example.com\nSubject: x\n"
             f"Message-ID: <{uuid.uuid4().hex}@mail.example.com>\n"]
    parts += [f'Content-Type: multipart/mixed; boundary="b{i}"\n\n--b{i}\n' for i in range(levels)]
    return "".join([*parts, "Content-Type: text/plain\n\nhi\n"]).encode()


def test_f4_a_poison_message_is_skipped_and_the_mailbox_keeps_going(inbox, caplog):
    db, (lead0, lead1, _) = inbox.db, inbox.leads
    inbox.claude.reply_verdicts["stop emailing me"] = "unsubscribe_request"
    poison = deliver(inbox.acct, _nested(lead0.email))
    last = deliver(inbox.acct, eml("reply", LEAD=lead1.email, BODY="stop emailing me"))
    with caplog.at_level("INFO"):
        assert _poll(db) == 1
    assert _outcomes(db, lead1, m.OutcomeEvent.UNSUBSCRIBED) == 1
    assert inbox.acct.imap_last_uid == last and inbox.acct.imap_last_error == "message_skipped"
    assert (f"smtp_inbox_message_skipped mailbox_id={inbox.acct.id} uid={poison} "
            "error_type=RecursionError") in caplog.text
    assert "skipped=1" in caplog.text and lead0.email not in caplog.text
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 0
    assert inbox.acct.imap_last_error is None and inbox.acct.is_active is True


def test_f4_a_routing_failure_is_retried_a_bounded_number_of_times(inbox, monkeypatch):
    db, (lead0, lead1, _) = inbox.db, inbox.leads
    real = outreach_tasks.route_inbound_impl

    def route(session, inbound, *args, **kwargs):
        if inbound.from_address == lead0.email:
            raise RuntimeError("database is away")
        return real(session, inbound, *args, **kwargs)

    monkeypatch.setattr(outreach_tasks, "route_inbound_impl", route)
    stuck = deliver(inbox.acct, eml("reply", LEAD=lead0.email))
    deliver(inbox.acct, eml("reply", LEAD=lead1.email))
    for attempt in (1, 2, 3):                        # not skipped: it may be transient
        routed = _poll(db, now=LATER + timedelta(minutes=30 * attempt))
        assert routed == (1 if attempt == 1 else 0), "the message behind it is not held up"
        assert inbox.acct.imap_last_error == f"route_failed uid={stuck} attempt={attempt}"
        assert inbox.acct.imap_last_uid == stuck - 1 and lead1.status is m.LeadStatus.REPLIED
    assert _poll(db, now=LATER + timedelta(minutes=120)) == 0     # ...but not for ever
    assert inbox.acct.imap_last_uid == stuck + 1
    assert inbox.acct.imap_last_error == "message_skipped"
    assert len(_replies(db)) == 1 and _outcomes(db, lead1, m.OutcomeEvent.REPLIED) == 1


@pytest.mark.parametrize("smtp_host, expected", [
    ("smtp.com", "smtp.com"), ("smtp.co.uk", "smtp.co.uk"), ("smtp.ne.jp", "smtp.ne.jp"),
    ("smtp.internal", "smtp.internal"), ("smtp.10.0.0.1", "smtp.10.0.0.1"),
    ("169.254.169.254", "169.254.169.254"), ("mail.example.com", "mail.example.com"),
    ("smtp.example.co.uk", "imap.example.co.uk"),
    ("SMTP.Mail.Example.com.", "imap.mail.example.com"),
])
def test_f5_the_imap_host_is_never_somebody_elses_domain(smtp_host, expected):
    box = SimpleNamespace(imap_host=None, imap_port=None, smtp_host=smtp_host)
    assert smtp_inbox.imap_endpoint(box) == (expected, 993)


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "192.168.1.9",
                                     "0.0.0.0", "224.0.0.1", "::1", "fe80::1", "::ffff:10.0.0.5"])
def test_f5_a_host_that_resolves_inward_is_refused_and_backs_off(inbox, address):
    db = inbox.db
    FakeImap.boxes["dns"] = {"imap.example.com": address}
    deliver(inbox.acct, eml("reply", LEAD=inbox.leads[0].email))
    assert _poll(db) == 0 and inbox.connects == [], "no connection, so no credentials sent"
    assert inbox.acct.imap_last_error == "host_not_allowed" and inbox.acct.is_active is True
    FakeImap.boxes["dns"] = {}
    assert _poll(db, now=LATER + timedelta(hours=23)) == 0 and inbox.connects == []
    assert _poll(db, now=LATER + timedelta(hours=25)) == 1


def test_f5_tcp_goes_to_the_validated_address_and_tls_checks_the_name(monkeypatch):
    seen = {}
    sock = SimpleNamespace(do_handshake=lambda: None, close=lambda: None)
    monkeypatch.setattr(smtp_inbox.socket, "create_connection",
                        lambda address, timeout: seen.update(tcp=address) or "raw")
    monkeypatch.setattr(smtp_inbox, "_watchdog", lambda conn, s, seconds: seen.update(
        cut_after=seconds) or SimpleNamespace(cancel=lambda: None))
    conn = object.__new__(smtp_inbox._GuardedImap)
    conn.host, conn.port, conn._address, conn._seconds = "imap.example.com", 993, PUBLIC, 60
    conn.ssl_context = SimpleNamespace(wrap_socket=lambda raw, **k: seen.update(tls=k) or sock)
    assert conn._create_socket(15) is sock
    assert seen["tcp"] == (PUBLIC, 993) and seen["tls"]["server_hostname"] == "imap.example.com"
    assert seen["cut_after"] == 60


def test_a_refused_login_is_not_retried_every_sweep(inbox):
    db = inbox.db
    FakeImap.boxes[inbox.acct.smtp_username]["fail"] = imaplib.IMAP4.error("LOGIN failed")
    logins = lambda: len([c for c in FakeImap.log if c[0] == "LOGIN"])   # noqa: E731
    _poll(db)
    assert inbox.acct.imap_last_error == "auth_failed" and logins() == 1
    _poll(db, now=LATER + timedelta(minutes=30))
    _poll(db, now=LATER + timedelta(hours=23))
    assert logins() == 1 and inbox.acct.is_active is True, "one refusal, one attempt a day"
    _poll(db, now=LATER + timedelta(hours=25))
    assert logins() == 2
