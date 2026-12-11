"""Sending from a connected Microsoft 365 mailbox through Microsoft Graph
(docs/features/microsoft365-send.md).

Offline: every HTTP call is a fake, no network, no real send (R-G6, R-S6).

Reading this mailbox back is GAP-OUT-22's subject and lives in
tests/test_microsoft365_inbox.py; what stays here is only that this channel
no longer refuses outright (TestRepliesAreNowRead).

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
import uuid
from datetime import timedelta

import httpx
import pytest

from app.db import models as m
from app.integrations import microsoft365 as ms365
from app.integrations.outreach_base import OutboundMessage
from app.integrations.plumbing import ExternalAPIError, OutcomeUnknown
from tests.conftest import NOW


def _out(**kwargs) -> OutboundMessage:
    base = {
        "message_id": str(uuid.uuid4()), "lead_id": str(uuid.uuid4()),
        "to_address": "prospect@example.com", "subject": "Quick question",
        "body": "Body text",
        "headers": {"List-Unsubscribe": "<https://api.example.com/unsubscribe/tok>",
                    "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"},
    }
    base.update(kwargs)
    return OutboundMessage(**base)


def _channel(db, account, captured: dict):
    """A channel whose `call` records what would go on the wire."""
    channel = ms365.Microsoft365Channel(account=account, session=db)

    def fake_call(method, endpoint, **kw):
        captured.update({"method": method, "endpoint": endpoint, **kw})
        return {}          # Graph answers 202 with an EMPTY body
    channel.call = fake_call                                    # type: ignore[assignment]
    return channel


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
# The scope the mailbox owner granted
# --------------------------------------------------------------------------


class TestScope:
    def test_mail_send_is_requested(self):
        """Without it Graph refuses /me/sendMail with 403 ErrorAccessDenied,
        and the connect flow would keep reporting success."""
        assert "https://graph.microsoft.com/Mail.Send" in ms365.MICROSOFT365_SCOPES

    def test_the_consent_url_carries_it(self, monkeypatch):
        monkeypatch.setattr(ms365.Microsoft365OAuth, "_redirect_uri",
                            staticmethod(lambda: "https://app.example.com/cb"))
        url = ms365.Microsoft365OAuth().build_auth_url("state-1")
        assert "Mail.Send" in url

    def test_an_account_connected_before_this_cannot_send(self, db_session,
                                                          microsoft365_account):
        """The scopes string on the row is the only record of what the user
        consented to. An old row is reported, never silently attempted --
        Graph would answer 403 on every message instead."""
        assert not ms365.can_send(microsoft365_account)
        microsoft365_account.scopes = (
            "openid profile offline_access User.Read https://graph.microsoft.com/Mail.Send")
        assert ms365.can_send(microsoft365_account)

# --------------------------------------------------------------------------
# send()
# --------------------------------------------------------------------------


class TestSend:
    def test_it_posts_base64_mime_as_text_plain(self, db_session, microsoft365_account):
        captured: dict = {}
        result = _channel(db_session, microsoft365_account, captured).send(_out())

        assert result.ok
        assert captured["method"] == "POST"
        assert captured["endpoint"] == "/me/sendMail"
        assert captured["content_type"] == "text/plain"
        assert captured["idempotent"] is False
        # Standard base64, NOT Gmail's urlsafe alphabet: Graph rejects
        # "-" and "_" with "Invalid base64 string for MIME content".
        decoded = base64.b64decode(captured["content"])
        assert decoded.startswith(b"From:") or b"\nFrom:" in decoded

    def test_the_one_click_unsubscribe_headers_survive(self, db_session,
                                                       microsoft365_account):
        """R-L2. The whole reason this channel sends MIME."""
        captured: dict = {}
        _channel(db_session, microsoft365_account, captured).send(_out())
        sent = email.message_from_bytes(base64.b64decode(captured["content"]),
                                        policy=email.policy.default)
        assert sent["List-Unsubscribe"] == "<https://api.example.com/unsubscribe/tok>"
        assert sent["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
        # Unencoded, on one line (OUTBOUND_POLICY -- M-70's SmtpChannel bug).
        assert b"=?utf-8?" not in base64.b64decode(captured["content"])

    def test_it_sends_exactly_what_build_mime_emits(self, db_session, microsoft365_account):
        """Same bytes as the Gmail path, so the F03 one-click preflight that
        inspects build_mime also describes this channel."""
        from app.integrations import gmail

        captured: dict = {}
        out = _out(metadata={"html_body": "<p>Body text</p>"})
        _channel(db_session, microsoft365_account, captured).send(out)
        sent = email.message_from_bytes(base64.b64decode(captured["content"]),
                                        policy=email.policy.default)
        built = gmail.build_mime(microsoft365_account.email_address, out)

        def shape(msg):   # the multipart boundary is random; nothing else is
            return ([(k, v) for k, v in msg.items()
                     if k not in ("Content-Type", "Message-ID")],
                    [(p.get_content_type(), p.get_content()) for p in msg.iter_parts()])

        assert shape(sent) == shape(built)
        assert sent["From"] == microsoft365_account.email_address

    def test_it_mints_its_own_message_id(self, db_session, microsoft365_account):
        """Graph answers 202 with an EMPTY body: no message id, no thread id,
        and nothing to read back (Gmail reads its own Message-ID from the
        sent message). So the id must be in the MIME we send, or a follow-up
        can never set In-Reply-To and no client threads the conversation."""
        captured: dict = {}
        result = _channel(db_session, microsoft365_account, captured).send(_out())
        sent = email.message_from_bytes(base64.b64decode(captured["content"]),
                                        policy=email.policy.default)

        assert result.rfc_message_id
        assert result.rfc_message_id == sent["Message-ID"]
        assert result.rfc_message_id.startswith("<") and result.rfc_message_id.endswith(">")
        # It is what the message is found by later, so it is also the id.
        assert result.provider_message_id == result.rfc_message_id

    def test_a_follow_up_threads_on_the_parent(self, db_session, microsoft365_account):
        captured: dict = {}
        out = _out(headers={"In-Reply-To": "<parent@example.com>",
                            "References": "<parent@example.com>"})
        _channel(db_session, microsoft365_account, captured).send(out)
        sent = email.message_from_bytes(base64.b64decode(captured["content"]),
                                        policy=email.policy.default)
        assert sent["In-Reply-To"] == "<parent@example.com>"

    def test_an_empty_202_body_is_a_success_not_a_failure(self, db_session,
                                                          microsoft365_account):
        """The resend trap: Graph returns 202 and no body, so a send path that
        treats an unparseable body as an error would mail the prospect twice."""
        captured: dict = {}
        assert _channel(db_session, microsoft365_account, captured).send(_out()).ok

    def test_an_unknown_outcome_is_never_resent(self, db_session, microsoft365_account):
        """A timeout or 5xx after the request left: Graph may have sent it."""
        channel = ms365.Microsoft365Channel(account=microsoft365_account, session=db_session)

        def boom(*a, **kw):
            raise OutcomeUnknown("microsoft365", "/me/sendMail", "outcome unknown", status=503)
        channel.call = boom                                     # type: ignore[assignment]

        result = channel.send(_out())
        assert not result.ok
        assert result.permanent_failure is True                 # => not retried
        assert result.raw.get("outcome_unknown") is True
        assert "Sent" in (result.error or "")                   # tells the operator where to look

    @pytest.mark.parametrize("status,permanent", [(400, True), (403, True),
                                                  (429, False), (503, False)])
    def test_a_provider_error_is_classified_by_status(self, db_session, microsoft365_account,
                                                      status, permanent):
        channel = ms365.Microsoft365Channel(account=microsoft365_account, session=db_session)

        def boom(*a, **kw):
            raise ExternalAPIError("microsoft365", "/me/sendMail", f"HTTP {status}",
                                   status=status)
        channel.call = boom                                     # type: ignore[assignment]

        result = channel.send(_out())
        assert not result.ok
        assert result.permanent_failure is permanent

# --------------------------------------------------------------------------
# An empty 2xx body must not raise in the shared HTTP layer
# --------------------------------------------------------------------------


class TestEmptyBody:
    def test_a_202_with_no_body_returns_an_empty_dict(self, fake_redis):
        """Before this, `call` parsed every non-204 body as JSON, so Graph's
        202-with-no-body raised on a send that had SUCCEEDED."""
        from app.integrations.plumbing import BaseHttpAdapter

        class _Adapter(BaseHttpAdapter):
            provider = "microsoft365"
            base_url = "https://graph.example.test"

            def _auth(self):
                return {}

        transport = httpx.MockTransport(
            lambda request: httpx.Response(202, content=b""))
        adapter = _Adapter(redis=fake_redis, sleep=lambda s: None,
                           http=httpx.Client(transport=transport,
                                             base_url="https://graph.example.test"))
        assert adapter.call("POST", "/me/sendMail", content=b"x",
                            content_type="text/plain", idempotent=False) == {}

    def test_the_body_goes_on_the_wire_verbatim(self, fake_redis):
        from app.integrations.plumbing import BaseHttpAdapter

        class _Adapter(BaseHttpAdapter):
            provider = "microsoft365"
            base_url = "https://graph.example.test"

            def _auth(self):
                return {}

        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["body"] = request.content
            seen["ctype"] = request.headers.get("content-type")
            return httpx.Response(202, content=b"")

        adapter = _Adapter(redis=fake_redis, sleep=lambda s: None,
                           http=httpx.Client(transport=httpx.MockTransport(handler),
                                             base_url="https://graph.example.test"))
        adapter.call("POST", "/me/sendMail", content=b"RkZG",
                     content_type="text/plain", idempotent=False)
        assert seen["body"] == b"RkZG"
        assert seen["ctype"] == "text/plain"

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

    def test_sends_are_counted_by_sender_ref_and_sent_at(self, db_session, verified_strategy,
                                                         microsoft365_account):
        """M-70's third bug: counting by created_at reads 0 for ever, because
        a step-1 row is created at enrolment, not at send."""
        assert ms365.sends_today(db_session, microsoft365_account.id, now=NOW) == 0
        self._sent(db_session, verified_strategy, microsoft365_account, 3)
        assert ms365.sends_today(db_session, microsoft365_account.id, now=NOW) == 3

    def test_yesterdays_sends_do_not_count(self, db_session, verified_strategy,
                                           microsoft365_account):
        self._sent(db_session, verified_strategy, microsoft365_account, 2,
                   when=NOW - timedelta(days=1))
        assert ms365.sends_today(db_session, microsoft365_account.id, now=NOW) == 0


# --------------------------------------------------------------------------
# What is deliberately still missing
# --------------------------------------------------------------------------


class TestRepliesAreNowRead:
    """REQUIREMENT CHANGED (GAP-OUT-22, docs/features/microsoft365-inbox.md).

    This class used to assert `fetch_replies` RAISES ChannelNotReady, and
    that was the correct assertion while the reader did not exist: nothing
    called it, so a reply, a bounce and an unsubscribe-by-reply to this
    mailbox were invisible. The reader now exists, so the assertion is
    inverted rather than removed -- what must not regress is that this
    channel is read at all, and that a mailbox whose consent does not cover
    reading says so instead of silently returning nothing (M-62).
    """

    def test_fetch_replies_no_longer_refuses_outright(self, db_session,
                                                      microsoft365_account):
        from app.services import ms365_inbox

        microsoft365_account.scopes = (
            "https://graph.microsoft.com/Mail.Send "
            "https://graph.microsoft.com/Mail.Read")
        db_session.commit()
        channel = ms365.Microsoft365Channel(account=microsoft365_account,
                                            session=db_session)
        channel.call = lambda *a, **kw: {"value": []}    # type: ignore[assignment]
        assert channel.fetch_replies() == []
        assert ms365_inbox.FOLDERS

    def test_a_mailbox_without_read_consent_says_so(self, db_session,
                                                    microsoft365_account):
        """Not a silent empty list: an owner who has not reconnected since
        Mail.Read was requested must be distinguishable from an owner whose
        mailbox is simply quiet."""
        from app.services import ms365_inbox

        microsoft365_account.scopes = "https://graph.microsoft.com/Mail.Send"
        db_session.commit()
        channel = ms365.Microsoft365Channel(account=microsoft365_account,
                                            session=db_session)
        with pytest.raises(ms365_inbox.GraphUnavailable):
            channel.fetch_replies()
