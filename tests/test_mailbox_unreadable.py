"""An owner is told, once, that a connected mailbox cannot be read
(docs/features/reply-and-bounce-reading.md).

Found live: three Gmail connections refused by Google and two IMAP logins
rejected, each recorded in a column and a log line, while replies and stop
requests in those mailboxes were missed and nobody knew.

Driven through the real polls. Offline and deterministic (R-G6, R-S6).
"""

from __future__ import annotations

import httpx
import pytest
import structlog
from celery.exceptions import SoftTimeLimitExceeded

from app.core import redis_client
from app.db import models as m
from app.integrations import gmail
from app.integrations import microsoft365 as ms365
from app.services import mailbox_unreadable, ms365_inbox, smtp_inbox
from app.workers import outreach_tasks
from tests.test_microsoft365_inbox import READ, SEND, FakeGraph, _err
from tests.test_smtp_inbox import NOW, PASSWORD, FakeImap, mailbox  # noqa: F401


@pytest.fixture(autouse=True)
def nothing_remembered(monkeypatch):
    monkeypatch.setattr(mailbox_unreadable, "_local", {}, raising=False)


@pytest.fixture()
def notices(queued_jobs):
    return lambda: [(user, kw) for user, event, kw in queued_jobs.get("events", [])
                    if event == "deliverability_warning"]


def _refuse(reason):
    def connect(_account):
        raise smtp_inbox.ImapUnavailable(reason)
    return connect


def _smtp(db, account, connect):
    return smtp_inbox.poll_account(db, account, now=NOW, connect_fn=connect)


def _google(status):
    """GmailChannel's token refresh answered by Google's token endpoint."""
    request = httpx.Request("POST", gmail.GOOGLE_TOKEN_ENDPOINT)
    return httpx.HTTPStatusError(
        "refused", request=request,
        response=httpx.Response(status, json={"error": "invalid_grant"}, request=request))


class _Gmail:
    def __init__(self, error=None):
        self.error = error

    def fetch_replies(self, since=None):
        if self.error:
            raise self.error
        return []


class TestASmtpMailbox:
    def test_the_owner_is_told_once_and_again_only_after_it_worked(
            self, db_session, mailbox, notices):
        refused = _refuse(smtp_inbox.ERROR_LOGIN)
        for _ in range(5):
            assert _smtp(db_session, mailbox, refused) == 0
        (user_id, notice), = notices()
        assert str(user_id) == str(mailbox.user_id)

        _smtp(db_session, mailbox, lambda _a: FakeImap({}))
        assert mailbox.imap_last_error is None and len(notices()) == 1
        _smtp(db_session, mailbox, refused)
        assert len(notices()) == 2

    def test_it_says_what_is_missed_and_how_to_repair_it(self, db_session, mailbox, notices):
        _smtp(db_session, mailbox, _refuse(smtp_inbox.ERROR_LOGIN))
        (_, notice), = notices()
        said = notice["body"]
        assert mailbox.email_address in said
        assert "Replies and stop requests" in said and "missed" in said
        assert "Re-enter password" in said and "IMAP" in said
        assert len(said) <= 900, "event_bus cuts a push there, and the remedy comes last"
        assert notice["deep_link"] == "/settings?tab=integrations"
        assert notice["webhook_payload"] is None, "an address must not leave to a webhook"

    def test_a_microsoft_mailbox_is_sent_to_the_button_that_works(self, db_session, mailbox,
                                                                  notices):
        """Microsoft refuses every password for IMAP: a new one changes nothing."""
        mailbox.smtp_host = "smtp.office365.com"
        db_session.commit()
        _smtp(db_session, mailbox, _refuse(smtp_inbox.ERROR_LOGIN))
        (_, notice), = notices()
        assert "under Microsoft 365" in notice["body"] and "password" in notice["body"]
        assert "Re-enter" not in notice["body"]

    def test_a_server_that_does_not_answer_is_given_time(self, db_session, mailbox, notices):
        down = _refuse(smtp_inbox.ERROR_CONNECT)
        _smtp(db_session, mailbox, down)
        _smtp(db_session, mailbox, down)
        assert notices() == []
        _smtp(db_session, mailbox, lambda _a: FakeImap({}))     # it answered again
        _smtp(db_session, mailbox, down)
        _smtp(db_session, mailbox, down)
        assert notices() == []
        _smtp(db_session, mailbox, down)
        assert len(notices()) == 1

    @pytest.mark.parametrize("error,reason", [
        (smtp_inbox.imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials"),
         smtp_inbox.ERROR_LOGIN),
        (smtp_inbox.imaplib.IMAP4.error("[UNAVAILABLE] Temporary failure"),
         smtp_inbox.ERROR_CONNECT),
        (smtp_inbox.imaplib.IMAP4.abort("socket error: EOF"), smtp_inbox.ERROR_CONNECT),
        (TimeoutError("timed out"), smtp_inbox.ERROR_CONNECT)])
    def test_a_dropped_line_is_not_called_a_refused_password(self, mailbox, monkeypatch,
                                                             error, reason):
        server = FakeImap({})

        def login(_user, _password):
            raise error

        server.login = login
        monkeypatch.setattr(smtp_inbox.imaplib, "IMAP4_SSL", lambda *a, **k: server)
        with pytest.raises(smtp_inbox.ImapUnavailable) as refused:
            smtp_inbox.login(mailbox)
        assert refused.value.reason == reason

    def test_two_mailboxes_are_two_notices(self, db_session, mailbox, notices):
        from app.db import models as m

        other = m.CustomSmtpAccount(
            user_id=mailbox.user_id, email_address="second@mail.example.com",
            smtp_host="smtp.example.com", smtp_port=587, smtp_username="second@mail.example.com",
            smtp_password_ciphertext=mailbox.smtp_password_ciphertext, daily_limit=25,
            is_active=True)
        db_session.add(other)
        db_session.commit()
        for account in (mailbox, other, mailbox, other):
            _smtp(db_session, account, _refuse(smtp_inbox.ERROR_LOGIN))
        assert len(notices()) == 2

    def test_a_notice_nobody_received_is_tried_again(self, db_session, mailbox, monkeypatch,
                                                     notices):
        from app.workers import notification_tasks

        def broken(*_a, **_k):
            raise RuntimeError("broker down")

        with monkeypatch.context() as down:
            down.setattr(notification_tasks, "enqueue_event", broken)
            _smtp(db_session, mailbox, _refuse(smtp_inbox.ERROR_LOGIN))
        assert notices() == []
        _smtp(db_session, mailbox, _refuse(smtp_inbox.ERROR_LOGIN))
        _smtp(db_session, mailbox, _refuse(smtp_inbox.ERROR_LOGIN))
        assert len(notices()) == 1

    def test_without_redis_it_is_still_told_once(self, db_session, mailbox, monkeypatch,
                                                 notices):
        def gone():
            raise ConnectionError("no redis")

        monkeypatch.setattr(redis_client, "get_sync_redis", gone)
        for _ in range(3):
            _smtp(db_session, mailbox, _refuse(smtp_inbox.ERROR_LOGIN))
        assert len(notices()) == 1


class TestAGmailMailbox:
    def _poll(self, db, account, error=None):
        return outreach_tasks.poll_account_replies_impl(db, account, channel=_Gmail(error),
                                                        now=NOW)

    @pytest.mark.parametrize("error", [_google(400), _google(401), ValueError("cannot decrypt"),
                                       KeyError("refresh_token")], ids=repr)
    def test_a_refused_sign_in_is_told_once(self, db_session, gmail_account, notices, error):
        for _ in range(3):
            assert self._poll(db_session, gmail_account, error) == 0
        (_, notice), = notices()
        assert "press Reconnect next to Gmail" in notice["body"]
        assert "Replies and stop requests" in notice["body"]
        assert gmail_account.last_poll_at is None, "the unread window stays open"
        self._poll(db_session, gmail_account)
        self._poll(db_session, gmail_account, error)
        assert len(notices()) == 2

    def test_google_being_down_is_not_a_refused_sign_in(self, db_session, gmail_account,
                                                        notices):
        for expected in (0, 0, 1, 1):
            self._poll(db_session, gmail_account, _google(503))
            assert len(notices()) == expected


class TestAMicrosoftMailbox:
    def _poll(self, db, account, graph):
        return ms365_inbox.poll_account(db, account, now=NOW, channel=graph)

    @pytest.fixture()
    def account(self, db_session, microsoft365_account):
        microsoft365_account.scopes = f"{SEND} {READ}"
        db_session.commit()
        return microsoft365_account

    @pytest.mark.parametrize("error,reason", [
        (_err(401), ms365_inbox.ERROR_TOKEN), (_google(400), ms365_inbox.ERROR_TOKEN),
        (_err(403), ms365_inbox.ERROR_NO_CONSENT)], ids=repr)
    def test_a_refused_sign_in_is_told_once(self, db_session, account, notices, error, reason):
        for _ in range(3):
            self._poll(db_session, account, FakeGraph([], list_errors={"inbox": error}))
        assert account.read_last_error == reason
        (_, notice), = notices()
        assert "press Reconnect next to Microsoft 365" in notice["body"]
        self._poll(db_session, account, FakeGraph([]))
        self._poll(db_session, account, FakeGraph([], list_errors={"inbox": error}))
        assert len(notices()) == 2

    def test_one_that_sends_but_may_never_be_read_is_told(
            self, db_session, microsoft365_account, notices, monkeypatch):
        """`pollable` leaves it out, so no poll ever fails and nobody was told."""
        microsoft365_account.scopes = SEND
        db_session.commit()
        monkeypatch.setattr(outreach_tasks, "SessionLocal", lambda: db_session)
        monkeypatch.setattr(db_session, "close", lambda: None, raising=False)
        monkeypatch.setattr(smtp_inbox, "pollable", lambda _session: [])
        assert ms365_inbox.pollable(db_session) == []
        outreach_tasks.poll_replies()
        outreach_tasks.poll_replies()
        (_, notice), = notices()
        assert "permission to read mail" in notice["body"]


class TestTheWholePoll:
    @pytest.fixture()
    def run(self, db_session, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "SessionLocal", lambda: db_session)
        monkeypatch.setattr(db_session, "close", lambda: None, raising=False)
        return outreach_tasks.poll_replies

    def test_a_broken_mailbox_does_not_stop_the_next_one(
            self, db_session, gmail_account, mailbox, run, monkeypatch):
        """The Gmail branch did not roll back: one failed statement and every
        mailbox after it failed too."""
        def poisons(session, _account, **_kw):
            session.add(outreach_tasks.InboundReply(from_address=None, body=None))
            session.flush()

        seen = []
        monkeypatch.setattr(outreach_tasks, "poll_account_replies_impl", poisons)
        monkeypatch.setattr(smtp_inbox, "poll_account",
                            lambda s, a, **k: seen.append(a.email_address) or 1)
        assert run() == 1
        assert seen == ["sender@mail.example.com"]

    def test_running_out_of_time_leaves_the_rest_first_in_line(
            self, db_session, gmail_account, mailbox, run, monkeypatch):
        """The real IMAP poll meets the task's time limit while connecting. The
        mailbox it did not reach is read by the next run, before that one."""
        gmail_account.last_poll_at = NOW
        db_session.commit()

        def out_of_time(*_a, **_k):
            raise SoftTimeLimitExceeded()

        seen = []
        monkeypatch.setattr(smtp_inbox.imaplib, "IMAP4_SSL", out_of_time)
        monkeypatch.setattr(outreach_tasks, "poll_account_replies_impl",
                            lambda s, a, **k: seen.append("gmail") or 1)
        assert run() == 0 and seen == []
        assert mailbox.imap_last_error is None, "the task was late, not the server"
        assert run() == 1 and seen == ["gmail"]

    def test_a_gmail_mailbox_that_never_ends_leaves_time_for_the_others(
            self, db_session, gmail_account, mailbox, run, monkeypatch):
        """It keeps its place at the front, so it must not use the whole task."""
        clock = iter(range(0, 10_000, 40))
        monkeypatch.setattr("time.monotonic", lambda: next(clock))
        fetched, seen = [], []

        class Endless(_Gmail):
            def iter_replies(self, since=None):
                for number in range(200):
                    fetched.append(number)
                    yield gmail.UnreadMessage(f"m{number}", "ReadTimeout")

        monkeypatch.setattr(outreach_tasks, "_get_channel", lambda *_a: Endless())
        monkeypatch.setattr(smtp_inbox, "poll_account",
                            lambda s, a, **k: seen.append("smtp") or 1)
        assert run() == 1 and seen == ["smtp"]
        assert len(fetched) < 10
        assert gmail_account.last_poll_at is None, "what was not reached is read next time"

    def test_a_failure_is_logged_without_what_the_database_quotes(
            self, db_session, mailbox, run, monkeypatch, caplog):
        def refused(_session, _account, **_kw):
            raise RuntimeError("duplicate key (linkedin_profile)=(jane-roe-00) token gAAAAAB")

        monkeypatch.setattr(smtp_inbox, "poll_account", refused)
        with caplog.at_level("DEBUG"):
            run()
        assert "RuntimeError" in caplog.text and str(mailbox.id) in caplog.text
        assert "jane-roe-00" not in caplog.text and "gAAAAAB" not in caplog.text


class TestNothingPrivateIsLogged:
    def test_no_address_token_or_server_text(self, db_session, mailbox, gmail_account,
                                             microsoft365_account, caplog, notices):
        """Both logging systems: a structlog event never reaches caplog (M-108)."""
        microsoft365_account.scopes = f"{SEND} {READ}"
        db_session.commit()
        with caplog.at_level("DEBUG"), structlog.testing.capture_logs() as events:
            _smtp(db_session, mailbox, _refuse(smtp_inbox.ERROR_LOGIN))
            outreach_tasks.poll_account_replies_impl(
                db_session, gmail_account, channel=_Gmail(_google(400)), now=NOW)
            ms365_inbox.poll_account(db_session, microsoft365_account, now=NOW, channel=FakeGraph(
                [], list_errors={"inbox": _err(401)}))
        assert len(notices()) == 3
        written = caplog.text + repr(events)
        assert str(mailbox.id) in written, "the id is what an operator looks it up by"
        for secret in (mailbox.email_address, gmail_account.email_address,
                       microsoft365_account.email_address, PASSWORD, "invalid_grant",
                       gmail_account.token_ciphertext):
            assert secret not in written
        assert ms365.can_read(microsoft365_account)


# --------------------------------------------------------------------------
# By email too: an owner with no app and no Slack heard nothing
# --------------------------------------------------------------------------


@pytest.fixture()
def mail(monkeypatch):
    """Every service mail handed over. `mail.down` makes the next ones fail."""
    from app.services import email_sender

    class Mail(list):
        down = False

    sent = Mail()

    def send_email(**kw):
        if sent.down:
            raise email_sender.EmailSendError("refused owner@example.com")
        sent.append(kw)
        return "id"

    monkeypatch.setattr(email_sender, "send_email", send_email)
    return sent


@pytest.fixture()
def owned(db_session, mailbox):  # noqa: F811
    owner = db_session.get(m.User, mailbox.user_id)
    owner.email_verified = True
    db_session.commit()
    return owner


def test_the_owner_is_mailed_once_with_the_same_words(db_session, mailbox, owned, mail,  # noqa: F811
                                                      notices):
    for _ in range(3):
        _smtp(db_session, mailbox, _refuse(smtp_inbox.ERROR_LOGIN))
    message, = mail
    assert message["to"] == owned.email
    (_user, notice), = notices()
    for part in ("Replies and stop requests", "IMAP is switched on", mailbox.email_address):
        assert part in message["text"] and part in message["html"]
        assert part in notice["body"]
    assert "/settings?tab=integrations" in message["text"]


def test_a_later_outage_is_mailed_again(db_session, mailbox, owned, mail):  # noqa: F811
    _smtp(db_session, mailbox, _refuse(smtp_inbox.ERROR_LOGIN))
    _smtp(db_session, mailbox, lambda _account: FakeImap([]))
    _smtp(db_session, mailbox, _refuse(smtp_inbox.ERROR_LOGIN))
    assert len(mail) == 2


def test_a_mail_that_fails_is_tried_again_and_the_app_is_not_told_twice(
        db_session, mailbox, owned, mail, notices, caplog):  # noqa: F811
    mail.down = True
    with caplog.at_level("INFO"), structlog.testing.capture_logs() as logs:
        _smtp(db_session, mailbox, _refuse(smtp_inbox.ERROR_LOGIN))
    assert owned.email not in caplog.text + str(logs)
    assert len(notices()) == 1 and not mail
    mail.down = False
    _smtp(db_session, mailbox, _refuse(smtp_inbox.ERROR_LOGIN))
    _smtp(db_session, mailbox, _refuse(smtp_inbox.ERROR_LOGIN))
    assert len(mail) == 1 and len(notices()) == 1


@pytest.mark.parametrize("change", [{"email_verified": False}, {"is_suspended": True}])
def test_nobody_is_mailed_at_an_address_that_is_not_proven_or_is_suspended(
        db_session, mailbox, owned, mail, notices, change):  # noqa: F811
    for key, value in change.items():
        setattr(owned, key, value)
    db_session.commit()
    for _ in range(2):
        _smtp(db_session, mailbox, _refuse(smtp_inbox.ERROR_LOGIN))
    assert not mail and len(notices()) == 1
