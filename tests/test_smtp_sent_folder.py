"""A copy of every message sent through a custom SMTP mailbox is filed in
that mailbox's own Sent folder (docs/features/smtp-sent-folder.md).

Offline: no network, no real IMAP server (R-G6). The fake below answers the
three commands this path uses -- LIST, APPEND, LOGOUT -- and records what it
was given, because the thing under test is WHICH folder and WHICH bytes.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from app.db.models import CustomSmtpAccount
from app.services import smtp_inbox, smtp_sent_folder
from app.services.smtp_inbox import ImapUnavailable

#: Captured at import, BEFORE conftest's `no_sent_copy_imap` stubs it per
#: test: this file is the one that tests the real filing, so it puts the real
#: function back. Module fixtures run after the session-level autouse one, so
#: this restore wins.
_REAL_FILE_SENT_COPY = smtp_sent_folder.file_sent_copy


@pytest.fixture(autouse=True)
def real_file_sent_copy(monkeypatch):
    monkeypatch.setattr(smtp_sent_folder, "file_sent_copy", _REAL_FILE_SENT_COPY)


OFFICE_LIST = [
    rb'(\HasNoChildren \Drafts) "/" "Drafts"',
    rb'(\HasNoChildren) "/" "INBOX"',
    rb'(\HasNoChildren \Sent) "/" "Sent Items"',
    rb'(\HasNoChildren \Junk) "/" "Junk Email"',
]
PRIVATEEMAIL_LIST = [
    rb'(\HasNoChildren) "." "INBOX"',
    rb'(\HasNoChildren) "." "INBOX.Sent"',
    rb'(\HasNoChildren) "." "INBOX.Trash"',
]


class FakeImap:
    """Enough IMAP to answer LIST and APPEND, and to record both."""

    def __init__(self, listing=None, *, list_status="OK", append_status="OK",
                 fail_folders=()):
        self._listing = OFFICE_LIST if listing is None else listing
        self._list_status = list_status
        self._append_status = append_status
        self._fail_folders = {f.strip('"') for f in fail_folders}
        self.appends: list[tuple[str, str, bytes]] = []
        self.list_calls = 0
        self.closed = False

    def list(self):  # noqa: A003 - the IMAP command's own name
        self.list_calls += 1
        return self._list_status, list(self._listing)

    def append(self, folder, flags, stamp, raw):
        self.appends.append((folder.strip('"'), flags, raw))
        if folder.strip('"') in self._fail_folders:
            return "NO", [b"append refused"]
        return self._append_status, [b"ok"]

    def close(self):
        self.closed = True

    def logout(self):
        self.closed = True


@pytest.fixture()
def account(db_session):
    row = CustomSmtpAccount(
        user_id=uuid.uuid4(),
        email_address="akash@example.com",
        smtp_host="mail.privateemail.com",
        smtp_port=587,
        smtp_username="akash@example.com",
        smtp_password_ciphertext="ciphertext",
        use_tls=True,
        daily_limit=25,
        is_active=True,
    )
    db_session.add(row)
    db_session.flush()
    return row


def _login(monkeypatch, conn):
    monkeypatch.setattr(smtp_inbox, "login", lambda account, timeout=None: conn)


# ---------------------------------------------------------------------------
# Folder discovery
# ---------------------------------------------------------------------------


class TestFolderChoice:
    def test_special_use_wins_over_every_name(self):
        """RFC 6154 is the server's own answer. A folder literally called
        "Sent" must NOT beat the one the server flagged \\Sent."""
        folders = [("Sent", set()), ("Archivio", {"\\sent"})]
        assert smtp_sent_folder.choose_folder(folders) == "Archivio"

    def test_office_365_names_its_folder_sent_items(self):
        folders = smtp_sent_folder.parse_folders(OFFICE_LIST)
        assert smtp_sent_folder.choose_folder(folders) == "Sent Items"

    def test_private_email_prefixes_with_inbox(self):
        """Private Email's folders sit under INBOX with a "." delimiter, so a
        bare "Sent" does not exist and "INBOX.Sent" does."""
        folders = smtp_sent_folder.parse_folders(PRIVATEEMAIL_LIST)
        assert smtp_sent_folder.choose_folder(folders) == "INBOX.Sent"

    def test_a_noselect_container_is_never_chosen(self):
        """APPEND to a \\Noselect folder fails: it holds folders, not mail."""
        folders = [("INBOX.Sent", {"\\noselect"}), ("Sent Messages", set())]
        assert smtp_sent_folder.choose_folder(folders) == "Sent Messages"

    def test_no_sent_folder_anywhere_is_none_not_a_guess(self):
        """Returning a name the server never listed would make APPEND create
        a folder on some servers."""
        folders = smtp_sent_folder.parse_folders(
            [rb'(\HasNoChildren) "/" "INBOX"'])
        assert smtp_sent_folder.choose_folder(folders) is None

    def test_an_unparseable_line_does_not_cost_the_copy(self):
        folders = smtp_sent_folder.parse_folders(
            [b"* BAD", None, rb'(\Sent) "/" "Sent"'])
        assert smtp_sent_folder.choose_folder(folders) == "Sent"


# ---------------------------------------------------------------------------
# Filing
# ---------------------------------------------------------------------------


class TestFileSentCopy:
    def test_the_message_is_appended_to_the_sent_folder(
            self, db_session, account, monkeypatch):
        conn = FakeImap()
        _login(monkeypatch, conn)

        folder = smtp_sent_folder.file_sent_copy(
            db_session, account, b"From: a@b\r\nSubject: hi\r\n\r\nbody")

        assert folder == "Sent Items"
        assert len(conn.appends) == 1
        assert conn.appends[0][0] == "Sent Items"
        assert account.sent_folder == "Sent Items"
        assert account.sent_copy_last_error is None

    def test_the_exact_sent_bytes_are_filed_unchanged(
            self, db_session, account, monkeypatch):
        """Not a rebuild: the copy must be what the recipient received, with
        the one-click unsubscribe headers it was sent with (R-L2)."""
        raw = (b"From: a@b\r\nTo: c@d\r\n"
               b"List-Unsubscribe: <https://x.test/u/tok>\r\n"
               b"List-Unsubscribe-Post: List-Unsubscribe=One-Click\r\n"
               b"\r\nbody")
        conn = FakeImap()
        _login(monkeypatch, conn)

        smtp_sent_folder.file_sent_copy(db_session, account, raw)

        assert conn.appends[0][2] == raw

    def test_the_copy_is_marked_read(self, db_session, account, monkeypatch):
        """The owner did not receive this message; an unread count that grows
        with every send is noise."""
        conn = FakeImap()
        _login(monkeypatch, conn)

        smtp_sent_folder.file_sent_copy(db_session, account, b"raw")

        assert conn.appends[0][1] == r"(\Seen)"

    def test_the_folder_is_discovered_once_and_then_reused(
            self, db_session, account, monkeypatch):
        conn = FakeImap()
        _login(monkeypatch, conn)

        smtp_sent_folder.file_sent_copy(db_session, account, b"one")
        smtp_sent_folder.file_sent_copy(db_session, account, b"two")

        assert conn.list_calls == 1
        assert len(conn.appends) == 2

    def test_a_stale_cached_folder_is_rediscovered_once(
            self, db_session, account, monkeypatch):
        """A renamed folder must cost one failed append, not every future
        copy."""
        account.sent_folder = "Old Name"
        conn = FakeImap(fail_folders=("Old Name",))
        _login(monkeypatch, conn)

        folder = smtp_sent_folder.file_sent_copy(db_session, account, b"raw")

        assert folder == "Sent Items"
        assert [a[0] for a in conn.appends] == ["Old Name", "Sent Items"]
        assert account.sent_folder == "Sent Items"

    def test_nothing_is_committed_by_the_bookkeeping(
            self, db_session, account, monkeypatch):
        """`SmtpChannel.send` is called with work already pending on this
        session, inside a try whose handlers roll back. A commit here would
        persist the caller's half-finished transaction."""
        conn = FakeImap()
        _login(monkeypatch, conn)
        commits: list = []
        monkeypatch.setattr(type(db_session), "commit",
                            lambda self: commits.append(1))

        smtp_sent_folder.file_sent_copy(db_session, account, b"raw")

        assert commits == [], "the sent copy must not commit the send's session"
        assert account.sent_folder == "Sent Items"

    def test_the_connection_is_always_closed(
            self, db_session, account, monkeypatch):
        conn = FakeImap()
        _login(monkeypatch, conn)

        smtp_sent_folder.file_sent_copy(db_session, account, b"raw")

        assert conn.closed is True


class TestFailureIsNeverTheMessagesProblem:
    def test_a_rejected_imap_login_records_a_coarse_reason(
            self, db_session, account, monkeypatch):
        """Microsoft refuses basic auth on IMAP, so a Microsoft mailbox added
        as custom SMTP lands here however correct its password is."""
        def refuse(account, timeout=None):
            raise ImapUnavailable(smtp_inbox.ERROR_LOGIN)
        monkeypatch.setattr(smtp_inbox, "login", refuse)

        assert smtp_sent_folder.file_sent_copy(db_session, account, b"raw") is None
        assert account.sent_copy_last_error == smtp_inbox.ERROR_LOGIN
        assert account.sent_copy_last_error in smtp_sent_folder.ERRORS

    def test_no_sent_folder_on_the_server_is_recorded_and_nothing_appended(
            self, db_session, account, monkeypatch):
        conn = FakeImap(listing=[rb'(\HasNoChildren) "/" "INBOX"'])
        _login(monkeypatch, conn)

        assert smtp_sent_folder.file_sent_copy(db_session, account, b"raw") is None
        assert conn.appends == []
        assert account.sent_copy_last_error == smtp_sent_folder.ERROR_NO_FOLDER

    def test_a_refused_append_is_recorded(self, db_session, account, monkeypatch):
        conn = FakeImap(append_status="NO")
        _login(monkeypatch, conn)

        assert smtp_sent_folder.file_sent_copy(db_session, account, b"raw") is None
        assert account.sent_copy_last_error == smtp_sent_folder.ERROR_APPEND

    def test_an_exploding_server_never_raises(
            self, db_session, account, monkeypatch):
        """The recipient already has the message: nothing here may propagate."""
        class Exploding(FakeImap):
            def append(self, *a, **k):
                raise OSError("connection reset")
        _login(monkeypatch, Exploding())

        assert smtp_sent_folder.file_sent_copy(db_session, account, b"raw") is None

    def test_an_exploding_login_never_raises(
            self, db_session, account, monkeypatch):
        def explode(account, timeout=None):
            raise RuntimeError("boom")
        monkeypatch.setattr(smtp_inbox, "login", explode)

        assert smtp_sent_folder.file_sent_copy(db_session, account, b"raw") is None

    def test_switching_the_setting_off_files_nothing(
            self, db_session, account, monkeypatch):
        from app.services import system_settings

        system_settings.set(db_session, smtp_sent_folder.SETTING_ENABLED, False)
        conn = FakeImap()
        _login(monkeypatch, conn)

        assert smtp_sent_folder.file_sent_copy(db_session, account, b"raw") is None
        assert conn.appends == []
        assert account.sent_copy_last_error == smtp_sent_folder.ERROR_DISABLED

    def test_a_microsoft_mailbox_is_not_dialled_at_all(
            self, db_session, account, monkeypatch):
        """Microsoft refuses a password on IMAP, so an attempt is a certain
        failure plus its timeout on EVERY message. The reason names the route
        that does work."""
        account.smtp_host = "smtp.office365.com"
        dialled: list = []
        monkeypatch.setattr(smtp_inbox, "login",
                            lambda a, timeout=None: dialled.append(1))

        assert smtp_sent_folder.file_sent_copy(db_session, account, b"raw") is None
        assert dialled == [], "no connection may be opened for this provider"
        assert account.sent_copy_last_error == smtp_sent_folder.ERROR_NEEDS_OAUTH

    def test_private_email_is_still_dialled(
            self, db_session, account, monkeypatch):
        """The skip must be narrow: the provider that CAN file a copy still
        does."""
        conn = FakeImap(listing=PRIVATEEMAIL_LIST)
        _login(monkeypatch, conn)

        assert smtp_sent_folder.file_sent_copy(
            db_session, account, b"raw") == "INBOX.Sent"

    def test_a_mailbox_with_no_host_records_that_and_dials_nothing(
            self, db_session, account, monkeypatch):
        account.smtp_host = ""
        dialled: list = []
        monkeypatch.setattr(smtp_inbox, "login",
                            lambda a, timeout=None: dialled.append(1))

        assert smtp_sent_folder.file_sent_copy(db_session, account, b"raw") is None
        assert dialled == []
        assert account.sent_copy_last_error == smtp_inbox.ERROR_NO_HOST

    def test_it_is_on_by_default(self):
        from app.services.system_settings import DEFAULTS

        assert DEFAULTS[smtp_sent_folder.SETTING_ENABLED][0] is True


# ---------------------------------------------------------------------------
# The IMAP endpoint these mailboxes actually have
# ---------------------------------------------------------------------------


class TestImapEndpoint:
    def test_office_365_does_not_derive_imap_office365_com(self, db_session):
        """`smtp.` -> `imap.` gives `imap.office365.com`, which is not a
        Microsoft endpoint, so the poll could never have connected."""
        row = CustomSmtpAccount(smtp_host="smtp.office365.com")
        host, port = smtp_inbox.imap_endpoint(row)
        assert host == "outlook.office365.com"
        assert port == 993

    def test_private_email_uses_the_same_host_for_both(self, db_session):
        row = CustomSmtpAccount(smtp_host="mail.privateemail.com")
        assert smtp_inbox.imap_endpoint(row)[0] == "mail.privateemail.com"

    def test_an_explicit_imap_host_still_wins(self, db_session):
        row = CustomSmtpAccount(smtp_host="smtp.office365.com",
                                imap_host="imap.example.test")
        assert smtp_inbox.imap_endpoint(row)[0] == "imap.example.test"

    def test_an_unknown_provider_keeps_the_derivation(self, db_session):
        row = CustomSmtpAccount(smtp_host="smtp.example.test")
        assert smtp_inbox.imap_endpoint(row)[0] == "imap.example.test"


# ---------------------------------------------------------------------------
# The send path calls it
# ---------------------------------------------------------------------------


class FakeSmtp:
    """Enough smtplib to let SmtpChannel.send run its whole conversation."""

    def __init__(self, *a, **k):
        self.sent: list = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, **k):
        return None

    def login(self, *a):
        return None

    def send_message(self, msg):
        self.sent.append(msg)


class TestTheSendPathFilesACopy:
    """Driven through `send()` itself, NOT by calling the helper. A test that
    calls the helper directly passes even when nothing in the send path calls
    it, which is the defect it is supposed to catch (M-80)."""

    def _send(self, db_session, account, monkeypatch, *, session=True):
        import smtplib

        from app.integrations.outreach_base import OutboundMessage
        from app.services import smtp_channel

        monkeypatch.setattr(smtplib, "SMTP", FakeSmtp)
        monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSmtp)
        monkeypatch.setattr(smtp_channel, "decrypt_str", lambda c: "pw")
        channel = smtp_channel.SmtpChannel(
            account=account, session=db_session if session else None)
        return channel.send(OutboundMessage(
            message_id=str(uuid.uuid4()),
            lead_id=str(uuid.uuid4()),
            to_address="lead@example.com",
            subject="hello",
            body="body",
            headers={"List-Unsubscribe": "<https://x.test/u/tok>"},
        ))

    def test_a_successful_send_files_the_bytes_it_sent(
            self, db_session, account, monkeypatch):
        filed: list[bytes] = []
        monkeypatch.setattr(
            smtp_sent_folder, "file_sent_copy",
            lambda session, acct, raw, **k: filed.append(raw) or "Sent")

        result = self._send(db_session, account, monkeypatch)

        assert result.ok is True
        assert len(filed) == 1, "the send path filed no copy"
        assert b"Subject: hello" in filed[0]
        # The compliance headers travel on the copy (R-L2).
        assert b"List-Unsubscribe" in filed[0]

    def test_a_failing_copy_does_not_fail_the_send(
            self, db_session, account, monkeypatch):
        """The recipient has the message. A copy that cannot be filed must
        leave the result untouched, or the message is resent."""
        def explode(*a, **k):
            raise RuntimeError("imap down")
        monkeypatch.setattr(smtp_sent_folder, "file_sent_copy", explode)

        result = self._send(db_session, account, monkeypatch)

        assert result.ok is True
        assert result.error is None

    def test_no_session_means_no_copy_rather_than_a_crash(
            self, db_session, account, monkeypatch):
        called: list = []
        monkeypatch.setattr(
            smtp_sent_folder, "file_sent_copy",
            lambda *a, **k: called.append(1))

        result = self._send(db_session, account, monkeypatch, session=False)

        assert result.ok is True
        assert called == []


def test_the_stamp_is_a_valid_imap_internaldate():
    import imaplib
    import time

    stamp = imaplib.Time2Internaldate(time.mktime(
        datetime(2026, 12, 15, 9, 30, tzinfo=timezone.utc).timetuple()))
    assert stamp.startswith('"') and stamp.endswith('"')
