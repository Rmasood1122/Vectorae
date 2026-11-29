"""SMTP outreach channel for custom email accounts.

Implements OutreachChannel for user-connected SMTP accounts
(CustomSmtpAccount). One instance per send call — no connection pooling
so we never leak an idle SMTP socket across Celery task boundaries.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
import uuid
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formataddr

from sqlalchemy.orm import Session

from app.core.mime_policy import OUTBOUND_POLICY
from app.db.models import CustomSmtpAccount
from app.integrations.outreach_base import (
    InboundMessage,
    OutboundMessage,
    OutreachChannel,
    SendResult,
)
from app.core.crypto import decrypt as decrypt_str, encrypt as encrypt_str

logger = logging.getLogger(__name__)

MAX_ACCOUNTS_PER_USER = 50


class SmtpChannelError(Exception):
    pass


class SmtpChannel(OutreachChannel):
    """Sends via a user-connected custom SMTP account."""

    channel = "email"
    provider = "smtp"

    def __init__(self, account: CustomSmtpAccount) -> None:
        self._account = account

    # ------------------------------------------------------------------
    # OutreachChannel interface
    # ------------------------------------------------------------------

    def send(self, message: OutboundMessage) -> SendResult:
        try:
            password = decrypt_str(self._account.smtp_password_ciphertext)
        except Exception as exc:
            logger.error("smtp: failed to decrypt password for account %s: %s",
                         self._account.id, exc)
            return self._mailbox_unusable("credential decrypt failed")

        # OUTBOUND_POLICY: the default policy RFC-2047-encodes the long
        # List-Unsubscribe URI, which breaks one-click unsubscribe (R-L2).
        msg = EmailMessage(policy=OUTBOUND_POLICY)
        from_addr = self._account.email_address
        display = self._account.display_name or ""
        msg["From"] = formataddr((display, from_addr)) if display else from_addr
        msg["To"] = message.to_address
        msg["Subject"] = message.subject or ""
        msg["Message-ID"] = f"<{message.message_id}@{self._account.smtp_host}>"
        for key, value in (message.headers or {}).items():
            msg[key] = value

        # Plain text, as the Gmail channel sends it: the body is written as
        # text, and a "<" in it ("<5%") must not turn it into HTML. A non-ASCII
        # body goes quoted-printable: OUTBOUND_POLICY would write it 8bit, and
        # no 8BITMIME is negotiated with the server.
        msg.set_content(message.body,
                        cte=None if message.body.isascii() else "quoted-printable")

        # Where the conversation is when it fails decides what the failure
        # means: before DATA nothing was sent; during it the outcome is unknown.
        phase = "connect"
        host, port = self._account.smtp_host, self._account.smtp_port
        try:
            with (smtplib.SMTP(host, port, timeout=30) if self._account.use_tls
                  else smtplib.SMTP_SSL(host, port, timeout=30)) as conn:
                if self._account.use_tls:
                    conn.starttls(context=ssl.create_default_context())
                conn.login(self._account.smtp_username, password)
                phase = "data"
                conn.send_message(msg)
                phase = "sent"
        except (smtplib.SMTPException, OSError) as exc:
            if phase != "sent":
                return self._send_failure(exc, phase, message)
            # The server accepted the message; only the QUIT failed.
            logger.warning("smtp: QUIT failed after an accepted send, account %s: %s",
                           self._account.id, exc)

        provider_id = msg["Message-ID"]
        return SendResult(
            ok=True,
            provider_message_id=provider_id,
            rfc_message_id=provider_id,
        )

    @staticmethod
    def _mailbox_unusable(error: str) -> SendResult:
        """The MAILBOX is at fault, not the message: transient for the message
        (it stays scheduled); the send path takes the mailbox out of rotation."""
        return SendResult(ok=False, error=error, raw={"mailbox_unusable": True})

    def _send_failure(self, exc: Exception, phase: str, message: OutboundMessage) -> SendResult:
        if isinstance(exc, smtplib.SMTPAuthenticationError):
            logger.warning("smtp: auth failed for account %s: %s", self._account.id, exc)
            return self._mailbox_unusable(f"SMTP auth failed: {exc.smtp_error}")
        if isinstance(exc, smtplib.SMTPRecipientsRefused):
            logger.warning("smtp: recipient refused %s: %s", message.to_address, exc)
            return SendResult(ok=False, error="recipient refused", permanent_failure=True)
        logger.warning("smtp: send failed for account %s: %s", self._account.id, exc)
        if phase == "data" and not isinstance(exc, smtplib.SMTPResponseException) \
                and isinstance(exc, (smtplib.SMTPServerDisconnected, OSError)):
            # A timeout or disconnect inside send_message does not prove the
            # server did not accept the email. Like Gmail's OutcomeUnknown:
            # never resent automatically (a resend would also be new copy).
            return SendResult(
                ok=False, permanent_failure=True, raw={"outcome_unknown": True},
                error=(f"{exc} -- the SMTP server did not confirm this send, so it is "
                       "not resent automatically; check the mailbox's Sent folder"))
        return SendResult(ok=False, error=str(exc))   # the server answered, or never got DATA

    def fetch_replies(self, since: datetime | None = None) -> list[InboundMessage]:
        # Custom SMTP accounts do not poll for replies in this version.
        return []

    def status(self, provider_message_id: str) -> dict:
        return {}

    last_check = None   # the SmtpCheck behind the most recent health_check()

    def health_check(self) -> bool:
        self.last_check = self.diagnose()
        return self.last_check.ok

    def diagnose(self):
        """Connect and log in, sending nothing; on failure say WHY, as a
        `smtp_diagnostics.SmtpCheck`. Exception text is never returned or logged."""
        from app.services import smtp_diagnostics as diag  # noqa: PLC0415

        account = self._account
        try:
            password = decrypt_str(account.smtp_password_ciphertext)
        except Exception as exc:
            return self._failed(diag.failure("password_undecryptable"), "decrypt", exc)
        phase = "connect"
        try:
            with (smtplib.SMTP(account.smtp_host, account.smtp_port, timeout=10)
                  if account.use_tls else
                  smtplib.SMTP_SSL(account.smtp_host, account.smtp_port, timeout=10)) as conn:
                if account.use_tls:
                    phase = "starttls"
                    conn.starttls(context=ssl.create_default_context())
                phase = "login"
                conn.login(account.smtp_username, password)
                phase = "done"
        except Exception as exc:
            if phase != "done":     # after "done" the login was accepted; only QUIT failed
                return self._failed(diag.classify(exc, phase), phase, exc)
        return diag.OK

    def _failed(self, check, phase: str, exc: Exception):
        logger.warning("smtp_test_failed mailbox_id=%s %s phase=%s error_type=%s",
                       self._account.id, check.summary(), phase, type(exc).__name__)
        return check
