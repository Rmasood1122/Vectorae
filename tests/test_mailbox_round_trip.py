"""The full mailbox test: send, be read, answer (docs/features/mailbox-round-trip-test.md).

A login test passed mailboxes whose replies nobody could read. Offline (R-G6):
only the three network edges are fakes -- the SMTP client, the IMAP connection
and Gmail's HTTP API -- so the code between them is the real one.
"""

from __future__ import annotations

import base64
import email
import imaplib
import json
import smtplib
import uuid
from email.message import EmailMessage

import httpx
import pytest

from app.core.crypto import encrypt
from app.db import models as m
from app.integrations import gmail as gmail_api
from app.services import crypto, mailbox_round_trip as rt, smtp_inbox
from app.services.smtp_channel import SmtpChannel, SmtpChannelError

BOX, GMAIL = "sender@example.com", "owner@example.org"
PASSWORD = "not-a-real-secret"


class World:
    """Two mailboxes and the wires between them. Each `*_holds` keeps mail back."""

    def __init__(self):
        self.smtp_sent: list[EmailMessage] = []
        self.gmail_sent: list[EmailMessage] = []
        self.gmail_payloads: list[dict] = []
        self.gmail_holds = self.imap_holds = False
        self.labels = ["INBOX"]
        self.smtp_error: Exception | None = None
        self.imap_error: str | None = None
        self.gmail_status = {}          # path suffix -> status
        self.queries: list[str] = []
        self.fetched: list[tuple] = []

    # --- SMTP ---
    def smtp(self, *_a, **_k):
        world = self

        class Conn:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def starttls(self, **_k): pass
            def login(self, *_a): pass
            def send_message(self, msg):
                if world.smtp_error:
                    raise world.smtp_error
                world.smtp_sent.append(msg)
        return Conn()

    # --- IMAP ---
    def imap(self, _account):
        if self.imap_error:
            raise smtp_inbox.ImapUnavailable(self.imap_error)
        world = self

        class Conn:
            def uid(self, command, *args):
                mails = [] if world.imap_holds else world.gmail_sent
                if command == "SEARCH":
                    assert args[1:3] == ("HEADER", "SUBJECT")
                    return "OK", [" ".join(str(i + 1) for i, x in enumerate(mails)
                                           if args[3] in x["Subject"]).encode()]
                world.fetched.append(args)
                return "OK", [(b"x", mails[int(args[0]) - 1].as_bytes()), b")"]
            def close(self): pass
            def logout(self): pass
        return Conn()

    # --- Gmail ---
    def gmail(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        for suffix, status in self.gmail_status.items():
            if path.endswith(suffix):
                return httpx.Response(status, json={"error": {"message": "no"}})
        if path.endswith("/messages/send"):
            payload = json.loads(request.content)
            self.gmail_payloads.append(payload)
            self.gmail_sent.append(email.message_from_bytes(
                base64.urlsafe_b64decode(payload["raw"])))
            return httpx.Response(200, json={"id": "sent-1"})
        if path.endswith("/messages"):
            self.queries.append(request.url.params["q"])
            assert request.url.params["includeSpamTrash"] == "true"
            stubs = [] if self.gmail_holds else [
                {"id": str(i)} for i in range(len(self.smtp_sent))]
            return httpx.Response(200, json={"messages": stubs})
        mail = self.smtp_sent[int(path.rsplit("/", 1)[-1])]
        return httpx.Response(200, json={
            "threadId": "thread-9", "labelIds": self.labels,
            "payload": {"headers": [{"name": k, "value": v} for k, v in mail.items()]}})


@pytest.fixture()
def world(monkeypatch):
    w = World()
    monkeypatch.setattr(smtplib, "SMTP", w.smtp)
    monkeypatch.setattr(smtplib, "SMTP_SSL", w.smtp)
    monkeypatch.setattr(smtp_inbox, "connect", w.imap)
    monkeypatch.setattr(gmail_api, "_gmail_http", lambda: httpx.Client(
        base_url=gmail_api.GMAIL_API_BASE, transport=httpx.MockTransport(w.gmail)))
    monkeypatch.setattr(gmail_api, "get_valid_access_token", lambda *a, **k: "token")
    return w


def _mailbox(db, user, **kwargs):
    row = m.CustomSmtpAccount(**{**dict(
        user_id=user.id, email_address=BOX, display_name="Sam", smtp_host="smtp.example.com",
        smtp_port=587, smtp_username=BOX, smtp_password_ciphertext=encrypt(PASSWORD),
        use_tls=True, daily_limit=5, is_active=True), **kwargs})
    db.add(row)
    db.commit()
    return row


def _gmail(db, user, address=GMAIL):
    row = m.GmailAccount(user_id=user.id, email_address=address,
                         token_ciphertext=crypto.encrypt_json({"refresh_token": "x"}))
    db.add(row)
    db.commit()
    return row


@pytest.fixture()
def box(db_session, test_user):
    return _mailbox(db_session, test_user)


@pytest.fixture()
def gmail(db_session, test_user):
    return _gmail(db_session, test_user)


def _start(client, box):
    resp = client.post(f"/smtp-accounts/{box.id}/round-trip")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _step(client, box, run):
    return client.post(f"/smtp-accounts/{box.id}/round-trip/{run['run_id']}").json()


class TestTheConversation:
    def test_it_passes_only_after_send_read_and_answer(self, client, db_session, box, gmail,
                                                       world):
        run = _start(client, box)
        assert run["status"] == "running" and len(world.smtp_sent) == 1
        assert not world.gmail_sent

        assert _step(client, box, run)["status"] == "running"
        assert len(world.gmail_sent) == 1 and len(world.smtp_sent) == 1

        done = _step(client, box, run)
        assert done["status"] == "passed" and done["warning"] is None
        assert len(world.smtp_sent) == 2 and len(world.gmail_sent) == 1

        first, answer = world.smtp_sent
        reply = world.gmail_sent[0]
        assert first["To"] == answer["To"] == GMAIL and reply["To"] == BOX
        assert reply["In-Reply-To"] == first["Message-ID"]
        assert world.gmail_payloads[0]["threadId"] == "thread-9"
        assert answer["Subject"].startswith("Re: ")

    def test_it_does_not_count_as_outreach_or_change_the_mailbox(self, client, db_session, box,
                                                                 gmail, world):
        run = _start(client, box)
        _step(client, box, run)
        _step(client, box, run)
        db_session.refresh(box)
        assert db_session.query(m.Message).count() == 0
        assert box.is_active and box.imap_last_uid is None

    def test_nothing_is_sent_while_an_email_is_on_its_way(self, client, box, gmail, world):
        world.gmail_holds = world.imap_holds = True
        run = _start(client, box)
        for _ in range(3):
            assert _step(client, box, run)["status"] == "running"
        assert (len(world.smtp_sent), len(world.gmail_sent)) == (1, 0)
        world.gmail_holds = False
        for _ in range(3):
            assert _step(client, box, run)["status"] == "running"
        assert (len(world.smtp_sent), len(world.gmail_sent)) == (1, 1)

    def test_only_the_test_email_is_searched_for(self, client, box, gmail, world):
        run = _start(client, box)
        _step(client, box, run)
        token = world.smtp_sent[0]["Subject"].split()[-1]
        assert world.queries == [f"from:{BOX} subject:{token}"]

    def test_a_finished_test_cannot_go_on(self, client, box, gmail, world):
        run = _start(client, box)
        _step(client, box, run)
        _step(client, box, run)
        resp = client.post(f"/smtp-accounts/{box.id}/round-trip/{run['run_id']}")
        assert resp.status_code == 404
        assert resp.json()["detail"]["error"] == "mailbox_test_not_found"
        assert len(world.smtp_sent) == 2

    def test_a_paused_mailbox_can_be_tested_and_stays_paused(self, client, db_session,
                                                             test_user, gmail, world):
        box = _mailbox(db_session, test_user, is_active=False)
        run = _start(client, box)
        _step(client, box, run)
        assert _step(client, box, run)["status"] == "passed"
        db_session.refresh(box)
        assert box.is_active is False

    def test_spam_is_a_warning(self, client, box, gmail, world):
        world.labels = ["SPAM"]
        run = _start(client, box)
        assert "Spam" in _step(client, box, run)["warning"]
        done = _step(client, box, run)
        assert done["status"] == "passed" and "Spam" in done["warning"]


class TestWhatFails:
    def test_a_mailbox_that_cannot_be_read_fails_and_sends_nothing(self, client, box, gmail,
                                                                   world):
        """The defect: the login test passed this mailbox."""
        world.imap_error = smtp_inbox.ERROR_LOGIN
        assert client.post(f"/smtp-accounts/{box.id}/test").json() == {"ok": True}
        run = _start(client, box)
        assert run["status"] == "failed" and run["run_id"] is None
        assert "cannot read replies" in run["message"]
        assert world.smtp_sent == []

    def test_a_refused_sending_login(self, client, box, gmail, world, monkeypatch):
        monkeypatch.setattr(SmtpChannel, "health_check", lambda self: False)
        run = _start(client, box)
        assert run["status"] == "failed" and "login for sending failed" in run["message"]

    def test_no_gmail(self, client, box, world):
        run = _start(client, box)
        assert run["status"] == "failed" and "none is connected" in run["message"]
        assert world.smtp_sent == []

    def test_the_same_gmail(self, client, db_session, test_user, box, world):
        _gmail(db_session, test_user, BOX.upper())
        assert "different Gmail" in _start(client, box)["message"]
        assert world.smtp_sent == []

    def test_a_gmail_google_refuses(self, client, box, gmail, world, monkeypatch):
        def _refuse(*_a, **_k):
            req = httpx.Request("POST", "https://oauth2.googleapis.com/token")
            raise httpx.HTTPStatusError("invalid_grant", request=req,
                                        response=httpx.Response(400, request=req))
        monkeypatch.setattr(gmail_api, "get_valid_access_token", _refuse)
        run = _start(client, box)
        assert run["status"] == "failed" and "Reconnect Gmail" in run["message"]
        assert world.smtp_sent == []

    def test_a_refused_send_shows_the_code_and_not_the_servers_text(self, client, box, gmail,
                                                                    world):
        world.smtp_error = smtplib.SMTPDataError(554, b"secret words from the server")
        run = _start(client, box)
        assert run["status"] == "failed" and "554" in run["message"]
        assert "secret words" not in run["message"]

    @pytest.mark.parametrize("held, words", [("gmail_holds", "did not reach owner@example.org"),
                                             ("imap_holds", "Look in its Spam folder")])
    def test_mail_that_never_arrives(self, client, box, gmail, world, monkeypatch, held, words):
        setattr(world, held, True)
        run = _start(client, box)
        _step(client, box, run)
        real = rt.time.time
        monkeypatch.setattr(rt.time, "time", lambda: real() + rt.ARRIVAL_SECONDS + 1)
        done = _step(client, box, run)
        assert done["status"] == "failed" and words in done["message"]

    def test_a_short_imap_outage_is_waited_out(self, client, box, gmail, world):
        run = _start(client, box)
        _step(client, box, run)
        world.imap_error = smtp_inbox.ERROR_CONNECT
        assert _step(client, box, run)["status"] == "running"
        world.imap_error = None
        assert _step(client, box, run)["status"] == "passed"

    def test_a_reply_gmail_did_not_confirm_is_never_sent_again(self, client, box, gmail, world):
        world.gmail_status["/messages/send"] = 503
        run = _start(client, box)
        assert _step(client, box, run)["status"] == "failed"
        world.gmail_status.clear()
        assert client.post(
            f"/smtp-accounts/{box.id}/round-trip/{run['run_id']}").status_code == 404
        assert world.gmail_sent == []

    def test_a_call_that_died_while_sending_ends_the_test(self, client, box, gmail, world,
                                                          isolated_rate_limiter):
        run = _start(client, box)
        key = rt._key(box.id)
        state = json.loads(isolated_rate_limiter.get(key))
        isolated_rate_limiter.set(key, json.dumps({**state, "stage": rt.REPLYING}))
        assert "interrupted" in _step(client, box, run)["message"]
        assert world.gmail_sent == []

    def test_a_second_call_at_the_same_moment_sends_nothing(self, client, box, gmail, world,
                                                            isolated_rate_limiter):
        run = _start(client, box)
        isolated_rate_limiter.set(rt._key(box.id, "lock"), "x")
        assert _step(client, box, run)["status"] == "running"
        assert world.gmail_sent == []

    def test_without_redis_nothing_is_sent(self, client, box, gmail, world, monkeypatch):
        def _down():
            raise ConnectionError
        monkeypatch.setattr("app.core.redis_client.get_sync_redis", _down)
        resp = client.post(f"/smtp-accounts/{box.id}/round-trip")
        assert resp.status_code == 503
        assert resp.json()["detail"]["error"] == "mailbox_test_unavailable"
        assert world.smtp_sent == []


class TestWhoseMailboxes:
    @pytest.fixture()
    def stranger(self, db_session):
        user = m.User(email="stranger@example.com", email_verified=True)
        db_session.add(user)
        db_session.commit()
        return user

    def test_another_accounts_mailbox_is_404(self, client, db_session, stranger, gmail, world):
        theirs = _mailbox(db_session, stranger)
        for path in ("round-trip", f"round-trip/{uuid.uuid4().hex}"):
            assert client.post(f"/smtp-accounts/{theirs.id}/{path}").status_code == 404
        assert world.smtp_sent == []

    def test_another_accounts_gmail_is_never_used(self, client, db_session, stranger, box,
                                                  world):
        _gmail(db_session, stranger)
        assert "none is connected" in _start(client, box)["message"]

    def test_a_removed_mailbox_is_409(self, client, db_session, box, gmail, world):
        assert client.delete(f"/smtp-accounts/{box.id}").status_code == 204
        assert client.post(f"/smtp-accounts/{box.id}/round-trip").status_code == 409

    def test_the_senders_refuse_a_recipient_of_another_owner(self, db_session, stranger, box,
                                                             gmail, world):
        """These two emails carry no unsubscribe link, so they must have no way
        to reach anyone but the owner (R-L1, R-L2)."""
        with pytest.raises(SmtpChannelError):
            SmtpChannel(box).send_to_own_gmail(_gmail(db_session, stranger, "x@example.net"),
                                               subject="s", body="b")
        with pytest.raises(ValueError):
            gmail_api.reply_to_own_mailbox(
                db_session, gmail, _mailbox(db_session, stranger), subject="s", body="b",
                thread_ref=None, reply_headers=None)
        assert world.smtp_sent == [] and world.gmail_sent == []


class TestFindTestReply:
    def _conn(self, *mails):
        w = World()
        for sender, subject, body in mails:
            msg = EmailMessage()
            msg["From"], msg["Subject"], msg["Message-ID"] = sender, subject, "<r@example.org>"
            msg.set_content(body)
            w.gmail_sent.append(msg)
        return w

    def test_a_mail_from_someone_else_is_not_opened(self):
        w = self._conn(("other@example.net", "Re: test vtest1", "vtest1"))
        assert smtp_inbox.find_test_reply(None, sender=GMAIL, token="vtest1",
                                          connect_fn=w.imap) is None
        assert [args[1] for args in w.fetched] == ["(BODY.PEEK[HEADER])"]

    def test_a_dropped_connection_is_unavailable(self):
        class Conn:
            def uid(self, *_a): raise imaplib.IMAP4.abort("gone")
            def close(self): pass
            def logout(self): pass
        with pytest.raises(smtp_inbox.ImapUnavailable):
            smtp_inbox.find_test_reply(None, sender=GMAIL, token="t",
                                       connect_fn=lambda _a: Conn())
