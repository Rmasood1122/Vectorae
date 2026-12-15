"""Which mailbox the send path picks now that Microsoft 365 can send, and the
real compliance-guarded path end to end (docs/features/microsoft365-send.md).

Part 2 of the Microsoft 365 send channel. Part 1 shipped the transport and
its own tests (tests/test_microsoft365_send.py); nothing called it. These
are the tests that need the picker, so they could not live there.

Offline: every HTTP call is a fake, no network, no real send (R-G6, R-S6).

Why MIME and not Graph's JSON message object -- the decision these tests
pin: Graph's `internetMessageHeaders` REFUSES a header that does not start
with `x-`, and R-L2 requires `List-Unsubscribe` and
`List-Unsubscribe-Post` on every commercial email. So the JSON object
cannot carry a compliant email at all, and the send path posts the same
RFC 5322 bytes `build_mime` already produces for Gmail, base64-encoded,
with `Content-Type: text/plain`.
"""

from __future__ import annotations

import base64
import email
import email.policy

import pytest

from app.db import models as m
from app.integrations import microsoft365 as ms365
from app.integrations.plumbing import ExternalAPIError
from app.workers import outreach_tasks
from tests.conftest import NOW


def _smtp(db, strategy, name="one"):
    from app.core.crypto import encrypt

    product = db.get(m.Product, strategy.product_id)
    address = f"{name}@mail.example.com"
    account = m.CustomSmtpAccount(
        user_id=product.user_id, email_address=address, smtp_host="smtp.example.com",
        smtp_port=587, smtp_username=address,
        smtp_password_ciphertext=encrypt("not-a-real-password"),
        daily_limit=25, is_active=True)
    db.add(account)
    db.commit()
    return account

# --------------------------------------------------------------------------
# Which mailbox the send path picks
# --------------------------------------------------------------------------


class TestSenderPriority:
    def test_microsoft_is_used_when_it_is_the_only_mailbox(self, db_session,
                                                           verified_strategy,
                                                           microsoft365_account):
        """Before this it raised NoSenderAccount: a connected Microsoft
        mailbox was invisible to the send path."""
        microsoft365_account.scopes = "https://graph.microsoft.com/Mail.Send"
        db_session.commit()
        account = outreach_tasks._account_for_strategy(db_session, verified_strategy, now=NOW)
        assert account.id == microsoft365_account.id

    def test_microsoft_is_preferred_over_gmail(self, db_session, verified_strategy,
                                               gmail_account, microsoft365_account):
        """The user connected Microsoft to replace the mailboxes they removed."""
        microsoft365_account.scopes = "https://graph.microsoft.com/Mail.Send"
        db_session.commit()
        account = outreach_tasks._account_for_strategy(db_session, verified_strategy, now=NOW)
        assert isinstance(account, m.Microsoft365Account)

    def test_custom_smtp_still_comes_first(self, db_session, verified_strategy,
                                           gmail_account, microsoft365_account):
        """M-70 unchanged: adding a third sender does not demote SMTP."""
        microsoft365_account.scopes = "https://graph.microsoft.com/Mail.Send"
        smtp = _smtp(db_session, verified_strategy)
        account = outreach_tasks._account_for_strategy(db_session, verified_strategy, now=NOW)
        assert account.id == smtp.id

    def test_a_microsoft_mailbox_without_mail_send_is_skipped(self, db_session,
                                                              verified_strategy,
                                                              gmail_account,
                                                              microsoft365_account):
        """Connected under the old consent: Graph would answer 403 on every
        message, so Gmail is used and the operator is told to reconnect."""
        assert not ms365.can_send(microsoft365_account)
        account = outreach_tasks._account_for_strategy(db_session, verified_strategy, now=NOW)
        assert isinstance(account, m.GmailAccount)

    def test_the_channel_for_a_microsoft_account_is_the_microsoft_channel(
        self, db_session, microsoft365_account,
    ):
        channel = outreach_tasks._get_channel(db_session, microsoft365_account)
        assert isinstance(channel, ms365.Microsoft365Channel)
        assert channel.provider == "microsoft365"

# --------------------------------------------------------------------------
# The daily cap
# --------------------------------------------------------------------------


class TestDailyCap:
    def _sent(self, db, strategy, account, count, *, when=None):
        sequence = m.Sequence(strategy_id=strategy.id, name="S", channel="email",
                              status=m.SequenceStatus.ACTIVE)
        lead = m.Lead(strategy_id=strategy.id, source="apollo", external_id="cap-1",
                      full_name="Cap Lead", title="Owner", company="Co",
                      email="cap@example.com", status=m.LeadStatus.VERIFIED)
        db.add_all([sequence, lead])
        db.commit()
        for _ in range(count):
            db.add(m.Message(
                sequence_id=sequence.id, lead_id=lead.id, channel="email", step_no=1,
                template="t", status=m.MessageStatus.SENT,
                sender_ref=f"ms365:{account.id}", sent_at=when or NOW))
        db.commit()

    def test_at_the_cap_gmail_is_used_instead(self, db_session, verified_strategy,
                                             gmail_account, microsoft365_account,
                                             monkeypatch):
        from app.config import settings

        microsoft365_account.scopes = "https://graph.microsoft.com/Mail.Send"
        db_session.commit()
        monkeypatch.setattr(settings, "microsoft365_daily_cap", 2)
        self._sent(db_session, verified_strategy, microsoft365_account, 2)
        account = outreach_tasks._account_for_strategy(db_session, verified_strategy, now=NOW)
        assert isinstance(account, m.GmailAccount)

    def test_the_default_cap_is_three_thousand(self):
        """Founder instruction 2026-12-15 (GAP-OUT-28), raised from 100.

        Pinned so a later change to the number is a deliberate decision. Note
        this path has NO warmup ramp -- unlike custom SMTP
        (`custom_smtp_service.WARMUP_DAILY_CAP`) -- so this is the figure a
        mailbox may send on its FIRST day.
        """
        from app.config import Settings

        assert Settings().microsoft365_daily_cap == 3000

    def test_microsoft_has_no_warmup_ramp(self):
        """The premise of the comment above, asserted: nothing in the
        Microsoft send path consults account age, so the cap is the only
        limit."""
        import inspect

        from app.integrations import microsoft365

        source = inspect.getsource(microsoft365)
        assert "warmup" not in source.lower(), \
            "a warmup ramp now exists here -- the cap comment must be corrected"

    def test_under_the_cap_microsoft_is_still_used(self, db_session, verified_strategy,
                                                   gmail_account, microsoft365_account,
                                                   monkeypatch):
        from app.config import settings

        microsoft365_account.scopes = "https://graph.microsoft.com/Mail.Send"
        db_session.commit()
        monkeypatch.setattr(settings, "microsoft365_daily_cap", 5)
        self._sent(db_session, verified_strategy, microsoft365_account, 2)
        account = outreach_tasks._account_for_strategy(db_session, verified_strategy, now=NOW)
        assert isinstance(account, m.Microsoft365Account)


# --------------------------------------------------------------------------
# The REAL send path, end to end (M-91: isolation proves nothing)
# --------------------------------------------------------------------------


class TestTheRealSendPath:
    """Not `_get_channel` replaced with a fake, as the sender-priority tests
    do, but the real Microsoft365Channel with only its HTTP call stubbed --
    so what is asserted is the bytes the compliance-guarded send path really
    hands to Graph, footer and unsubscribe token included (R-L1, R-L2)."""

    @pytest.fixture()
    def on_the_wire(self, monkeypatch) -> dict:
        captured: dict = {}

        def fake_call(self, method, endpoint, **kw):
            captured.update({"method": method, "endpoint": endpoint, **kw})
            return {}
        monkeypatch.setattr(ms365.Microsoft365Channel, "call", fake_call)
        return captured

    def test_a_queued_email_leaves_through_graph(self, db_session, fake_claude, on_the_wire,
                                                 email_sequence, verified_leads,
                                                 microsoft365_account):
        from app.services import sequence_engine as engine

        microsoft365_account.scopes = "https://graph.microsoft.com/Mail.Send"
        db_session.commit()
        engine.enroll_leads(db_session, email_sequence, now=NOW)
        msg = (db_session.query(m.Message)
               .filter_by(status=m.MessageStatus.SCHEDULED, step_no=1).first())

        assert outreach_tasks.send_message_impl(db_session, msg.id, now=NOW) == "sent"
        assert msg.sender_ref == f"ms365:{microsoft365_account.id}"
        assert on_the_wire["endpoint"] == "/me/sendMail"
        assert on_the_wire["content_type"] == "text/plain"

    def test_the_unsubscribe_link_reaches_the_wire(self, db_session, fake_claude, on_the_wire,
                                                   email_sequence, verified_leads,
                                                   microsoft365_account):
        """R-L2 proven on the real path, not on a hand-built OutboundMessage:
        the footer and the one-click headers are added upstream of the
        channel, so only an end-to-end run shows they survive to Graph."""
        from app.services import sequence_engine as engine

        microsoft365_account.scopes = "https://graph.microsoft.com/Mail.Send"
        db_session.commit()
        engine.enroll_leads(db_session, email_sequence, now=NOW)
        msg = (db_session.query(m.Message)
               .filter_by(status=m.MessageStatus.SCHEDULED, step_no=1).first())
        outreach_tasks.send_message_impl(db_session, msg.id, now=NOW)

        sent = email.message_from_bytes(base64.b64decode(on_the_wire["content"]),
                                        policy=email.policy.default)
        assert sent["List-Unsubscribe"], "no unsubscribe header reached Graph"
        assert sent["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
        assert msg.unsubscribe_token and msg.unsubscribe_token in sent["List-Unsubscribe"]
        assert sent["From"] == microsoft365_account.email_address

    def test_a_graph_failure_does_not_mark_the_message_sent(self, db_session, fake_claude,
                                                            monkeypatch, email_sequence,
                                                            verified_leads,
                                                            microsoft365_account):
        from app.services import sequence_engine as engine

        reached: list[str] = []

        def boom(self, method, endpoint, **kw):
            reached.append(endpoint)
            raise ExternalAPIError("microsoft365", endpoint, "HTTP 403", status=403)
        monkeypatch.setattr(ms365.Microsoft365Channel, "call", boom)
        microsoft365_account.scopes = "https://graph.microsoft.com/Mail.Send"
        db_session.commit()
        engine.enroll_leads(db_session, email_sequence, now=NOW)
        msg = (db_session.query(m.Message)
               .filter_by(status=m.MessageStatus.SCHEDULED, step_no=1).first())

        assert outreach_tasks.send_message_impl(db_session, msg.id, now=NOW) != "sent"
        assert msg.status != m.MessageStatus.SENT
        # Without this the test passed even with the Microsoft branch of the
        # picker disabled -- "nothing sent" was true for the wrong reason
        # (NoSenderAccount), so it proved nothing about Graph.
        assert reached == ["/me/sendMail"]
