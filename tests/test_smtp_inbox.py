"""Reading a custom SMTP mailbox's inbox over IMAP (GAP-OUT-19).

Before this, `SmtpChannel.fetch_replies` returned `[]` and the beat poll
iterated `GmailAccount` only -- while custom SMTP is the FIRST-CHOICE sender
(M-70). So a prospect who replied kept getting follow-ups, a prospect who
replied "stop" was invisible (R-L2) and a bounce was never recorded, so the
bounce-rate auto-pause could not fire.

Everything here is offline and deterministic: `FakeImap` stands in for
`imaplib.IMAP4_SSL`, no socket is opened, no mailbox is touched and there is
no sleep (R-G6, R-S6).
"""

from __future__ import annotations

import email
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import structlog
from sqlalchemy import select

from app.db import models as m
from app.services import smtp_inbox
from app.services.smtp_channel import SmtpChannel
from app.workers import outreach_tasks

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
PASSWORD = "not-a-real-password"      # synthetic (R-S5)
OUR_ID = "<step1.abc@mail.example.com>"


# --------------------------------------------------------------------------
# A fake IMAP server
# --------------------------------------------------------------------------


class FakeImap:
    """The handful of imaplib calls `smtp_inbox` makes, and nothing else.

    `messages` maps a UID to raw RFC 822 bytes. It records every SELECT and
    every FETCH so a test can assert what was -- and was not -- downloaded.
    """

    def __init__(self, messages: dict[int, bytes], uidvalidity: int = 7):
        self.messages = messages
        self.uidvalidity = uidvalidity
        self.fetched: list[tuple[int, str]] = []
        self.searches: list[list[str]] = []
        self.selected: list[tuple[str, bool]] = []
        self.closed = False

    # -- imaplib surface ------------------------------------------------
    def select(self, mailbox, readonly=False):
        self.selected.append((mailbox, readonly))
        return "OK", [b"3"]

    def response(self, name):
        if name == "UIDVALIDITY":
            return name, [str(self.uidvalidity).encode()]
        return name, []

    def uid(self, command, *args):
        if command == "SEARCH":
            self.searches.append([str(a) for a in args[1:]])
            uids = sorted(self.messages)
            if args[1] == "UID":
                floor = int(str(args[2]).split(":", 1)[0])
                uids = [u for u in uids if u >= floor] or [max(self.messages, default=1)]
            return "OK", [" ".join(str(u) for u in uids).encode()]
        if command == "FETCH":
            uid = int(args[0])
            section = "HEADER" if "HEADER" in args[1] else ""
            self.fetched.append((uid, section))
            raw = self.messages[uid]
            if section == "HEADER":
                raw = raw.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
            return "OK", [(f"{uid} (UID {uid} BODY[{section}] ".encode(), raw), b")"]
        raise AssertionError(f"unexpected IMAP command {command}")

    def close(self):
        self.closed = True

    def logout(self):
        pass


def _raw(frm: str, to: str, subject: str, body: str, *,
         message_id: str = "<inbound-1@prospect.example>",
         in_reply_to: str | None = None, extra: str = "") -> bytes:
    headers = [f"From: {frm}", f"To: {to}", f"Subject: {subject}",
               f"Message-ID: {message_id}", "Date: Sun, 6 Dec 2026 11:00:00 +0000",
               "Content-Type: text/plain; charset=utf-8"]
    if in_reply_to:
        headers += [f"In-Reply-To: {in_reply_to}", f"References: {in_reply_to}"]
    if extra:
        headers.append(extra)
    return ("\r\n".join(headers) + "\r\n\r\n" + body).encode()


def _dsn(to: str, bounced_address: str, *, original_id: str | None = OUR_ID) -> bytes:
    """An RFC 3464 delivery-status notification, as a real MTA sends one."""
    original = (f"From: sender@mail.example.com\r\nTo: {bounced_address}\r\n"
                f"Subject: Quick question\r\n"
                + (f"Message-ID: {original_id}\r\n" if original_id else "")
                + "\r\nthe original body\r\n")
    return (
        "From: MAILER-DAEMON@mail.example.com\r\n"
        f"To: {to}\r\n"
        "Subject: Undelivered Mail Returned to Sender\r\n"
        "Message-ID: <dsn-1@mail.example.com>\r\n"
        "Date: Sun, 6 Dec 2026 11:30:00 +0000\r\n"
        'Content-Type: multipart/report; report-type=delivery-status; '
        'boundary="B1"\r\n'
        "\r\n"
        "--B1\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n\r\n"
        "This is the mail system at host mail.example.com.\r\n"
        "Delivery to the following recipient failed permanently.\r\n"
        "--B1\r\n"
        "Content-Type: message/delivery-status\r\n\r\n"
        "Reporting-MTA: dns; mail.example.com\r\n\r\n"
        f"Final-Recipient: rfc822; {bounced_address}\r\n"
        "Action: failed\r\n"
        "Status: 5.1.1\r\n"
        "--B1\r\n"
        "Content-Type: message/rfc822\r\n\r\n"
        f"{original}"
        "--B1--\r\n"
    ).encode()


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------


@pytest.fixture()
def mailbox(db_session, verified_strategy):
    from app.core.crypto import encrypt

    product = db_session.get(m.Product, verified_strategy.product_id)
    account = m.CustomSmtpAccount(
        user_id=product.user_id, email_address="sender@mail.example.com",
        smtp_host="smtp.example.com", smtp_port=587,
        smtp_username="sender@mail.example.com",
        smtp_password_ciphertext=encrypt(PASSWORD),
        daily_limit=25, is_active=True)
    db_session.add(account)
    db_session.commit()
    return account


@pytest.fixture()
def sent_step1(db_session, enrolled, verified_leads, mailbox):
    """Step 1 SENT to lead 0 from this mailbox, with its own Message-ID -- the
    state a reply arrives into."""
    message = db_session.execute(
        select(m.Message).where(m.Message.lead_id == verified_leads[0].id)
    ).scalars().first()
    message.status = m.MessageStatus.SENT
    message.sent_at = NOW - timedelta(hours=2)
    message.sender_ref = f"smtp:{mailbox.id}"
    message.rfc_message_id = OUR_ID
    db_session.commit()
    return message


def _poll(db_session, mailbox, server, now=NOW):
    return smtp_inbox.poll_account(db_session, mailbox, now=now,
                                  connect_fn=lambda _a: server)


# --------------------------------------------------------------------------
# The endpoint and who may be polled
# --------------------------------------------------------------------------


class TestEndpoint:
    def test_smtp_host_becomes_the_imap_host(self, mailbox):
        assert smtp_inbox.imap_endpoint(mailbox) == ("imap.example.com", 993)

    def test_a_host_without_the_prefix_is_left_alone(self, mailbox):
        mailbox.smtp_host = "mail.example.com"
        assert smtp_inbox.imap_endpoint(mailbox)[0] == "mail.example.com"

    def test_an_explicit_override_wins(self, mailbox):
        mailbox.imap_host, mailbox.imap_port = "inbox.example.net", 143
        assert smtp_inbox.imap_endpoint(mailbox) == ("inbox.example.net", 143)

    def test_no_host_at_all_refuses(self, mailbox):
        mailbox.smtp_host = ""
        with pytest.raises(smtp_inbox.ImapUnavailable) as exc:
            smtp_inbox.imap_endpoint(mailbox)
        assert exc.value.reason == smtp_inbox.ERROR_NO_HOST


class TestPollable:
    def test_a_removed_or_switched_off_mailbox_is_never_polled(self, db_session, mailbox):
        assert [a.id for a in smtp_inbox.pollable(db_session)] == [mailbox.id]
        mailbox.is_active = False
        db_session.commit()
        assert smtp_inbox.pollable(db_session) == []
        mailbox.is_active = True
        mailbox.removed_at = NOW
        mailbox.smtp_password_ciphertext = None
        db_session.commit()
        assert smtp_inbox.pollable(db_session) == []


# --------------------------------------------------------------------------
# What is read, and what is never downloaded
# --------------------------------------------------------------------------


class TestWhatIsRead:
    def test_the_inbox_is_opened_read_only(self, mailbox, monkeypatch):
        """Through the real `connect`: this is the user's own mailbox, so the
        poll must not mark their mail \\Seen or move anything."""
        server = FakeImap({})
        logins: list[str] = []
        monkeypatch.setattr(smtp_inbox.imaplib, "IMAP4_SSL",
                            lambda host, port, timeout=None: server)
        monkeypatch.setattr(server, "login",
                            lambda u, p: logins.append(u) or ("OK", []),
                            raising=False)
        assert smtp_inbox.connect(mailbox) is server
        assert server.selected == [("INBOX", True)]
        assert logins == ["sender@mail.example.com"], \
            "IMAP logs in with the SMTP credentials; there is no second password"

    def test_unrelated_inbox_mail_is_never_downloaded_or_stored(
            self, db_session, mailbox, sent_step1, fake_claude):
        fake_claude.reply_verdicts["yes please"] = "interested"
        server = FakeImap({
            1: _raw("lead0@co0.com", "sender@mail.example.com", "Re: hello",
                    "yes please", in_reply_to=OUR_ID),
            2: _raw("family@elsewhere.example", "sender@mail.example.com",
                    "Dinner", "are you coming on Friday?"),
        })
        assert _poll(db_session, mailbox, server) == 1
        assert (2, "") not in server.fetched, \
            "the private email's body must never be downloaded"
        stored = db_session.execute(select(m.InboundReply)).scalars().all()
        assert [r.from_address for r in stored] == ["lead0@co0.com"]

    def test_a_fresh_mail_from_a_lead_we_emailed_is_read(self, db_session, mailbox,
                                                        sent_step1, fake_claude):
        """A reply written as a new message, not a threaded one ("please stop")."""
        fake_claude.reply_verdicts["take me off"] = "unsubscribe_request"
        server = FakeImap({1: _raw("lead0@co0.com", "sender@mail.example.com",
                                   "stop", "take me off your list")})
        assert _poll(db_session, mailbox, server) == 1

    def test_another_tenants_lead_is_not_matched(self, db_session, mailbox,
                                                 verified_leads, enrolled, fake_claude):
        """The reply's address belongs to a lead of ANOTHER account, and this
        mailbox has emailed nobody: it must not be read at all."""
        other = m.User(email="other@tenant.test", email_verified=True)
        db_session.add(other)
        db_session.flush()
        mailbox.user_id = other.id
        db_session.commit()
        server = FakeImap({1: _raw("lead0@co0.com", "sender@mail.example.com",
                                   "Re: hello", "yes please", in_reply_to=OUR_ID)})
        assert _poll(db_session, mailbox, server) == 0
        assert db_session.execute(select(m.InboundReply)).scalars().all() == []


# --------------------------------------------------------------------------
# Routing: the EXISTING stop path, not a new one
# --------------------------------------------------------------------------


class TestRouting:
    def test_a_reply_stops_the_sequence_and_marks_the_lead_replied(
            self, db_session, mailbox, sent_step1, verified_leads, fake_claude):
        fake_claude.reply_verdicts["yes please"] = "interested"
        server = FakeImap({1: _raw("lead0@co0.com", "sender@mail.example.com",
                                   "Re: hello", "yes please", in_reply_to=OUR_ID)})
        assert _poll(db_session, mailbox, server) == 1
        db_session.expire_all()
        assert verified_leads[0].status is m.LeadStatus.REPLIED
        enrollments = db_session.execute(
            select(m.SequenceEnrollment)
            .where(m.SequenceEnrollment.lead_id == verified_leads[0].id)
        ).scalars().all()
        assert enrollments and all(
            e.status is m.EnrollmentStatus.STOPPED for e in enrollments)

    def test_the_reply_is_threaded_onto_the_message_it_answers(
            self, db_session, mailbox, sent_step1, fake_claude):
        fake_claude.reply_verdicts["yes please"] = "interested"
        server = FakeImap({1: _raw("lead0@co0.com", "sender@mail.example.com",
                                   "Re: hello", "yes please", in_reply_to=OUR_ID)})
        _poll(db_session, mailbox, server)
        reply = db_session.execute(select(m.InboundReply)).scalars().one()
        assert reply.message_id == sent_step1.id, \
            "matched on References, the way RFC 5322 identifies a conversation"

    def test_stop_suppresses_the_lead(self, db_session, mailbox, sent_step1,
                                      verified_leads, fake_claude):
        server = FakeImap({1: _raw("lead0@co0.com", "sender@mail.example.com",
                                   "Re: hello", "Please stop emailing me.",
                                   in_reply_to=OUR_ID)})
        assert _poll(db_session, mailbox, server) == 1
        db_session.expire_all()
        suppressed = db_session.execute(
            select(m.SuppressionEntry).where(
                m.SuppressionEntry.email == verified_leads[0].email)
        ).scalars().first()
        assert suppressed is not None, "an unsubscribe-by-reply must suppress (R-L2)"

    def test_an_out_of_office_pauses_instead_of_stopping(
            self, db_session, mailbox, sent_step1, verified_leads, fake_claude):
        fake_claude.reply_verdicts["on leave"] = "out_of_office"
        server = FakeImap({1: _raw("lead0@co0.com", "sender@mail.example.com",
                                   "Away", "I am on leave until January.",
                                   in_reply_to=OUR_ID)})
        _poll(db_session, mailbox, server)
        db_session.expire_all()
        assert verified_leads[0].status is not m.LeadStatus.REPLIED
        enrollment = db_session.execute(
            select(m.SequenceEnrollment)
            .where(m.SequenceEnrollment.lead_id == verified_leads[0].id)
        ).scalars().first()
        assert enrollment.status is m.EnrollmentStatus.PAUSED


# --------------------------------------------------------------------------
# Bounces
# --------------------------------------------------------------------------


class TestBounces:
    def test_a_delivery_status_notice_records_the_bounce(
            self, db_session, mailbox, sent_step1, verified_leads, fake_claude):
        fake_claude.reply_verdicts["mail system"] = "bounce"
        server = FakeImap({1: _dsn("sender@mail.example.com", "lead0@co0.com")})
        assert _poll(db_session, mailbox, server) == 1
        db_session.expire_all()
        assert verified_leads[0].status is m.LeadStatus.DROPPED
        assert sent_step1.status is m.MessageStatus.BOUNCED, \
            "the notice embeds the original Message-ID, so the send is identified"
        outcomes = db_session.execute(
            select(m.Outcome).where(m.Outcome.event == m.OutcomeEvent.BOUNCED)
        ).scalars().all()
        assert len(outcomes) == 1, "the bounce-rate auto-pause reads this row"

    def test_a_notice_about_nobody_we_know_is_discarded_unstored(
            self, db_session, mailbox, sent_step1, fake_claude):
        """Fetched only to read the recipient it names. Not ours -> dropped
        before it is stored or classified: it must never be guessed onto a
        lead."""
        server = FakeImap({1: _dsn("sender@mail.example.com",
                                   "someone@unrelated.example",
                                   original_id=None)})
        assert _poll(db_session, mailbox, server) == 0
        assert db_session.execute(select(m.InboundReply)).scalars().all() == []

    def test_the_recipient_is_parsed_from_the_delivery_status_part(self):
        parsed = smtp_inbox._dsn_details(
            email.message_from_bytes(_dsn("us@mail.example.com", "lead0@co0.com")))
        assert parsed["recipient"] == "lead0@co0.com"
        assert parsed["status"] == "5.1.1"
        assert parsed["action"] == "failed"
        assert parsed["original_message_id"] == OUR_ID


# --------------------------------------------------------------------------
# The watermark
# --------------------------------------------------------------------------


class TestWatermark:
    def test_a_second_poll_reads_nothing_twice(self, db_session, mailbox, sent_step1,
                                               fake_claude):
        fake_claude.reply_verdicts["yes please"] = "interested"
        messages = {1: _raw("lead0@co0.com", "sender@mail.example.com", "Re: hello",
                            "yes please", in_reply_to=OUR_ID)}
        assert _poll(db_session, mailbox, FakeImap(messages)) == 1
        assert mailbox.imap_last_uid == 1
        assert mailbox.imap_uidvalidity == 7
        assert _poll(db_session, mailbox, FakeImap(messages)) == 0
        assert db_session.execute(
            select(m.InboundReply)).scalars().all().__len__() == 1

    def test_a_changed_uidvalidity_falls_back_to_a_date_window(
            self, db_session, mailbox, sent_step1, fake_claude):
        mailbox.imap_last_uid, mailbox.imap_uidvalidity = 99, 7
        db_session.commit()
        server = FakeImap({1: _raw("lead0@co0.com", "sender@mail.example.com",
                                   "Re: hello", "yes please", in_reply_to=OUR_ID)},
                          uidvalidity=8)
        _poll(db_session, mailbox, server)
        assert server.searches == [["SINCE", "04-Dec-2026"]], \
            "a UID means nothing under a new UIDVALIDITY (RFC 3501 2.3.1.1)"
        assert mailbox.imap_uidvalidity == 8

    def test_an_unreadable_mailbox_records_a_reason_and_keeps_sending(
            self, db_session, mailbox):
        def refuse(_account):
            raise smtp_inbox.ImapUnavailable(smtp_inbox.ERROR_LOGIN)

        assert smtp_inbox.poll_account(db_session, mailbox, now=NOW,
                                       connect_fn=refuse) == 0
        assert mailbox.imap_last_error == smtp_inbox.ERROR_LOGIN
        assert mailbox.is_active is True, \
            "a wrong IMAP host must not stop the mailbox SENDING (M-71)"
        assert mailbox.last_poll_at is not None


# --------------------------------------------------------------------------
# The channel and the beat task
# --------------------------------------------------------------------------


class TestChannelAndTask:
    def test_fetch_replies_without_a_session_is_empty_not_a_crash(self, mailbox):
        assert SmtpChannel(mailbox).fetch_replies() == []

    def test_fetch_replies_reads_the_inbox(self, db_session, mailbox, sent_step1,
                                          monkeypatch):
        server = FakeImap({1: _raw("lead0@co0.com", "sender@mail.example.com",
                                   "Re: hello", "yes please", in_reply_to=OUR_ID)})
        monkeypatch.setattr(smtp_inbox, "connect", lambda _a: server)
        inbound = SmtpChannel(mailbox, session=db_session).fetch_replies()
        assert [i.from_address for i in inbound] == ["lead0@co0.com"]
        assert inbound[0].thread_ref is None, "IMAP has no provider thread id"
        assert inbound[0].rfc_references == OUR_ID

    def test_the_beat_task_polls_smtp_mailboxes_too(self, db_session, mailbox,
                                                    sent_step1, monkeypatch):
        """One beat entry, one task (M-37: beat runs in exactly one container,
        so a second schedule entry is a second place to get that wrong)."""
        polled: list[uuid.UUID] = []
        monkeypatch.setattr(outreach_tasks, "SessionLocal", lambda: db_session)
        monkeypatch.setattr(db_session, "close", lambda: None, raising=False)
        # The enrolled fixture also has a Gmail account. Without this stub its poll
        # reaches for Google whenever a Redis is up, and passes only when none is.
        monkeypatch.setattr(outreach_tasks, "poll_account_replies_impl",
                            lambda s, a, **kw: 0)
        monkeypatch.setattr(smtp_inbox, "poll_account",
                            lambda s, a, **kw: polled.append(a.id) or 1)
        assert outreach_tasks.poll_replies() >= 1
        assert polled == [mailbox.id]


# --------------------------------------------------------------------------
# Nothing secret is logged (R-S1, R-S5; M-108: structlog AND caplog)
# --------------------------------------------------------------------------


class TestNothingSecretIsLogged:
    def test_no_address_body_or_password_reaches_a_log(self, db_session, mailbox,
                                                      sent_step1, fake_claude, caplog):
        fake_claude.reply_verdicts["yes please"] = "interested"
        secret_body = "yes please, my direct line is on the way"
        server = FakeImap({
            1: _raw("lead0@co0.com", "sender@mail.example.com", "Re: hello",
                    secret_body, in_reply_to=OUR_ID),
            2: _dsn("sender@mail.example.com", "someone@unrelated.example",
                    original_id=None),
        })
        with caplog.at_level("DEBUG"), structlog.testing.capture_logs() as events:
            _poll(db_session, mailbox, server)
        written = caplog.text + repr(events)
        for secret in ("lead0@co0.com", "someone@unrelated.example", secret_body,
                       PASSWORD, "sender@mail.example.com"):
            assert secret not in written, f"{secret!r} must never be logged"
