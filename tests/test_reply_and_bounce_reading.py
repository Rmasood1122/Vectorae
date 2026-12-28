"""Receiving mail: nothing hides a reply, and a notice is never an opt-out
(docs/features/reply-and-bounce-reading.md).

Three promises, each driven through the real poll and the real router:

1. READING. Unrelated mail moves the cursor too, so a busy inbox cannot hide a
   reply, a stop request or a bounce; a poll that fails half-way neither skips
   nor repeats anything.
2. BOUNCES. A notice with a machine-readable delivery status is decided from
   that status. No model answer and no word in the quoted email changes it.
3. OPT-OUTS (the legal side). A person who asks to stop is unsubscribed: also
   when they quote or attach a notice, and also from a role address.

Offline: fake IMAP, Graph and Gmail servers, no socket, no sleep (R-G6, R-S6).
All addresses are synthetic (R-S5).
"""

from __future__ import annotations

import base64
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from app.db import models as m
from app.integrations import gmail
from app.integrations.outreach_base import InboundMessage
from app.services import ms365_inbox, reply_classification, smtp_inbox
from app.workers import outreach_tasks
from app.workers.lead_tasks import is_suppressed
from tests.test_microsoft365_inbox import (  # noqa: F401 -- fixtures
    _err,
    _item,
    _reply_mime,
    emailed_lead,
    readable,
)
from tests.test_smtp_inbox import (  # noqa: F401 -- fixtures
    NOW,
    OUR_ID,
    FakeImap,
    _dsn,
    _poll,
    _raw,
    mailbox,
    sent_step1,
)

US = "sender@mail.example.com"
LEAD = "lead0@co0.com"
STRANGER = "shop@newsletter.example"
FOOTER = ("Don't want these emails? Unsubscribe instantly: "
          "https://api.example.com/unsubscribe/abc")
#: Exchange signs its own notices as MicrosoftExchange<32 hex>@<the recipient's domain>.
EXCHANGE = "MicrosoftExchange329e71ec88ae4615bbc36ab6ce41109e@co0.com"

EVERY_LABEL = ["bounce", "unsubscribe_request", "automated_response", "out_of_office",
               "question", "interested", "not_interested", RuntimeError("model down")]


@pytest.fixture()
def model(monkeypatch):
    """The classifier's model, answering whatever a test says. Counts calls."""
    class Client:
        answer: object = "question"
        calls = 0

        def complete_json(self, **_kw):
            self.calls += 1
            if isinstance(self.answer, Exception):
                raise self.answer
            return {"classification": self.answer}

    client = Client()
    monkeypatch.setattr(reply_classification, "get_client", lambda: client)
    return client


@pytest.fixture()
def step2(db_session, sent_step1):
    """The next email of the same lead, waiting. What a stop must cancel."""
    row = m.Message(sequence_id=sent_step1.sequence_id, lead_id=sent_step1.lead_id,
                    channel=m.ChannelType.EMAIL, step_no=2, template="t",
                    status=m.MessageStatus.SCHEDULED, scheduled_at=NOW + timedelta(days=1))
    db_session.add(row)
    db_session.commit()
    return row


def _replies(db):
    return db.execute(select(m.InboundReply)).scalars().all()


def _outcomes(db, event):
    return db.execute(select(m.Outcome).where(m.Outcome.event == event)).scalars().all()


def _enrollment(db, lead):
    return db.execute(select(m.SequenceEnrollment).where(
        m.SequenceEnrollment.lead_id == lead.id)).scalars().first()


def notice(to=LEAD, *, status="5.1.1", action="failed", sender="MAILER-DAEMON@mail.example.com",
           words="Your message could not be delivered.", original_id=OUR_ID, original_to=None,
           diagnostic=None, subject="Undeliverable: Quick question", message_id="<ndr-1@co0.com>"):
    """An RFC 3464 notice that quotes our whole email, footer included."""
    fields = [f"Final-Recipient: rfc822; {to}"]
    fields += [f"Action: {action}"] if action else []
    fields += [f"Status: {status}"] if status else []
    fields += [f"Diagnostic-Code: smtp; {diagnostic}"] if diagnostic else []
    original = [f"From: {US}", f"To: {original_to or to}", "Subject: Quick question"]
    original += [f"Message-ID: {original_id}"] if original_id else []
    return "\r\n".join([
        f"From: {sender}", f"To: {US}", f"Subject: {subject}", f"Message-ID: {message_id}",
        "Date: Sun, 6 Dec 2026 11:30:00 +0000",
        'Content-Type: multipart/report; report-type=delivery-status; boundary="B1"', "",
        "--B1", "Content-Type: text/plain; charset=utf-8", "",
        words, "", "Original message:", "Hi there", FOOTER, "or reply unsubscribe", "",
        "--B1", "Content-Type: message/delivery-status", "",
        "Reporting-MTA: dns; mail.example.com", "", *fields, "",
        "--B1", "Content-Type: message/rfc822", "", *original, "", "Hi there", FOOTER, "",
        "--B1--", ""]).encode()


def _unrelated(n, start=1):
    return {uid: _raw(STRANGER, US, f"Offer {uid}", "Click to unsubscribe",
                      message_id=f"<offer-{uid}@newsletter.example>")
            for uid in range(start, start + n)}


# --------------------------------------------------------------------------
# 1. Reading: a custom SMTP mailbox (finding 1)
# --------------------------------------------------------------------------


class TestABusyImapInbox:
    @pytest.fixture(autouse=True)
    def _small_poll(self, monkeypatch):
        monkeypatch.setattr(smtp_inbox, "MAX_UIDS_PER_POLL", 5)

    def test_a_stop_request_behind_unrelated_mail_is_reached(
            self, db_session, mailbox, sent_step1, verified_leads, model):
        inbox = _unrelated(12)
        inbox[13] = _raw(LEAD, US, "Re: hello", "Please stop emailing me.", in_reply_to=OUR_ID)
        for _ in range(3):
            _poll(db_session, mailbox, FakeImap(inbox))
        assert is_suppressed(db_session, email=LEAD), \
            "twelve newsletters hid a stop request from every later poll"
        assert mailbox.imap_last_uid == 13

    def test_unrelated_mail_is_looked_at_once(self, db_session, mailbox, sent_step1, model):
        server = FakeImap(_unrelated(4))
        _poll(db_session, mailbox, server)
        again = FakeImap(_unrelated(4))
        _poll(db_session, mailbox, again)
        assert len(server.fetched) == 4 and again.fetched == []
        assert mailbox.imap_last_uid == 4

    def test_a_notice_about_someone_else_moves_the_cursor_too(
            self, db_session, mailbox, sent_step1, model):
        server = FakeImap({3: notice("someone@unrelated.example", original_id=None)})
        assert _poll(db_session, mailbox, server) == 0
        assert _replies(db_session) == [] and mailbox.imap_last_uid == 3

    def test_mail_with_unencoded_headers_does_not_stop_the_mailbox(
            self, db_session, mailbox, sent_step1, verified_leads, model):
        """8-bit bytes in a header come back from Python as a Header object."""
        broken = ("From: Caf\u00e9 <shop@newsletter.example>\r\nSubject: D\u00e9j\u00e0 vu\r\n"
                  "Content-Type: text/plain; name=\u00e9\r\nReferences: \u00e9\r\n\r\nhello"
                  ).encode("latin-1")
        server = FakeImap({1: broken, 2: _raw(LEAD, US, "Re: hello", "stop", in_reply_to=OUR_ID)})
        _poll(db_session, mailbox, server)
        assert is_suppressed(db_session, email=LEAD)


class TestAnImapPollThatFailsHalfWay:
    def _three(self):
        return {uid: _raw(LEAD, US, "Re: hello", f"thought number {uid}", in_reply_to=OUR_ID,
                          message_id=f"<r{uid}@co0.com>") for uid in (1, 2, 3)}

    def test_a_dropped_connection_keeps_what_was_read_and_loses_nothing(
            self, db_session, mailbox, sent_step1, model):
        class Drops(FakeImap):
            def uid(self, command, *args):
                if command == "FETCH" and int(args[0]) == 3:
                    raise smtp_inbox.imaplib.IMAP4.abort("socket error: EOF")
                return super().uid(command, *args)

        assert _poll(db_session, mailbox, Drops(self._three())) == 2
        assert mailbox.imap_last_uid == 2
        assert mailbox.imap_last_error == smtp_inbox.ERROR_CONNECT
        assert _poll(db_session, mailbox, FakeImap(self._three())) == 1
        assert sorted(r.body for r in _replies(db_session)) == [
            "thought number 1", "thought number 2", "thought number 3"]
        assert mailbox.imap_last_error is None

    def test_one_message_that_cannot_be_routed_does_not_block_or_get_lost(
            self, db_session, mailbox, sent_step1, model, monkeypatch):
        real = outreach_tasks.route_inbound_impl

        def fails_on_two(session, inbound, account):
            if "number 2" in inbound.body:
                raise RuntimeError("database hiccup")
            return real(session, inbound, account)

        monkeypatch.setattr(outreach_tasks, "route_inbound_impl", fails_on_two)
        assert _poll(db_session, mailbox, FakeImap(self._three())) == 2
        assert mailbox.imap_last_uid == 1, "the cursor stays in front of the failed message"
        monkeypatch.setattr(outreach_tasks, "route_inbound_impl", real)
        assert _poll(db_session, mailbox, FakeImap(self._three())) == 1, \
            "message 3 was already handled and is not handled again"
        assert sorted(r.body for r in _replies(db_session)) == [
            "thought number 1", "thought number 2", "thought number 3"]
        assert mailbox.imap_last_uid == 3

    def test_a_message_that_never_routes_is_passed_after_a_day_and_reported(
            self, db_session, mailbox, sent_step1, model, monkeypatch, queued_jobs):
        """Held for ever it would become the wall this whole change removes."""
        monkeypatch.setattr(outreach_tasks, "route_inbound_impl",
                            lambda *_a: (_ for _ in ()).throw(RuntimeError("always")))
        one = {1: self._three()[1]}
        for _ in range(47):
            _poll(db_session, mailbox, FakeImap(one))
        assert mailbox.imap_last_uid is None and queued_jobs.get("events", []) == []
        _poll(db_session, mailbox, FakeImap(one))
        assert mailbox.imap_last_uid == 1
        (_user, event, kwargs), = queued_jobs["events"]
        assert event == "deliverability_warning"
        assert "stop" in kwargs["body"] and mailbox.email_address in kwargs["body"]


# --------------------------------------------------------------------------
# 1. Reading: a Microsoft 365 mailbox (finding 2)
# --------------------------------------------------------------------------


class PagedGraph:
    """Graph as documented: `ge since`, oldest first, at most `top` items."""

    def __init__(self, items, mime=None, mime_errors=None):
        self.items, self.mime = list(items), dict(mime or {})
        self.mime_errors = dict(mime_errors or {})
        self.opened: list[str] = []

    def list_folder(self, folder, *, since, top):
        found = sorted((i for i in self.items
                        if i["_folder"] == folder and i["receivedDateTime"] >= since),
                       key=lambda i: i["receivedDateTime"])
        return {"value": [{k: v for k, v in i.items() if k != "_folder"} for i in found[:top]]}

    def fetch_mime(self, message_id):
        self.opened.append(message_id)
        if message_id in self.mime_errors:
            raise self.mime_errors[message_id]
        return self.mime[message_id]


def _mail(n, *, first, every=60, folder="inbox"):
    return [_item(f"n{folder}{i}", sender=STRANGER, subject=f"Offer {i}", folder=folder,
                  received=first + timedelta(seconds=i * every)) for i in range(n)]


class TestABusyMicrosoftInbox:
    def _poll(self, db, account, graph, now=NOW):
        return ms365_inbox.poll_account(db, account, now=now, channel=graph)

    def _stop(self, lead, received, folder="inbox"):
        return (_item("stop", sender=lead.email, received=received, folder=folder),
                {"stop": _reply_mime("stop", lead.email, body="Please stop emailing me.")})

    @pytest.mark.parametrize("count,every", [(60, 60), (400, 1), (120, 0)])
    def test_a_stop_request_behind_unrelated_mail_is_reached(
            self, db_session, readable, emailed_lead, model, count, every):
        """`every=0`: more mail than one page inside a single second."""
        first = NOW - timedelta(hours=10)
        item, mime = self._stop(emailed_lead, first + timedelta(hours=2))
        graph = PagedGraph([*_mail(count, first=first, every=every), item], mime)
        for _ in range(3):
            self._poll(db_session, readable, graph)
        assert is_suppressed(db_session, email=emailed_lead.email)

    def test_a_folder_that_is_ahead_does_not_drag_the_cursor_past_a_busy_one(
            self, db_session, readable, emailed_lead, model, monkeypatch):
        monkeypatch.setattr(ms365_inbox, "MAX_PAGES_PER_FOLDER", 1, raising=False)
        first = NOW - timedelta(hours=20)
        item, mime = self._stop(emailed_lead, first + timedelta(hours=3))
        late = _item("late", sender=emailed_lead.email, folder="junkemail",
                     received=NOW - timedelta(hours=1))
        mime["late"] = _reply_mime("late", emailed_lead.email, body="Tell me more")
        graph = PagedGraph([*_mail(100, first=first), item, late], mime)
        for _ in range(4):
            self._poll(db_session, readable, graph)
        assert is_suppressed(db_session, email=emailed_lead.email), \
            "a newer message in Junk moved the cursor past the unread Inbox"

    def test_the_last_message_is_routed_once_however_often_it_is_listed(
            self, db_session, readable, emailed_lead, model):
        """`$filter ge` returns the message the cursor stands on every time."""
        model.answer = "interested"
        arrived = NOW - timedelta(hours=3)
        graph = PagedGraph([_item("g", sender=emailed_lead.email, received=arrived)],
                           {"g": _reply_mime("g", emailed_lead.email, body="Tell me more")})
        assert [self._poll(db_session, readable, graph) for _ in range(3)] == [1, 0, 0]
        assert len(_replies(db_session)) == 1
        assert len(_outcomes(db_session, m.OutcomeEvent.REPLIED)) == 1

    def test_a_message_that_cannot_be_opened_is_read_later_and_the_rest_now(
            self, db_session, readable, emailed_lead, model):
        at = [NOW - timedelta(hours=h) for h in (5, 4, 3)]
        items = [_item(f"g{i}", sender=emailed_lead.email, received=t) for i, t in enumerate(at)]
        mime = {f"g{i}": _reply_mime(f"g{i}", emailed_lead.email, body=f"note {i}")
                for i in range(3)}
        graph = PagedGraph(items, mime, mime_errors={"g1": _err(500)})
        assert self._poll(db_session, readable, graph) == 2
        assert readable.last_read_at <= at[1], "never past the message that was not read"
        graph.mime_errors.clear()
        assert self._poll(db_session, readable, graph) == 1
        assert sorted(r.body.strip() for r in _replies(db_session)) == ["note 0", "note 1", "note 2"]

    def _five(self, lead):
        """Three emails, then a request to stop, then one more."""
        ids = ["g0", "g1", "g2", "stop", "g4"]
        items = [_item(g, sender=lead.email, received=NOW - timedelta(hours=9 - i))
                 for i, g in enumerate(ids)]
        return items, {g: _reply_mime(g, lead.email, body="Please stop emailing me."
                                      if g == "stop" else f"note {g}") for g in ids}

    def test_three_unreadable_emails_do_not_hide_a_stop_request(
            self, db_session, readable, emailed_lead, model):
        """Review of release 2A, item 4: the third one in a row ended the poll."""
        items, mime = self._five(emailed_lead)
        graph = PagedGraph(items, mime,
                           mime_errors={g: _err(500) for g in ("g0", "g1", "g2")})
        self._poll(db_session, readable, graph)
        assert is_suppressed(db_session, email=emailed_lead.email)
        assert readable.read_last_error is None
        assert readable.last_read_at is None or readable.last_read_at <= NOW - timedelta(hours=9), \
            "and the three are read again"

    def test_when_nothing_can_be_opened_the_mailbox_is_unreadable_and_no_email_is_given_up(
            self, db_session, readable, emailed_lead, model, monkeypatch):
        from app.services import mailbox_unreadable

        given_up = []
        monkeypatch.setattr(mailbox_unreadable, "give_up",
                            lambda *a: given_up.append(a) or False)
        items, mime = self._five(emailed_lead)
        graph = PagedGraph(items, mime, mime_errors={g: _err(500) for g in mime})
        self._poll(db_session, readable, graph)
        assert readable.read_last_error == ms365_inbox.ERROR_GRAPH
        assert given_up == [], "an outage of a day would otherwise pass all of them"
        graph.mime_errors.clear()
        self._poll(db_session, readable, graph)
        assert is_suppressed(db_session, email=emailed_lead.email)

    def _real_client(self, db, account, redis, graph, broken=()):
        """The real Graph client and its circuit breaker over a fake wire. A
        request in `broken` ("list" or a message id) gets HTTP 503, or an
        exception when the value is one."""
        from app.integrations import microsoft365

        def answer(request):
            path = request.url.path
            what = path.split("/messages/")[1].split("/")[0] if "/messages/" in path else "list"
            if what in broken:
                fault = broken[what] if isinstance(broken, dict) else 503
                if isinstance(fault, Exception):
                    raise fault
                return httpx.Response(fault, text="refused")
            if what != "list":
                return httpx.Response(200, content=graph.mime[what])
            since = request.url.params["$filter"].rpartition(" ")[2]
            return httpx.Response(200, json=graph.list_folder(
                path.split("/mailFolders/")[1].split("/")[0], since=since,
                top=int(request.url.params["$top"])))

        channel = microsoft365.Microsoft365Channel(
            account=account, session=db, redis=redis, sleep=lambda _s: None,
            http=httpx.Client(base_url=microsoft365.GRAPH_API_BASE,
                              transport=httpx.MockTransport(answer)))
        channel._auth = lambda: {"headers": {}}      # type: ignore[assignment]
        return channel

    @pytest.mark.parametrize("order", [
        ["r1", "b0", "b1", "b2", "b3", "b4", "stop", "r2"],     # one readable before and after
        ["b0", "b1", "b2", "b3", "b4", "stop"],                 # nothing readable first
        ["b0", "b1", "b2", "b3", "b4", "b5", "b6", "b7", "r1", "stop"]])
    @pytest.mark.parametrize("fault", [500, 503, 429])
    def test_five_refused_emails_do_not_close_the_way_to_a_stop_request(
            self, db_session, readable, emailed_lead, model, fake_redis, order, fault):
        """Second review of release 2A, item 1: the fifth refusal opened the
        circuit breaker, so everything behind it counted as unreadable too."""
        items = [_item(g, sender=emailed_lead.email, received=NOW - timedelta(hours=20 - i))
                 for i, g in enumerate(order)]
        graph = PagedGraph(items, {g: _reply_mime(
            g, emailed_lead.email, body="Please stop emailing me." if g == "stop" else f"note {g}")
            for g in order})
        channel = self._real_client(db_session, readable, fake_redis, graph,
                                    {g: fault for g in order if g.startswith("b")})
        self._poll(db_session, readable, channel)
        assert is_suppressed(db_session, email=emailed_lead.email)
        assert not channel.breaker.is_open()

    def test_a_stop_behind_five_emails_that_time_out_is_applied_in_the_end(
            self, db_session, readable, emailed_lead, model, fake_redis, monkeypatch):
        """Third review of release 2A, item 2. The fifth timeout opens the
        breaker, so the stop behind it was never asked for. It was counted as
        failed all the same, and after a day it was passed unread."""
        from app.services import mailbox_unreadable

        counted = []
        real = mailbox_unreadable.give_up
        monkeypatch.setattr(mailbox_unreadable, "give_up",
                            lambda kind, account, ref: counted.append(ref) or real(kind, account, ref))
        order = ["r1", "b0", "b1", "b2", "b3", "b4", "stop"]
        items = [_item(g, sender=emailed_lead.email, received=NOW - timedelta(hours=20 - i))
                 for i, g in enumerate(order)]
        graph = PagedGraph(items, {g: _reply_mime(
            g, emailed_lead.email, body="Please stop emailing me." if g == "stop" else f"note {g}")
            for g in order})
        channel = self._real_client(db_session, readable, fake_redis, graph, {
            g: httpx.ReadTimeout("no answer") for g in order if g.startswith("b")})
        for _ in range(48):
            self._poll(db_session, readable, channel)
            assert channel.breaker.is_open()
            assert readable.read_last_error == ms365_inbox.ERROR_GRAPH
            fake_redis.delete(channel.breaker._open_key)         # its pause is over
        assert "stop" not in counted and set(counted) == {"b0", "b1", "b2", "b3", "b4"}
        assert not is_suppressed(db_session, email=emailed_lead.email)
        self._poll(db_session, readable, channel)
        assert is_suppressed(db_session, email=emailed_lead.email)

    @pytest.mark.parametrize("broken", ["list", "timeout"])
    def test_a_real_outage_still_opens_the_circuit_breaker(
            self, db_session, readable, fake_redis, broken):
        fault = {"list": 503} if broken == "list" else {"g": httpx.ReadTimeout("no answer")}
        channel = self._real_client(db_session, readable, fake_redis, PagedGraph([]), fault)
        for _ in range(channel.breaker.failure_threshold):
            assert not channel.breaker.is_open()
            with pytest.raises(Exception, match="failed after|could not be read"):
                if broken == "list":
                    channel.list_folder("inbox", since="2026-08-01T00:00:00Z", top=5)
                else:
                    channel.fetch_mime("g")
        assert channel.breaker.is_open()

    def test_mail_that_shows_up_late_in_the_listing_is_still_read(
            self, db_session, readable, emailed_lead, model):
        """Graph can list a message seconds after a newer one."""
        graph = PagedGraph(_mail(1, first=NOW - timedelta(seconds=20)))
        self._poll(db_session, readable, graph)
        item, mime = self._stop(emailed_lead, NOW - timedelta(seconds=40))
        graph.items.append(item)
        graph.mime.update(mime)
        self._poll(db_session, readable, graph, now=NOW + timedelta(minutes=30))
        assert is_suppressed(db_session, email=emailed_lead.email)

    def test_an_inbox_that_may_not_be_listed_is_not_a_successful_read(
            self, db_session, readable, model):
        class Refused(PagedGraph):
            def list_folder(self, folder, *, since, top):
                raise _err(403)

        assert self._poll(db_session, readable, Refused([])) == 0
        assert readable.read_last_error == ms365_inbox.ERROR_NO_CONSENT


# --------------------------------------------------------------------------
# 1. Reading: a Gmail mailbox
# --------------------------------------------------------------------------


def _b64(text):
    return base64.urlsafe_b64encode(text if isinstance(text, bytes) else text.encode()).decode()


def _gmail_text(gmail_id, body, *, sender=LEAD, thread="T1"):
    return {"id": gmail_id, "threadId": thread, "snippet": body[:20], "payload": {
        "mimeType": "text/plain", "body": {"data": _b64(body)},
        "headers": [{"name": "From", "value": sender}, {"name": "Subject", "value": "Re: hello"},
                    {"name": "Message-ID", "value": f"<{gmail_id}@co0.com>"}]}}


class GmailServer:
    def __init__(self, messages, *, raw=None, broken=None):
        self.messages = {msg["id"]: msg for msg in messages}
        self.raw, self.broken = dict(raw or {}), dict(broken or {})
        self.queries: list[str] = []
        self.fetched: list[tuple[str, str]] = []

    def __call__(self, request):
        path, params = request.url.path, request.url.params
        if path.endswith("/users/me/messages"):
            self.queries.append(params["q"])
            ids = list(self.messages.values())
            if "{from:" in params["q"]:          # Gmail filters by sender itself
                ids = [i for i in ids if "payload" in i
                       and f"from:{i['payload']['headers'][0]['value']}" in params["q"]]
            start, size = int(params.get("pageToken") or 0), int(params["maxResults"])
            page = {"messages": [{"id": i["id"], "threadId": i["threadId"]}
                                 for i in ids[start:start + size]]}
            if start + size < len(ids):
                page["nextPageToken"] = str(start + size)
            return httpx.Response(200, json=page)
        msg_id = path.rsplit("/", 1)[-1]
        self.fetched.append((msg_id, params["format"]))
        if msg_id in self.broken:
            return httpx.Response(self.broken[msg_id], json={"error": {}})
        if params["format"] == "raw":
            return httpx.Response(200, json={"id": msg_id, "raw": _b64(self.raw[msg_id])})
        return httpx.Response(200, json=self.messages[msg_id])


@pytest.fixture()
def gmail_poll(db_session, enrolled, verified_leads, gmail_account, fake_redis):
    sent = db_session.execute(select(m.Message).where(
        m.Message.lead_id == verified_leads[0].id)).scalars().one()
    sent.status, sent.sent_at = m.MessageStatus.SENT, NOW - timedelta(hours=2)
    sent.thread_ref, sent.rfc_message_id = "T1", OUR_ID
    sent.sender_ref = str(gmail_account.id)
    db_session.commit()

    def poll(server, now=NOW):
        channel = gmail.GmailChannel(
            account=gmail_account, session=db_session, redis=fake_redis,
            http=httpx.Client(base_url=gmail.GMAIL_API_BASE,
                              transport=httpx.MockTransport(server)),
            max_retries=1, sleep=lambda s: None)
        channel._auth = lambda: {"headers": {"Authorization": "Bearer at"}}
        return outreach_tasks.poll_account_replies_impl(db_session, gmail_account,
                                                        channel=channel, now=now)

    return poll


class TestABusyGmailInbox:
    def test_a_reply_older_than_the_newest_thousands_is_reached(
            self, db_session, gmail_poll, model, monkeypatch):
        """Gmail lists newest first, so a page limit loses the oldest mail. A
        colleague answers in our thread: no search by sender finds that one."""
        monkeypatch.setattr(gmail, "_INBOX_PAGE_SIZE", 2)
        crowd = [{"id": f"x{i}", "threadId": f"other{i}"} for i in range(60)]
        server = GmailServer([*crowd, _gmail_text(
            "old", "Please stop emailing us.", sender="office@co0.com")])
        assert gmail_poll(server) == 1
        assert is_suppressed(db_session, email=LEAD)
        assert [i for i, _ in server.fetched] == ["old"], "nobody else's mail is opened"

    def test_one_message_that_fails_is_read_later_and_the_rest_now(
            self, db_session, gmail_account, gmail_poll, model):
        messages = [_gmail_text(i, f"note {i}") for i in ("a", "b", "c")]
        assert gmail_poll(GmailServer(messages, broken={"b": 500})) == 2
        assert gmail_account.last_poll_at is None, "the window must still cover message b"
        assert gmail_poll(GmailServer(messages)) == 1
        assert sorted(r.body for r in _replies(db_session)) == ["note a", "note b", "note c"]
        assert gmail_account.last_poll_at == NOW

    def test_a_message_deleted_meanwhile_is_not_a_failure(
            self, db_session, gmail_account, gmail_poll, model):
        messages = [_gmail_text(i, f"note {i}") for i in ("a", "b")]
        assert gmail_poll(GmailServer(messages, broken={"a": 404})) == 1
        assert gmail_account.last_poll_at == NOW

    def test_mail_indexed_after_the_poll_is_read_and_nothing_is_read_twice(
            self, db_session, gmail_poll, model):
        server = GmailServer([_gmail_text("a", "note a")])
        assert gmail_poll(server) == 1
        server.queries.clear()
        assert gmail_poll(server, now=NOW + timedelta(minutes=30)) == 0
        assert len(_replies(db_session)) == 1
        after = int(server.queries[0].rsplit("after:", 1)[1])
        assert after < NOW.timestamp(), "the next window overlaps the last one"

    def test_a_long_reply_with_an_attachment_is_read_whole(self, db_session, gmail_poll, model):
        """Only a top-level text part was read; a reply with a file showed the
        classifier Gmail's 200-character preview."""
        text = "Thank you for the note. " * 20 + "\nPlease stop emailing me."
        data = _gmail_text("a", text)
        data["payload"]["mimeType"] = "multipart/mixed"
        data["payload"]["body"] = {}
        data["payload"]["parts"] = [
            {"mimeType": "multipart/alternative", "parts": [
                {"mimeType": "text/plain", "body": {"data": _b64(text)}}]},
            {"mimeType": "application/pdf", "filename": "a.pdf", "body": {"attachmentId": "x"}}]
        gmail_poll(GmailServer([data]))
        assert is_suppressed(db_session, email=LEAD)


# --------------------------------------------------------------------------
# 2. A machine-readable notice is decided from its status (3, 4, 5, 9)
# --------------------------------------------------------------------------


class TestADeadAddress:
    @pytest.mark.parametrize("sender", ["MAILER-DAEMON@mail.example.com", EXCHANGE,
                                        "noreply@someserver.example", LEAD])
    @pytest.mark.parametrize("answer", EVERY_LABEL, ids=str)
    def test_no_model_answer_and_no_quoted_word_changes_it(
            self, db_session, mailbox, sent_step1, step2, verified_leads, model, answer, sender):
        model.answer = answer
        assert _poll(db_session, mailbox, FakeImap({5: notice(sender=sender)})) == 1
        db_session.expire_all()
        lead = verified_leads[0]
        assert lead.status is m.LeadStatus.DROPPED
        assert sent_step1.status is m.MessageStatus.BOUNCED
        assert step2.status is m.MessageStatus.CANCELLED
        assert len(_outcomes(db_session, m.OutcomeEvent.BOUNCED)) == 1
        assert not is_suppressed(db_session, email=LEAD), "nobody asked to unsubscribe"
        assert _outcomes(db_session, m.OutcomeEvent.UNSUBSCRIBED) == []
        assert [r.classification for r in _replies(db_session)] == ["bounce"]
        assert model.calls == 0, "the server already said it; no model is asked"

    @pytest.mark.parametrize("status,diagnostic", [
        ("5.1.10", None), ("5.1.1 (bad destination mailbox address)", None), ("5.2.1", None),
        ("5.4.1", None), ("5.0.0", "550 5.1.1 User unknown"), (None, "550-5.1.1 no such user"),
        ("4.4.7", "delivery time expired")])
    def test_every_spelling_of_a_final_failure_stops_the_lead(
            self, db_session, mailbox, sent_step1, verified_leads, model, status, diagnostic):
        _poll(db_session, mailbox, FakeImap({5: notice(status=status, diagnostic=diagnostic)}))
        db_session.expire_all()
        assert verified_leads[0].status is m.LeadStatus.DROPPED


class TestNotAFailure:
    @pytest.mark.parametrize("sender", ["MAILER-DAEMON@mail.example.com", EXCHANGE])
    @pytest.mark.parametrize("status,action", [
        ("4.4.7", "delayed"), ("4.2.2", "delayed"), ("4.7.0", "Delayed (will retry)"),
        ("2.0.0", "relayed"), ("2.1.5", "delivered"), ("2.0.0", "expanded"), ("4.4.1", None)])
    def test_a_delay_or_a_receipt_changes_nothing(
            self, db_session, mailbox, sent_step1, step2, verified_leads, model,
            status, action, sender):
        model.answer = "bounce"
        before = verified_leads[0].status
        _poll(db_session, mailbox, FakeImap({5: notice(status=status, action=action,
                                                       sender=sender)}))
        db_session.expire_all()
        assert verified_leads[0].status is before
        assert _enrollment(db_session, verified_leads[0]).status is m.EnrollmentStatus.ACTIVE
        assert sent_step1.status is m.MessageStatus.SENT
        assert step2.status is m.MessageStatus.SCHEDULED
        assert db_session.execute(select(m.Outcome)).scalars().all() == []
        assert not is_suppressed(db_session, email=LEAD)
        assert len(_replies(db_session)) == 1, "it is kept for the owner to see"


class TestOurOwnReputation:
    @pytest.mark.parametrize("sender", ["MAILER-DAEMON@mail.example.com", EXCHANGE])
    @pytest.mark.parametrize("answer", EVERY_LABEL, ids=str)
    @pytest.mark.parametrize("status,diagnostic", [
        ("5.7.708", None), ("5.7.1 (blocked)", None), ("5.0.0", "550 5.7.1 Blocked, see http://x")])
    def test_the_lead_is_kept(self, db_session, mailbox, sent_step1, step2, verified_leads,
                              model, answer, sender, status, diagnostic):
        model.answer = answer
        before = verified_leads[0].status
        _poll(db_session, mailbox, FakeImap({5: notice(status=status, sender=sender,
                                                       diagnostic=diagnostic)}))
        db_session.expire_all()
        assert verified_leads[0].status is before
        assert sent_step1.status is m.MessageStatus.REJECTED_DOWNSTREAM
        assert _enrollment(db_session, verified_leads[0]).status is m.EnrollmentStatus.ACTIVE
        assert step2.status is m.MessageStatus.SCHEDULED
        assert _outcomes(db_session, m.OutcomeEvent.BOUNCED) == []
        assert len(_outcomes(db_session, m.OutcomeEvent.DELIVERY_REJECTED)) == 1
        assert not is_suppressed(db_session, email=LEAD)


class TestANoticeWithNoMachineReadablePart:
    """Old servers send prose only. The wording decides, not the model."""

    WORDS = ("This is the mail system at host mx.co0.com.\n\nI'm sorry to have to inform you "
             "that your message could not be delivered to one or more recipients.\n\n"
             f"<{LEAD}>: 550 no such user\n\n--- Below this line is a copy of the message.\n\n"
             f"Hi there\nReply stop and I will not write again.\n{FOOTER}\n")

    @pytest.mark.parametrize("answer", EVERY_LABEL, ids=str)
    @pytest.mark.parametrize("sender", ["mailer-daemon@co0.com", "postmaster@co0.com", EXCHANGE])
    def test_it_is_a_bounce(self, model, answer, sender):
        model.answer = answer
        assert reply_classification.classify_reply(
            sender, "Mail delivery failed", self.WORDS) == "bounce"

    @pytest.mark.parametrize("answer", EVERY_LABEL, ids=str)
    def test_a_delay_in_words_is_not(self, model, answer):
        model.answer = answer
        words = ("Delivery incomplete\n\nThere was a temporary problem delivering your message to "
                 f"{LEAD}. Gmail will retry for 47 more hours. You'll be notified if the delivery "
                 f"fails permanently.\n\n{FOOTER}")
        assert reply_classification.classify_reply(
            "mailer-daemon@googlemail.com", "Delivery Status Notification (Delay)",
            words) == "automated_response"


# --------------------------------------------------------------------------
# 2. Which email it is about (finding 11), and Gmail (finding 10)
# --------------------------------------------------------------------------


class TestWhichEmailBounced:
    def test_a_forwarded_address_is_matched_by_our_message_id(
            self, db_session, mailbox, sent_step1, verified_leads, model):
        raw = notice("other@forward.example", original_to="undisclosed-recipients:;")
        assert _poll(db_session, mailbox, FakeImap({5: raw})) == 1
        db_session.expire_all()
        assert verified_leads[0].status is m.LeadStatus.DROPPED
        assert sent_step1.status is m.MessageStatus.BOUNCED

    def test_the_same_on_microsoft_365(self, db_session, readable, emailed_lead, model):
        raw = notice("other@forward.example", original_to="undisclosed-recipients:;",
                     original_id="<opener-1@tenant.example.com>")
        graph = PagedGraph([_item("n", sender=EXCHANGE, subject="Undeliverable: hi",
                                  received=NOW - timedelta(hours=1))], {"n": raw})
        assert ms365_inbox.poll_account(db_session, readable, now=NOW, channel=graph) == 1
        db_session.refresh(emailed_lead)
        assert emailed_lead.status is m.LeadStatus.DROPPED

    def test_someone_elses_email_is_still_not_ours(
            self, db_session, mailbox, sent_step1, verified_leads, model):
        raw = notice("friend@elsewhere.example", original_id="<private@mail.example.com>")
        assert _poll(db_session, mailbox, FakeImap({5: raw})) == 0
        assert _replies(db_session) == []

    def test_the_exact_email_is_marked_not_the_newest_in_the_thread(
            self, db_session, mailbox, sent_step1, step2, verified_leads, gmail_account, model):
        sent_step1.thread_ref = step2.thread_ref = "T1"
        step2.status, step2.sent_at, step2.rfc_message_id = (
            m.MessageStatus.SENT, NOW, "<step2@mail.example.com>")
        db_session.commit()
        outreach_tasks.route_inbound_impl(db_session, InboundMessage(
            provider_message_id="g", thread_ref="T1", from_address="mailer-daemon@googlemail.com",
            to_address=US, subject="Delivery Status Notification (Failure)", body="failed",
            raw={"bounce": {"status": "5.1.1", "action": "failed", "recipient": LEAD,
                            "recipients": [LEAD], "original_message_id": OUR_ID}}), gmail_account)
        db_session.expire_all()
        assert (sent_step1.status, step2.status) == (m.MessageStatus.BOUNCED,
                                                     m.MessageStatus.SENT)

    def test_the_owners_own_email_to_a_colleague_does_not_drop_the_lead(
            self, db_session, sent_step1, verified_leads, gmail_account, model):
        """The owner answers by hand in the same thread, copies a colleague
        with a dead address, and that notice lands in the thread."""
        model.answer = "bounce"
        sent_step1.thread_ref = "T1"
        db_session.commit()
        before = verified_leads[0].status
        outreach_tasks.route_inbound_impl(db_session, InboundMessage(
            provider_message_id="g", thread_ref="T1", from_address="mailer-daemon@googlemail.com",
            to_address=US, subject="Delivery Status Notification (Failure)", body="failed",
            raw={"bounce": {"status": "5.1.1", "action": "failed",
                            "recipient": "colleague@other.example",
                            "recipients": ["colleague@other.example"],
                            "original_message_id": "<by-hand@mail.example.com>"}}), gmail_account)
        db_session.expire_all()
        assert verified_leads[0].status is before
        assert _outcomes(db_session, m.OutcomeEvent.BOUNCED) == []


def _gmail_notice(gmail_id="g1", *, status="5.7.708", nested=True):
    """Gmail's JSON for a notice. `nested=False`: the status part carries no
    fields, so only the raw message can say what happened."""
    fields = f"Reporting-MTA: dns; x\n\nFinal-Recipient: rfc822; {LEAD}\nAction: failed\nStatus: {status}"
    return {"id": gmail_id, "threadId": "T1", "snippet": "", "payload": {
        "mimeType": "multipart/report",
        "headers": [{"name": "From",
                     "value": "Mail Delivery Subsystem <mailer-daemon@googlemail.com>"},
                    {"name": "Subject", "value": "Delivery Status Notification (Failure)"},
                    {"name": "Message-ID", "value": f"<{gmail_id}@mail.gmail.com>"},
                    {"name": "Content-Type",
                     "value": "multipart/report; report-type=delivery-status; boundary=x"}],
        "parts": [
            {"mimeType": "multipart/related", "parts": [
                {"mimeType": "text/plain", "body": {"data": _b64("Message blocked")}}]},
            {"mimeType": "message/delivery-status", "body": {},
             "parts": [{"mimeType": "text/plain", "body": {"data": _b64(fields)}}]
             if nested else []}]}}


class TestGmailNotices:
    @pytest.mark.parametrize("answer", EVERY_LABEL, ids=str)
    def test_a_reputation_refusal_keeps_the_lead(
            self, db_session, gmail_poll, verified_leads, model, answer):
        model.answer = answer
        before = verified_leads[0].status
        gmail_poll(GmailServer([_gmail_notice()], raw={"g1": notice(status="5.7.708")}))
        db_session.expire_all()
        assert verified_leads[0].status is before
        assert len(_outcomes(db_session, m.OutcomeEvent.DELIVERY_REJECTED)) == 1
        assert _replies(db_session)[0].body.strip() != "", "the owner can read what it says"

    @pytest.mark.parametrize("nested", [True, False])
    @pytest.mark.parametrize("answer", EVERY_LABEL, ids=str)
    def test_a_dead_address_stops_the_lead(
            self, db_session, gmail_poll, verified_leads, model, answer, nested):
        model.answer = answer
        gmail_poll(GmailServer([_gmail_notice(status="5.1.1", nested=nested)],
                               raw={"g1": notice(status="5.1.1")}))
        db_session.expire_all()
        assert verified_leads[0].status is m.LeadStatus.DROPPED
        assert not is_suppressed(db_session, email=LEAD)

    def test_the_json_alone_is_enough_when_the_raw_message_is_refused(self):
        inbound = gmail.GmailChannel._parse_inbound(_gmail_notice(status="5.7.708"))
        assert inbound.raw["bounce"]["status"] == "5.7.708"
        assert inbound.raw["bounce"]["recipient"] == LEAD
        assert inbound.body == "Message blocked"

    def test_an_ordinary_reply_is_fetched_once(self, gmail_poll, model):
        server = GmailServer([_gmail_text("a", "Tell me more")])
        gmail_poll(server)
        assert server.fetched == [("a", "full")]


# --------------------------------------------------------------------------
# 3. A person who asks to stop is unsubscribed. Always.
# --------------------------------------------------------------------------


QUOTED_NOTICE = ("\n\n> From: MAILER-DAEMON@mail.example.com\n> Delivery has failed to these "
                 "recipients\n> Status: 5.1.1\n")

STOPS = ["Please stop emailing me.", "stop", "STOP.", "unsubscribe", "Unsubscribe me please",
         "remove me from your list", "Take us off this list", "Do not contact me again",
         "I want to opt out", "Leave us alone", "No more emails, thanks", "Delete my data"]


def _attached_notice(words, sender=LEAD, content_type="text/plain"):
    """A person's reply with a whole delivery notice attached to it."""
    return b"\r\n".join([
        f"From: {sender}\r\nTo: {US}\r\nSubject: Re: Quick question\r\n"
        f"Message-ID: <human@co0.com>\r\nIn-Reply-To: {OUR_ID}\r\n"
        'Content-Type: multipart/mixed; boundary="H"\r\n'.encode(),
        f"--H\r\nContent-Type: {content_type}; charset=utf-8\r\n\r\n{words}\r\n".encode(),
        b"--H\r\nContent-Type: message/rfc822\r\n", notice(), b"--H--\r\n"])


class TestARealOptOutIsNeverLost:
    @pytest.mark.parametrize("words", STOPS)
    @pytest.mark.parametrize("answer", [a for a in EVERY_LABEL if a != "unsubscribe_request"],
                             ids=str)
    @pytest.mark.parametrize("sender", [LEAD, "postmaster@co0.com", "no-reply@co0.com",
                                        "bounces@co0.com", "system@co0.com", EXCHANGE])
    def test_whatever_the_model_says_and_whoever_writes(self, model, words, answer, sender):
        model.answer = answer
        assert reply_classification.classify_reply(
            sender, "Re: Quick question", words + QUOTED_NOTICE) == "unsubscribe_request"

    @pytest.mark.parametrize("body", [
        "", "  \n", "Sent from my iPhone", f"{FOOTER}",
        "On Mon, 3 Aug 2026 at 10:00, Sales <s@example.com> wrote:\n> Quick question"])
    @pytest.mark.parametrize("subject", [
        "STOP", "stop.", "Re: STOP", "Unsubscribe", "Remove me", "Please stop emailing me",
        "Abmelden", "AW: Stopp", "Désabonnement", "BAJA"])
    def test_a_stop_in_the_subject_of_an_empty_email(self, model, subject, body):
        """Review of release 2A, item 5. The model is not asked."""
        assert reply_classification.classify_reply(LEAD, subject, body) == "unsubscribe_request"
        assert model.calls == 0

    @pytest.mark.parametrize("subject,body", [
        ("Re: Stop losing leads", ""), ("Re: Unsubscribe rates in your market", ""),
        ("Stop by our office", ""), ("Re: Quick question", ""),
        ("Re: Quick question", "Sent from my iPhone"), ("Stop", "Yes, let us talk on Friday.")])
    def test_an_ordinary_subject_is_not_one(self, model, subject, body):
        model.answer = "question"
        assert reply_classification.classify_reply(LEAD, subject, body) == "question"

    @pytest.mark.parametrize("words", [
        "Bitte keine E-Mails mehr.", "Bitte senden Sie mir keine weiteren Nachrichten.",
        "Schreiben Sie mir nicht mehr", "Kontaktieren Sie uns bitte nicht mehr.",
        "Bitte nehmen Sie mich aus dem Verteiler", "Löschen Sie meine Daten.",
        "Keine E-Mails mehr!", "Keine weiteren Emails bitte", "Bitte keine Anrufe mehr.",
        "Ich will keine Werbung mehr von Ihnen bekommen", "Wir möchten keine weiteren Mails.",
        "Bitte streichen Sie uns von Ihrer Liste", "Nimm mich bitte von der Liste",
        "Tragen Sie mich bitte aus.", "Bitte tragen Sie mich aus dem Newsletter aus",
        "Bitte entfernen Sie mich.", "Wir möchten nicht mehr kontaktiert werden",
        "Hiermit melde ich mich vom Newsletter ab", "Rufen Sie mich nicht mehr an.",
        "Je ne veux plus être contacté", "Nous ne souhaitons plus être sollicités.",
        "Je ne veux plus recevoir de publicité", "Je ne souhaite plus rien recevoir.",
        "Ich möchte keine E-Mails mehr erhalten", "Ich möchte mich abmelden", "Abmelden",
        "Ne me contactez plus.", "Merci de ne plus m’écrire", "Désabonnez-moi",
        "Je ne souhaite plus recevoir vos emails", "Arrêtez de m'envoyer des mails",
        "Merci de me désinscrire", "Veuillez nous retirer de votre liste", "Stop aux emails svp",
        "Veuillez supprimer mes données", "Retirez-moi de votre liste",
        "No me escriban más", "Por favor, no me envíen más correos",
        "Denme de baja", "Quiero darme de baja", "Dejen de escribirme",
        "No quiero más correos.", "No quiero más correos suyos", "No deseo recibir más información",
        "Quítenme de la lista", "Sáquenme de su lista de correo", "No me llamen más",
        "No me envíen nada más", "Bórrenme, por favor", "No más llamadas",
        "No más correos, por favor", "No quiero recibir más correos",
        "Elimínenme de su lista", "Baja",
        # third review of release 2A: plain stops that only the model caught
        "No quiero recibir más correos electrónicos", "No deseo recibir publicidad",
        "No deseo recibir publicidad, gracias.", "No quiero correos.", "No quiero publicidad.",
        "No más correos electrónicos, por favor", "No me envíen más correos electrónicos.",
        "No quiero más llamadas", "No quiero recibir más llamadas suyas.",
        "No deseo recibir mensajes suyos.",
        "No quiero más llamadas, por favor.", "No me llame más, por favor.", "No me llamen.",
        "Ich möchte keinen Kontakt mehr", "Wir wünschen keinen weiteren Kontakt.",
        "Ich möchte keinen Kontakt mehr mit Ihnen haben.", "Ich will keinen Kontakt mehr, danke.",
        "Bitte keinen Kontakt mehr.", "Kein Kontakt mehr bitte",
        "Je ne souhaite plus recevoir vos offres", "Je ne veux plus recevoir vos offres commerciales.",
        "Nous ne souhaitons plus recevoir vos sollicitations, merci.",
        "Elimíneme", "Bórreme de su base de datos.", "Elimíneme los datos, por favor.",
        # review of release 2B, item 2
        "Ich möchte keine Anrufe mehr von Ihnen", "Wir wollen keine Anrufe mehr von euch, danke.",
        "Ich will keine weiteren Anrufe von Ihnen erhalten.", "Ich möchte keine Anrufe mehr.",
        "Ich möchte keine Anrufe mehr von Ihnen. Ich möchte auch keine Briefe.",
        "Keine Anrufe mehr von Ihnen, bitte", "Ich will nichts mehr von Ihnen hören.",
        "Je ne veux plus d'emails", "Je ne veux plus d’e-mails, merci.",
        "Nous ne voulons plus de messages de votre part.", "Je ne souhaite plus de vos mails",
        "Je ne veux plus d'appels.", "Je ne veux plus d'emails commerciaux, svp",
        "Je ne veux plus d'emails. Je veux être retiré du fichier.",
        "Je ne veux plus rien de votre part.",
        "No quiero recibir nada de ustedes", "No deseo recibir nada más de su empresa, gracias.",
        "No queremos nada de ustedes.", "No quiero recibir nada.", "No quiero saber nada de ustedes!",
    ])
    @pytest.mark.parametrize("answer", ["not_interested", RuntimeError("model down")])
    def test_a_stop_in_german_french_or_spanish(self, model, words, answer):
        model.answer = answer
        assert reply_classification.classify_reply(
            LEAD, "Re: Quick question", f"Hallo,\n{words}\nM. Example") == "unsubscribe_request"

    @pytest.mark.parametrize("words", [
        # a newsletter or company footer
        "Wenn Sie keine E-Mails mehr erhalten möchten, klicken Sie hier.",
        "Bitte klicken Sie hier, falls Sie keine weiteren E-Mails wünschen.",
        "Hier können Sie sich vom Newsletter abmelden.",
        "Si vous ne souhaitez plus recevoir nos emails, cliquez ici.",
        "Pour vous désabonner, cliquez ici.",
        "Si no desea recibir más correos, puede darse de baja aquí.",
        # ordinary answers
        "Hören Sie auf uns, das klappt.", "Tragen Sie mich bitte für Freitag ein.",
        "Je veux plus de détails.", "Merci de ne pas nous envoyer de pièces jointes.",
        "Wir haben keine E-Mails mehr von Ihnen erhalten.", "Löschen Sie bitte den Termin.",
        "No me llamen antes de las 9.", "No me envíe el contrato todavía.",
        "La tarifa más baja, por favor.",
        "Ich möchte mehr erfahren.", "Le bus s'arrête ici.",
        # interested, in the words of a stop (second review of release 2A, item 2)
        "No quiero más llamadas perdidas, cuénteme más",
        "No quiero recibir más llamadas perdidas, ¿cómo funciona?",
        "No quiero más correos rebotados, cuénteme más.", "Quíteme una duda: ¿cuánto cuesta?",
        "¿Puedo darme de baja cuando quiera?", "No me llame al fijo, mejor al móvil.",
        "No me envíe el correo a esta dirección, use la de abajo.",
        "Ich will keine Anrufe mehr verpassen, erzählen Sie mehr!",
        "Wir möchten keine E-Mails mehr verpassen.", "Wir wollen keine Werbung mehr schalten.",
        "Bitte helfen Sie uns, damit wir keine Nachrichten mehr verlieren.",
        "Wir wollen keine Kontaktformulare mehr, sondern echte Anrufe.",
        "Tragen Sie mich bitte in den Kalender von Montag ein",
        "Nehmen Sie mich bitte auf die Liste von Interessenten",
        "Tragen Sie uns in die Liste vom Webinar ein.", "Löschen Sie meine Anfrage von gestern.",
        "Rufen Sie mich bitte nicht mehr vor 9 Uhr an.",
        "Nous ne voulons plus être dépendants des plateformes.",
        "Nous ne voulons plus recevoir de faux leads.", "Nous ne voulons plus manquer d'appels.",
        "Enlevez-moi un doute : combien ça coûte ?",
        # third review of release 2A
        "No me llame, mándeme la propuesta por correo", "No me llame. Mejor envíeme los precios.",
        "No me llamen, por favor escríbanme por correo.", "Elimíneme la duda: cuánto cuesta?",
        "Elimíneme una duda, ¿cuánto cuesta?", "Bórreme la cita del viernes, mejor el lunes.",
        "No quiero más llamadas. Mándeme la propuesta por correo.",
        "No quiero publicidad. Quiero clientes.", "No quiero recibir publicidad engañosa, ¿y ustedes?",
        "No quiero correos rebotados.", "No quiero mensajes, llámeme mañana.",
        "Wir wollen keinen Kontakt mehr verpassen.", "Wir möchten keinen Kontakt mehr verlieren!",
        "Wir wollen keinen Kontakt mehr, der nicht passt. Erzählen Sie mehr.",
        "Nous ne voulons plus recevoir d'offres sans suite, dites-m'en plus.",
        "Nous ne voulons plus recevoir des offres de faux clients.",
        # review of release 2B, item 2: the same words from somebody who is interested
        "Ich möchte keine Anrufe mehr verlieren.", "Wir wollen keine Anrufe mehr von Kunden verpassen",
        "Wir wollen keine Anrufe mehr von Werbeagenturen, sondern von Kunden.",
        "Ich möchte keine Anrufe mehr, schreiben Sie mir lieber.",
        "Ich möchte keine Anrufe mehr von Ihnen. Bitte schicken Sie mir das Angebot per Mail.",
        "Wir wollen keine Anrufe mehr. Wir suchen echte Aufträge.",
        "Ich möchte nichts mehr von Ihnen verpassen!", "Wir wollen nichts mehr dem Zufall überlassen.",
        "Je ne veux plus d'emails perdus, comment ça marche ?", "Je veux plus d'emails",
        "Nous ne voulons plus d'appels manqués.", "Je ne veux plus d'emails. Appelez-moi plutôt.",
        "Je ne veux plus d'appels, envoyez-moi le devis.",
        "Nous ne voulons plus de publicité. Nous voulons des clients.",
        "Je ne veux plus d'emails qui rebondissent.", "Je ne veux plus rien rater de votre part",
        "No quiero perderme nada de ustedes", "No quiero recibir nada de ustedes por teléfono, sí por correo",
        "No quiero recibir nada de ustedes hasta enero.", "No quiero nada complicado, ¿cuánto cuesta?",
        "No quiero recibir nada. Mándeme solo la propuesta.", "No quiero saber nada de anuncios, solo de citas.",
        "No quiero nada, gracias.",
    ])
    def test_ordinary_german_french_or_spanish_is_not_one(self, model, words):
        model.answer = "question"
        assert reply_classification.classify_reply(LEAD, "Re: Quick question", words) == "question"

    @pytest.mark.parametrize("header", [
        "Von: Sales <s@example.com>\nGesendet: Montag, 3. August 2026 10:00\nAn: L\nBetreff: Hi",
        "De : Sales <s@example.com>\nEnvoyé : lundi 3 août 2026 10:00\nÀ : L\nObjet : Hi",
        "De: Sales <s@example.com>\nEnviado: lunes, 3 de agosto de 2026\nPara: L\nAsunto: Hi",
        "El lun, 3 ago 2026 a las 10:00, Sales (<s@example.com>) escribió:"])
    def test_the_email_they_quote_is_not_their_words(self, model, header):
        model.answer = "interested"
        body = f"Ja, gern!\n\n{header}\n\nReply no more emails and I will stop.\nAbmelden\n"
        assert reply_classification.classify_reply(LEAD, "AW: Hi", body) == "interested"

    @pytest.mark.parametrize("module,name", [
        ("reply_copilot", "_OPT_OUT"), ("reply_copilot", "_OPT_OUT_DE_FR_ES"),
        ("reply_classification", "_SENT_FROM_A_PHONE")])
    def test_a_line_pattern_never_reads_past_its_own_line(self, module, name):
        """Second review of release 2A, item 3: `^\\s*` starts on every line and
        runs over all the blank lines after it, which took 58 seconds for
        19,900 of them. Checked on the pattern, not on a clock (R-G6)."""
        import importlib
        import re

        pattern = getattr(importlib.import_module(f"app.services.{module}"), name)
        assert not re.search(r"\^\\s[*+]", pattern.pattern)
        assert not re.search(r"\\s\*\[[^\]]*\]\*\\s\*\$", pattern.pattern), \
            "two runs of blanks side by side are tried in every split"

    def test_no_two_runs_of_blanks_stand_side_by_side(self):
        """With only an optional comma between them every split is tried: 16
        seconds for "no me llame" and 20,000 blanks."""
        from app.services.reply_copilot import _OPT_OUT_DE_FR_ES

        blanks = r"[^\S\n]*"
        for optional in ("[,.;:]?", ",?", "(?:,)?", ""):
            assert blanks + optional + blanks not in _OPT_OUT_DE_FR_ES.pattern

    @pytest.mark.parametrize("newline", ["\n", "\r\n"])
    def test_a_stop_among_very_many_blank_lines(self, model, newline):
        blank = newline * 19_900
        for word in ("STOP", "Abmelden", "\u00a0 Baja. "):
            assert reply_classification.classify_reply(
                LEAD, "Re: Hi", f"Hi{blank}{word}{blank}x") == "unsubscribe_request"
        assert model.calls == 3
        assert reply_classification.classify_reply(LEAD, "Re: Hi", f"Hi{blank}x") == "question"

    def test_a_foreign_bounce_notice_that_quotes_a_footer_stays_a_bounce(self, model):
        model.answer = "bounce"
        body = ("Ihre Nachricht konnte nicht zugestellt werden.\n\nQuick question\n"
                "Bitte keine E-Mails mehr? Einfach antworten.\nAbmelden\n")
        assert reply_classification.classify_reply(
            "postmaster@example.com", "Nachricht unzustellbar", body) == "bounce"

    @pytest.mark.parametrize("words", STOPS)
    @pytest.mark.parametrize("sender", [LEAD, "postmaster@co0.com"])
    def test_quoting_a_notice_through_the_whole_poll(
            self, db_session, mailbox, sent_step1, step2, model, words, sender):
        model.answer = "bounce"
        _poll(db_session, mailbox, FakeImap({1: _raw(
            sender, US, "Re: Undeliverable: Quick question", words + QUOTED_NOTICE,
            in_reply_to=OUR_ID)}))
        db_session.expire_all()
        assert is_suppressed(db_session, email=LEAD)
        assert step2.status is m.MessageStatus.CANCELLED
        assert _outcomes(db_session, m.OutcomeEvent.BOUNCED) == []

    @pytest.mark.parametrize("sender", [LEAD, "postmaster@co0.com"])
    @pytest.mark.parametrize("words,content_type", [
        ("Please stop emailing me, see attached.", "text/plain"),
        ("<html><head><style>p{color:red}</style></head><body><p>STOP</p></body></html>",
         "text/html")])
    def test_attaching_a_notice(self, db_session, mailbox, sent_step1, model, sender, words,
                                content_type):
        """The attached notice says 5.1.1. The person says stop. The person wins."""
        model.answer = "bounce"
        _poll(db_session, mailbox, FakeImap({1: _attached_notice(words, sender, content_type)}))
        assert is_suppressed(db_session, email=LEAD)
        assert _outcomes(db_session, m.OutcomeEvent.BOUNCED) == []

    def test_attaching_a_notice_over_graph(self, db_session, readable, emailed_lead, model):
        """The subject alone made the Microsoft reader treat this as a notice."""
        model.answer = "bounce"
        raw = _attached_notice("Please stop emailing me, see attached.", emailed_lead.email)
        graph = PagedGraph([_item("h", sender=emailed_lead.email,
                                  subject="Undeliverable: Quick question",
                                  received=NOW - timedelta(hours=1))], {"h": raw})
        ms365_inbox.poll_account(db_session, readable, now=NOW, channel=graph)
        assert is_suppressed(db_session, email=emailed_lead.email)

    @pytest.mark.parametrize("answer", ["bounce", "question", RuntimeError("down")], ids=str)
    def test_a_postmaster_who_says_it_after_describing_the_bounce(self, model, answer):
        model.answer = answer
        assert reply_classification.classify_reply(
            "postmaster@co0.com", "Your mail",
            "Your message was returned to sender.\nStop emailing us."
        ) == "unsubscribe_request"

    # Said in words no fixed list has. The person mentions the bounce, or answers
    # under its subject, and that must not turn their request into one.
    UNUSUAL = ["I no longer wish to receive these emails. Your last one could not be delivered "
               "to my colleague.",
               "Take jane@co0.com off your mailing list. It was returned to sender.",
               "We are not interested, do not want these. The message was not delivered to us."]

    @pytest.mark.parametrize("words", UNUSUAL + [
        "Kindly cease this correspondence. Your message was undeliverable anyway."])
    def test_a_person_in_unusual_words_under_a_bounce_subject(self, model, words):
        """The model understands them; the wording of the bounce must not decide first."""
        model.answer = "unsubscribe_request"
        assert reply_classification.classify_reply(
            LEAD, "Undeliverable: Quick question", words) == "unsubscribe_request"

    @pytest.mark.parametrize("words", UNUSUAL)
    @pytest.mark.parametrize("sender", ["postmaster@co0.com", "bounces@co0.com"])
    def test_a_role_address_in_unusual_words(self, model, words, sender):
        model.answer = "unsubscribe_request"
        assert reply_classification.classify_reply(
            sender, "Undeliverable: Quick question", words) == "unsubscribe_request"

    @pytest.mark.parametrize("answer", EVERY_LABEL, ids=str)
    def test_the_parts_of_a_notice_inside_a_persons_email(
            self, db_session, mailbox, sent_step1, model, answer):
        """Some mail programs forward a notice as loose parts, not as an attached
        email. A status in an email that is not itself a notice proves nothing."""
        model.answer = answer
        _poll(db_session, mailbox, FakeImap({1: b"\r\n".join([
            f"From: postmaster@co0.com\r\nTo: {US}\r\nSubject: Re: Quick question\r\n"
            f"Message-ID: <human@co0.com>\r\nIn-Reply-To: {OUR_ID}\r\n"
            'Content-Type: multipart/mixed; boundary="H"\r\n'.encode(),
            b"--H\r\nContent-Type: text/plain\r\n\r\nPlease stop emailing us.\r\n",
            b"--H\r\nContent-Type: message/delivery-status\r\n\r\nReporting-MTA: dns; x\r\n"
            + f"\r\nFinal-Recipient: rfc822; {LEAD}\r\nAction: failed\r\n"
              "Status: 5.1.1\r\n".encode(), b"--H--\r\n"])}))
        assert is_suppressed(db_session, email=LEAD)
        assert _outcomes(db_session, m.OutcomeEvent.BOUNCED) == []

    def test_the_same_from_an_ordinary_sender_over_graph(self, db_session, readable,
                                                         emailed_lead, model):
        """This reader knows a notice by its subject, which a person's answer keeps."""
        model.answer = "unsubscribe_request"
        raw = b"\r\n".join([
            f"From: {emailed_lead.email}\r\nTo: {US}\r\nSubject: Undeliverable: hi\r\n"
            'Message-ID: <human@co0.com>\r\nContent-Type: multipart/mixed; boundary="H"\r\n'
            .encode(),
            b"--H\r\nContent-Type: text/plain\r\n\r\nKindly cease this correspondence.\r\n",
            b"--H\r\nContent-Type: message/delivery-status\r\n\r\nReporting-MTA: dns; x\r\n"
            + f"\r\nFinal-Recipient: rfc822; {emailed_lead.email}\r\nAction: failed\r\n"
              "Status: 5.1.1\r\n".encode(), b"--H--\r\n"])
        graph = PagedGraph([_item("h", sender=emailed_lead.email, subject="Undeliverable: hi",
                                  received=NOW - timedelta(hours=1))], {"h": raw})
        ms365_inbox.poll_account(db_session, readable, now=NOW, channel=graph)
        assert is_suppressed(db_session, email=emailed_lead.email)
        assert _outcomes(db_session, m.OutcomeEvent.BOUNCED) == []

    def test_a_stop_is_applied_once_when_the_mail_is_read_again(
            self, db_session, sent_step1, gmail_account, model):
        inbound = InboundMessage(
            provider_message_id="g", thread_ref=None, from_address=LEAD, to_address=US,
            subject="Re: hello", body="Please stop emailing me.", rfc_message_id="<s@co0.com>",
            rfc_references=OUR_ID)
        assert outreach_tasks.route_inbound_impl(
            db_session, inbound, gmail_account) == "unsubscribe_request"
        outreach_tasks.route_inbound_impl(db_session, inbound, gmail_account)
        assert len(_replies(db_session)) == 1
        assert len(_outcomes(db_session, m.OutcomeEvent.UNSUBSCRIBED)) == 1

    def test_a_stop_that_reuses_an_earlier_message_id_is_not_taken_for_a_repeat(
            self, db_session, sent_step1, gmail_account, model):
        def mail(body):
            return InboundMessage(
                provider_message_id="g", thread_ref=None, from_address=LEAD, to_address=US,
                subject="Re: hello", body=body, rfc_message_id="<same@co0.com>",
                rfc_references=OUR_ID)

        outreach_tasks.route_inbound_impl(db_session, mail("Who is this?"), gmail_account)
        outreach_tasks.route_inbound_impl(db_session, mail("stop"), gmail_account)
        assert is_suppressed(db_session, email=LEAD)

    def test_a_crash_while_unsubscribing_leaves_the_mail_to_be_read_again(
            self, db_session, mailbox, sent_step1, model, monkeypatch):
        """Stored-but-not-applied would make the next poll call it a repeat."""
        real = outreach_tasks.engine.unsubscribe_lead
        monkeypatch.setattr(outreach_tasks.engine, "unsubscribe_lead",
                            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("killed")))
        inbox = {1: _raw(LEAD, US, "Re: hello", "stop", in_reply_to=OUR_ID)}
        _poll(db_session, mailbox, FakeImap(inbox))
        assert not is_suppressed(db_session, email=LEAD)
        monkeypatch.setattr(outreach_tasks.engine, "unsubscribe_lead", real)
        _poll(db_session, mailbox, FakeImap(inbox))
        assert is_suppressed(db_session, email=LEAD)

    def test_characters_the_database_refuses_do_not_lose_the_mail(
            self, db_session, sent_step1, gmail_account, model):
        """PostgreSQL refuses NUL and over-long values; SQLite does not, so what
        is stored is asserted, not that storing it worked."""
        outreach_tasks.route_inbound_impl(db_session, InboundMessage(
            provider_message_id="g", thread_ref=None, from_address=LEAD, to_address=US,
            subject="x" * 900, body="stop\x00", rfc_message_id="<n@co0.com>",
            rfc_references=OUR_ID), gmail_account)
        stored, = _replies(db_session)
        assert "\x00" not in stored.body and len(stored.subject) == 500
        assert is_suppressed(db_session, email=LEAD)
