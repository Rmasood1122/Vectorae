"""The mailbox test says WHY it failed, and says nothing it should not. No
socket is opened: `smtplib.SMTP` / `SMTP_SSL` are a fake that raises on the
chosen step (R-S6, R-G6). Spec: docs/features/smtp-test-diagnostics.md."""

from __future__ import annotations

import errno
import logging
import smtplib
import socket
import ssl

import pytest

from app.core.crypto import encrypt
from app.db import models as m
from app.services import smtp_diagnostics as diag
from app.services.smtp_channel import SmtpChannel

PASSWORD = "Zq9-synthetic-pw"
USERNAME = "login-name@example.com"
RAW = b"5.7.8 RAWSERVERTEXT not accepted for login-name@example.com"
SECRETS = (PASSWORD, USERNAME, "RAWSERVERTEXT")


class FakeSmtp:
    """Raises `exc` at `step` (connect | starttls | login); records the calls."""

    step, exc, calls = None, None, []

    def __init__(self, host, port, timeout=None, **kwargs):
        self._hit("connect")

    def _hit(self, step):
        FakeSmtp.calls.append(step)
        if FakeSmtp.step == step:
            raise FakeSmtp.exc

    __enter__ = lambda self: self                               # noqa: E731
    __exit__ = lambda self, *exc_info: False                    # noqa: E731
    starttls = lambda self, *a, **k: self._hit("starttls")      # noqa: E731
    login = lambda self, *a: self._hit("login")                 # noqa: E731


@pytest.fixture()
def fake_smtp(monkeypatch):
    def arm(step=None, exc=None):
        FakeSmtp.step, FakeSmtp.exc, FakeSmtp.calls = step, exc, []
    arm()
    monkeypatch.setattr(smtplib, "SMTP", FakeSmtp)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSmtp)
    return arm


def _account(db, user, *, use_tls=True, ciphertext=None) -> m.CustomSmtpAccount:
    row = m.CustomSmtpAccount(
        user_id=user.id, email_address="sender@example.com", smtp_host="smtp.example.com",
        smtp_port=587 if use_tls else 465, smtp_username=USERNAME,
        smtp_password_ciphertext=ciphertext or encrypt(PASSWORD),
        use_tls=use_tls, daily_limit=25, is_active=True)
    db.add(row)
    db.commit()
    return row


REFUSED = ConnectionRefusedError(errno.ECONNREFUSED, "refused")
CASES = [   # use_tls, step, exception, reason, smtp_code
    (True, "login", smtplib.SMTPAuthenticationError(535, RAW), "credentials_rejected", 535),
    (False, "login", smtplib.SMTPAuthenticationError(534, RAW), "credentials_rejected", 534),
    (True, "connect", socket.gaierror(-2, "Name or service not known"), "host_not_found", None),
    (True, "connect", REFUSED, "connection_refused", None),
    (True, "connect", OSError(errno.ENETUNREACH, "unreachable"), "host_unreachable", None),
    (True, "connect", TimeoutError("timed out"), "timeout", None),
    (True, "login", TimeoutError("timed out"), "timeout", None),
    (True, "starttls", ssl.SSLCertVerificationError(1, "certificate verify failed"),
     "tls_certificate_invalid", None),
    (False, "connect", ssl.SSLError(1, "[SSL: WRONG_VERSION_NUMBER]"), "tls_failed", None),
    (True, "starttls", smtplib.SMTPNotSupportedError("STARTTLS extension not supported"),
     "starttls_not_offered", None),
    (True, "starttls", smtplib.SMTPResponseException(454, RAW), "tls_failed", 454),
    (True, "login", smtplib.SMTPNotSupportedError("SMTP AUTH extension not supported"),
     "auth_not_offered", None),
    (True, "login", smtplib.SMTPException("No suitable authentication method found."),
     "auth_not_offered", None),
    (True, "connect", smtplib.SMTPConnectError(554, RAW), "unexpected_reply", 554),
    (True, "login", smtplib.SMTPResponseException(451, RAW), "unexpected_reply", 451),
    (True, "connect", smtplib.SMTPServerDisconnected("Connection unexpectedly closed"),
     "server_disconnected", None),
    (True, "login", ConnectionResetError(errno.ECONNRESET, "reset"), "server_disconnected", None),
    (True, "connect", OSError(errno.EPERM, "RAWSERVERTEXT"), "connection_failed", None),
    (True, "login", RuntimeError("RAWSERVERTEXT " + PASSWORD), "unexpected_error", None),
]


@pytest.mark.parametrize("use_tls,step,exc,reason,smtp_code", CASES)
def test_each_failure_gets_its_own_reason_and_leaks_nothing(
        db_session, test_user, fake_smtp, caplog, use_tls, step, exc, reason, smtp_code):
    fake_smtp(step, exc)
    channel = SmtpChannel(_account(db_session, test_user, use_tls=use_tls))
    with caplog.at_level(logging.DEBUG):
        check = channel.diagnose()

    assert (check.ok, check.reason, check.smtp_code) == (False, reason, smtp_code)
    assert check.message == diag.MESSAGES[reason]
    logged = caplog.text + "".join(str(r.__dict__) for r in caplog.records)
    for secret in SECRETS:
        assert secret not in repr(check) and secret not in str(check.as_dict())
        assert secret not in logged
    assert reason in caplog.text            # the reason IS logged, at WARNING
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_the_vocabulary_is_closed_and_every_reason_has_its_sentence():
    assert {case[3] for case in CASES} | {"password_undecryptable"} == set(diag.MESSAGES)
    for reason, message in diag.MESSAGES.items():
        assert reason == reason.lower() and " " not in reason
        assert 30 < len(message) < 260, reason
    # M-71's category: these two are the MAILBOX's fault, as on the send path.
    assert diag.MAILBOX_UNUSABLE == {"credentials_rejected", "password_undecryptable"}


def test_health_check_stays_a_bool_and_keeps_the_detail(db_session, test_user, fake_smtp):
    channel = SmtpChannel(_account(db_session, test_user))
    assert channel.health_check() is True and channel.last_check.ok is True
    assert FakeSmtp.calls == ["connect", "starttls", "login"]

    fake_smtp("login", smtplib.SMTPAuthenticationError(535, RAW))
    assert channel.health_check() is False
    assert channel.last_check.reason == "credentials_rejected"

    fake_smtp()
    assert SmtpChannel(_account(db_session, test_user, use_tls=False)).health_check() is True
    assert FakeSmtp.calls == ["connect", "login"]       # implicit TLS: no STARTTLS

    # A password that cannot be decrypted is reported without opening a connection.
    fake_smtp()
    check = SmtpChannel(_account(db_session, test_user, ciphertext="not-fernet")).diagnose()
    assert (check.ok, check.reason, FakeSmtp.calls) == (False, "password_undecryptable", [])


def test_the_route_answers_422_with_the_reason(client, db_session, test_user, fake_smtp):
    account = _account(db_session, test_user)
    fake_smtp("login", smtplib.SMTPAuthenticationError(535, RAW))
    resp = client.post(f"/smtp-accounts/{account.id}/test")
    assert resp.status_code == 422
    assert resp.json()["detail"] == {
        "error": "smtp_test_failed", "reason": "credentials_rejected",
        "message": diag.MESSAGES["credentials_rejected"], "smtp_code": 535,
        "mailbox_unusable": True}
    for secret in SECRETS:
        assert secret not in resp.text

    fake_smtp("connect", REFUSED)
    detail = client.post(f"/smtp-accounts/{account.id}/test").json()["detail"]
    assert (detail["reason"], detail["smtp_code"], detail["mailbox_unusable"]) \
        == ("connection_refused", None, False)

    fake_smtp()
    assert client.post(f"/smtp-accounts/{account.id}/test").json() == {"ok": True}
