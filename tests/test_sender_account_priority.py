"""Which mailbox an email leaves from (docs/features/sender-account-priority.md).

Founder decision 2026-11-24: custom SMTP mailboxes first; Gmail only when the
user has no active one. A pool that cannot send right now DEFERS the message --
never Gmail, never failed, never dropped. Driven through the real send path.
"""

from __future__ import annotations

import io
import smtplib
import uuid
from datetime import timedelta
from email import message_from_bytes
from email.generator import BytesGenerator
from unittest.mock import MagicMock, patch

import pytest

from app.db import models as m
from app.integrations.outreach_base import OutboundMessage
from app.services import custom_smtp_service as svc
from app.services import sequence_engine as engine
from app.services.smtp_channel import SmtpChannel
from tests.conftest import NOW


def _smtp(db, strategy, name="one", domain="mail.example.com", **kwargs):
    from app.core.crypto import encrypt

    product = db.get(m.Product, strategy.product_id)
    address = f"{name}@{domain}"
    account = m.CustomSmtpAccount(
        user_id=product.user_id, email_address=address, smtp_port=587, smtp_username=address,
        **{"smtp_password_ciphertext": encrypt("not-a-real-password"),
           "smtp_host": "smtp.example.com",
           "daily_limit": 25, "is_active": True, **kwargs})
    db.add(account)
    db.commit()
    return account


def _enroll(db, sequence):
    engine.enroll_leads(db, sequence, now=NOW)
    return (db.query(m.Message).filter_by(status=m.MessageStatus.SCHEDULED, step_no=1)
            .order_by(m.Message.created_at, m.Message.id).all())


@pytest.fixture()
def wired(monkeypatch, fake_channel):
    """The real send path with the transmit replaced; records the account used."""
    from app.workers import outreach_tasks

    monkeypatch.setattr(outreach_tasks, "used", [], raising=False)
    monkeypatch.setattr(outreach_tasks, "_get_channel",
                        lambda s, account: outreach_tasks.used.append(account) or fake_channel)
    return outreach_tasks


class TestPriority:
    def test_gmail_and_active_smtp_sends_from_smtp(self, db_session, fake_claude, wired,
                                                   email_sequence, verified_leads,
                                                   verified_strategy, gmail_account):
        smtp = _smtp(db_session, verified_strategy)
        msg = _enroll(db_session, email_sequence)[0]
        assert wired.send_message_impl(db_session, msg.id, now=NOW) == "sent"
        assert wired.used == [smtp]
        assert msg.sender_ref == f"smtp:{smtp.id}"

    def test_gmail_only_sends_from_gmail(self, db_session, fake_claude, wired, email_sequence,
                                         verified_leads, gmail_account):
        msg = _enroll(db_session, email_sequence)[0]
        assert wired.send_message_impl(db_session, msg.id, now=NOW) == "sent"
        assert wired.used == [gmail_account]
        assert msg.sender_ref == str(gmail_account.id)

    def test_an_inactive_smtp_mailbox_does_not_displace_gmail(
            self, db_session, fake_claude, wired, email_sequence, verified_leads,
            verified_strategy, gmail_account):
        _smtp(db_session, verified_strategy, is_active=False)
        msg = _enroll(db_session, email_sequence)[0]
        assert wired.send_message_impl(db_session, msg.id, now=NOW) == "sent"
        assert wired.used == [gmail_account]

    def test_smtp_only_sends_from_smtp(self, db_session, fake_claude, wired, email_sequence,
                                       verified_leads, verified_strategy):
        smtp = _smtp(db_session, verified_strategy)
        msg = _enroll(db_session, email_sequence)[0]
        assert wired.send_message_impl(db_session, msg.id, now=NOW) == "sent"
        assert wired.used == [smtp]

    def test_smtp_pool_at_cap_defers_and_never_uses_gmail(
            self, db_session, fake_claude, wired, fake_channel, email_sequence,
            verified_leads, verified_strategy, gmail_account):
        _smtp(db_session, verified_strategy, "one", daily_limit=0)
        _smtp(db_session, verified_strategy, "two", daily_limit=0)
        msg = _enroll(db_session, email_sequence)[0]
        assert wired.send_message_impl(db_session, msg.id, now=NOW) == "deferred_cap"
        db_session.refresh(msg)
        assert wired.used == [] and fake_channel.sent == []
        assert msg.status == m.MessageStatus.SCHEDULED       # deferred, not failed
        assert msg.sender_ref is None and msg.sent_at is None
        scheduled_at = msg.scheduled_at.replace(tzinfo=NOW.tzinfo)
        assert scheduled_at >= NOW.replace(hour=0) + timedelta(days=1)   # tomorrow's window

    def test_neither_account_raises(self, db_session, fake_claude, wired, email_sequence,
                                    verified_leads, verified_strategy):
        """REQUIREMENT CHANGED 2026-12-03 (production-readiness sweep, "no sender
        at all fails silently for ever"; spec section "No sender at all" in
        docs/features/sender-account-priority.md). This test used to assert
        that send_message_impl itself raised the RuntimeError. That raise was
        the defect: the task retried three times, the row kept `error` NULL and
        every sweep repeated it. The lookup still raises (first assertion, same
        match as before); the SEND now defers. The SCHEDULED assertion is kept.
        Full coverage: tests/test_no_sender_deferral.py."""
        with pytest.raises(RuntimeError, match="no sending account"):
            wired._account_for_strategy(db_session, verified_strategy)
        msg = _enroll(db_session, email_sequence)[0]
        assert wired.send_message_impl(db_session, msg.id, now=NOW) == "deferred_no_sender"
        db_session.refresh(msg)
        assert msg.status == m.MessageStatus.SCHEDULED
        assert (msg.error or "").startswith("no sending account: ")
        assert wired.used == [] and msg.sender_ref is None


class TestClientDomainPool:
    """The pick only offers mailboxes the client's pool allows: never a terminal FAILED."""

    @pytest.fixture()
    def only_client_domain(self, monkeypatch):
        from app.services import client_workspaces

        monkeypatch.setattr(
            client_workspaces, "domain_allowed", lambda db, strategy, address:
            None if address.endswith("@client.example.com") else "not in the pool")

    def test_a_mailbox_outside_the_pool_is_never_picked(
            self, db_session, fake_claude, wired, email_sequence, verified_leads,
            verified_strategy, only_client_domain):
        _smtp(db_session, verified_strategy, "older", "other.example.com")   # idle, listed first
        inside = _smtp(db_session, verified_strategy, "newer", "client.example.com")
        msg = _enroll(db_session, email_sequence)[0]
        assert wired.send_message_impl(db_session, msg.id, now=NOW) == "sent"
        assert wired.used == [inside]

    def test_no_mailbox_inside_the_pool_defers_with_the_reason(
            self, db_session, fake_claude, wired, fake_channel, email_sequence,
            verified_leads, verified_strategy, gmail_account, only_client_domain):
        _smtp(db_session, verified_strategy, "one", "other.example.com")
        msg = _enroll(db_session, email_sequence)[0]
        assert wired.send_message_impl(db_session, msg.id, now=NOW) == "deferred_cap"
        db_session.refresh(msg)
        assert msg.status == m.MessageStatus.SCHEDULED and fake_channel.sent == []
        assert "sending-domain pool" in msg.error
        # Recoverable: once a mailbox inside the pool exists, the same message sends.
        inside = _smtp(db_session, verified_strategy, "two", "client.example.com")
        assert wired.send_message_impl(db_session, msg.id, now=NOW) == "sent"
        assert wired.used == [inside] and msg.error is None


class TestSpreadAndCap:
    """`sends_today` counts what a mailbox sent (or has claimed) today, by `sent_at`."""

    def _six_due(self, db, sequence, strategy):
        for i in range(3, 6):
            db.add(m.Lead(strategy_id=strategy.id, source="apollo", external_id=f"L{i}",
                          full_name=f"Lead {i}", title="Owner", company=f"Co {i}",
                          email=f"lead{i}@co{i}.com", status=m.LeadStatus.VERIFIED,
                          enrichment_json={"company_domain": f"co{i}.com"}))
        db.commit()
        return _enroll(db, sequence)

    def test_six_due_messages_spread_two_each_over_three_mailboxes(
            self, db_session, fake_claude, wired, email_sequence, verified_leads,
            verified_strategy):
        boxes = [_smtp(db_session, verified_strategy, n) for n in ("one", "two", "three")]
        # REQUIREMENT CHANGED 2026-12-29 (founder): a mailbox starts at 10 a day (was
        # a flat 50), or at its own daily_limit when that is lower. This test only
        # needs the cap to be above the 2 messages each mailbox takes.
        limits = svc.warmup_limits(db_session, boxes, NOW)
        assert all(limits[box.id] == min(10, box.daily_limit) for box in boxes)
        assert all(limit > 2 for limit in limits.values())
        messages = self._six_due(db_session, email_sequence, verified_strategy)
        assert len(messages) == 6
        for msg in messages:
            # Enrolled the day before: the old created_at count never saw these.
            msg.created_at = NOW - timedelta(days=1)
        db_session.commit()
        for msg in messages:
            assert wired.send_message_impl(db_session, msg.id, now=NOW) == "sent"
        assert [svc.sends_today(db_session, box.id, NOW) for box in boxes] == [2, 2, 2]

    def _mark_sent(self, db, msg, box, sent_at):
        msg.status, msg.sent_at, msg.sender_ref = m.MessageStatus.SENT, sent_at, f"smtp:{box.id}"
        db.commit()

    def test_a_mailbox_at_its_effective_cap_is_skipped(
            self, db_session, fake_claude, email_sequence, verified_leads, verified_strategy):
        """Renamed and re-pinned 2026-12-15: the warmup cap became a flat
        WARMUP_DAILY_CAP, so five sends no longer fills a mailbox. The
        behaviour under test is unchanged -- a mailbox at its EFFECTIVE cap
        (the lower of the warmup cap and its own daily_limit) is skipped -- so
        the cap is now set explicitly instead of leaning on the old week-1 5
        (R-G2: the requirement moved, the assertion did not weaken). Since
        2026-12-29 the warmup cap is the founder's ramp, 10 on day one."""
        full = _smtp(db_session, verified_strategy, "full")
        spare = _smtp(db_session, verified_strategy, "spare")
        full.daily_limit = 5          # effective cap: min(10, 5)
        db_session.commit()
        messages = self._six_due(db_session, email_sequence, verified_strategy)
        for msg in messages[:5]:
            self._mark_sent(db_session, msg, full, NOW - timedelta(hours=1))
        assert svc.pick_account(db_session, full.user_id, now=NOW) == spare
        self._mark_sent(db_session, messages[5], spare, NOW)
        assert svc.sends_today(db_session, full.id, NOW) == 5
        limits = svc.warmup_limits(db_session, [full], NOW)
        assert limits[full.id] == 5, "daily_limit must still bind"
        spare.daily_limit = 1
        db_session.commit()
        assert svc.pick_account(db_session, full.user_id, now=NOW) is None

    def test_counts_by_sent_at_and_a_claimed_send_but_not_a_retry(
            self, db_session, fake_claude, email_sequence, verified_leads, verified_strategy):
        box = _smtp(db_session, verified_strategy)
        today, yesterday, claimed = _enroll(db_session, email_sequence)
        today.created_at = NOW - timedelta(days=1)          # created yesterday, sent today
        self._mark_sent(db_session, today, box, NOW - timedelta(hours=2))
        assert svc.sends_today(db_session, box.id, NOW) == 1
        self._mark_sent(db_session, yesterday, box, NOW - timedelta(days=1))
        assert svc.sends_today(db_session, box.id, NOW) == 1      # yesterday's send
        claimed.status, claimed.sender_ref = m.MessageStatus.SENDING, f"smtp:{box.id}"
        db_session.commit()
        assert svc.sends_today(db_session, box.id, NOW) == 2      # claimed, not yet sent
        claimed.status = m.MessageStatus.SCHEDULED                # transient failure: retried
        db_session.commit()
        assert svc.sends_today(db_session, box.id, NOW) == 1


class TestSmtpWire:
    """R-L2: one-click unsubscribe reaches the wire as a URI, not an RFC 2047 word."""

    def _wire(self, db, strategy, outbound) -> tuple[str, str]:
        channel = SmtpChannel(_smtp(db, strategy))
        with patch("smtplib.SMTP") as smtp_cls:
            conn = MagicMock()
            smtp_cls.return_value.__enter__ = lambda s: conn
            smtp_cls.return_value.__exit__ = MagicMock(return_value=False)
            assert channel.send(outbound).ok
        mime = conn.send_message.call_args[0][0]
        buf = io.BytesIO()        # exactly how smtplib.SMTP.send_message serialises it
        BytesGenerator(buf, policy=mime.policy.clone(utf8=False)).flatten(mime, linesep="\r\n")
        raw = buf.getvalue()
        assert max(raw) < 128             # 7-bit clean: no 8BITMIME is negotiated
        head, _, _ = raw.decode("ascii").partition("\r\n\r\n")
        self.parsed = message_from_bytes(raw, policy=mime.policy)
        return head, mime.get_content_type()

    def test_one_click_unsubscribe_headers_reach_the_wire_unencoded(
            self, db_session, verified_strategy, verified_leads, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "public_base_url", "https://api.example.com")
        lead = verified_leads[0]
        lead.email = "a.rather.long.recipient.name@a-long-company-domain.example.com"
        subject, body, headers, token = engine.build_compliant_email(lead, "Hello", "Hi there")
        assert len(token) >= 268                         # the real, long token
        head, _ = self._wire(db_session, verified_strategy, OutboundMessage(
            message_id=str(uuid.uuid4()), lead_id=str(lead.id), to_address=lead.email,
            subject=subject, body=body, headers=headers))
        lines = head.split("\r\n")
        assert f"List-Unsubscribe: <https://api.example.com/unsubscribe/{token}>" in lines
        assert "List-Unsubscribe-Post: List-Unsubscribe=One-Click" in lines
        assert "=?utf-8?" not in head

    def test_a_plain_text_body_with_an_angle_bracket_stays_plain_text(
            self, db_session, verified_strategy):
        _, content_type = self._wire(db_session, verified_strategy, OutboundMessage(
            message_id=str(uuid.uuid4()), lead_id="lead", to_address="p@example.com",
            subject="Hello", body="Costs fell to <5%.\n\nSecond paragraph."))
        assert content_type == "text/plain"

    def test_a_non_ascii_body_is_seven_bit_on_the_wire_and_decodes_back(
            self, db_session, verified_strategy, verified_leads, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "public_base_url", "https://api.example.com")
        lead = verified_leads[0]
        text = "Caf\u00e9 costs fell \u2014 by a third \U0001f680.\n\nSecond paragraph."
        subject, body, headers, token = engine.build_compliant_email(lead, "Hello", text)
        head, _ = self._wire(db_session, verified_strategy, OutboundMessage(
            message_id=str(uuid.uuid4()), lead_id=str(lead.id), to_address=lead.email,
            subject=subject, body=body, headers=headers))
        received = self.parsed.get_content().replace("\r\n", "\n")    # the wire is CRLF
        assert received.rstrip("\n") == body.rstrip("\n")
        assert f"List-Unsubscribe: <https://api.example.com/unsubscribe/{token}>" in head


def _outbound():
    return OutboundMessage(message_id=str(uuid.uuid4()), lead_id="lead",
                           to_address="p@example.com", subject="Hello", body="Hi there")


@pytest.fixture()
def smtp_server():
    """A scriptable stand-in for the SMTP conversation (no socket is opened)."""
    with patch("smtplib.SMTP") as smtp_cls:
        conn = MagicMock()
        smtp_cls.return_value.__enter__ = lambda s: conn
        smtp_cls.return_value.__exit__ = MagicMock(return_value=False)
        conn.cls = smtp_cls
        yield conn


class TestSmtpFailures:
    """Review of b45a96a (R1, R3): a bad mailbox must not cost a lead its message,
    and a send whose outcome is unknown must never be re-sent."""

    def test_bad_credentials_retire_the_mailbox_not_the_message(
            self, db_session, fake_claude, smtp_server, email_sequence, verified_leads,
            verified_strategy, caplog):
        from app.workers import outreach_tasks

        bad = _smtp(db_session, verified_strategy, "bad")
        good = _smtp(db_session, verified_strategy, "good")

        def _login(username, password):
            if username == bad.smtp_username:
                raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

        smtp_server.login.side_effect = _login
        msg = _enroll(db_session, email_sequence)[0]
        assert outreach_tasks.send_message_impl(db_session, msg.id, now=NOW) == "failed_transient"
        db_session.refresh(bad)
        db_session.refresh(msg)
        assert bad.is_active is False                       # out of rotation
        assert msg.status == m.MessageStatus.SCHEDULED      # the message survives
        assert svc.sends_today(db_session, bad.id, NOW) == 0
        assert str(bad.id) in caplog.text and bad.email_address not in caplog.text
        assert outreach_tasks.send_message_impl(db_session, msg.id, now=NOW) == "sent"
        assert msg.sender_ref == f"smtp:{good.id}"

    def test_an_undecryptable_password_is_a_mailbox_fault(self, db_session, verified_strategy):
        result = SmtpChannel(_smtp(db_session, verified_strategy,
                                   smtp_password_ciphertext="not-ciphertext")).send(_outbound())
        assert not result.ok and not result.permanent_failure
        assert result.raw.get("mailbox_unusable") is True

    def _send(self, db, strategy):
        return SmtpChannel(_smtp(db, strategy)).send(_outbound())

    def test_a_connect_timeout_is_transient(self, db_session, verified_strategy, smtp_server):
        smtp_server.cls.side_effect = TimeoutError("timed out")
        result = self._send(db_session, verified_strategy)
        assert not result.ok and not result.permanent_failure and not result.raw

    @pytest.mark.parametrize("fault", [TimeoutError("timed out"),
                                       smtplib.SMTPServerDisconnected("connection lost")])
    def test_a_lost_connection_while_sending_is_never_resent(
            self, db_session, verified_strategy, smtp_server, fault):
        smtp_server.send_message.side_effect = fault
        result = self._send(db_session, verified_strategy)
        assert not result.ok and result.permanent_failure      # FAILED, not rescheduled
        assert result.raw.get("outcome_unknown") is True

    def test_a_4xx_answer_to_the_data_is_transient(self, db_session, verified_strategy,
                                                   smtp_server):
        smtp_server.send_message.side_effect = smtplib.SMTPDataError(451, b"try again later")
        result = self._send(db_session, verified_strategy)
        assert not result.ok and not result.permanent_failure and not result.raw

    def test_a_refused_recipient_is_still_permanent(self, db_session, verified_strategy,
                                                    smtp_server):
        smtp_server.send_message.side_effect = smtplib.SMTPRecipientsRefused({})
        result = self._send(db_session, verified_strategy)
        assert result.permanent_failure and not result.raw.get("outcome_unknown")

    def test_a_failed_quit_after_an_accepted_send_is_still_sent(
            self, db_session, verified_strategy, smtp_server):
        smtp_server.cls.return_value.__exit__ = MagicMock(side_effect=TimeoutError("quit"))
        assert self._send(db_session, verified_strategy).ok


class TestFailingMailboxDoesNotBlockTheQueue:
    """Review R4: a mailbox whose sends fail transiently (host down, wrong port)
    sorts AFTER healthy ones instead of being the first pick for ever."""

    @pytest.fixture()
    def hosts_down(self):
        down = set()

        def _connect(host, port, timeout=None):
            if host in down:
                raise ConnectionRefusedError(f"connection refused: {host}")
            server = MagicMock()
            server.__enter__ = lambda s: server
            server.__exit__ = MagicMock(return_value=False)
            return server

        with patch("smtplib.SMTP", side_effect=_connect):
            yield down

    def _setup(self, db, sequence, strategy):
        boxes = []
        for age, name in enumerate(("oldest", "middle", "newest")):
            box = _smtp(db, strategy, name, smtp_host=f"{name}.example.com")
            box.created_at = box.created_at - timedelta(minutes=10 * (3 - age))
            boxes.append(box)
        db.add(m.Lead(strategy_id=strategy.id, source="apollo", external_id="L3",
                      full_name="Lead 3", title="Owner", company="Co 3",
                      email="lead3@co3.com", status=m.LeadStatus.VERIFIED,
                      enrichment_json={"company_domain": "co3.com"}))
        db.commit()
        return boxes, _enroll(db, sequence)

    def test_one_dead_mailbox_delays_one_message_and_the_rest_send(
            self, db_session, fake_claude, hosts_down, email_sequence, verified_leads,
            verified_strategy):
        from app.workers.outreach_tasks import send_message_impl

        (oldest, middle, newest), messages = self._setup(db_session, email_sequence,
                                                         verified_strategy)
        hosts_down.add("oldest.example.com")
        results = [send_message_impl(db_session, msg.id, now=NOW) for msg in messages]
        assert results == ["failed_transient", "sent", "sent", "sent"]
        first = messages[0]
        assert first.status == m.MessageStatus.SCHEDULED and "refused" in first.error
        assert [msg.sender_ref for msg in messages[1:]] == [
            f"smtp:{middle.id}", f"smtp:{newest.id}", f"smtp:{middle.id}"]
        assert svc.open_failures(db_session, oldest.id) == 1
        # Second pass: the delayed message leaves from a healthy mailbox.
        assert send_message_impl(db_session, first.id, now=NOW) == "sent"
        assert first.sender_ref == f"smtp:{newest.id}" and first.error is None
        assert svc.open_failures(db_session, oldest.id) == 0     # recovered: tried again

    def test_all_mailboxes_failing_fails_nothing(
            self, db_session, fake_claude, hosts_down, email_sequence, verified_leads,
            verified_strategy):
        from app.workers.outreach_tasks import send_message_impl

        boxes, messages = self._setup(db_session, email_sequence, verified_strategy)
        hosts_down.update(box.smtp_host for box in boxes)
        for _ in range(2):                                   # two dispatch rounds
            assert {send_message_impl(db_session, msg.id, now=NOW)
                    for msg in messages} == {"failed_transient"}
        assert {msg.status for msg in messages} == {m.MessageStatus.SCHEDULED}
        assert all(box.is_active for box in boxes)           # still tried, not retired
        assert sum(svc.open_failures(db_session, box.id) for box in boxes) == len(messages)

    def test_a_pool_deferral_is_not_counted_as_a_mailbox_failure(
            self, db_session, fake_claude, hosts_down, email_sequence, verified_leads,
            verified_strategy):
        from app.workers.outreach_tasks import send_message_impl

        (oldest, middle, newest), messages = self._setup(db_session, email_sequence,
                                                         verified_strategy)
        hosts_down.add("oldest.example.com")
        assert send_message_impl(db_session, messages[0].id, now=NOW) == "failed_transient"
        for box in (oldest, middle, newest):
            box.daily_limit = 0
        db_session.commit()
        assert send_message_impl(db_session, messages[0].id, now=NOW) == "deferred_cap"
        assert svc.open_failures(db_session, oldest.id) == 0
