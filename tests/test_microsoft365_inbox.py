"""Reading a connected Microsoft 365 mailbox over Graph: replies and bounces
(docs/features/microsoft365-inbox.md, GAP-OUT-22).

Offline: every Graph call is a fake, no network (R-G6, R-S6).

The two facts these tests exist to pin:

1. A message is NOT OPENED unless its sender is a lead this owner emailed,
   or it looks like a delivery notice. The listing asks Graph for header
   fields only, so a message that fails triage is never downloaded -- which
   is what `docs/PRIVACY_POLICY.md` promises and what a broad `Mail.Read`
   consent does not by itself guarantee.

2. Four folders are read and four are deliberately not. Sent Items, Drafts,
   Notes and Conversation History hold no inbound mail about our sends, so
   reading them would add nothing and disclose more.

And the live failure that prompted it: Graph answers /me/sendMail with
202 *Accepted* while Exchange refuses the message downstream with
550 5.7.708, so a run marks messages `sent` that were never delivered and
the only record is the notice in this mailbox.
"""

from __future__ import annotations

import email
from datetime import timedelta

import pytest

from app.db import models as m
from app.integrations import microsoft365 as ms365
from app.services import ms365_inbox, smtp_inbox
from tests.conftest import NOW

READ = "https://graph.microsoft.com/Mail.Read"
SEND = "https://graph.microsoft.com/Mail.Send"


# --------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------


def _item(graph_id, *, sender, subject="Re: Quick question", folder="inbox",
          received=None, conversation="conv-1"):
    return {
        "id": graph_id,
        "internetMessageId": f"<{graph_id}@example.com>",
        "conversationId": conversation,
        "subject": subject,
        "from": {"emailAddress": {"address": sender}},
        "receivedDateTime": (received or NOW).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "_folder": folder,
    }


def _reply_mime(graph_id, sender, body="Not interested, thanks.",
                references=None):
    refs = f"References: {references}\nIn-Reply-To: {references}\n" if references else ""
    return (f"From: {sender}\nTo: us@tenant.example.com\n"
            f"Subject: Re: Quick question\nMessage-ID: <{graph_id}@example.com>\n"
            f"{refs}Content-Type: text/plain\n\n{body}\n").encode()


def _ndr_mime(bounced_address, *, status="5.7.708", original_id=None):
    """An Exchange-shaped NDR: multipart/report with RFC 3464's structured
    delivery-status part. The 550 5.7.708 shape that actually arrived."""
    original = (f"Message-ID: {original_id}\nTo: {bounced_address}\n"
                "Subject: Pro Roofing in AI search results\n\n"
                if original_id else f"To: {bounced_address}\n\n")
    return (
        "From: postmaster@tenant.example.com\n"
        "To: us@tenant.example.com\n"
        "Subject: Undeliverable: Pro Roofing in AI search results\n"
        'Content-Type: multipart/report; report-type=delivery-status;'
        ' boundary="b1"\n\n'
        "--b1\nContent-Type: text/plain\n\n"
        "Delivery has failed to these recipients or groups:\n"
        f"{bounced_address}\n\n"
        "--b1\nContent-Type: message/delivery-status\n\n"
        "Reporting-MTA: dns;tenant.example.com\n\n"
        f"Final-Recipient: rfc822;{bounced_address}\n"
        "Action: failed\n"
        f"Status: {status}\n"
        "Diagnostic-Code: smtp;550 5.7.708 Service unavailable. Access denied,"
        " traffic not accepted from this IP\n\n"
        "--b1\nContent-Type: message/rfc822\n\n"
        f"{original}"
        "--b1--\n"
    ).encode()


class FakeGraph:
    """Records every folder listed and every message opened, so a test can
    assert what was NOT read as easily as what was."""

    def __init__(self, items, mime=None, list_errors=None, mime_errors=None):
        self.items = list(items)
        self.mime = dict(mime or {})
        self.list_errors = dict(list_errors or {})
        self.mime_errors = dict(mime_errors or {})
        self.folders_listed: list[str] = []
        self.opened: list[str] = []
        self.list_params: list[dict] = []

    def list_folder(self, folder, *, since, top):
        self.folders_listed.append(folder)
        self.list_params.append({"since": since, "top": top})
        if folder in self.list_errors:
            raise self.list_errors[folder]
        return {"value": [{k: v for k, v in i.items() if k != "_folder"}
                          for i in self.items if i["_folder"] == folder]}

    def fetch_mime(self, message_id):
        self.opened.append(message_id)
        if message_id in self.mime_errors:
            raise self.mime_errors[message_id]
        return self.mime.get(message_id, b"")


def _err(status):
    from app.integrations.plumbing import ExternalAPIError
    return ExternalAPIError("microsoft365", "/x", f"HTTP {status}", status=status)


@pytest.fixture()
def readable(db_session, microsoft365_account):
    microsoft365_account.scopes = f"{SEND} {READ}"
    db_session.commit()
    return microsoft365_account


@pytest.fixture()
def emailed_lead(db_session, verified_strategy):
    """A lead this owner has EMAILED -- which is what makes its address one
    the triage will open a message from."""
    lead = m.Lead(strategy_id=verified_strategy.id, company="Pro Roofing",
                  source="fakesource",
                  email="juan@myproroofing.example.com", status=m.LeadStatus.CONTACTED)
    seq = m.Sequence(strategy_id=verified_strategy.id,
                     channel=m.ChannelType.EMAIL, name="Outreach",
                     status=m.SequenceStatus.ACTIVE)
    db_session.add_all([lead, seq])
    db_session.flush()
    sent = m.Message(sequence_id=seq.id, lead_id=lead.id,
                     channel=m.ChannelType.EMAIL,
                     status=m.MessageStatus.SENT, step_no=1,
                     template="opener", subject="Pro Roofing in AI search results",
                     body="hello", sent_at=NOW,
                     rfc_message_id="<opener-1@tenant.example.com>")
    db_session.add(sent)
    db_session.commit()
    return lead


# --------------------------------------------------------------------------
# What is read, and what is not
# --------------------------------------------------------------------------


class TestWhichFoldersAreRead:
    def test_four_folders_are_read(self, db_session, readable):
        graph = FakeGraph([])
        ms365_inbox.fetch_replies(db_session, readable, channel=graph)
        assert graph.folders_listed == ["inbox", "junkemail", "archive",
                                        "deleteditems"]

    def test_sent_drafts_notes_and_history_are_never_listed(self, db_session,
                                                            readable):
        """The privacy promise, asserted rather than described: these four
        hold no inbound mail about our sends."""
        graph = FakeGraph([])
        ms365_inbox.fetch_replies(db_session, readable, channel=graph)
        for folder in ("sentitems", "drafts", "notes", "conversationhistory"):
            assert folder not in graph.folders_listed

    def test_a_folder_this_tenant_lacks_does_not_stop_the_others(
            self, db_session, readable, emailed_lead):
        """Archive is absent in some tenants: a 404 on one folder must not
        cost the mailbox its Inbox."""
        item = _item("g1", sender=emailed_lead.email)
        graph = FakeGraph([item], mime={"g1": _reply_mime("g1", emailed_lead.email)},
                          list_errors={"archive": _err(404)})
        out = ms365_inbox.fetch_replies(db_session, readable, channel=graph)
        assert len(out) == 1
        assert graph.folders_listed == ["inbox", "junkemail", "archive",
                                        "deleteditems"]

    def test_a_reply_misfiled_into_junk_is_still_found(self, db_session, readable,
                                                       emailed_lead):
        item = _item("g9", sender=emailed_lead.email, folder="junkemail")
        graph = FakeGraph([item], mime={"g9": _reply_mime("g9", emailed_lead.email)})
        out = ms365_inbox.fetch_replies(db_session, readable, channel=graph)
        assert [msg.provider_message_id for msg in out] == ["ms365:g9"]


class TestTriageHappensBeforeAnyBodyIsDownloaded:
    def test_a_stranger_is_never_opened(self, db_session, readable, emailed_lead):
        """The whole privacy argument in one assertion: an unrelated personal
        email in the same Inbox is listed and never fetched."""
        graph = FakeGraph([_item("g2", sender="aunt@family.example.com",
                                 subject="Lunch on Sunday?")])
        out = ms365_inbox.fetch_replies(db_session, readable, channel=graph)
        assert out == []
        assert graph.opened == []

    def test_a_lead_we_emailed_is_opened(self, db_session, readable, emailed_lead):
        graph = FakeGraph([_item("g3", sender=emailed_lead.email)],
                          mime={"g3": _reply_mime("g3", emailed_lead.email)})
        out = ms365_inbox.fetch_replies(db_session, readable, channel=graph)
        assert graph.opened == ["g3"]
        assert out[0].from_address == emailed_lead.email
        assert "Not interested" in out[0].body

    def test_a_lead_we_have_not_emailed_is_not_opened(self, db_session, readable,
                                                      verified_strategy):
        """A lead row alone is not enough: the address must be one Vectorae
        actually sent to, or any address in the pool could open mail."""
        lead = m.Lead(strategy_id=verified_strategy.id, company="Cold",
                      source="fakesource",
                      email="never@example.com", status=m.LeadStatus.VERIFIED)
        db_session.add(lead)
        db_session.commit()
        graph = FakeGraph([_item("g4", sender="never@example.com")])
        assert ms365_inbox.fetch_replies(db_session, readable, channel=graph) == []
        assert graph.opened == []

    def test_the_listing_asks_for_header_fields_only(self, db_session, readable):
        """$select is the privacy control: without it Graph returns
        bodyPreview for every message in the folder."""
        channel = ms365.Microsoft365Channel(account=readable, session=db_session)
        seen: dict = {}

        def fake_call(method, endpoint, **kw):
            seen.update({"method": method, "endpoint": endpoint, **kw})
            return {"value": []}
        channel.call = fake_call                        # type: ignore[assignment]
        channel.list_folder("inbox", since="2026-12-10T00:00:00Z", top=50)

        select = seen["params"]["$select"]
        assert "bodyPreview" not in select
        assert "body" not in select.split(",")
        for field in ("id", "conversationId", "subject", "from", "receivedDateTime"):
            assert field in select
        assert seen["params"]["$filter"] == "receivedDateTime ge 2026-12-10T00:00:00Z"


# --------------------------------------------------------------------------
# Delivery notices -- the 550 5.7.708 that prompted this
# --------------------------------------------------------------------------


class TestDeliveryNotices:
    def test_an_undeliverable_from_a_server_is_opened(self, db_session, readable,
                                                      emailed_lead):
        """Exchange sends its NDR from the recipient's own server, not from a
        postmaster address, so the daemon test alone would have missed the
        live one: the subject's shape is what catches it."""
        item = _item("g5", sender="noreply@someserver.example.com",
                     subject="Undeliverable: Pro Roofing in AI search results")
        graph = FakeGraph([item], mime={"g5": _ndr_mime(emailed_lead.email)})
        out = ms365_inbox.fetch_replies(db_session, readable, channel=graph)
        assert graph.opened == ["g5"]
        assert out[0].raw["bounce"]["recipient"] == emailed_lead.email
        assert out[0].raw["bounce"]["status"] == "5.7.708"

    def test_the_bounced_recipient_comes_from_the_structured_part(
            self, db_session, readable, emailed_lead):
        """Why raw MIME is fetched at all: Graph's JSON message object omits
        RFC 3464's message/delivery-status part, so the recipient and the
        status code would have had to be guessed from prose."""
        mime = _ndr_mime(emailed_lead.email, status="5.1.1",
                         original_id="<opener-1@tenant.example.com>")
        parsed = email.message_from_bytes(mime)
        details = smtp_inbox.delivery_notice_details(parsed)
        assert details["recipient"] == emailed_lead.email
        assert details["status"] == "5.1.1"
        assert details["original_message_id"] == "<opener-1@tenant.example.com>"

    def test_a_notice_about_someone_elses_lead_is_discarded(self, db_session,
                                                            readable, emailed_lead):
        """Opened only to read the recipient it names. Not one of this
        owner's leads, so it is dropped unstored."""
        item = _item("g6", sender="postmaster@elsewhere.example.com",
                     subject="Undeliverable: something else")
        graph = FakeGraph([item],
                          mime={"g6": _ndr_mime("stranger@other.example.com")})
        out = ms365_inbox.fetch_replies(db_session, readable, channel=graph)
        assert graph.opened == ["g6"]
        assert out == []

    def test_a_reply_mentioning_undeliverable_is_not_treated_as_a_notice(
            self, db_session, readable, emailed_lead):
        """Matched on the START of the subject only, so ordinary copy that
        happens to use the word is not reclassified as a bounce."""
        item = _item("g7", sender=emailed_lead.email,
                     subject="Re: your email was undeliverable to my colleague")
        graph = FakeGraph([item], mime={"g7": _reply_mime("g7", emailed_lead.email)})
        out = ms365_inbox.fetch_replies(db_session, readable, channel=graph)
        assert "bounce" not in out[0].raw


# --------------------------------------------------------------------------
# Consent
# --------------------------------------------------------------------------


class TestConsent:
    def test_a_mailbox_without_mail_read_is_not_polled(self, db_session,
                                                       microsoft365_account):
        microsoft365_account.scopes = SEND
        db_session.commit()
        assert ms365_inbox.pollable(db_session) == []

    def test_a_mailbox_with_mail_read_is_polled(self, db_session, readable):
        assert [a.id for a in ms365_inbox.pollable(db_session)] == [readable.id]

    def test_reading_without_consent_raises_rather_than_calling_graph(
            self, db_session, microsoft365_account):
        microsoft365_account.scopes = SEND
        db_session.commit()
        graph = FakeGraph([])
        with pytest.raises(ms365_inbox.GraphUnavailable) as exc:
            ms365_inbox.fetch_replies(db_session, microsoft365_account, channel=graph)
        assert exc.value.reason == ms365_inbox.ERROR_NO_CONSENT
        assert graph.folders_listed == []

    def test_mail_readbasic_is_not_enough(self):
        """It withholds the body, so a bounce could not be matched to the
        send that failed."""
        class Account:
            scopes = "https://graph.microsoft.com/Mail.ReadBasic"
        assert ms365.can_read(Account()) is False

    def test_mail_read_is_requested_at_connect(self):
        assert ms365.MAIL_READ_SCOPE in ms365.MICROSOFT365_SCOPES


# --------------------------------------------------------------------------
# The poll
# --------------------------------------------------------------------------


class TestPoll:
    def test_it_routes_through_the_existing_router(self, db_session, readable,
                                                   emailed_lead, monkeypatch):
        """R-L1: no new send-path or compliance code. Suppression, stop words
        and bounce recording stay where they already are."""
        routed: list = []
        monkeypatch.setattr("app.workers.outreach_tasks.route_inbound_impl",
                            lambda s, msg, acct: routed.append((msg, acct)))
        graph = FakeGraph([_item("g8", sender=emailed_lead.email)],
                          mime={"g8": _reply_mime("g8", emailed_lead.email)})
        assert ms365_inbox.poll_account(db_session, readable, now=NOW,
                                        channel=graph) == 1
        assert routed[0][0].provider_message_id == "ms365:g8"
        assert routed[0][1].id == readable.id

    def test_a_read_failure_records_a_reason_and_never_deactivates(
            self, db_session, microsoft365_account):
        """M-71: a SEND failure retires a mailbox. A missing Mail.Read must
        not stop this mailbox sending."""
        microsoft365_account.scopes = SEND
        db_session.commit()
        assert ms365_inbox.poll_account(db_session, microsoft365_account,
                                        now=NOW, channel=FakeGraph([])) == 0
        assert microsoft365_account.read_last_error == ms365_inbox.ERROR_NO_CONSENT
        assert microsoft365_account.last_poll_at == NOW

    def test_a_successful_read_clears_a_previous_error(self, db_session, readable):
        readable.read_last_error = ms365_inbox.ERROR_GRAPH
        db_session.commit()
        ms365_inbox.poll_account(db_session, readable, now=NOW,
                                 channel=FakeGraph([]))
        assert readable.read_last_error is None

    def test_the_watermark_stops_at_the_message_it_routed(self, db_session,
                                                          readable, emailed_lead,
                                                          monkeypatch):
        """A later message Graph would not return is re-read next poll, not
        skipped for ever."""
        monkeypatch.setattr("app.workers.outreach_tasks.route_inbound_impl",
                            lambda s, msg, acct: None)
        first = NOW - timedelta(hours=2)
        graph = FakeGraph([_item("ga", sender=emailed_lead.email, received=first)],
                          mime={"ga": _reply_mime("ga", emailed_lead.email)})
        ms365_inbox.poll_account(db_session, readable, now=NOW, channel=graph)
        assert readable.last_read_at is not None
        assert readable.last_read_at < NOW

    def test_the_watermark_uses_graphs_clock_not_the_senders_date(
            self, db_session, readable, emailed_lead, monkeypatch):
        """The defect this test was written for: the received time was taken
        from the MIME `Date:` header, which the SENDER writes. With no Date
        the watermark jumped to `now` and every message behind it would have
        been skipped for ever. `$filter` runs on Graph's receivedDateTime, so
        the watermark has to be in the same clock.
        """
        monkeypatch.setattr("app.workers.outreach_tasks.route_inbound_impl",
                            lambda s, msg, acct: None)
        arrived = NOW - timedelta(hours=3)
        mime = _reply_mime("gd", emailed_lead.email)
        assert b"Date:" not in mime          # the sender wrote none
        graph = FakeGraph([_item("gd", sender=emailed_lead.email, received=arrived)],
                          mime={"gd": mime})
        out = ms365_inbox.fetch_replies(db_session, readable, channel=graph)
        assert out[0].received_at == arrived
        ms365_inbox.poll_account(db_session, readable, now=NOW, channel=graph)
        assert readable.last_read_at == arrived

    def test_an_unparseable_received_time_falls_back_rather_than_raising(self):
        assert ms365_inbox.received_at({"receivedDateTime": "not a date"}) is None
        assert ms365_inbox.received_at({}) is None

    def test_the_first_poll_is_bounded(self, db_session, readable):
        """A newly connected mailbox is not read from the beginning of its
        history."""
        graph = FakeGraph([])
        ms365_inbox.poll_account(db_session, readable, now=NOW, channel=graph)
        since = graph.list_params[0]["since"]
        expected = (NOW - timedelta(days=ms365_inbox.FIRST_POLL_DAYS))
        assert since == expected.strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_the_same_mail_in_two_folders_is_routed_once(self, db_session, readable,
                                                         emailed_lead):
        items = [_item("gz", sender=emailed_lead.email, folder="inbox"),
                 _item("gz", sender=emailed_lead.email, folder="archive")]
        graph = FakeGraph(items, mime={"gz": _reply_mime("gz", emailed_lead.email)})
        out = ms365_inbox.fetch_replies(db_session, readable, channel=graph)
        assert len(out) == 1
        assert graph.opened == ["gz"]


class TestFetchMimeDoesNotLeakProviderText:
    """ERRORS.md section 5: provider text must not reach a user. The AST scan
    in tests/test_gaps_sweep_2.py caught the first version of this doing
    exactly that -- `raise ExternalAPIError(..., f"{type(exc).__name__}:
    {exc}")` inside an except handler -- and the capped quick gate did not
    run that scan, so the whole offline suite is what found it.
    """

    def test_a_transport_error_raises_fixed_text(self, db_session, readable,
                                                 fake_redis):
        import httpx

        from app.integrations.plumbing import ExternalAPIError

        channel = ms365.Microsoft365Channel(account=readable, session=db_session,
                                            redis=fake_redis)

        def boom(*a, **kw):
            raise httpx.ReadTimeout("graph.microsoft.com said something specific")
        channel.http.request = boom                     # type: ignore[assignment]
        channel._auth = lambda: {"headers": {}}         # type: ignore[assignment]

        with pytest.raises(ExternalAPIError) as exc:
            channel.fetch_mime("some-id")
        assert "something specific" not in str(exc.value)
        assert "ReadTimeout" not in str(exc.value)
        assert "could not be read" in str(exc.value)

    def test_a_4xx_is_not_retried_and_carries_its_status(self, db_session,
                                                         readable, fake_redis):
        """Not retried on purpose: the watermark only advances past a message
        it has routed, so an unread one is re-read next poll instead."""
        from app.integrations.plumbing import ExternalAPIError

        calls: list = []

        class Resp:
            status_code = 403
            text = "ErrorAccessDenied"
            content = b""

        def once(*a, **kw):
            calls.append(1)
            return Resp()
        channel = ms365.Microsoft365Channel(account=readable, session=db_session,
                                            redis=fake_redis)
        channel.http.request = once                     # type: ignore[assignment]
        channel._auth = lambda: {"headers": {}}         # type: ignore[assignment]

        with pytest.raises(ExternalAPIError) as exc:
            channel.fetch_mime("some-id")
        assert exc.value.status == 403
        assert len(calls) == 1

    def test_a_single_unreadable_message_does_not_fail_the_whole_poll(
            self, db_session, readable, emailed_lead):
        """A 403 or 404 on ONE message is skipped; anything else stops the
        folder so nothing is silently passed over."""
        graph = FakeGraph([_item("gx", sender=emailed_lead.email),
                           _item("gy", sender=emailed_lead.email)],
                          mime={"gy": _reply_mime("gy", emailed_lead.email)},
                          mime_errors={"gx": _err(404)})
        out = ms365_inbox.fetch_replies(db_session, readable, channel=graph)
        assert [msg.provider_message_id for msg in out] == ["ms365:gy"]

    def test_an_unexpected_mime_error_stops_rather_than_skips(self, db_session,
                                                              readable,
                                                              emailed_lead):
        graph = FakeGraph([_item("gw", sender=emailed_lead.email)],
                          mime_errors={"gw": _err(500)})
        with pytest.raises(ms365_inbox.GraphUnavailable):
            ms365_inbox.fetch_replies(db_session, readable, channel=graph)


class TestTheChannelNoLongerRefuses:
    def test_fetch_replies_delegates_instead_of_raising(self, db_session, readable,
                                                        monkeypatch):
        """Before this it raised ChannelNotReady, which is why poll_replies
        never called it."""
        called: dict = {}
        monkeypatch.setattr(ms365_inbox, "fetch_replies",
                            lambda s, a, **kw: (called.update(kw=kw), [])[1])
        channel = ms365.Microsoft365Channel(account=readable, session=db_session)
        assert channel.fetch_replies(since=NOW) == []
        assert called["kw"]["since"] == NOW

    def test_the_beat_task_polls_microsoft_mailboxes(self):
        """The dispatcher has to name this module, or the reader is dead code
        exactly as GAP-UI-01's controls were."""
        import inspect

        from app.workers import outreach_tasks
        source = inspect.getsource(outreach_tasks.poll_replies)
        assert "ms365_inbox.pollable" in source
        assert "ms365_inbox.poll_account" in source
