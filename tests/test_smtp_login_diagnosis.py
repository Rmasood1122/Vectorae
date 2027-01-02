"""A mailbox test must say why it failed (docs/features/mailbox-login-diagnosis.md).

Seen live 2027-01-02: dozens of refused logins all read "check the host, port,
password", and a server that said 535 first was recorded as 554. The server
here is a real socket on 127.0.0.1, so smtplib's own behaviour is under test;
nothing leaves the machine (R-G6).
"""

from __future__ import annotations

import smtplib
import socket
import socketserver
import ssl
import threading
import uuid

import pytest

from app.core.crypto import encrypt
from app.db.models import CustomSmtpAccount
from app.integrations.outreach_base import OutboundMessage
from app.services import smtp_channel
from app.services.smtp_channel import SmtpChannel

BOX = "sender@example.com"


@pytest.fixture()
def server():
    """An SMTP server that gives `answers` to AUTH, in order; None hangs up."""
    attempts: list[bytes] = []
    answers: list[bytes | None] = []

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            def say(line):
                self.wfile.write(line + b"\r\n")
            say(b"220 ready")
            for line in self.rfile:
                word = line.split()[0].upper() if line.split() else b""
                if word == b"EHLO":
                    say(b"250-here")
                    say(b"250 AUTH LOGIN PLAIN")
                elif word == b"AUTH":
                    attempts.append(line.split()[1])
                    answer = answers.pop(0)
                    if answer is None:
                        return
                    say(answer)
                elif word == b"QUIT":
                    say(b"221 bye")
                    return
                else:
                    say(b"250 ok")

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.attempts, srv.answers = attempts, answers
    yield srv
    srv.shutdown()
    srv.server_close()


def _login(server, *answers):
    server.answers.extend(answers)
    with smtplib.SMTP(*server.server_address, timeout=5) as conn:
        smtp_channel.sign_in(conn, BOX, "pw")


class TestSignIn:
    def test_the_first_refusal_is_the_one_reported(self, server):
        with pytest.raises(smtplib.SMTPAuthenticationError) as got:
            _login(server, b"535 5.7.8 bad password", b"554 5.7.0 too many errors")
        assert got.value.smtp_code == 535
        assert server.attempts == [b"PLAIN", b"LOGIN"]

    def test_a_hang_up_after_a_refusal_does_not_hide_it(self, server):
        with pytest.raises(smtplib.SMTPAuthenticationError) as got:
            _login(server, b"535 5.7.8 bad password", None)
        assert got.value.smtp_code == 535

    def test_a_method_the_server_does_not_support_is_not_the_reason(self, server):
        with pytest.raises(smtplib.SMTPAuthenticationError) as got:
            _login(server, b"504 no such method", b"535 bad password")
        assert got.value.smtp_code == 535

    def test_the_second_method_can_still_succeed(self, server):
        _login(server, b"535 no", b"235 ok")
        assert server.attempts == [b"PLAIN", b"LOGIN"]

    def test_success_needs_one_attempt(self, server):
        _login(server, b"235 ok")
        assert server.attempts == [b"PLAIN"]

    def test_a_hang_up_with_no_refusal_is_a_connection_problem(self, server):
        with pytest.raises(smtplib.SMTPServerDisconnected):
            _login(server, None)


def _say(exc, username=BOX):
    return smtp_channel.explain_login_failure(exc, username=username, email_address=BOX)


class TestExplain:
    @pytest.mark.parametrize("code, text, words", [
        (535, b"5.7.8 authentication failed", "username or password is wrong"),
        (535, b"5.7.9 Application-specific password required", "app password, not"),
        (554, b"5.7.1 SMTP access disabled for this user", "blocks outside apps"),
        (421, b"4.7.0 later", "limiting logins"),
        (554, b"5.7.0 too many errors", "limiting logins"),
        (554, b"no", "not with the usual wrong-password code"),
    ])
    def test_a_refusal(self, code, text, words):
        said = _say(smtplib.SMTPAuthenticationError(code, text))
        assert words in said and str(code) in said

    def test_the_servers_own_words_are_never_shown(self):
        said = _say(smtplib.SMTPAuthenticationError(535, b"5.7.8 no person@example.org here"))
        assert "person@example.org" not in said and "5.7.8" not in said

    def test_a_username_that_is_not_the_address_is_named(self):
        exc = smtplib.SMTPAuthenticationError(535, b"no")
        assert 'username "s"' in _say(exc, "s")
        assert "signed in with" not in _say(exc, BOX.upper())
        assert "signed in with" not in _say(exc, "api_token")     # right for Cloudflare

    @pytest.mark.parametrize("exc, words", [
        (socket.gaierror(), "host name does not exist"),
        (ssl.SSLError("WRONG_VERSION_NUMBER"), "encryption setting does not match"),
        (ssl.SSLCertVerificationError("x"), "could not prove"),
        (TimeoutError(), "did not answer"),
        (smtplib.SMTPServerDisconnected("x"), "closed the connection"),
        (UnicodeEncodeError("ascii", "\xa0", 0, 1, "x"), "invisible"),
        (ValueError("x"), "Enter it again"),
    ])
    def test_everything_else(self, exc, words):
        assert words in _say(exc)


@pytest.fixture()
def box(db_session, test_user, server):
    account = CustomSmtpAccount(
        id=uuid.uuid4(), user_id=test_user.id, email_address=BOX, smtp_username="s",
        smtp_host=server.server_address[0], smtp_port=server.server_address[1],
        smtp_password_ciphertext=encrypt("pw"), use_tls=True, daily_limit=5, is_active=True)
    db_session.add(account)
    db_session.commit()
    return account


@pytest.fixture()
def no_tls(monkeypatch):
    monkeypatch.setattr(smtplib.SMTP, "starttls", lambda self, **_k: None)


class TestWhereItShows:
    def test_the_mailbox_test_says_why(self, client, server, box, no_tls):
        server.answers.extend([b"535 5.7.8 no", b"554 5.7.0 no"])
        run = client.post(f"/smtp-accounts/{box.id}/round-trip").json()
        assert run["status"] == "failed"
        assert "code 535" in run["message"] and 'username "s"' in run["message"]

    def test_the_login_test_says_why(self, client, server, box, no_tls, caplog):
        server.answers.extend([b"535 5.7.8 secret-words", b"554 5.7.0 no"])
        resp = client.post(f"/smtp-accounts/{box.id}/test")
        assert resp.status_code == 422 and "code 535" in resp.json()["detail"]
        # The exact code goes to the log, without the server's words (R-S5).
        assert "(SMTP 535 5.7.8)" in caplog.text and "secret-words" not in caplog.text

    def test_the_username_can_be_corrected_and_is_what_logs_in(self, client, server, box,
                                                               no_tls, monkeypatch):
        seen = []
        real = smtp_channel.sign_in
        monkeypatch.setattr(smtp_channel, "sign_in",
                            lambda c, u, p: (seen.append((u, p)), real(c, u, p)))
        resp = client.patch(f"/smtp-accounts/{box.id}", json={"smtp_username": f" {BOX} "})
        assert resp.status_code == 200 and resp.json()["smtp_username"] == BOX
        server.answers.append(b"235 ok")
        assert client.post(f"/smtp-accounts/{box.id}/test").json() == {"ok": True}
        assert seen == [(BOX, "pw")]        # the saved password was kept

    def test_a_blank_username_is_refused(self, client, db_session, box):
        assert client.patch(f"/smtp-accounts/{box.id}",
                            json={"smtp_username": "  "}).status_code == 422
        db_session.refresh(box)
        assert box.smtp_username == "s"

    def test_a_space_copied_with_the_login_is_not_stored(self, client):
        made = client.post("/smtp-accounts", json={
            "email_address": BOX, "smtp_host": " smtp.example.com ", "smtp_port": 465,
            "smtp_username": f"{BOX} ", "smtp_password": "pw", "use_tls": False}).json()
        assert (made["smtp_host"], made["smtp_username"]) == ("smtp.example.com", BOX)


class TestSending:
    def _send(self, box):
        return SmtpChannel(box)._send_failure, OutboundMessage(
            lead_id="1", to_address="lead@example.org", subject="s", body="b", message_id="1")

    def test_try_again_later_does_not_retire_the_mailbox(self, box):
        fail, msg = self._send(box)
        result = fail(smtplib.SMTPAuthenticationError(421, b"later"), "connect", msg)
        assert not result.ok and not result.permanent_failure
        assert "mailbox_unusable" not in (result.raw or {})

    def test_a_wrong_password_still_does(self, box):
        fail, msg = self._send(box)
        result = fail(smtplib.SMTPAuthenticationError(535, b"no"), "connect", msg)
        assert result.raw == {"mailbox_unusable": True}
