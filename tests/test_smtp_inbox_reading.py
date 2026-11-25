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
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import delete, event, select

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
    assert inbox.connects == [("smtp.example.com", PUBLIC, 993)], "the validated address"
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
    inbox.acct.is_active = False
    db.commit()
    assert _poll(db) == 0
    inbox.acct.is_active = True
    system_settings.set(db, smtp_inbox.FLAG, False)
    db.commit()
    assert _poll(db) == 0 and FakeImap.log == []
    assert "poll-smtp-inboxes" in outreach_tasks.celery_app.conf.beat_schedule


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


# --- Review round 2 (A3-A5): empty answers, the per-run bounds, the task's time limit ---


def _answer(monkeypatch, kind: str, uid_: int, how: str) -> None:
    """Make the server answer `kind` ("HEADER.FIELDS" | "BODY.PEEK[]") for one UID
    the way real servers do when there is nothing to send."""
    real = FakeImap.uid

    def uid(self, command, *args):
        if how == "gone" and command == "FETCH" and kind in args[1]:
            self.box["msgs"].pop(uid_, None)        # left INBOX since the search
        out = real(self, command, *args)
        if command != "FETCH" or kind not in args[1] or how == "gone":
            return out
        status, data = out
        for i, item in enumerate(data):
            if isinstance(item, tuple) and b"UID %d " % uid_ in item[0]:
                head = item[0].rsplit(b"{", 1)[0]
                data[i:i + 2] = {"nil": [head + b"NIL)"], "quoted": [head + b'"")'],
                                 "empty": [(head + b"{0}", b""), b")"]}[how]
                break
        return status, data

    monkeypatch.setattr(FakeImap, "uid", uid)


@pytest.mark.parametrize("how", ["gone", "nil", "quoted", "empty"])
def test_a3_an_empty_body_answer_is_never_stored_or_routed_as_a_reply(inbox, monkeypatch, caplog,
                                                                      how):
    """Real imaplib answers `UID FETCH` of a UID that has left INBOX with `OK, [None]`.
    That is not an empty reply. The watermark passes it -- the message is gone, and
    retrying it for ever is the F4 failure mode -- and the log says which."""
    db, (lead0, lead1, _) = inbox.db, inbox.leads
    monkeypatch.setattr(outreach_tasks, "classify_reply", lambda *a, **k: "interested")
    gone = deliver(inbox.acct, eml("reply", LEAD="colleague@elsewhere.example.com", EXTRA=(
        f"In-Reply-To: {inbox.sent[lead0.id].rfc_message_id}\n")))
    last = deliver(inbox.acct, eml("reply", LEAD=lead1.email))
    _answer(monkeypatch, "BODY.PEEK[]", gone, how)
    with caplog.at_level("INFO"):
        assert _poll(db) == 1
    assert [r.lead_id for r in _replies(db)] == [lead1.id], "nothing stored for the empty one"
    assert lead0.status is m.LeadStatus.CONTACTED
    assert _enrollment(db, lead0).status is m.EnrollmentStatus.ACTIVE
    assert _outcomes(db, lead0, m.OutcomeEvent.REPLIED) == 0 and inbox.notified == [lead1.id]
    assert (f"smtp_inbox_message_skipped mailbox_id={inbox.acct.id} uid={gone} "
            "error_type=empty_body") in caplog.text
    assert inbox.acct.imap_last_uid == last and inbox.acct.imap_last_error == "message_skipped"
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 0 and len(_replies(db)) == 1


@pytest.mark.parametrize("how", ["nil", "quoted", "empty"])
def test_a3_a_header_answer_without_a_literal_is_logged_and_counted(inbox, monkeypatch, caplog,
                                                                    how):
    db, (lead0, lead1, _) = inbox.db, inbox.leads
    blank = deliver(inbox.acct, eml("reply", LEAD=lead0.email))
    last = deliver(inbox.acct, eml("reply", LEAD=lead1.email))
    _answer(monkeypatch, "HEADER.FIELDS", blank, how)
    with caplog.at_level("INFO"):
        assert _poll(db) == 1
    assert [r.lead_id for r in _replies(db)] == [lead1.id]
    assert [c[1] for c in FakeImap.fetches("BODY.PEEK[]")] == [str(last)], "never opened"
    assert (f"smtp_inbox_message_skipped mailbox_id={inbox.acct.id} uid={blank} "
            "error_type=no_header") in caplog.text
    assert "new=2 routed=1 skipped=1" in caplog.text
    assert inbox.acct.imap_last_uid == last and inbox.acct.imap_last_error == "message_skipped"
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 0 and len(_replies(db)) == 1


def test_a3_a_uid_the_server_leaves_out_of_a_header_fetch_is_logged_and_counted(inbox, monkeypatch,
                                                                              caplog):
    """The search named it and the header FETCH said nothing about it at all (it left
    INBOX in between, or the server chose to). Passed, but never silently."""
    db, (lead0, lead1, _) = inbox.db, inbox.leads
    absent = deliver(inbox.acct, eml("reply", LEAD=lead0.email))
    last = deliver(inbox.acct, eml("reply", LEAD=lead1.email))
    _answer(monkeypatch, "HEADER.FIELDS", absent, "gone")
    with caplog.at_level("INFO"):
        assert _poll(db) == 1
    assert [r.lead_id for r in _replies(db)] == [lead1.id]
    assert [c[1] for c in FakeImap.fetches("BODY.PEEK[]")] == [str(last)], "never opened"
    assert (f"smtp_inbox_message_skipped mailbox_id={inbox.acct.id} uid={absent} "
            "error_type=no_answer") in caplog.text
    assert "new=2 routed=1 skipped=1" in caplog.text
    assert inbox.acct.imap_last_uid == last and inbox.acct.imap_last_error == "message_skipped"
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 0 and len(_replies(db)) == 1


def test_a5_the_time_limit_is_not_swallowed_while_closing_a_failed_connection(inbox, monkeypatch):
    db = inbox.db
    FakeImap.boxes[inbox.acct.smtp_username]["fail"] = imaplib.IMAP4.error("LOGIN failed")

    def shutdown(self):
        raise SoftTimeLimitExceeded()

    monkeypatch.setattr(FakeImap, "shutdown", shutdown)
    with pytest.raises(SoftTimeLimitExceeded):
        _poll(db)
    db.expire_all()
    assert inbox.acct.imap_last_error is None, "the task ran out of time; the mailbox did not fail"


def _three_replies(inbox) -> list[int]:
    return [deliver(inbox.acct, eml("reply", LEAD=lead.email)) for lead in inbox.leads]


def _each_lead_replied_exactly_once(inbox) -> None:
    db = inbox.db
    assert sorted(r.lead_id for r in _replies(db)) == sorted(lead.id for lead in inbox.leads)
    assert [_outcomes(db, lead, m.OutcomeEvent.REPLIED) for lead in inbox.leads] == [1, 1, 1]
    assert sorted(inbox.notified) == sorted(lead.id for lead in inbox.leads)
    assert _poll(db, now=LATER + timedelta(hours=2)) == 0 and len(_replies(db)) == 3


def test_a4_the_routed_cap_loses_nothing_and_routes_nothing_twice(inbox, monkeypatch):
    db = inbox.db
    monkeypatch.setattr(smtp_inbox, "MAX_ROUTED", 2)
    uids = _three_replies(inbox)
    assert _poll(db) == 2
    assert inbox.acct.imap_last_uid == uids[1] and inbox.acct.imap_last_error is None
    assert len(FakeImap.fetches("BODY.PEEK[]")) == 2, "the third is not opened this run"
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 1
    assert inbox.acct.imap_last_uid == uids[2]
    _each_lead_replied_exactly_once(inbox)


def test_a4_the_header_cap_loses_nothing_and_routes_nothing_twice(inbox, monkeypatch):
    db = inbox.db
    monkeypatch.setattr(smtp_inbox, "MAX_HEADERS", 2)
    monkeypatch.setattr(smtp_inbox, "HEADER_BATCH", 1)
    private = deliver(inbox.acct, eml("unrelated"))
    uids = _three_replies(inbox)
    assert _poll(db) == 1
    assert [c[1] for c in FakeImap.fetches("HEADER.FIELDS")] == [str(private), str(uids[0])]
    assert inbox.acct.imap_last_uid == uids[0], "never past a message whose header is unread"
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 2
    assert inbox.acct.imap_last_uid == uids[2]
    _each_lead_replied_exactly_once(inbox)


def test_a4_the_mailbox_deadline_loses_nothing_and_routes_nothing_twice(inbox):
    db = inbox.db
    uids = _three_replies(inbox)
    late = smtp_inbox.MAILBOX_SOFT_SECONDS + 1          # the clock jumps once a body is read
    assert _poll(db, clock=lambda: late if FakeImap.fetches("BODY.PEEK[]") else 0) == 1
    assert inbox.acct.imap_last_uid == uids[0] and inbox.acct.imap_last_error is None
    assert inbox.acct.last_read_at is not None, "a mailbox cut short is not a failed mailbox"
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 2
    assert inbox.acct.imap_last_uid == uids[2]
    _each_lead_replied_exactly_once(inbox)


@pytest.mark.parametrize("where", ["route_inbound_impl", "_header_facts", "_parse"])
def test_a5_the_tasks_soft_time_limit_is_not_swallowed_as_a_mailbox_error(inbox, monkeypatch,
                                                                         where):
    """Celery raises SoftTimeLimitExceeded INSIDE whatever is running. It is the
    task being told to stop, not this mailbox's fault and not this message's."""
    db, lead = inbox.db, inbox.leads[0]
    uid = deliver(inbox.acct, eml("reply", LEAD=lead.email))

    def out_of_time(*args, **kwargs):
        raise SoftTimeLimitExceeded()

    with monkeypatch.context() as patch:
        patch.setattr(outreach_tasks if where == "route_inbound_impl" else smtp_inbox, where,
                      out_of_time)
        with pytest.raises(SoftTimeLimitExceeded):
            _poll(db)
    db.expire_all()
    assert inbox.acct.imap_last_error is None and inbox.acct.imap_last_uid == uid - 1
    assert _replies(db) == [] and ("SHUTDOWN",) in FakeImap.log
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 1, "read again once the claim lapses"
    assert len(_replies(db)) == 1 and lead.status is m.LeadStatus.REPLIED


# --- Re-audit (N1-N4, L1): what a stranger, or a lead, can do with mail they write ---

STRANGER = b"Mail Delivery Subsystem <mailer-daemon@attacker.example.net>"


def _forged_report(lead_email: str, **fields) -> bytes:
    """A structural report anyone can write: their own domain, no original Message-ID."""
    return eml("dsn", LEAD=lead_email, **fields).replace(
        b"Mail Delivery Subsystem <MAILER-DAEMON@mx.example.com>", STRANGER)


def _suppressed(db) -> list[str]:
    return sorted(s.email for s in db.execute(select(m.SuppressionEntry)).scalars())


def test_n1_a_recipient_only_bounce_drops_its_lead_but_cannot_pause_the_campaign(inbox,
                                                                                monkeypatch):
    """A report with no Message-ID of ours proves only that its sender knows the lead's
    address. It still drops that ONE lead (accepted: see the spec), but it is not
    evidence about the campaign: it never counts toward the bounce-rate pause."""
    db, (lead0, lead1, _) = inbox.db, inbox.leads
    monkeypatch.setattr(settings, "bounce_min_sends", 3)
    deliver(inbox.acct, _forged_report(lead0.email))
    assert _poll(db) == 1
    assert lead0.status is m.LeadStatus.DROPPED and _enrollment(db, lead0).stop_reason == "bounced"
    assert inbox.strategy.campaign_state != engine.CAMPAIGN_PAUSED_BOUNCE
    outcome = db.execute(select(m.Outcome).where(
        m.Outcome.lead_id == lead0.id, m.Outcome.event == m.OutcomeEvent.BOUNCED)).scalar_one()
    assert outcome.meta_json["evidence"] == "recipient_only"
    deliver(inbox.acct, eml("dsn", LEAD=lead1.email,     # proven by OUR Message-ID: counts
                            ORIGINAL=f"Message-ID: {inbox.sent[lead1.id].rfc_message_id}\n"))
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 1
    assert inbox.strategy.campaign_state == engine.CAMPAIGN_PAUSED_BOUNCE
    assert "(1/3)" in inbox.strategy.campaign_pause_reason, "the unproven one is not counted"


def test_n1_repeat_reports_about_one_lead_bounce_it_once(inbox):
    db, lead = inbox.db, inbox.leads[0]
    for _ in range(5):
        last = deliver(inbox.acct, _forged_report(lead.email))
    proven = eml("dsn", LEAD=lead.email,
                 ORIGINAL=f"Message-ID: {inbox.sent[lead.id].rfc_message_id}\n")
    assert _poll(db) == 1
    last = deliver(inbox.acct, proven)
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 0
    assert _outcomes(db, lead, m.OutcomeEvent.BOUNCED) == 1 and len(_replies(db)) == 1
    assert inbox.acct.imap_last_uid == last and inbox.acct.imap_last_error is None


def test_n1_recipient_only_bounces_are_capped_per_sweep_and_the_rest_wait_in_order(inbox,
                                                                                  monkeypatch):
    db = inbox.db
    monkeypatch.setattr(smtp_inbox, "MAX_UNPROVEN_BOUNCES", 1)
    uids = [deliver(inbox.acct, _forged_report(lead.email)) for lead in inbox.leads]
    behind = deliver(inbox.acct, eml("unrelated"))
    for sweep, lead in enumerate(inbox.leads):
        assert _poll(db, now=LATER + timedelta(minutes=30 * sweep)) == 1
        assert lead.status is m.LeadStatus.DROPPED
        assert [x.status for x in inbox.leads[sweep + 1:]] == (
            [m.LeadStatus.CONTACTED] * (2 - sweep)), "not dropped, not skipped past: waiting"
        assert inbox.acct.imap_last_uid == (uids[sweep] if sweep < 2 else behind)
        assert inbox.acct.imap_last_error is None
    assert [_outcomes(db, lead, m.OutcomeEvent.BOUNCED) for lead in inbox.leads] == [1, 1, 1]


def test_n2_a_forged_report_reusing_a_stored_message_id_cannot_opt_out_another_lead(inbox):
    db, (victim, attacker, _) = inbox.db, inbox.leads
    inbox.claude.reply_verdicts["stop emailing me"] = "unsubscribe_request"
    deliver(inbox.acct, eml("reply", LEAD=attacker.email, BODY="stop emailing me", RID="chosen"))
    _poll(db)
    assert _suppressed(db) == [attacker.email]
    deliver(inbox.acct, _forged_report(victim.email, RID="chosen").replace(
        b"@mx.example.com>", b"@mail.example.com>"))    # the same Message-ID, naming the victim
    _poll(db, now=LATER + timedelta(minutes=30))
    assert _suppressed(db) == [attacker.email], "no suppression from a report, ever"
    assert _outcomes(db, victim, m.OutcomeEvent.UNSUBSCRIBED) == 0
    assert _outcomes(db, victim, m.OutcomeEvent.REPLIED) == 0 and victim.id not in inbox.notified
    assert victim.status is not m.LeadStatus.REPLIED
    assert sorted(r.classification for r in _replies(db)) == ["bounce", "unsubscribe_request"]


def test_n2_a_second_mail_reusing_a_message_id_is_routed_not_taken_for_a_resume(inbox):
    db, lead = inbox.db, inbox.leads[0]
    inbox.claude.reply_verdicts["stop emailing me"] = "unsubscribe_request"
    deliver(inbox.acct, eml("reply", LEAD=lead.email, RID="same"))                  # interested
    _poll(db)
    deliver(inbox.acct, eml("reply", LEAD=lead.email, RID="same", BODY="stop emailing me"))
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 1
    assert len(_replies(db)) == 2 and _suppressed(db) == [lead.email], "the opt-out is honoured"


def test_n3_a_control_character_in_from_never_reaches_the_database(inbox):
    """psycopg2 refuses a NUL in a bound string; SQLite does not, so that refusal is
    emulated. The poll used to fail there every sweep with the watermark stuck."""
    db, lead = inbox.db, inbox.leads[1]
    inbox.claude.reply_verdicts["stop emailing me"] = "unsubscribe_request"

    def refuse_nul(conn, cursor, statement, parameters, context, executemany):
        flat = parameters if isinstance(parameters, (list, tuple)) else list(parameters.values())
        if any(isinstance(p, str) and chr(0) in p for p in flat):
            raise ValueError("A string literal cannot contain NUL (0x00) characters.")

    event.listen(db.get_bind(), "before_cursor_execute", refuse_nul)
    try:
        deliver(inbox.acct, b"From: <a" + bytes(1) + b"b@stranger.example.net>\nSubject: x\n\nhi\n")
        deliver(inbox.acct, eml("reply", LEAD=lead.email, BODY="stop\x00 emailing me").replace(
            lead.email.encode(), lead.email.encode().replace(b"@", b"\x00\x07@")))
        last = deliver(inbox.acct, eml("unrelated"))
        assert _poll(db) == 1
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", refuse_nul)
    assert _suppressed(db) == [lead.email] and _replies(db)[0].from_address == lead.email
    assert inbox.acct.imap_last_uid == last and inbox.acct.imap_last_error is None


def test_n3_a_failure_while_judging_a_header_is_retried_then_skipped_and_blinds_nothing(
        inbox, monkeypatch):
    db, lead = inbox.db, inbox.leads[0]
    real = smtp_inbox._candidate

    def judge(session, owned, own, facts):
        if facts["sender"] == "poison@elsewhere.example.net":
            raise ValueError("the database refused this value")
        return real(session, owned, own, facts)

    monkeypatch.setattr(smtp_inbox, "_candidate", judge)
    stuck = deliver(inbox.acct, eml("reply", LEAD="poison@elsewhere.example.net"))
    last = deliver(inbox.acct, eml("reply", LEAD=lead.email))
    for attempt in (1, 2, 3):
        routed = _poll(db, now=LATER + timedelta(minutes=30 * attempt))
        assert routed == (1 if attempt == 1 else 0), "the reply behind it is not held up"
        assert inbox.acct.imap_last_error == f"judge_failed uid={stuck} attempt={attempt}"
        assert inbox.acct.imap_last_uid == stuck - 1
    assert _poll(db, now=LATER + timedelta(minutes=120)) == 0
    assert inbox.acct.imap_last_uid == last and inbox.acct.imap_last_error == "message_skipped"
    assert len(_replies(db)) == 1 and _outcomes(db, lead, m.OutcomeEvent.REPLIED) == 1


def test_n4_the_deadline_is_checked_between_headers_and_keeps_what_was_judged(inbox, monkeypatch):
    db, lead = inbox.db, inbox.leads[0]
    uids = [deliver(inbox.acct, eml("unrelated")) for _ in range(3)]
    reply = deliver(inbox.acct, eml("reply", LEAD=lead.email))
    real, judged = smtp_inbox._header_facts, []
    monkeypatch.setattr(smtp_inbox, "_header_facts", lambda raw: (judged.append(1), real(raw))[1])
    late = smtp_inbox.MAILBOX_SOFT_SECONDS + 1
    assert _poll(db, clock=lambda: late if len(judged) >= 2 else 0) == 0
    assert len(judged) == 2 and inbox.acct.imap_last_uid == uids[1], "not stuck behind them"
    assert _poll(db, now=LATER + timedelta(minutes=30)) == 1
    assert inbox.acct.imap_last_uid == reply and len(_replies(db)) == 1


def test_n4_a_time_limit_while_judging_headers_keeps_the_watermark_it_had_earned(inbox,
                                                                                 monkeypatch):
    db = inbox.db
    first = deliver(inbox.acct, eml("unrelated"))
    deliver(inbox.acct, eml("reply", LEAD="slow@elsewhere.example.net"))
    real = smtp_inbox._header_facts

    def facts(raw):
        if b"slow@" in raw:
            raise SoftTimeLimitExceeded()
        return real(raw)

    monkeypatch.setattr(smtp_inbox, "_header_facts", facts)
    with pytest.raises(SoftTimeLimitExceeded):
        _poll(db)
    db.expire_all()
    assert inbox.acct.imap_last_uid == first, "what was judged before the limit is not re-read"


def test_a_goodbye_that_fails_still_releases_the_connection(inbox, monkeypatch):
    db, lead = inbox.db, inbox.leads[0]
    monkeypatch.setattr(FakeImap, "logout", lambda self: (_ for _ in ()).throw(OSError("gone")))
    deliver(inbox.acct, eml("reply", LEAD=lead.email))
    assert _poll(db) == 1 and inbox.acct.imap_last_error is None
    assert ("SHUTDOWN",) in FakeImap.log, "the watchdog timer and the socket are released"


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
    assert parsed == [], "the oversized body was never parsed (nor, since N4, any header)"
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
    # Requirement changed by the re-audit (L1, 2026-11-25): `smtp.<x>` -> `imap.<x>` was a
    # guess, and under a suffix anyone can register (herokuapp.com, github.io, uk.com,
    # vercel.app) it handed the mailbox's credentials to a stranger. Only named providers
    # are mapped now; every other host is read where it sends, or needs `imap_host`.
    ("smtp.gmail.com", "imap.gmail.com"), ("smtp.zoho.com", "imap.zoho.com"),
    ("smtppro.zoho.com", "imappro.zoho.com"), ("smtp.zoho.eu", "imap.zoho.eu"),
    ("smtppro.zoho.eu", "imappro.zoho.eu"), ("smtp.zoho.in", "imap.zoho.in"),
    ("smtppro.zoho.in", "imappro.zoho.in"), ("smtp.zoho.com.au", "imap.zoho.com.au"),
    ("smtp.office365.com", "outlook.office365.com"),
    ("SMTP-mail.Outlook.com.", "outlook.office365.com"),
    ("smtp.example.co.uk", "smtp.example.co.uk"), ("smtp.herokuapp.com", "smtp.herokuapp.com"),
    ("smtp.github.io", "smtp.github.io"), ("smtp.uk.com", "smtp.uk.com"),
    ("smtp.vercel.app", "smtp.vercel.app"), ("smtp.com", "smtp.com"),
    ("smtp.office365.com.evil.example.net", "smtp.office365.com.evil.example.net"),
    ("smtp.gmail.com.evil.example.net", "smtp.gmail.com.evil.example.net"),
    ("169.254.169.254", "169.254.169.254"), ("Mail.Example.com.", "mail.example.com"),
])
def test_f5_the_imap_host_is_never_somebody_elses_domain(smtp_host, expected):
    box = SimpleNamespace(imap_host=None, imap_port=None, smtp_host=smtp_host)
    assert smtp_inbox.imap_endpoint(box) == (expected, 993)
    box.imap_host = "in.example.com"                # what the user named always wins
    assert smtp_inbox.imap_endpoint(box) == ("in.example.com", 993)


def test_l1_a_relay_with_no_inbox_is_not_connected_to_and_backs_off(inbox):
    db = inbox.db
    inbox.acct.smtp_host = "smtp-relay.gmail.com"
    db.commit()
    with pytest.raises(smtp_inbox._Failed, match="no_inbox"):
        smtp_inbox.imap_endpoint(inbox.acct)
    assert _poll(db) == 0 and inbox.connects == [] and FakeImap.log == []
    assert inbox.acct.imap_last_error == "no_inbox" and inbox.acct.is_active is True
    assert _poll(db, now=LATER + timedelta(hours=23)) == 0 and inbox.connects == []


def test_n4_header_parsing_is_linear_and_bounded_whatever_the_server_sends(monkeypatch):
    """policy.default's address grammar is quadratic in a From of commas (60 KB: ~30 s).
    No grammar is run over more than VALUE_CAP characters, whatever the size sent, and
    the email parser is not used on a header literal at all."""
    seen = []
    real = smtp_inbox.parseaddr
    monkeypatch.setattr(smtp_inbox, "parseaddr", lambda value: (seen.append(len(value)),
                                                                 real(value))[1])
    monkeypatch.setattr(smtp_inbox.email, "message_from_bytes",
                        lambda *a, **k: pytest.fail("the email parser saw a header literal"))
    for size in (1_000, 16_000, 60_000):
        for unit in (b",", b'"', b",,,,,,,,\r\n "):
            facts = smtp_inbox._header_facts(b"From: " + unit * (size // len(unit)) + b"\r\n\r\n")
            assert facts["sender"] == ""
    assert max(seen) <= smtp_inbox.VALUE_CAP, "the cost cannot grow with what was sent"
    facts = smtp_inbox._header_facts(
        b"Content-Type: Multipart/Report;\r\n\tboundary=x\r\nIn-Reply-To: <a@b.example>\r\n"
        b"From: =?utf-8?q?J=C3=BCrgen?= <Lead\x00@Example.com>\r\nFrom: <second@example.com>\r\n"
        b"References: <c@d.example>\r\n <e@f.example>\r\n\r\nFrom: <body@example.com>\r\n")
    assert facts == {"raw_sender": "Lead@Example.com", "sender": "lead@example.com",
                     "type": "multipart/report; boundary=x",
                     "ids": ["<a@b.example>", "<c@d.example>", "<e@f.example>"]}
    late = b"X-Pad: " + b"p" * smtp_inbox.HEADER_PARSE_CAP + b"\r\nFrom: <late@example.com>\r\n\r\n"
    assert smtp_inbox._header_facts(late)["sender"] == "", "past the cap: not read"


def test_a_watchdog_cut_while_connecting_is_a_timeout_not_a_connection_failure(monkeypatch):
    def cut(self, *args, **kwargs):                  # the watchdog fired during the greeting
        self.timed_out = True
        raise BrokenPipeError()

    monkeypatch.setattr(imaplib.IMAP4_SSL, "__init__", cut)
    with pytest.raises(smtp_inbox._Failed, match="timeout"):
        smtp_inbox._GuardedImap("imap.example.com", PUBLIC, 993, 60)
    monkeypatch.setattr(imaplib.IMAP4_SSL, "__init__",
                        lambda self, *a, **k: (_ for _ in ()).throw(ConnectionRefusedError()))
    with pytest.raises(ConnectionRefusedError):
        smtp_inbox._GuardedImap("imap.example.com", PUBLIC, 993, 60)


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "192.168.1.9",
                                     "0.0.0.0", "224.0.0.1", "::1", "fe80::1", "::ffff:10.0.0.5"])
def test_f5_a_host_that_resolves_inward_is_refused_and_backs_off(inbox, address):
    db = inbox.db
    FakeImap.boxes["dns"] = {"smtp.example.com": address}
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
