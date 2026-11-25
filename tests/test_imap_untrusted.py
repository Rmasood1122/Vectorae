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
    ("smtp.com", "smtp.com"), ("smtp.co.uk", "smtp.co.uk"), ("smtp.ne.jp", "smtp.ne.jp"),
    ("smtp.internal", "smtp.internal"), ("smtp.10.0.0.1", "smtp.10.0.0.1"),
    ("169.254.169.254", "169.254.169.254"), ("mail.example.com", "mail.example.com"),
    ("smtp.example.co.uk", "imap.example.co.uk"),
    ("SMTP.Mail.Example.com.", "imap.mail.example.com"),
])
def test_f5_the_imap_host_is_never_somebody_elses_domain(smtp_host, expected):
    box = SimpleNamespace(imap_host=None, imap_port=None, smtp_host=smtp_host)
    assert imap_untrusted.imap_endpoint(box) == (expected, 993)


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
