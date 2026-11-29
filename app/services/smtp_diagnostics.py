"""Why a custom SMTP mailbox test failed, as a small closed vocabulary.

`SmtpChannel.diagnose` hands the exception here with the step it broke on --
the rule `_send_failure` applies to a send (M-71). Nothing in a `SmtpCheck`
comes from the exception's TEXT (a rejected login's reply repeats the
username), so `app.core.errors.public_detail`, which logs `str(exc)`, is not
used. Spec: docs/features/smtp-test-diagnostics.md.
"""

from __future__ import annotations

import errno
import smtplib
import socket
import ssl
from dataclasses import dataclass

_PORTS = "587 with STARTTLS, 465 with SSL"
# reason -> the one sentence the mailbox's owner reads.
MESSAGES: dict[str, str] = {
    "credentials_rejected":
        "The server rejected the username or password. Check both; if the provider uses "
        "two-factor sign-in it needs an app-specific password, and SMTP access may have to "
        "be switched on for the mailbox.",
    "password_undecryptable":
        "The stored password can no longer be decrypted (the encryption key changed). "
        "Add the mailbox again with its password.",
    "host_not_found": "The SMTP host name does not resolve. Check the host for a typo.",
    "connection_refused":
        f"The server refused the connection. Check the host and the port ({_PORTS}).",
    "host_unreachable":
        "The server could not be reached from Vectorae's network. Check the host, and "
        "whether the provider only accepts connections from allowed IP addresses.",
    "timeout":
        "The server did not answer within 10 seconds. Check the port, that the TLS setting "
        f"matches it ({_PORTS}), and any firewall or IP allow-list at the provider.",
    "tls_certificate_invalid":
        "The server's TLS certificate could not be verified (expired, self-signed or issued "
        "for another host name). Use the host name the certificate was issued for.",
    "tls_failed":
        "The encrypted connection could not be set up. Check that the TLS setting matches "
        f"the port ({_PORTS}).",
    "starttls_not_offered":
        "The server does not offer STARTTLS on this port. Use port 587, or switch the "
        "mailbox to SSL on port 465.",
    "auth_not_offered":
        "The server does not offer a login method Vectorae can use on this port. Check that "
        "it is the provider's authenticated submission port (587 or 465), not 25.",
    "server_disconnected":
        "The server closed the connection before the login finished. Check that the TLS "
        f"setting matches the port ({_PORTS}).",
    "unexpected_reply":
        "The server answered with an SMTP status Vectorae did not expect. Look the status "
        "code up with the provider; a 4xx code is usually temporary.",
    "connection_failed":
        "The connection failed at the network level. Check the host and port, then try again.",
    "unexpected_error":
        "The test failed for a reason Vectorae could not classify. Try again; if it repeats, "
        "contact support with the time of the test.",
}

# The MAILBOX is at fault (M-71): the send path retires a mailbox for these.
MAILBOX_UNUSABLE = frozenset({"credentials_rejected", "password_undecryptable"})
_DISCONNECTS = (smtplib.SMTPServerDisconnected, ConnectionResetError,
                ConnectionAbortedError, BrokenPipeError)
_UNREACHABLE = frozenset({errno.ENETUNREACH, errno.EHOSTUNREACH})


@dataclass(frozen=True)
class SmtpCheck:
    ok: bool
    reason: str | None = None        # a key of MESSAGES; None when ok
    message: str = "The server accepted the login."
    smtp_code: int | None = None     # e.g. 535; never the server's text

    def as_dict(self) -> dict:
        return {"reason": self.reason, "message": self.message, "smtp_code": self.smtp_code,
                "mailbox_unusable": self.reason in MAILBOX_UNUSABLE}

    def summary(self) -> str:     # safe for an audit row or a log line: codes only
        code = f" smtp_code={self.smtp_code}" if self.smtp_code is not None else ""
        return f"reason={self.reason}{code}"


OK = SmtpCheck(ok=True)


def failure(reason: str, smtp_code: int | None = None) -> SmtpCheck:
    return SmtpCheck(ok=False, reason=reason, message=MESSAGES[reason], smtp_code=smtp_code)


def _reason(exc: BaseException, phase: str) -> str:
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "credentials_rejected"
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        return "starttls_not_offered" if phase == "starttls" else "auth_not_offered"
    if isinstance(exc, smtplib.SMTPResponseException):
        return "tls_failed" if phase == "starttls" else "unexpected_reply"
    if isinstance(exc, _DISCONNECTS):
        return "server_disconnected"
    if isinstance(exc, smtplib.SMTPException):
        # login() raises a bare SMTPException when no AUTH mechanism matches.
        return "auth_not_offered" if phase == "login" else "unexpected_reply"
    for kind, reason in ((ssl.SSLCertVerificationError, "tls_certificate_invalid"),
                         (ssl.SSLError, "tls_failed"), (socket.gaierror, "host_not_found"),
                         (TimeoutError, "timeout"),
                         (ConnectionRefusedError, "connection_refused")):
        if isinstance(exc, kind):
            return reason
    if isinstance(exc, OSError):
        return "host_unreachable" if exc.errno in _UNREACHABLE else "connection_failed"
    return "unexpected_error"


def classify(exc: BaseException, phase: str) -> SmtpCheck:
    """The check for a failure raised during `phase`. Reads no exception text."""
    code = exc.smtp_code if isinstance(exc, smtplib.SMTPResponseException) else None
    return failure(_reason(exc, phase), code if isinstance(code, int) else None)


def run(channel) -> SmtpCheck:
    """Test a mailbox through `health_check()` -- the seam callers and tests
    already use. A channel that recorded no detail (a stub) still gets a check."""
    ok = channel.health_check()
    check = getattr(channel, "last_check", None)
    if isinstance(check, SmtpCheck) and check.ok == ok:
        return check
    return OK if ok else failure("unexpected_error")
