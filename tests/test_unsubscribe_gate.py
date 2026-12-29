"""No commercial email leaves without an unsubscribe link that works (R-L2).

The gate is app/services/unsubscribe_gate.py. Sends here go through the REAL
channels with only the last hop faked, so what is asserted is the bytes.
"""

from __future__ import annotations

import ast
import base64
import email
import email.policy
import json
import logging
import uuid
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import fakeredis
import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select

from app.config import settings
from app.db import models as m
from app.integrations import gmail
from app.integrations.outreach_base import OutboundMessage
from app.services import (
    link_domains,
    meeting_followup,
    open_tracking,
    safe_fetch,
    send_review,
    system_settings,
    unsubscribe_gate as gate,
    unsubscribe_outage as outage,
)
from app.services import sequence_engine as engine
from app.workers import outreach_tasks
from tests.conftest import NOW
from tests.test_sender_account_priority import _enroll, _smtp

#: The real network call. conftest replaces it for every test.
REAL_HTTP_GET = gate.http_get
API = "https://api.example.com"
YES = (200, b'{"ok":true}')
APP = Path(gate.__file__).parents[1]


@pytest.fixture(autouse=True)
def _https_deployment(monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", API)
    monkeypatch.setattr(settings, "link_base_url", None)
    # A remembered outage is its own test; the others each start by asking.
    monkeypatch.setattr(gate, "DOWN_FOR_SECONDS", 0.0)


class Live:
    """Scripted answers to the live check, and what it was asked."""

    def __init__(self, monkeypatch, *answers):
        self.answers, self.urls = list(answers) or [YES], []
        monkeypatch.setattr(gate, "http_get", self)

    def __call__(self, url, *, public_only):
        self.urls.append(url)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


class Smtp:
    """Stands in for the SMTP server and keeps the bytes it was handed."""

    def __init__(self, monkeypatch):
        self.wire: list[bytes] = []
        self.opened = 0
        monkeypatch.setattr("app.services.smtp_channel.smtplib.SMTP", self._connect)

    def _connect(self, *_a, **_k):
        self.opened += 1
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, **_k):
        pass

    def login(self, *_a):
        pass

    def send_message(self, msg):
        self.wire.append(msg.as_bytes())


@pytest.fixture()
def smtp(monkeypatch):
    return Smtp(monkeypatch)


@pytest.fixture()
def queued(db_session, fake_claude, verified_strategy, email_sequence, verified_leads, smtp):
    """One due first-touch message on a custom SMTP mailbox."""
    _smtp(db_session, verified_strategy)
    return _enroll(db_session, email_sequence)[0]


def _send(db, message, now=NOW):
    out = outreach_tasks.send_message_impl(db, message.id, now=now)
    db.refresh(message)
    return out


def _at(value):
    return value.replace(tzinfo=NOW.tzinfo)


def _parsed(raw):
    return email.message_from_bytes(raw, policy=email.policy.default)


# --------------------------------------------------------------------------
# The endpoint the live check asks
# --------------------------------------------------------------------------


class TestCheckEndpoint:
    def test_a_link_this_service_can_read_is_ok_and_nothing_changes(
            self, anon_client, db_session, verified_leads):
        lead = verified_leads[0]
        before = lead.status
        token = engine.make_unsubscribe_token(lead.id, lead.email)
        response = anon_client.get(f"/unsubscribe-check/{token}")
        assert response.status_code == 200
        assert response.json() == {"ok": True}
        assert response.headers["cache-control"] == "no-store"
        db_session.refresh(lead)
        assert lead.status is before
        for table in (m.SuppressionEntry, m.UnsubscribeEvent):
            assert db_session.scalar(select(func.count()).select_from(table)) == 0

    def test_a_lead_that_does_not_exist_gets_the_same_answer(self, anon_client):
        """So the answer says nothing about whether a lead is on record."""
        token = engine.make_unsubscribe_token(uuid.uuid4(), "nobody@example.com")
        response = anon_client.get(f"/unsubscribe-check/{token}")
        assert (response.status_code, response.json()) == (200, {"ok": True})

    @pytest.mark.parametrize("token", ["nonsense", "gAAAAAB-not-a-token"])
    def test_an_unreadable_link_is_refused(self, anon_client, token):
        response = anon_client.get(f"/unsubscribe-check/{token}")
        assert response.status_code == 400
        assert response.json() == {"ok": False}
        assert response.headers["cache-control"] == "no-store"

    def test_a_token_minted_under_another_key_is_refused(self, anon_client):
        """GAP-SEC-09: the worker holds a key the API does not."""
        foreign = Fernet(Fernet.generate_key()).encrypt(json.dumps(
            {"lead_id": str(uuid.uuid4()), "purpose": "unsubscribe"}).encode()).decode()
        assert anon_client.get(f"/unsubscribe-check/{foreign}").status_code == 400

    def test_a_token_for_another_purpose_is_refused(self, anon_client):
        from app.core import crypto

        other = crypto.encrypt_link_json({"lead_id": str(uuid.uuid4()), "purpose": "optin"})
        assert anon_client.get(f"/unsubscribe-check/{other}").status_code == 400

    def test_our_own_worker_is_never_rate_limited(self, anon_client, fake_redis):
        token = engine.make_unsubscribe_token(uuid.uuid4())
        assert {anon_client.get(f"/unsubscribe-check/{token}").status_code
                for _ in range(80)} == {200}


# --------------------------------------------------------------------------
# The live check
# --------------------------------------------------------------------------


class TestLiveCheck:
    def test_it_opens_exactly_this_token(self, monkeypatch):
        live = Live(monkeypatch)
        gate.live_check(API, "tok", public_only=False)
        assert live.urls == [f"{API}/unsubscribe-check/tok"]

    @pytest.mark.parametrize("answer, says", [
        ((302, b""), "redirects"),
        ((301, b'{"ok":true}'), "redirects"),
        ((200, b"<html>ok</html>"), "not as the unsubscribe page"),
        ((200, b'{"ok":true,"lead":"x"}'), "not as the unsubscribe page"),
        ((200, b'{"ok":false}'), "not as the unsubscribe page"),
        ((400, b'{"ok":false}'), "different encryption keys"),
        ((404, b""), "has not been updated"),
        ((429, b""), "HTTP 429"),
        ((503, b""), "not working"),
        (httpx.ConnectTimeout("secret-detail"), "could not be reached"),
        (safe_fetch.UnsafeURL("private"), "could not be reached"),
        (safe_fetch.FetchFailed("dns"), "could not be reached"),
    ])
    def test_anything_but_yes_is_refused(self, monkeypatch, answer, says):
        Live(monkeypatch, answer)
        with pytest.raises(gate.UnsubscribeCheckFailed) as exc:
            gate.live_check(API, "tok-abc", public_only=False)
        assert says in exc.value.reason
        assert exc.value.transient
        assert "tok-abc" not in exc.value.reason and "secret-detail" not in exc.value.reason

    def test_one_dropped_connection_is_tried_again(self, monkeypatch):
        live = Live(monkeypatch, httpx.ReadTimeout("slow"), YES)
        gate.live_check(API, "tok", public_only=False)
        assert len(live.urls) == 2

    def test_a_refusal_is_not_tried_again(self, monkeypatch):
        live = Live(monkeypatch, (400, b""))
        with pytest.raises(gate.UnsubscribeCheckFailed):
            gate.live_check(API, "tok", public_only=False)
        assert len(live.urls) == 1


class TestTheRealRequest:
    def _client(self, monkeypatch, handler):
        monkeypatch.setattr(gate, "http_get", REAL_HTTP_GET)
        monkeypatch.setattr(safe_fetch, "_http", lambda: httpx.Client(
            transport=httpx.MockTransport(handler), follow_redirects=False))

    def test_a_redirect_is_never_followed(self, monkeypatch):
        asked = []

        def handler(request):
            asked.append(str(request.url))
            return httpx.Response(302, headers={"Location": f"{API}/elsewhere"})

        self._client(monkeypatch, handler)
        with pytest.raises(gate.UnsubscribeCheckFailed, match="redirects"):
            gate.live_check(API, "tok", public_only=False)
        assert asked == [f"{API}/unsubscribe-check/tok"]

    def test_the_link_reaches_no_log_line(self, monkeypatch, caplog):
        """httpx prints the whole URL of a request, and uvicorn the path: the
        token in it unsubscribes the lead for whoever reads the log."""
        import app.core.request_paths  # noqa: F401, PLC0415 -- the API's filter

        self._client(monkeypatch, lambda r: httpx.Response(200, json={"ok": True}))
        with (caplog.at_level(logging.INFO), caplog.at_level(logging.INFO, logger="httpx"),
              caplog.at_level(logging.INFO, logger="uvicorn.access")):
            gate.live_check(API, "tok-secret", public_only=False)
            logging.getLogger("uvicorn.access").info(
                '%s - "%s %s HTTP/%s" %d', "1.2.3.4", "GET",
                "/unsubscribe-check/tok-secret", "1.1", 200)
            logging.getLogger("uvicorn.access").info(
                '%s - "%s %s HTTP/%s" %d', "1.2.3.4", "GET", "/health", "1.1", 200)
        assert "tok-secret" not in caplog.text
        assert "/health" in caplog.text
        # The API's log does say that its unsubscribe page was asked.
        assert "GET /unsubscribe-check/{token} HTTP" in caplog.text

    def test_only_the_start_of_a_large_answer_is_read(self, monkeypatch):
        self._client(monkeypatch, lambda r: httpx.Response(200, content=b"x" * 500_000))
        status, body = REAL_HTTP_GET(f"{API}/unsubscribe-check/t", public_only=False)
        assert status == 200 and len(body) <= gate.LIVE_MAX_BYTES + 1

    def test_a_users_host_that_points_into_a_private_network_is_refused(self, monkeypatch):
        """R-L7: a link host is a name a user typed."""
        asked = []
        self._client(monkeypatch, lambda r: asked.append(r) or httpx.Response(200))
        monkeypatch.setattr(safe_fetch, "_resolve", lambda host: ["10.0.0.7"])
        with pytest.raises(gate.UnsubscribeCheckFailed, match="could not be reached"):
            gate.live_check("https://links.example.com", "tok", public_only=True)
        assert asked == []

    def test_a_public_host_is_asked_over_https(self, monkeypatch):
        asked = []

        def handler(request):
            asked.append(request.url)
            return httpx.Response(200, json={"ok": True})

        self._client(monkeypatch, handler)
        monkeypatch.setattr(safe_fetch, "_resolve", lambda host: ["93.184.216.34"])
        gate.live_check("https://links.example.com", "gAA-b_c==", public_only=True)
        assert str(asked[0]) == "https://links.example.com/unsubscribe-check/gAA-b_c=="


# --------------------------------------------------------------------------
# The bytes: each requirement, taken away one at a time
# --------------------------------------------------------------------------


def _need(lead, **changes):
    context = link_domains.LinkContext(
        base=API, token=engine.make_unsubscribe_token(lead.id, lead.email), lead_id=lead.id,
        address=lead.email, checked_at=1.0)
    return gate.Clearance(context=replace(context, **changes),
                          live_required=True)


def _wire(need, *, text=None, html=None, headers=None):
    url = need.context.url
    return gmail.build_mime("me@example.com", OutboundMessage(
        message_id="1", lead_id="1", to_address=need.context.address, subject="Hi",
        body=f"Hello.\n\nUnsubscribe instantly: {url}" if text is None else text,
        headers={"List-Unsubscribe": f"<{url}>", "List-Unsubscribe-Post": gate.ONE_CLICK}
        if headers is None else headers,
        metadata={"html_body": html} if html else {})).as_bytes()


class TestTheBytes:
    @pytest.fixture()
    def lead(self):
        return m.Lead(id=uuid.uuid4(), email="dana@example.com")

    def _refused(self, need, code, **wire):
        with pytest.raises(gate.UnsubscribeCheckFailed) as exc:
            gate.check_bytes(_wire(need, **wire), need)
        assert exc.value.code == code

    def test_a_complete_email_passes_in_text_and_html(self, lead):
        need = _need(lead)
        url = need.context.url
        gate.check_bytes(_wire(need), need)
        gate.check_bytes(_wire(need, html=f'<p>Hi</p><a href="{url}">Unsubscribe</a>'), need)

    def test_no_link_in_the_text(self, lead):
        self._refused(_need(lead), "link_missing", text="Hello.")

    def test_a_link_cut_short_is_not_the_link(self, lead):
        need = _need(lead)
        self._refused(need, "link_missing", text=f"Unsubscribe: {need.context.url[:-6]}")

    @pytest.mark.parametrize("html", [
        "<p>Hello</p>", '<a href="{url}"></a>', "<!-- {url} -->", "<p>{url}</p>"])
    def test_no_link_a_reader_can_press_in_the_html(self, lead, html):
        need = _need(lead)
        self._refused(need, "html_link_missing", html=html.replace("{url}", need.context.url))

    @pytest.mark.parametrize("html", [
        '<a href="{url}" style="display:none">Unsubscribe</a>',
        '<a href="{url}" style="DISPLAY : None !important">Unsubscribe</a>',
        '<a href="{url}" hidden>Unsubscribe</a>',
        '<div style="display:none"><p>Hi<p><a href="{url}">Unsubscribe</a></div>',
        '<div style="visibility:hidden"><a href="{url}">Unsubscribe</a></div>',
        '<span style="opacity:0"><a href="{url}">Unsubscribe</a></span>',
        '<a href="{url}" style="font-size:0px">Unsubscribe</a>',
        '<div style="font-size:1px"><a href="{url}">Unsubscribe</a></div>',
        '<div style="max-height:0;overflow:hidden"><a href="{url}">Unsubscribe</a></div>',
        '<a href="{url}" style="position:absolute;left:-9999px">Unsubscribe</a>',
        '<a href="{url}" style="text-indent:-999px;display:block">Unsubscribe</a>',
        '<a href="{url}" style="color:#fff">Unsubscribe</a>',
        '<a href="{url}" style="color:transparent">Unsubscribe</a>',
        '<td bgcolor="#123456"><a href="{url}" style="color:#123456">Unsubscribe</a></td>',
        '<font color="white"><a href="{url}">Unsubscribe</a></font>',
        '<a href="{url}">&#8203;&nbsp;&zwnj;</a>',
        '<template><a href="{url}">Unsubscribe</a></template>',
        '<style><a href="{url}">Unsubscribe</a></style>',
        '<!-- <a href="{url}">Unsubscribe</a> -->',
        '<a name="{url}">Unsubscribe</a>'])
    def test_a_link_a_reader_cannot_see_is_no_link(self, lead, html):
        need = _need(lead)
        self._refused(need, "html_link_missing", html=html.replace("{url}", need.context.url))

    @pytest.mark.parametrize("html", [
        '<a href="{url}"><b>Unsubscribe</b></a>',
        # Hidden text before it (a preheader), closed or with its end tag left out.
        '<div style="display:none">Preview</div><p><a href="{url}">Unsubscribe</a></p>',
        '<p style="display:none">Preview<p><a href="{url}">Unsubscribe</a>',
        '<ul><li style="display:none">x<li><a href="{url}">Unsubscribe</a></ul>',
        '<table><tr><td hidden>x<td><a href="{url}">Unsubscribe</a></table>',
        '<img hidden src="x"><br><a href="{url}">Unsubscribe</a>',
        # font-size:0 on a wrapper removes gaps; the link sets its own size.
        '<div style="font-size:0"><a href="{url}" style="font-size:13px">Unsubscribe</a></div>',
        '<body style="background:#000"><a href="{url}" style="color:#fff">Unsubscribe</a>',
        '<a href="{url}" style="color:#999;font-size:11px;line-height:0">Unsubscribe</a>',
        '<div style="max-height:0"></div></div><a href=\'{url}\'>Unsubscribe</a>'])
    def test_an_ordinary_visible_link_passes(self, lead, html):
        need = _need(lead)
        gate.check_bytes(_wire(need, html=html.replace("{url}", need.context.url)), need)

    def test_no_list_unsubscribe_header(self, lead):
        self._refused(_need(lead), "header_mismatch",
                      headers={"List-Unsubscribe-Post": gate.ONE_CLICK})

    def test_no_one_click_header(self, lead):
        need = _need(lead)
        self._refused(need, "header_missing",
                      headers={"List-Unsubscribe": f"<{need.context.url}>"})

    def test_a_header_with_another_link(self, lead):
        other = engine.make_unsubscribe_token(lead.id, lead.email)
        self._refused(_need(lead), "header_mismatch", headers={
            "List-Unsubscribe": f"<{API}/unsubscribe/{other}>",
            "List-Unsubscribe-Post": gate.ONE_CLICK})

    def test_a_header_no_mail_app_can_read(self, lead):
        """RFC 2047 encoded or folded: it parses here and works nowhere."""
        need = _need(lead)
        raw = _wire(need).replace(b"List-Unsubscribe: <", b"List-Unsubscribe:\n <")
        with pytest.raises(gate.UnsubscribeCheckFailed) as exc:
            gate.check_bytes(raw, need)
        assert exc.value.code == "header_mismatch"

    def test_a_link_for_another_lead(self, lead):
        """Complete, consistent and live, and it would unsubscribe somebody else."""
        other = engine.make_unsubscribe_token(uuid.uuid4(), "kim@example.com")
        self._refused(_need(lead, token=other), "wrong_lead")

    def test_a_link_for_this_lead_at_another_address(self, lead):
        other = engine.make_unsubscribe_token(lead.id, "old@example.com")
        self._refused(_need(lead, token=other), "wrong_lead")

    def test_a_second_link_that_belongs_to_another_lead(self, lead):
        need = _need(lead)
        other = engine.make_unsubscribe_token(uuid.uuid4(), "kim@example.com")
        self._refused(need, "wrong_lead", text=(
            f"{API}/unsubscribe/{other}\n\nUnsubscribe: {need.context.url}"))

    def test_a_token_nobody_can_read(self, lead):
        self._refused(_need(lead, token="gAAAAnot-a-token"), "token_unreadable")

    def test_a_link_that_was_never_opened(self, lead):
        self._refused(_need(lead, checked_at=None), "live_check_failed")

    @pytest.mark.parametrize("base", ["http://api.example.com", "http://localhost:8000",
                                      "http://10.0.0.5"])
    def test_a_link_that_is_not_https_in_production(self, lead, base, monkeypatch):
        monkeypatch.setattr(settings, "app_env", "production")
        self._refused(_need(lead, base=base), "not_https")

    def test_a_public_http_link_is_refused_in_development_too(self, lead):
        self._refused(_need(lead, base="http://api.example.com"), "not_https")

    def test_an_email_for_another_host_than_the_one_checked(self, lead):
        need = _need(lead)
        moved = _need(lead, token=need.context.token, base="https://links.example.com")
        with pytest.raises(gate.UnsubscribeCheckFailed):
            gate.check_bytes(_wire(moved), need)


class TestNotCleared:
    """Changed requirement (review finding 12): an email nobody prepared used to
    be let through unchecked, so a new caller of a channel sent without a link."""

    def _bare(self):
        return OutboundMessage(message_id="1", lead_id="1", to_address="dana@example.com",
                               subject="Hi", body="Hello.")

    def test_it_is_refused(self):
        out = self._bare()
        with pytest.raises(gate.UnsubscribeCheckFailed) as exc:
            gate.check_wire(gmail.build_mime("me@example.com", out).as_bytes(), out)
        assert exc.value.code == "not_cleared"
        assert exc.value.transient          # held and tried again, never failed for good

    def test_no_channel_transmits_it(self, db_session, verified_strategy, gmail_account,
                                     microsoft365_account, smtp):
        from app.integrations.microsoft365 import Microsoft365Channel
        from app.services.smtp_channel import SmtpChannel

        posted = []
        for channel in (SmtpChannel(_smtp(db_session, verified_strategy)),
                        gmail.GmailChannel(account=gmail_account, session=db_session),
                        Microsoft365Channel(account=microsoft365_account, session=db_session)):
            channel.call = lambda *a, **k: posted.append(a) or {}
            with pytest.raises(gate.UnsubscribeCheckFailed):
                channel.send(self._bare())
        assert posted == [] and smtp.wire == []

    def test_only_the_named_channel_tests_may_send_a_bare_message(self):
        """tests/conftest.py lets the listed modules test a channel's transport
        alone. app/ has no such list, and this one may only shrink."""
        from tests import conftest

        sealed = {"test_deliverability_autopilot", "test_gmail_send_once_guards",
                  "test_unsubscribe_headers_raw"}
        assert conftest.BARE_MAIL_TESTS - sealed == {
            "test_custom_smtp_accounts", "test_gmail_threading", "test_microsoft365_send",
            "test_revenue_analytics", "test_sender_account_priority", "test_smtp_sent_folder"}


# --------------------------------------------------------------------------
# The send path
# --------------------------------------------------------------------------


class TestASendThatWorks:
    def test_the_link_that_leaves_is_the_link_that_was_opened(self, db_session, queued, smtp,
                                                              monkeypatch):
        live = Live(monkeypatch)
        assert _send(db_session, queued) == "sent"
        sent = _parsed(smtp.wire[0])
        url = sent["List-Unsubscribe"].strip("<>")
        assert url in sent.get_content()
        assert sent["List-Unsubscribe-Post"] == gate.ONE_CLICK
        assert live.urls == [url.replace("/unsubscribe/", "/unsubscribe-check/")]
        assert queued.unsubscribe_token == url.rsplit("/", 1)[1]
        assert engine.parse_unsubscribe_token(queued.unsubscribe_token) == queued.lead_id

    def test_no_answer_is_reused_for_another_email(self, db_session, queued, email_sequence,
                                                   verified_leads, monkeypatch):
        live = Live(monkeypatch)
        rows = db_session.query(m.Message).filter_by(step_no=1).all()
        assert len(rows) == 3
        for row in rows:
            assert _send(db_session, row) == "sent"
        assert len(set(live.urls)) == 3

    def test_no_transaction_is_open_while_the_link_is_opened(self, db_session, queued,
                                                             monkeypatch):
        seen = []

        def answer(url, *, public_only):
            seen.append((db_session.in_transaction(), db_session.get(
                m.Message, queued.id, populate_existing=True).status))
            db_session.rollback()
            return YES

        monkeypatch.setattr(gate, "http_get", answer)
        assert _send(db_session, queued) == "sent"
        assert seen == [(False, m.MessageStatus.SCHEDULED)]     # and not claimed yet

    def test_a_link_opened_long_ago_is_opened_again(self, db_session, queued, monkeypatch):
        """The render can take minutes; "immediately before" must stay true."""
        live = Live(monkeypatch)
        monkeypatch.setattr(gate, "LIVE_MAX_AGE_SECONDS", -1.0)
        assert _send(db_session, queued) == "sent"
        assert len(live.urls) == 2 and len(set(live.urls)) == 1


class TestTheHold:
    def test_an_outage_holds_the_email_before_anything_is_spent(
            self, db_session, queued, smtp, fake_claude, monkeypatch):
        Live(monkeypatch, (503, b""))
        spent = fake_claude.completions
        assert _send(db_session, queued) == gate.HELD
        assert queued.status is m.MessageStatus.SCHEDULED
        assert _at(queued.scheduled_at) == NOW + gate.RETRY_FIRST
        assert queued.error.startswith("unsubscribe_check_failed:")
        assert "api.example.com" in queued.error
        assert smtp.opened == 0
        assert fake_claude.completions == spent
        decisions = db_session.execute(select(m.ComplianceAuditLog.decision).where(
            m.ComplianceAuditLog.message_id == queued.id)).scalars().all()
        assert decisions == [gate.HELD] and len(gate.HELD) <= 30        # M-100

    def test_the_wait_grows_and_is_bounded_and_it_never_fails_for_good(
            self, db_session, queued, smtp, monkeypatch):
        Live(monkeypatch, httpx.ConnectError("down"))
        now, waits = NOW, []
        for _ in range(9):
            assert _send(db_session, queued, now=now) == gate.HELD
            waits.append(_at(queued.scheduled_at) - now)
            assert queued.status is m.MessageStatus.SCHEDULED
        assert waits[:4] == [timedelta(minutes=n) for n in (15, 30, 60, 120)]
        assert waits[-1] == gate.RETRY_MAX and max(waits) == gate.RETRY_MAX
        assert queued.error.endswith("(attempt 9)")

    def test_it_sends_once_the_page_is_back_and_the_reason_is_cleared(
            self, db_session, queued, smtp, monkeypatch):
        Live(monkeypatch, (503, b""), (503, b""), YES)
        assert _send(db_session, queued) == gate.HELD
        assert _send(db_session, queued, now=_at(queued.scheduled_at)) == "sent"
        assert queued.error is None and len(smtp.wire) == 1

    def test_one_outage_tells_the_owner_once_and_not_per_message(
            self, db_session, queued, queued_jobs, test_user, monkeypatch):
        """Changed requirement (review finding 2): it used to tell nobody, so a
        whole account's email stopped with nothing on any screen."""
        live = Live(monkeypatch, (503, b""))
        rows = db_session.query(m.Message).filter_by(step_no=1).all()
        for row in rows:
            assert _send(db_session, row) == gate.HELD
        (user_id, event, said), = queued_jobs["events"]
        assert (str(user_id), event) == (str(test_user.id), "deliverability_warning")
        assert "not working (HTTP 503)" in said["body"] and "waiting" in said["title"]
        assert len(rows) == 3
        # It ends and starts again. Changed 2026-12-28: a page that comes and goes
        # told the owner each time; now it is one notice in six hours.
        live.answers = [YES]
        assert _send(db_session, rows[0], now=_at(rows[0].scheduled_at)) == "sent"
        assert outage.current() is None
        live.answers = [(503, b"")]
        for row in rows[1:]:
            assert _send(db_session, row, now=_at(row.scheduled_at)) == gate.HELD
        assert len(queued_jobs["events"]) == 1

    def test_an_outage_is_asked_about_once_a_minute_not_once_per_email(
            self, db_session, queued, monkeypatch):
        """One worker slot: a slow timeout per due email would stall all of it."""
        monkeypatch.setattr(gate, "DOWN_FOR_SECONDS", 60.0)
        live = Live(monkeypatch, httpx.ConnectTimeout("slow"))
        rows = db_session.query(m.Message).filter_by(step_no=1).all()
        for row in rows:
            assert _send(db_session, row) == gate.HELD
        assert len(rows) == 3 and len(live.urls) == gate.LIVE_ATTEMPTS
        live.answers = [YES]
        monkeypatch.setattr(gate, "_down", (gate.time.monotonic() - 1, "over"))
        assert _send(db_session, queued, now=_at(queued.scheduled_at)) == "sent"

    def test_a_refusal_is_not_remembered_for_the_next_email(self, db_session, queued,
                                                            monkeypatch):
        monkeypatch.setattr(gate, "DOWN_FOR_SECONDS", 60.0)
        live = Live(monkeypatch, (400, b""))
        for row in db_session.query(m.Message).filter_by(step_no=1).all():
            assert _send(db_session, row) == gate.HELD
        assert len(live.urls) == 3

    def test_an_api_with_other_keys_holds_every_email(self, db_session, queued, smtp,
                                                      monkeypatch):
        """GAP-SEC-09: such a send used to read as sent, with a dead link."""
        Live(monkeypatch, (400, b'{"ok":false}'))
        assert _send(db_session, queued) == gate.HELD
        assert "different encryption keys" in queued.error
        assert smtp.wire == [] and outage.current()["code"] == "key_mismatch"

    def test_an_api_that_was_not_updated_says_exactly_that(self, db_session, queued, smtp,
                                                           monkeypatch):
        """The worker was deployed before the API: a different repair."""
        Live(monkeypatch, (404, b'{"detail":"Not Found"}'))
        assert _send(db_session, queued) == gate.HELD
        assert "has not been updated" in queued.error and "key" not in queued.error
        assert smtp.wire == [] and outage.current()["code"] == "api_outdated"

    def test_switching_the_live_check_off_leaves_the_content_checks_on(
            self, db_session, queued, smtp, monkeypatch):
        system_settings.set(db_session, gate.LIVE_CHECK_SETTING, False)
        live = Live(monkeypatch, (503, b""))
        real = engine.build_compliant_email

        def without_headers(lead, subject, body):
            subject, body, _headers, token = real(lead, subject, body)
            return subject, body, {}, token

        monkeypatch.setattr(engine, "build_compliant_email", without_headers)
        assert _send(db_session, queued) == gate.HELD
        assert smtp.opened == 0
        monkeypatch.setattr(engine, "build_compliant_email", real)
        assert _send(db_session, queued, now=_at(queued.scheduled_at)) == "sent"
        assert live.urls == []

    def test_an_email_whose_headers_were_dropped_is_held(self, db_session, queued, smtp,
                                                         monkeypatch):
        real = engine.build_compliant_email

        def without_post(lead, subject, body):
            subject, body, headers, token = real(lead, subject, body)
            headers.pop("List-Unsubscribe-Post")
            return subject, body, headers, token

        monkeypatch.setattr(engine, "build_compliant_email", without_post)
        assert _send(db_session, queued) == gate.HELD
        assert queued.status is m.MessageStatus.SCHEDULED      # out of SENDING (M-85)
        assert "one-click" in queued.error and smtp.opened == 0


class TestTheOutage:
    """What is on record about our own unsubscribe page not working."""

    def _down(self, code="page_down"):
        outage.record(code, "the unsubscribe page at api.example.com is not working")

    def test_it_is_told_once_per_account_and_once_per_outage(self, queued_jobs):
        first, second = uuid.uuid4(), uuid.uuid4()
        assert outage.tell(first) is False              # nothing is wrong
        self._down()
        assert [outage.tell(u) for u in (first, first, second)] == [True, False, True]
        self._down("key_mismatch")                      # still the same outage
        assert outage.tell(first) is False
        outage.clear()
        assert outage.tell(first) is False
        assert len(queued_jobs["events"]) == 2

    def _later(self, monkeypatch, fake_redis, hours):
        """Let `hours` pass for the one notice's mark, in Redis and here."""
        for key in fake_redis.scan_iter(f"{outage.NOTICED}:*"):
            left = fake_redis.ttl(key) - int(hours * 3600)
            fake_redis.expire(key, left) if left > 0 else fake_redis.delete(key)
        real = outage._now()
        monkeypatch.setattr(outage, "_now", lambda: real + timedelta(hours=hours))

    @pytest.mark.parametrize("redis_up", [True, False])
    def test_a_page_that_comes_and_goes_is_one_notice_in_six_hours(
            self, queued_jobs, monkeypatch, redis_up):
        store = fakeredis.FakeRedis(decode_responses=True)

        def connect():
            if not redis_up:
                raise ConnectionError("redis")
            return store

        monkeypatch.setattr(outage, "get_sync_redis", connect)
        monkeypatch.setattr(outage, "_local", {})
        user, other = uuid.uuid4(), uuid.uuid4()
        told = []
        for _ in range(3):
            self._down()
            told.append(outage.tell(user))
            outage.clear()
        assert told == [True, False, False]
        self._down()
        assert outage.tell(other) is True               # each account has its own
        self._later(monkeypatch, store, 5.9)
        assert outage.tell(user) is False
        self._later(monkeypatch, store, 0.2)
        assert outage.tell(user) is True                # it is still down: say so once
        assert outage.tell(user) is False

    def test_with_redis_gone_the_hold_and_the_one_notice_still_work(
            self, db_session, queued, queued_jobs, monkeypatch):
        def gone():
            raise ConnectionError("redis")

        monkeypatch.setattr(outage, "get_sync_redis", gone)
        live = Live(monkeypatch, (503, b""))
        rows = db_session.query(m.Message).filter_by(step_no=1).all()
        assert {_send(db_session, row) for row in rows} == {gate.HELD}
        assert len(queued_jobs["events"]) == 1
        live.answers = [YES]
        assert _send(db_session, queued, now=_at(queued.scheduled_at)) == "sent"
        assert outage.current() is None

    def test_a_customers_broken_link_host_is_not_an_outage(self, db_session, test_user,
                                                           verified_leads, queued_jobs,
                                                           monkeypatch):
        db_session.add(m.LinkDomain(user_id=test_user.id, sending_domain="example.com",
                                    link_host="links.example.com", verified_at=NOW))
        db_session.commit()
        monkeypatch.setattr(gate, "http_get", lambda url, *, public_only: (
            (404, b"") if "links.example.com" in url else YES))
        with pytest.raises(gate.UnsubscribeCheckFailed) as exc:
            gate.preflight(db_session, verified_leads[0], user_id=test_user.id,
                           sender_address="a@example.com")
        assert outage.current() is None and exc.value.outage is False
        assert "links.example.com" in exc.value.reason
        assert "has not been updated" not in exc.value.reason

    def test_the_sweep_finds_out_that_it_is_over(self, db_session, monkeypatch):
        """Held email waits up to six hours; the record and /health should not."""
        live = Live(monkeypatch, (503, b""))
        gate.recheck_outage(db_session)
        assert live.urls == []                          # nothing is wrong: ask nobody
        self._down()
        gate.recheck_outage(db_session)
        assert outage.current() is not None and live.urls
        live.answers = [YES]
        gate.recheck_outage(db_session)
        assert outage.current() is None

    def test_the_dispatch_sweep_does_it_and_dispatches_whatever_it_says(
            self, db_session, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "SessionLocal", lambda: db_session)
        monkeypatch.setattr(db_session, "close", lambda: None)
        monkeypatch.setattr(outreach_tasks, "dispatch_due_messages_impl", lambda s: ["1"])
        asked = []
        monkeypatch.setattr(gate, "recheck_outage", asked.append)
        assert outreach_tasks.dispatch_due_messages() == 1 and asked == [db_session]
        monkeypatch.setattr(gate, "recheck_outage",
                            lambda s: (_ for _ in ()).throw(RuntimeError("x")))
        assert outreach_tasks.dispatch_due_messages() == 1


class TestApprovedText:
    """What a person approved is sent as it stands, footer included: the review
    stores the whole body and nothing re-adds a footer afterwards."""

    @pytest.fixture()
    def held(self, db_session, queued, monkeypatch):
        monkeypatch.setattr(send_review, "enabled",
                            lambda db, code=None: code in (None, send_review.VIP_TITLE))
        db_session.get(m.Lead, queued.lead_id).title = "Owner"
        db_session.commit()
        assert _send(db_session, queued) == "held_for_review"
        return send_review.review_for(db_session, queued.id)

    def test_the_text_is_sent_exactly_as_approved(self, db_session, queued, held, smtp):
        send_review.approve(db_session, held, now=NOW)
        assert _send(db_session, queued) == "sent"
        assert queued.body == held.body_snapshot
        assert _parsed(smtp.wire[0])["List-Unsubscribe"].strip("<>") in held.body_snapshot

    def test_text_that_lost_its_link_gets_our_footer_back(self, db_session, queued, held, smtp,
                                                          test_user, monkeypatch):
        """Changed requirement (review finding 3): this used to be HELD, and an
        approved text cannot be edited again, so it was held for ever. The words
        stay as approved; the legal footer is added under them and checked."""
        monkeypatch.setattr(settings, "sender_identity", "Deployment, 1 Main St")
        for field, value in (("line1", "9 Side St"), ("city", "Austin"), ("region", "TX"),
                             ("postal_code", "78701"), ("country", "US")):
            setattr(test_user, f"address_{field}", value)
        db_session.commit()
        live = Live(monkeypatch)
        send_review.approve(db_session, held, now=NOW, body="Hi Dana,\n\nShorter.\n\nBest")
        assert _send(db_session, queued) == "sent"
        sent = _parsed(smtp.wire[0])
        text, url = sent.get_content(), sent["List-Unsubscribe"].strip("<>")
        assert text.startswith("Hi Dana,\n\nShorter.\n\nBest")
        assert text.count("/unsubscribe/") == 1 and url in text
        # The campaign's own postal address, not the deployment's.
        assert "9 Side St" in text and "1 Main St" not in text
        assert live.urls == [url.replace("/unsubscribe/", "/unsubscribe-check/")]
        assert queued.body.strip() == text.strip()          # what is stored is what left
        assert queued.unsubscribe_token == url.rsplit("/", 1)[1]
        assert held.edited_body.endswith("Best")            # the approval is not rewritten

    def test_the_added_footer_reaches_the_html_part_too(
            self, db_session, fake_claude, gmail_account, email_sequence, verified_leads,
            monkeypatch):
        wire = []

        def call(channel, method, path, json_body=None, **_kw):
            if method == "POST":
                wire.append(base64.urlsafe_b64decode(json_body["raw"]))
            return {"id": "1", "threadId": "t"}

        monkeypatch.setattr(gmail.GmailChannel, "call", call)
        monkeypatch.setattr(open_tracking, "tracking_enabled", lambda *a: True)
        message = _enroll(db_session, email_sequence)[0]
        monkeypatch.setattr(outreach_tasks, "_approved_text", lambda *a: "Approved.")
        real = engine.build_compliant_email

        def approved_words(lead, subject, body):
            """The render: what was approved, with no footer. ("" asks for one.)"""
            _s, _b, headers, token = made = real(lead, subject, body)
            return (subject, "Hi Dana,\n\nShorter.", headers, token) if body else made

        monkeypatch.setattr(engine, "build_compliant_email", approved_words)
        assert _send(db_session, message) == "sent"
        sent = _parsed(wire[0])
        url = sent["List-Unsubscribe"].strip("<>")
        assert url in sent.get_body(("plain",)).get_content()
        assert f'<a href="{url}">' in sent.get_body(("html",)).get_content()

    def test_a_fresh_text_that_lost_its_link_is_still_held(self, db_session, queued, smtp,
                                                           monkeypatch):
        """Nobody approved it: our own render losing the link is a defect."""
        real = engine.build_compliant_email

        def without_footer(lead, subject, body):
            _s, _b, headers, token = real(lead, subject, body)
            return subject, body, headers, token

        monkeypatch.setattr(engine, "build_compliant_email", without_footer)
        assert _send(db_session, queued) == gate.HELD
        assert "no working unsubscribe link" in queued.error and smtp.opened == 0

    def test_text_carrying_another_leads_link_is_held(self, db_session, queued, held, smtp):
        other = engine.make_unsubscribe_token(uuid.uuid4(), "kim@example.com")
        send_review.approve(db_session, held, now=NOW, body=(
            f"Hi,\n\nShorter.\n\nUnsubscribe instantly: {API}/unsubscribe/{other}"))
        assert _send(db_session, queued) == gate.HELD
        assert "another contact" in queued.error and smtp.opened == 0

    def _with_another_link(self, db, review, now=NOW):
        other = engine.make_unsubscribe_token(uuid.uuid4(), "kim@example.com")
        send_review.approve(db, review, now=now, subject="Edited", body=(
            f"Hi,\n\nShorter.\n\nUnsubscribe instantly: {API}/unsubscribe/{other}"))

    def test_text_with_another_leads_link_goes_back_to_its_reviewer(
            self, db_session, queued, held, smtp, queued_jobs):
        """It was held for ever: approved text could not be edited again and
        nobody was told."""
        self._with_another_link(db_session, held)
        queued_jobs["events"].clear()
        assert _send(db_session, queued) == gate.HELD
        db_session.refresh(held)
        assert (held.status, held.decided_at, held.edited_body) == ("pending", None, None)
        assert queued.status is m.MessageStatus.AWAITING_REVIEW
        # The reviewer sees the words they last approved, and why it came back.
        assert held.subject_snapshot == "Edited" and "Shorter." in held.body_snapshot
        assert "belongs to another contact" in str(held.triggers_json)
        (_user, event, said), = queued_jobs["events"]
        assert event == "send_needs_review" and said["deep_link"] == "/campaigns?tab=review"
        # Approved again without the link: our footer, one link, and it leaves.
        send_review.approve(db_session, held, now=NOW, body="Hi,\n\nShorter.")
        assert _send(db_session, queued) == "sent"
        assert _parsed(smtp.wire[0]).get_content().count("/unsubscribe/") == 1

    def test_the_owner_is_told_once_even_when_it_comes_back_again(
            self, db_session, queued, held, smtp, queued_jobs):
        queued_jobs["events"].clear()
        for _ in range(3):
            self._with_another_link(db_session, held)
            assert _send(db_session, queued) == gate.HELD
        assert len(queued_jobs["events"]) == 1 and smtp.opened == 0

    @pytest.mark.parametrize("cut", ["the link", "the last line", "the line, not the space"])
    def test_the_postal_address_is_not_doubled_when_only_the_link_was_deleted(
            self, db_session, queued, held, smtp, cut):
        body = held.body_snapshot
        link = next(w for w in body.split() if "/unsubscribe/" in w)
        address = body.rsplit("\n--\n", 1)[1].splitlines()[0]
        shorter = {"the link": body.replace(link, ""),
                   "the last line": body[:body.rindex("Don't want")],
                   "the line, not the space": body[:body.rindex("Don't want")] + "\n \n"}[cut]
        send_review.approve(db_session, held, now=NOW, body=shorter)
        assert _send(db_session, queued) == "sent"
        text = _parsed(smtp.wire[0]).get_content()
        assert text.count(address) == 1 and text.count("/unsubscribe/") == 1
        assert text.count("Don't want these emails?") == 1
        assert text.split("\n--\n")[0].strip() == body.split("\n--\n")[0].strip()

    def test_a_link_on_an_address_that_has_since_moved_is_brought_up_to_date(
            self, db_session, queued, held, smtp, monkeypatch):
        send_review.approve(db_session, held, now=NOW)
        monkeypatch.setattr(settings, "link_base_url", "https://links.example.net")
        assert _send(db_session, queued) == "sent"
        sent = _parsed(smtp.wire[0])
        assert "https://links.example.net/unsubscribe/" in sent.get_content()
        assert f"{API}/unsubscribe/" not in sent.get_content()
        assert queued.unsubscribe_token in queued.body

    def test_somebody_elses_unsubscribe_page_is_left_alone(self, db_session, queued, held,
                                                           smtp):
        theirs = "https://news.example.org/unsubscribe/abc123"
        send_review.approve(db_session, held, now=NOW,
                            body=f"Your page {theirs} is slow." + held.body_snapshot)
        assert _send(db_session, queued) == "sent"
        assert theirs in _parsed(smtp.wire[0]).get_content()


class TestTheOtherChannels:
    """Gmail and Microsoft 365 check the same bytes before they transmit."""

    def _need(self, lead):
        return {gate.CLEARANCE_KEY: _need(lead)}

    def _out(self, lead, body, metadata):
        url = metadata[gate.CLEARANCE_KEY].context.url
        return OutboundMessage(
            message_id=str(uuid.uuid4()), lead_id=str(lead.id), to_address=lead.email,
            subject="Hi", body=body.replace("{url}", url), metadata=metadata,
            headers={"List-Unsubscribe": f"<{url}>", "List-Unsubscribe-Post": gate.ONE_CLICK})

    @pytest.fixture(params=["gmail", "microsoft365"])
    def channel(self, request, db_session, gmail_account, microsoft365_account):
        from app.integrations.microsoft365 import Microsoft365Channel

        channel = (gmail.GmailChannel(account=gmail_account, session=db_session)
                   if request.param == "gmail"
                   else Microsoft365Channel(account=microsoft365_account, session=db_session))
        channel.posted = []
        channel.call = lambda method, path, **kw: channel.posted.append(path) or {}
        return channel

    def test_complete_mail_is_transmitted(self, channel, verified_leads):
        lead = verified_leads[0]
        assert channel.send(self._out(lead, "Hi\n\n{url}", self._need(lead))).ok
        assert channel.posted[0] in ("/users/me/messages/send", "/me/sendMail")

    def test_mail_with_no_link_is_not(self, channel, verified_leads):
        lead = verified_leads[0]
        with pytest.raises(gate.UnsubscribeCheckFailed):
            channel.send(self._out(lead, "Hi", self._need(lead)))
        assert channel.posted == []

    def test_an_html_part_without_the_link_is_not(self, channel, verified_leads):
        lead = verified_leads[0]
        metadata = {**self._need(lead), "html_body": "<p>Hi</p>"}
        with pytest.raises(gate.UnsubscribeCheckFailed):
            channel.send(self._out(lead, "Hi\n\n{url}", metadata))
        assert channel.posted == []


@pytest.mark.parametrize("provider", ["gmail", "microsoft365"])
def test_a_tracked_html_email_goes_through_the_whole_send_path(
        db_session, fake_claude, provider, request, email_sequence, verified_leads, monkeypatch):
    """The HTML twin with its pixel and redirected links still shows a real
    unsubscribe link: the gate must not hold ordinary mail."""
    from app.integrations.microsoft365 import MAIL_SEND_SCOPE, Microsoft365Channel

    account = request.getfixturevalue(f"{provider}_account")
    if provider == "microsoft365":
        account.scopes = f"openid {MAIL_SEND_SCOPE}"
        db_session.commit()
    wire = []

    def call(self, method, path, json_body=None, content=None, **_kw):
        if method == "POST":
            wire.append(base64.urlsafe_b64decode(json_body["raw"]) if json_body
                        else base64.b64decode(content))
        return {"id": "1", "threadId": "t"}

    for channel in (gmail.GmailChannel, Microsoft365Channel):
        monkeypatch.setattr(channel, "call", call)
    monkeypatch.setattr("app.services.open_tracking.tracking_enabled", lambda *a: True)
    monkeypatch.setattr("app.services.open_tracking.click_tracking_enabled", lambda *a: True)
    message = _enroll(db_session, email_sequence)[0]
    assert _send(db_session, message) == "sent"
    sent = _parsed(wire[0])
    url = sent["List-Unsubscribe"].strip("<>")
    markup = sent.get_body(("html",)).get_content()
    assert f'<a href="{url}">' in markup and "/t/o/" in markup
    assert url in sent.get_body(("plain",)).get_content()


def test_click_tracking_never_redirects_the_unsubscribe_link():
    url = f"{API}/unsubscribe/tok=="
    html = open_tracking.html_body(f"See https://example.com/a\n\nUnsubscribe: {url}", None,
                                   click_url=lambda u: f"{API}/t/c/x?u=1")
    assert f'<a href="{url}">{url}</a>' in html
    assert f'<a href="{API}/t/c/x?u=1">https://example.com/a</a>' in html


# --------------------------------------------------------------------------
# Dispatch: a held message must not cost another one its place
# --------------------------------------------------------------------------


class TestDispatchOrder:
    def _slots(self, db, monkeypatch, slots):
        """Dispatch with room for `slots` first touches; the ids enqueued."""
        monkeypatch.setattr(settings, "send_stagger_seconds", 60)
        monkeypatch.setattr(outreach_tasks, "_stagger_window_seconds",
                            lambda now: 60 * (slots - 1))
        return outreach_tasks.dispatch_due_messages_impl(db, now=NOW, enqueue=lambda *a: None)

    def test_held_messages_take_only_the_slots_nobody_else_wants(
            self, db_session, enrolled, monkeypatch):
        rows = db_session.query(m.Message).filter_by(step_no=1).all()
        held, fresh = rows[0], rows[1:]
        held.error = f"{gate.ERROR_PREFIX}the page is down (attempt 3)"
        held.scheduled_at = NOW - timedelta(days=2)             # the oldest by far
        for row in fresh:
            row.scheduled_at = NOW - timedelta(minutes=5)
        db_session.commit()
        assert set(self._slots(db_session, monkeypatch, 2)) == {str(r.id) for r in fresh}
        assert self._slots(db_session, monkeypatch, 3)[-1] == str(held.id)

    def test_another_kind_of_error_keeps_its_place(self, db_session, enrolled, monkeypatch):
        """The underscores in the prefix must not act as wildcards."""
        rows = db_session.query(m.Message).filter_by(step_no=1).all()
        rows[0].error = "unsubscribe-check-failed: not this one"
        rows[0].scheduled_at = NOW - timedelta(days=2)
        db_session.commit()
        assert self._slots(db_session, monkeypatch, 1) == [str(rows[0].id)]


# --------------------------------------------------------------------------
# The meeting follow-up: a Gmail draft, sent by users.drafts.send
# --------------------------------------------------------------------------


class DraftHttp:
    """Gmail's drafts API holding one draft."""

    def __init__(self):
        self.raw: str | None = None
        self.sent: list[bytes] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def request(self, method, path, json=None, headers=None):
        body = {"id": "draft-1", "message": {"id": "msg-1"}}
        if path.endswith("/send"):
            self.sent.append(base64.urlsafe_b64decode(self.raw))
            body = {"id": "sent-1"}
        elif method == "GET":
            body["message"]["raw"] = self.raw
        else:
            self.raw = json["message"]["raw"]
        return httpx.Response(200, json=body, request=httpx.Request(method, "https://x.test"))


class TestMeetingFollowup:
    @pytest.fixture()
    def http(self, monkeypatch):
        http = DraftHttp()
        monkeypatch.setattr(gmail, "_gmail_http", lambda: http)
        monkeypatch.setattr(gmail, "get_valid_access_token", lambda *a, **k: "at")
        return http

    @pytest.fixture()
    def row(self, db_session, verified_leads, test_user, gmail_account, http):
        row = m.MeetingOutcome(lead_id=verified_leads[0].id, user_id=test_user.id,
                               outcome=m.MeetingOutcomeKind.INTERESTED,
                               followup_subject="Great speaking today",
                               followup_body="Thanks, next step as agreed.")
        db_session.add(row)
        db_session.commit()
        meeting_followup.save_gmail_draft(db_session, row, user=test_user)
        assert row.draft_status == "draft_saved"
        return row

    def _edit(self, http, **changes):
        """The person edits the draft in Gmail itself."""
        lead = changes.pop("to", None)
        draft = _parsed(base64.urlsafe_b64decode(http.raw))
        if lead:
            del draft["To"]
            draft["To"] = lead
        if "text" in changes:
            draft.set_content(changes["text"])
        if "html" in changes:
            draft.add_alternative(changes["html"], subtype="html")
        if "attachment" in changes:
            draft.add_attachment(changes["attachment"], maintype="application", subtype="pdf",
                                 filename="plan.pdf")
        http.raw = base64.urlsafe_b64encode(draft.as_bytes()).decode()

    def test_it_leaves_with_the_link_and_the_headers(self, db_session, row, http, test_user,
                                                     monkeypatch):
        live = Live(monkeypatch)
        meeting_followup.send_followup(db_session, row, user=test_user)
        sent = _parsed(http.sent[0])
        url = sent["List-Unsubscribe"].strip("<>")
        text = sent.get_content()
        assert "next step as agreed" in text
        assert text.count("/unsubscribe/") == 1 and url in text
        assert sent["List-Unsubscribe-Post"] == gate.ONE_CLICK
        assert live.urls == [url.replace("/unsubscribe/", "/unsubscribe-check/")]
        assert "unsubscribe" not in row.followup_body.lower()    # the page shows their words

    def test_edits_made_in_gmail_are_kept(self, db_session, row, http, test_user):
        self._edit(http, text="Rewritten in Gmail.",
                   html="<html><body><b>Rewritten</b></body></html>",
                   attachment=b"%PDF-1")
        meeting_followup.send_followup(db_session, row, user=test_user)
        sent = _parsed(http.sent[0])
        assert "Rewritten in Gmail." in sent.get_body(("plain",)).get_content()
        markup = sent.get_body(("html",)).get_content()
        assert "<b>Rewritten</b>" in markup and "/unsubscribe/" in markup
        assert [a.get_filename() for a in sent.iter_attachments()] == ["plan.pdf"]

    def _replace(self, http, mime):
        mime["To"], mime["From"], mime["Subject"] = (
            _parsed(base64.urlsafe_b64decode(http.raw))[h] for h in ("To", "From", "Subject"))
        http.raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()

    def test_html_that_shows_the_link_as_plain_text_gets_one_to_press(
            self, db_session, row, http, test_user):
        """What some mail apps save: our footer's address, not made into a link."""
        text = _parsed(base64.urlsafe_b64decode(http.raw)).get_content()
        self._edit(http, html="<div>" + text.strip().replace("\n", "<br>") + "</div>")
        meeting_followup.send_followup(db_session, row, user=test_user)
        sent = _parsed(http.sent[0])
        url = sent["List-Unsubscribe"].strip("<>")
        markup = sent.get_body(("html",)).get_content()
        assert f'<a href="{url}">{url}</a>' in markup
        assert markup.count(f">{url}<") == 1            # made a link, not added twice

    @pytest.mark.parametrize("attached", [False, True])
    def test_a_draft_with_html_only_gets_a_text_part(self, db_session, row, http, test_user,
                                                     attached):
        from email.message import EmailMessage

        mime = EmailMessage()
        mime.set_content("<html><body><h1>Plan</h1><p>As <b>agreed</b>.</p></BODY></html>",
                         subtype="html")
        if attached:
            mime.add_attachment(b"%PDF-1", maintype="application", subtype="pdf",
                                filename="plan.pdf")
        self._replace(http, mime)
        meeting_followup.send_followup(db_session, row, user=test_user)
        sent = _parsed(http.sent[0])
        url = sent["List-Unsubscribe"].strip("<>")
        text = sent.get_body(("plain",)).get_content()
        assert "Plan" in text and "As agreed." in text and "<" not in text.replace(url, "")
        assert text.count(url) == 1
        markup = sent.get_body(("html",)).get_content()
        assert markup.index(f'<a href="{url}">') < markup.lower().index("</body>")
        kinds = [p.get_content_type() for p in sent.walk()]
        assert kinds.index("text/plain") < kinds.index("text/html")     # RFC 2046: best last
        assert [a.get_filename() for a in sent.iter_attachments()] == (
            ["plan.pdf"] if attached else [])

    def test_a_link_hidden_in_the_draft_is_not_the_link(self, db_session, row, http, test_user):
        text = _parsed(base64.urlsafe_b64decode(http.raw)).get_content()
        url = next(iter(gate._links_in(text)))
        self._edit(http, html=f'<p>Hi</p><a href="{url}" style="display:none">Unsubscribe</a>')
        meeting_followup.send_followup(db_session, row, user=test_user)
        markup = _parsed(http.sent[0]).get_body(("html",)).get_content()
        assert markup.count("/unsubscribe/") > 1 and "display:none" in markup

    def test_an_email_attached_to_the_draft_is_not_rewritten(self, db_session, row, http,
                                                             test_user):
        from email.message import EmailMessage

        inner = EmailMessage()
        inner["Subject"] = "Earlier"
        inner.set_content("Their words.")
        draft = _parsed(base64.urlsafe_b64decode(http.raw))
        draft.add_attachment(inner)
        http.raw = base64.urlsafe_b64encode(draft.as_bytes()).decode()
        meeting_followup.send_followup(db_session, row, user=test_user)
        nested, = _parsed(http.sent[0]).iter_attachments()
        assert nested.get_content().get_content().strip() == "Their words."

    def test_an_outage_refuses_it_and_send_works_again_later(self, db_session, row, http,
                                                             test_user, monkeypatch):
        Live(monkeypatch, (503, b""), (503, b""), YES)
        with pytest.raises(meeting_followup.FollowupNotSendable, match="not sent: .*not working"):
            meeting_followup.send_followup(db_session, row, user=test_user)
        assert http.sent == [] and row.draft_status == "draft_saved" and row.sent_at is None
        meeting_followup.send_followup(db_session, row, user=test_user)
        assert row.draft_status == "sent" and row.draft_error is None
        assert _parsed(http.sent[0]).get_content().count("/unsubscribe/") == 1

    def test_a_draft_readdressed_to_someone_else_is_refused(self, db_session, row, http,
                                                            test_user):
        """Its link would unsubscribe the wrong person."""
        self._edit(http, to="kim@example.com")
        with pytest.raises(meeting_followup.FollowupNotSendable, match="addressed"):
            meeting_followup.send_followup(db_session, row, user=test_user)
        assert http.sent == []


# --------------------------------------------------------------------------
# Structure: a new way to send must come through here
# --------------------------------------------------------------------------

#: Every function in app/ that hands an email to a provider.
#: True = a commercial email, so the function must check the bytes itself.
TRANSMITS = {
    ("app/services/smtp_channel.py", "send"): True,
    ("app/integrations/gmail.py", "send"): True,
    ("app/integrations/microsoft365.py", "send"): True,
    # users.drafts.send: carries no bytes, so its one caller checks them.
    ("app/integrations/gmail.py", "send_draft"): False,
    # The mailbox test: between two mailboxes of ONE owner, enforced by both
    # functions (tests/test_mailbox_round_trip.py TestWhoseMailboxes).
    ("app/services/smtp_channel.py", "send_to_own_gmail"): False,
    ("app/integrations/gmail.py", "reply_to_own_mailbox"): False,
    # Vectorae's own mail to its account holders, never to a lead.
    ("app/services/email_sender.py", "_send_smtp"): False,
}

#: Modules that use that system mail gateway. None writes to a lead for a
#: campaign: codes, security, billing, notices to the account owner, booking
#: confirmations, and account_mail's product mail (which has its own opt-out).
SYSTEM_MAIL = {
    "app/services/autopilot.py", "app/services/billing.py",
    "app/services/billing_notifications.py", "app/services/call_sheet.py",
    "app/services/daily_send_approval.py", "app/services/email_verification.py",
    "app/services/feedback_email.py",
    "app/services/mailbox_plan.py",
    # To the account's owner only: a connected mailbox cannot be read, how to repair it.
    "app/services/mailbox_unreadable.py",
    "app/services/onboarding_email.py",
    "app/services/password_reset.py", "app/services/pilot_mode.py",
    "app/services/product_updates.py", "app/services/run_notice.py",
    "app/services/signup_watch.py", "app/services/spend_guard.py",
    "app/services/standing_enrollment.py", "app/services/two_step.py",
    "app/services/workspaces.py", "app/workers/calendar_tasks.py",
    "app/workers/run_report_tasks.py",
}

_PROVIDER_PATHS = ("/messages/send", "/drafts/send", "/sendmail", "/v3/mail/send")


def _functions():
    """(path, innermost function name, its AST) over all of app/."""
    for file in sorted(APP.rglob("*.py")):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        path = "app/" + file.relative_to(APP).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield path, node.name, node


def _calls(node):
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            yield child, getattr(child.func, "attr", None) or getattr(child.func, "id", None)


def _transmits(node) -> bool:
    for call, name in _calls(node):
        if name in ("send_message", "sendmail") and isinstance(call.func, ast.Attribute):
            return True
        if any(isinstance(arg, ast.Constant) and isinstance(arg.value, str)
               and arg.value.lower().endswith(_PROVIDER_PATHS) for arg in call.args):
            return True
    return False


def _modules_with(predicate) -> set[str]:
    return {"app/" + file.relative_to(APP).as_posix() for file in APP.rglob("*.py")
            if any(predicate(node) for node in ast.walk(
                ast.parse(file.read_text(encoding="utf-8"))))}


class TestNoWayRound:
    def test_no_other_module_can_reach_a_mail_server(self):
        """The function scan below reads call arguments; this catches a path
        kept in a constant, an f-string, or a new SMTP client."""
        def _path(node):
            return (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and " " not in node.value.strip() and "\n" not in node.value
                    and node.value.lower().endswith(_PROVIDER_PATHS))

        def _smtplib(node):
            return (isinstance(node, ast.Import) and any(a.name in ("smtplib", "aiosmtplib")
                                                         for a in node.names)
                    or isinstance(node, ast.ImportFrom) and node.module in ("smtplib",
                                                                            "aiosmtplib"))

        assert _modules_with(_path) == {"app/integrations/gmail.py",
                                        "app/integrations/microsoft365.py"}
        assert _modules_with(_smtplib) == {"app/services/smtp_channel.py",
                                           "app/services/email_sender.py"}
        assert _modules_with(lambda n: getattr(n, "attr", None) == "resend_api_url") == {
            "app/services/email_sender.py"}

    def test_every_function_that_transmits_an_email_is_known(self):
        found = {(path, name) for path, name, node in _functions() if _transmits(node)}
        # WhatsApp's Graph path ends in /messages, SMS and push have their own.
        assert found == set(TRANSMITS), (
            "a function that sends email was added or removed. A commercial one must "
            "call unsubscribe_gate.check_wire on its final bytes")

    def test_every_commercial_one_checks_its_bytes_before_transmitting(self):
        for path, name, node in _functions():
            if not TRANSMITS.get((path, name)):
                continue
            order = [n for _c, n in sorted(_calls(node), key=lambda c: c[0].lineno)
                     if n in ("check_wire", "send_message", "call")]
            assert order[0] == "check_wire", f"{path} {name} transmits before it checks"

    def test_channel_send_is_called_only_where_the_clearance_is_set(self):
        """An outbound with no clearance is refused (TestNotCleared), so a new
        caller must arm its email first. call_gate places phone calls."""
        callers = {(path, name) for path, name, node in _functions()
                   for call, called in _calls(node)
                   if called == "send" and isinstance(call.func, ast.Attribute)
                   and getattr(call.func.value, "id", "") == "channel"}
        assert {c for c in callers if not c[0].startswith("app/api/debug")} == {
            ("app/workers/outreach_tasks.py", "send_message_impl"),
            ("app/services/call_gate.py", "place")}

    def test_the_send_task_arms_after_the_last_edit_and_before_the_channel(self):
        node = next(n for p, name, n in _functions()
                    if p == "app/workers/outreach_tasks.py" and name == "send_message_impl")
        lines = {}
        for call, name in _calls(node):
            lines.setdefault(name, []).append(call.lineno)
        assert lines["_open_unsubscribe_link"][0] < lines["_render_email_outbound"][0]
        arm = lines["_arm_unsubscribe_check"]
        assert len(arm) == 1
        assert max(lines["gate"] + lines["sign"] + lines["send_copy_block"]) < arm[0]
        assert arm[0] < lines["confirm_send_claim"][0] < lines["send"][-1]

    def test_the_draft_is_finished_and_checked_before_it_is_sent(self):
        callers = {(p, name) for p, name, node in _functions()
                   for _c, called in _calls(node) if called == "send_draft"}
        assert callers == {("app/services/meeting_followup.py", "send_followup")}
        bodies = {name: node for p, name, node in _functions()
                  if p == "app/services/meeting_followup.py"}
        order = [n for c, n in sorted(_calls(bodies["send_followup"]),
                                      key=lambda c: c[0].lineno)
                 if n in ("_finish_draft", "send_draft")]
        assert order == ["_finish_draft", "send_draft"]
        order = [n for c, n in sorted(_calls(bodies["_finish_draft"]),
                                      key=lambda c: c[0].lineno)
                 if n in ("check_bytes", "replace_draft")]
        assert order == ["check_bytes", "replace_draft"]

    def test_the_system_mail_gateway_has_no_new_user(self):
        assert _modules_with(lambda n: "send_email" in (
            getattr(n, "attr", None), getattr(n, "id", None))) == SYSTEM_MAIL, (
            "a module started or stopped using send_email. It adds no unsubscribe link and "
            "is not checked, so it must never carry campaign mail to a lead")
