"""The untrusted-input layer of SMTP inbox reading (app/services/imap_untrusted.py),
tested directly: no poller, no database, no network. What it does to real mail --
parsing, delivery reports, which messages may be opened -- is exercised through the
poller in tests/test_smtp_inbox_reading.py. Spec: docs/features/smtp-inbox-reading.md."""

from __future__ import annotations

import imaplib
from types import SimpleNamespace

import pytest

from app.services import imap_untrusted

PUBLIC = "93.184.216.34"            # any public address; nothing ever connects to it


def test_f2_the_guard_refuses_a_literal_before_reading_it_and_caps_the_connection():
    import io

    class Plain(imap_untrusted._Guard, imaplib.IMAP4):   # the same mixin, without a socket
        def __init__(self, data: bytes) -> None:
            self.file = io.BytesIO(data)

    conn = Plain(b"x" * 100)
    conn.max_literal = 10
    with pytest.raises(imap_untrusted._Failed, match="response_too_large"):
        conn.read(200 * 1024 * 1024)                 # what the server ANNOUNCED
    assert conn.file.tell() == 0, "nothing was read, so nothing was allocated"
    assert conn.read(10) == b"x" * 10
    conn = Plain(b"line\r\n" * 4)
    conn._left = 13                                   # the whole connection's allowance
    assert conn.readline() == b"line\r\n" and conn.readline() == b"line\r\n"
    with pytest.raises(imap_untrusted._Failed, match="response_too_large"):
        conn.readline()


def test_f2_the_watchdog_cuts_a_socket_that_is_still_open():
    import socket

    ours, theirs = socket.socketpair()               # no network: a pair inside this process
    holder = SimpleNamespace(timed_out=False)
    timer = imap_untrusted._watchdog(holder, ours, 0)
    timer.join()
    assert holder.timed_out is True and ours.recv(1) == b"", "a blocked read now returns"
    ours.close()
    theirs.close()


@pytest.mark.parametrize("smtp_host, expected", [
    # Requirement changed by the re-audit (L1, 2026-11-25): `smtp.<x>` -> `imap.<x>` was a
    # guess, and under a suffix anyone can register (herokuapp.com, github.io, uk.com,
    # vercel.app) it handed the mailbox's credentials to a stranger. Only named providers
    # are mapped now; every other host is read where it sends, or needs `imap_host`.
    ("smtp.gmail.com", "imap.gmail.com"), ("smtp.zoho.com", "imap.zoho.com"),
    ("smtppro.zoho.com", "imappro.zoho.com"), ("smtp.zoho.eu", "imap.zoho.eu"),
    ("smtppro.zoho.eu", "imappro.zoho.eu"), ("smtp.zoho.in", "imap.zoho.in"),
    ("smtppro.zoho.in", "imappro.zoho.in"), ("smtp.zoho.com.au", "imap.zoho.com.au"),
    ("smtp.office365.com", "outlook.office365.com"),
    ("SMTP-mail.Outlook.com.", "outlook.office365.com"),
    ("smtp.example.co.uk", "smtp.example.co.uk"), ("smtp.herokuapp.com", "smtp.herokuapp.com"),
    ("smtp.github.io", "smtp.github.io"), ("smtp.uk.com", "smtp.uk.com"),
    ("smtp.vercel.app", "smtp.vercel.app"), ("smtp.com", "smtp.com"),
    ("smtp.office365.com.evil.example.net", "smtp.office365.com.evil.example.net"),
    ("smtp.gmail.com.evil.example.net", "smtp.gmail.com.evil.example.net"),
    ("169.254.169.254", "169.254.169.254"), ("Mail.Example.com.", "mail.example.com"),
])
def test_f5_the_imap_host_is_never_somebody_elses_domain(smtp_host, expected):
    box = SimpleNamespace(imap_host=None, imap_port=None, smtp_host=smtp_host)
    assert imap_untrusted.imap_endpoint(box) == (expected, 993)
    box.imap_host = "in.example.com"                # what the user named always wins
    assert imap_untrusted.imap_endpoint(box) == ("in.example.com", 993)


def test_n4_header_parsing_is_linear_and_bounded_whatever_the_server_sends(monkeypatch):
    """policy.default's address grammar is quadratic in a From of commas (60 KB: ~30 s).
    No grammar is run over more than VALUE_CAP characters, whatever the size sent, and
    the email parser is not used on a header literal at all."""
    seen = []
    real = imap_untrusted.parseaddr
    monkeypatch.setattr(imap_untrusted, "parseaddr", lambda value: (seen.append(len(value)),
                                                                 real(value))[1])
    monkeypatch.setattr(imap_untrusted.email, "message_from_bytes",
                        lambda *a, **k: pytest.fail("the email parser saw a header literal"))
    for size in (1_000, 16_000, 60_000):
        for unit in (b",", b'"', b",,,,,,,,\r\n "):
            facts = imap_untrusted._header_facts(
                b"From: " + unit * (size // len(unit)) + b"\r\n\r\n")
            assert facts["sender"] == ""
    assert max(seen) <= imap_untrusted.VALUE_CAP, "the cost cannot grow with what was sent"
    facts = imap_untrusted._header_facts(
        b"Content-Type: Multipart/Report;\r\n\tboundary=x\r\nIn-Reply-To: <a@b.example>\r\n"
        b"From: =?utf-8?q?J=C3=BCrgen?= <Lead\x00@Example.com>\r\nFrom: <second@example.com>\r\n"
        b"References: <c@d.example>\r\n <e@f.example>\r\n\r\nFrom: <body@example.com>\r\n")
    assert facts == {"raw_sender": "Lead@Example.com", "sender": "lead@example.com",
                     "type": "multipart/report; boundary=x",
                     "ids": ["<a@b.example>", "<c@d.example>", "<e@f.example>"]}
    late = (b"X-Pad: " + b"p" * imap_untrusted.HEADER_PARSE_CAP
            + b"\r\nFrom: <late@example.com>\r\n\r\n")
    assert imap_untrusted._header_facts(late)["sender"] == "", "past the cap: not read"


def test_a_watchdog_cut_while_connecting_is_a_timeout_not_a_connection_failure(monkeypatch):
    def cut(self, *args, **kwargs):                  # the watchdog fired during the greeting
        self.timed_out = True
        raise BrokenPipeError()

    monkeypatch.setattr(imaplib.IMAP4_SSL, "__init__", cut)
    with pytest.raises(imap_untrusted._Failed, match="timeout"):
        imap_untrusted._GuardedImap("imap.example.com", PUBLIC, 993, 60)
    monkeypatch.setattr(imaplib.IMAP4_SSL, "__init__",
                        lambda self, *a, **k: (_ for _ in ()).throw(ConnectionRefusedError()))
    with pytest.raises(ConnectionRefusedError):
        imap_untrusted._GuardedImap("imap.example.com", PUBLIC, 993, 60)


def test_f5_tcp_goes_to_the_validated_address_and_tls_checks_the_name(monkeypatch):
    seen = {}
    sock = SimpleNamespace(do_handshake=lambda: None, close=lambda: None)
    monkeypatch.setattr(imap_untrusted.socket, "create_connection",
                        lambda address, timeout: seen.update(tcp=address) or "raw")
    monkeypatch.setattr(imap_untrusted, "_watchdog", lambda conn, s, seconds: seen.update(
        cut_after=seconds) or SimpleNamespace(cancel=lambda: None))
    conn = object.__new__(imap_untrusted._GuardedImap)
    conn.host, conn.port, conn._address, conn._seconds = "imap.example.com", 993, PUBLIC, 60
    conn.ssl_context = SimpleNamespace(wrap_socket=lambda raw, **k: seen.update(tls=k) or sock)
    assert conn._create_socket(15) is sock
    assert seen["tcp"] == (PUBLIC, 993) and seen["tls"]["server_hostname"] == "imap.example.com"
    assert seen["cut_after"] == 60
