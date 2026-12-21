"""Connect a Cloudflare Email Service sending domain as a custom SMTP mailbox.

Cloudflare's outbound SMTP is a plain SMTP account with three fixed facts:
host `smtp.mx.cloudflare.net`, implicit TLS on port 465, and the literal
username `api_token` with a Cloudflare API token in the password field
(needs the "Email Sending: Edit" permission). Source: Cloudflare Email
Service SMTP docs (developers.cloudflare.com/email-service/api/send-emails/smtp/),
read via search summary on 2026-12-21; the primary page could not be fetched
from this session, so re-verify the host, port and username before relying on it.

So this module adds no sending code. It builds the payload for the existing
`POST /smtp-accounts` route, which already sends through `smtp_channel`, and
sets `use_tls=False`: in that model `use_tls=True` means STARTTLS, and False
means implicit TLS (`smtplib.SMTP_SSL`).

The token is a secret (R-S1): it is never logged, stored in a constant, or
echoed in an error message.
"""

from __future__ import annotations

import re

CLOUDFLARE_SMTP_HOST = "smtp.mx.cloudflare.net"
CLOUDFLARE_SMTP_PORT = 465
CLOUDFLARE_SMTP_USERNAME = "api_token"

_EMAIL = re.compile(r"^[^@\s]+@([^@\s]+\.[^@\s]+)$")


class CloudflareSmtpError(ValueError):
    """The sender address or token cannot be used. The message is safe to show."""


def cloudflare_smtp_account(*, sender_email: str, api_token: str,
                            display_name: str | None = None,
                            daily_limit: int = 25) -> dict:
    """The JSON body for POST /smtp-accounts that connects Cloudflare sending.

    `sender_email` must be on a domain onboarded for Email Sending on the
    Cloudflare account that owns `api_token`; otherwise Cloudflare answers
    550 5.7.1 on send. Raises CloudflareSmtpError on a malformed address or an
    empty token, without echoing either value.
    """
    sender = (sender_email or "").strip()
    if not _EMAIL.match(sender):
        raise CloudflareSmtpError("sender address is not a valid email address")
    token = (api_token or "").strip()
    if not token:
        raise CloudflareSmtpError("a Cloudflare API token is required")
    return {
        "email_address": sender,
        "display_name": display_name,
        "smtp_host": CLOUDFLARE_SMTP_HOST,
        "smtp_port": CLOUDFLARE_SMTP_PORT,
        "smtp_username": CLOUDFLARE_SMTP_USERNAME,
        "smtp_password": token,
        "use_tls": False,
        "daily_limit": daily_limit,
    }
