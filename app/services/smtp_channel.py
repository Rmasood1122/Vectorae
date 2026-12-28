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
from app.services import unsubscribe_gate

logger = logging.getLogger(__name__)


def _log_reason(exc: Exception) -> str:
    """What a LOG line says about an SMTP failure: the exception's type and
    the server's numeric code. Never its text -- a server's reply names the
    mailbox (SMTPSenderRefused) or the recipient, and can quote the message
    (R-S5). What the send path decides from the exception is unchanged."""
    code = getattr(exc, "smtp_code", None)
    return f"{type(exc).__name__} (SMTP {code})" if isinstance(code, int) \
        else type(exc).__name__

MAX_ACCOUNTS_PER_USER = 50


class SmtpChannelError(Exception):
    pass


class SmtpChannel(OutreachChannel):
    """Sends via a user-connected custom SMTP account."""

    channel = "email"
    provider = "smtp"

    def __init__(self, account: CustomSmtpAccount, session: Session | None = None) -> None:
        self._account = account
        # Reading replies needs the database: only the owner's own leads and
        # sent messages decide which inbox mail is ours (R-C4, privacy policy
        # section 3). Sending needs none, so this stays optional and every
        # existing caller is unchanged.
        self._session = session

    # ------------------------------------------------------------------
    # OutreachChannel interface
    # ------------------------------------------------------------------

    def send(self, message: OutboundMessage) -> SendResult:
        if not self._account.smtp_password_ciphertext:
            # A removed mailbox: its password was erased (remove_account). It
            # is never picked, so this is the last line, not the first.
            logger.warning("smtp: account %s has no stored password", self._account.id)
            return self._mailbox_unusable("mailbox has no stored password")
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

        # R-L2, on the bytes themselves and before a connection is opened. It
        # raises, and the send path holds the message.
        unsubscribe_gate.check_wire(msg.as_bytes(), message)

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
                           self._account.id, _log_reason(exc))

        # The recipient has it; now file a copy in the mailbox's own Sent
        # folder. SMTP writes nothing there (docs/features/smtp-sent-folder.md)
        # and these bytes are the ones that were actually sent, compliance
        # headers included -- a rebuild could differ from what was delivered.
        # Never raises, never resends, and a failure is recorded on the row:
        # an uncopied message is still a delivered message.
        self._file_sent_copy(msg)

        provider_id = msg["Message-ID"]
        return SendResult(
            ok=True,
            provider_message_id=provider_id,
            rfc_message_id=provider_id,
        )

    def _file_sent_copy(self, msg) -> None:
        """Put the sent bytes in the mailbox's Sent folder, if a session was
        handed in. No session (an older caller, a health check) means no row
        to record the outcome on, so the copy is skipped rather than filed
        silently."""
        if self._session is None:
            return
        try:
            from app.services import smtp_sent_folder  # noqa: PLC0415

            smtp_sent_folder.file_sent_copy(
                self._session, self._account, msg.as_bytes())
        except Exception as exc:  # noqa: BLE001 - a copy must not break a send
            logger.warning("smtp: filing the sent copy failed for account %s: %s",
                           self._account.id, type(exc).__name__)

    @staticmethod
    def _mailbox_unusable(error: str) -> SendResult:
        """The MAILBOX is at fault, not the message: transient for the message
        (it stays scheduled); the send path takes the mailbox out of rotation."""
        return SendResult(ok=False, error=error, raw={"mailbox_unusable": True})

    def _send_failure(self, exc: Exception, phase: str, message: OutboundMessage) -> SendResult:
        if isinstance(exc, smtplib.SMTPAuthenticationError):
            logger.warning("smtp: auth failed for account %s: %s", self._account.id,
                           _log_reason(exc))
            return self._mailbox_unusable(f"SMTP auth failed: {exc.smtp_error}")
        if isinstance(exc, smtplib.SMTPRecipientsRefused):
            # The refusal's text IS the recipient address (a dict keyed by it).
            logger.warning("smtp: recipient refused by the server for account %s",
                           self._account.id)
            return SendResult(ok=False, error="recipient refused", permanent_failure=True)
        logger.warning("smtp: send failed for account %s: %s", self._account.id,
                       _log_reason(exc))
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
        """Inbound mail for this mailbox, read over IMAP (app/services/smtp_inbox.py).

        Returns `[]` rather than raising when the mailbox cannot be read, or
        when no session was supplied: a reply poll that cannot reach one
        mailbox must not stop the others. The stateful poll that advances the
        UID watermark and records the reason is `smtp_inbox.poll_account`.
        """
        if self._session is None:
            logger.warning("smtp: fetch_replies without a session for account %s "
                           "- no replies read", self._account.id)
            return []
        from app.services import smtp_inbox  # noqa: PLC0415

        try:
            return smtp_inbox.fetch_replies(self._session, self._account, since=since)
        except smtp_inbox.ImapUnavailable as exc:
            logger.warning("smtp: inbox unreadable for account %s: %s",
                           self._account.id, exc.reason)
            return []

    def status(self, provider_message_id: str) -> dict:
        return {}

    def health_check(self) -> bool:
        if not self._account.smtp_password_ciphertext:
            return False     # removed: the password was erased, nothing to try
        try:
            password = decrypt_str(self._account.smtp_password_ciphertext)
            if self._account.use_tls:
                ctx = ssl.create_default_context()
                with smtplib.SMTP(self._account.smtp_host, self._account.smtp_port,
                                  timeout=10) as conn:
                    conn.starttls(context=ctx)
                    conn.login(self._account.smtp_username, password)
            else:
                with smtplib.SMTP_SSL(self._account.smtp_host, self._account.smtp_port,
                                      timeout=10) as conn:
                    conn.login(self._account.smtp_username, password)
            return True
        except Exception as exc:
            # WARNING, not debug: production runs above debug level, so the
            # real cause (the thing health_check's fixed-text response hides
            # from the caller, by design) was never reaching the log stream
            # either -- every failure looked identical with no way to tell a
            # genuine bad host/password from, say, a blocked outbound port.
            # _log_reason never includes the exception's own text (R-S5).
            logger.warning("smtp health_check failed: %s", _log_reason(exc))
            return False
