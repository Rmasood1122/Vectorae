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
            return SendResult(ok=False, error="credential decrypt failed",
                              permanent_failure=True)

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
        # text, and a "<" in it ("<5%") must not turn it into HTML.
        msg.set_content(message.body)

        try:
            if self._account.use_tls:
                context = ssl.create_default_context()
                with smtplib.SMTP(self._account.smtp_host, self._account.smtp_port,
                                  timeout=30) as conn:
                    conn.starttls(context=context)
                    conn.login(self._account.smtp_username, password)
                    conn.send_message(msg)
            else:
                with smtplib.SMTP_SSL(self._account.smtp_host, self._account.smtp_port,
                                      timeout=30) as conn:
                    conn.login(self._account.smtp_username, password)
                    conn.send_message(msg)
        except smtplib.SMTPAuthenticationError as exc:
            logger.warning("smtp: auth failed for account %s: %s", self._account.id, exc)
            return SendResult(ok=False, error=f"SMTP auth failed: {exc.smtp_error}",
                              permanent_failure=True)
        except smtplib.SMTPRecipientsRefused as exc:
            logger.warning("smtp: recipient refused %s: %s", message.to_address, exc)
            return SendResult(ok=False, error="recipient refused",
                              permanent_failure=True)
        except (smtplib.SMTPException, OSError) as exc:
            logger.warning("smtp: send failed for account %s: %s", self._account.id, exc)
            return SendResult(ok=False, error=str(exc))

        provider_id = msg["Message-ID"]
        return SendResult(
            ok=True,
            provider_message_id=provider_id,
            rfc_message_id=provider_id,
        )

    def fetch_replies(self, since: datetime | None = None) -> list[InboundMessage]:
        # Custom SMTP accounts do not poll for replies in this version.
        return []

    def status(self, provider_message_id: str) -> dict:
        return {}

    def health_check(self) -> bool:
        try:
            password = decrypt_str(self._account.smtp_password_ciphertext)
            if self._account.use_tls:
                ctx = ssl.create_default_context()
                with smtplib.SMTP(self._account.smtp_host, self._account.smtp_port,
                                  timeout=10) as conn:
                    conn.starttls(ctx)
                    conn.login(self._account.smtp_username, password)
            else:
                with smtplib.SMTP_SSL(self._account.smtp_host, self._account.smtp_port,
                                      timeout=10) as conn:
                    conn.login(self._account.smtp_username, password)
            return True
        except Exception as exc:
            logger.debug("smtp health_check failed: %s", exc)
            return False
