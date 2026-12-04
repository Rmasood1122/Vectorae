"""The single gateway for every transactional email Vectorae sends.

Before Feature 1 this codebase had NO way to send a system email at all.
app/integrations/gmail.py sends on behalf of a *customer's* connected Gmail
account as part of outreach; it is not, and must not become, the transport for
"here is your verification link" — that mail has to go out before the user has
connected anything, and it must come from Vectorae's own domain.

So: one function, `send_email`, and four interchangeable transports selected by
the EMAIL_PROVIDER setting.

    resend   HTTPS POST to api.resend.com.        Production.
    smtp     Plain SMTP.                          Mailtrap sandbox locally,
                                                  any relay in production.
    console  Prints the whole message to the  Local dev with no creds.
             developer's terminal, sends      REFUSED when APP_ENV is
             none.                            production (see below).
    memory   Appends to SENT_MESSAGES, sends none. The test suite asserts on it.

WHAT IS LOGGED (R-S5)
The "email sent" line carries the transport, the provider's message id and a
REFERENCE to the recipient (`recipient_ref`): a short keyed hash, the same
for the same address on this deployment, from which the address cannot be
read back. It never carries the address, the subject or the body -- these
emails are verification links, reset links and one-time codes, and a log
line is read by more people than the inbox is. A caller that knows the
account logs its user id itself.

The console transport is the one exception, on purpose: its whole job is to
show a developer the mail. So it must never run where the mail is real:
production start-up already refuses EMAIL_PROVIDER=console
(app/core/production_guard.py), and `_send_console` refuses again at send
time, which also covers a worker process that never ran the start-up check.
And it does not write to the application log at all: it prints through its
own logger (DEV_CONSOLE_LOGGER), which has its own stdout handler, does not
propagate, and is used only when APP_ENV is a development value
(app.config.DEBUG_ROUTE_ENVS). Anywhere else -- staging, a preview -- the
transport still sends nothing and says so in one line with no address,
subject or body.

WHAT AN ERROR CARRIES
`EmailSendError` is logged by its callers (`logger.error("... %s", exc)`),
so its text is safe by construction: a fixed sentence, the HTTP or SMTP
status code, and a category from a fixed vocabulary. The provider's
response body and the SMTP server's reply are NOT in it -- both quote the
recipient address -- and are not kept anywhere.

WHY THE PROVIDER IS EXPLICIT AND NOT INFERRED
A tempting design is "use Resend if RESEND_API_KEY is set, else log". That
fails silently in exactly the case that matters: a production deploy where the
key is missing or the variable name is misspelled keeps booting, keeps
answering health checks, and writes every user's verification link to a log
file nobody reads. Naming the transport means a misconfigured production
process raises at send time with a message that says which variable is wrong.

FAILURE POLICY
send_email raises EmailSendError on any transport failure. Callers decide
whether that is fatal. Signup deliberately does NOT let it be fatal — see
app/api/auth.py — because an account that was created and then 500'd because
the mail relay was briefly down is worse than an account that exists and needs
a resend click.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import smtplib
import ssl
import sys
from email.message import EmailMessage

import httpx

from app.config import settings
from app.core.exceptions import ClientHunterError

logger = logging.getLogger(__name__)

__all__ = [
    "EmailSendError",
    "SENT_MESSAGES",
    "recipient_ref",
    "send_email",
    "reset_sent_messages",
]

#: What `recipient_ref` answers when no reference can be computed.
NO_RECIPIENT_REF = "rcpt:-"


class EmailSendError(ClientHunterError):
    """The message could not be handed to the transport.

    The text is built here from fixed sentences, a status code and a
    category (`_category`), never from the provider's response or the SMTP
    server's reply, so logging it cannot print a recipient address. Still
    not for an API response as is (it names configuration variables)."""

    user_safe = False


#: A provider's own error category is used only when it looks like one: a
#: short lower-case identifier ("validation_error", "rate_limit_exceeded").
#: Anything else -- a sentence, an address, a quoted field -- is dropped.
_CATEGORY = re.compile(r"[a-z][a-z0-9_]{1,39}")

_HTTP_CATEGORIES = {401: "unauthorized", 403: "forbidden", 404: "not_found",
                    409: "conflict", 422: "validation_error", 429: "rate_limited"}


def _category(status_code: int, provider_name: object = None) -> str:
    """A fixed-vocabulary reason for an HTTP refusal: the provider's error
    `name` when it is a plain identifier, else one derived from the status."""
    if isinstance(provider_name, str) and _CATEGORY.fullmatch(provider_name):
        return provider_name
    if status_code in _HTTP_CATEGORIES:
        return _HTTP_CATEGORIES[status_code]
    return "provider_error" if status_code >= 500 else "rejected"


# In-process capture for EMAIL_PROVIDER=memory. Tests read this; nothing in
# production ever does. A module-level list is intentional — it must survive
# across the request boundary so a test can POST /auth/signup and then look.
SENT_MESSAGES: list[dict] = []


def reset_sent_messages() -> None:
    """Clear the memory transport. Call between tests."""
    SENT_MESSAGES.clear()


def recipient_ref(address: str | None) -> str:
    """A stable reference to a recipient for LOG lines: `rcpt:` and twelve
    hex characters of an HMAC of the lower-cased address under the
    deployment's one signing key (app.services.auth._secret -- the key
    phone_verification and two_step already hash with; no new secret).

    The same address always gives the same reference, so the lines about one
    recipient can be found; the address cannot be read back from it, and
    without the key it cannot be confirmed by guessing either. Never raises:
    a log line must not fail a send."""
    value = (address or "").strip().lower()
    if not value:
        return NO_RECIPIENT_REF
    try:
        from app.services.auth import _secret  # noqa: PLC0415 -- the one signing key

        digest = hmac.new(_secret().encode(), b"email-log-ref:" + value.encode("utf-8"),
                          hashlib.sha256).hexdigest()
    except Exception:  # noqa: BLE001 -- no key, no reference; the send goes on
        return NO_RECIPIENT_REF
    return f"rcpt:{digest[:12]}"


#: The console transport's own logger. NOT the application log: it does not
#: propagate, and its one handler writes to stdout. Used only in development.
DEV_CONSOLE_LOGGER = "vectorae.dev.console_mail"


def _is_development() -> bool:
    """APP_ENV is one of the development values (the list that also gates
    the debug routes). Unset means the settings default."""
    from app.config import DEBUG_ROUTE_ENVS  # noqa: PLC0415

    env = (os.getenv("APP_ENV", "") or settings.app_env or "").strip().lower()
    return env in DEBUG_ROUTE_ENVS


def _dev_console_logger() -> logging.Logger:
    dev = logging.getLogger(DEV_CONSOLE_LOGGER)
    dev.propagate = False               # never the application log
    dev.setLevel(logging.INFO)
    if not any(getattr(h, "_dev_console", False) for h in dev.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler._dev_console = True  # type: ignore[attr-defined]
        handler.setFormatter(logging.Formatter("%(message)s"))
        dev.addHandler(handler)
    for handler in dev.handlers:        # stdout as it is NOW (it can be replaced)
        if getattr(handler, "_dev_console", False):
            handler.setStream(sys.stdout)
    return dev


def _from_header() -> str:
    name = (settings.email_from_name or "").strip()
    addr = (settings.email_from or "").strip()
    if not addr:
        raise EmailSendError(
            "EMAIL_FROM is not set — there is no address to send from"
        )
    return f"{name} <{addr}>" if name else addr


# --------------------------------------------------------------------------
# Transports
# --------------------------------------------------------------------------


def _send_resend(to: str, subject: str, html: str, text: str) -> str:
    if not settings.resend_api_key:
        raise EmailSendError(
            "EMAIL_PROVIDER=resend but RESEND_API_KEY is empty. Set it in the "
            "environment (Render dashboard in production, .env locally)."
        )
    payload = {
        "from": _from_header(),
        "to": [to],
        "subject": subject,
        "html": html,
        "text": text,
    }
    try:
        resp = httpx.post(
            settings.resend_api_url,
            json=payload,
            headers={"Authorization": f"Bearer {settings.resend_api_key}"},
            timeout=settings.email_send_timeout_seconds,
        )
    except httpx.HTTPError as exc:
        # The exception's own text can quote the request; its type cannot.
        raise EmailSendError(
            f"resend request failed: {type(exc).__name__}") from None
    if resp.status_code >= 400:
        # Resend's reason is its error `name` (validation_error,
        # missing_api_key, rate_limit_exceeded ...). Its `message` and the
        # raw body quote the recipient, so neither is read into the error.
        try:
            provider_name = resp.json().get("name")
        except (ValueError, AttributeError):
            provider_name = None
        raise EmailSendError(
            f"resend rejected the message: HTTP {resp.status_code} "
            f"({_category(resp.status_code, provider_name)})"
        )
    try:
        message_id = resp.json().get("id", "")
    except ValueError:
        message_id = ""
    return message_id


def _send_smtp(to: str, subject: str, html: str, text: str) -> str:
    if not settings.smtp_host:
        raise EmailSendError(
            "EMAIL_PROVIDER=smtp but SMTP_HOST is empty. For the Mailtrap "
            "sandbox set SMTP_HOST=sandbox.smtp.mailtrap.io and SMTP_PORT=2525."
        )
    from app.core.mime_policy import OUTBOUND_POLICY  # noqa: PLC0415

    message = EmailMessage(policy=OUTBOUND_POLICY)   # long headers go out raw
    message["From"] = _from_header()
    message["To"] = to
    message["Subject"] = subject
    message.set_content(text)
    message.add_alternative(html, subtype="html")
    try:
        with smtplib.SMTP(
            settings.smtp_host,
            settings.smtp_port,
            timeout=settings.email_send_timeout_seconds,
        ) as server:
            if settings.smtp_starttls:
                server.starttls(context=ssl.create_default_context())
            if settings.smtp_user:
                server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(message)
    except (smtplib.SMTPException, OSError) as exc:
        # An SMTP reply names the address it refused (SMTPRecipientsRefused
        # is a dict keyed by it): keep the type and the numeric code only.
        code = getattr(exc, "smtp_code", None)
        detail = f" (SMTP {code})" if isinstance(code, int) else ""
        raise EmailSendError(
            f"smtp send failed: {type(exc).__name__}{detail}") from None
    return ""


def _send_console(to: str, subject: str, html: str, text: str) -> str:
    # A development tool: it prints the address, the subject and the body --
    # verification links and one-time codes included. Never in production.
    from app.core.production_guard import is_production  # noqa: PLC0415

    if is_production():
        raise EmailSendError(
            "EMAIL_PROVIDER=console is refused in production: it delivers nothing and "
            "writes the whole message to the log. Set EMAIL_PROVIDER=resend (or smtp)."
        )
    if not _is_development():
        # Not production, not a developer's machine (staging, a preview):
        # nothing is sent and nothing of the message is printed.
        logger.warning(
            "EMAIL NOT SENT (EMAIL_PROVIDER=console) recipient=%s; the message is "
            "shown only when APP_ENV is a development value", recipient_ref(to))
        return ""
    _dev_console_logger().warning(
        "EMAIL NOT SENT (EMAIL_PROVIDER=console). to=%s subject=%s\n"
        "----- text body -----\n%s\n---------------------",
        to,
        subject,
        text,
    )
    return ""


def _send_memory(to: str, subject: str, html: str, text: str) -> str:
    SENT_MESSAGES.append(
        {"to": to, "subject": subject, "html": html, "text": text}
    )
    return f"memory-{len(SENT_MESSAGES)}"


_TRANSPORTS = {
    "resend": _send_resend,
    "smtp": _send_smtp,
    "console": _send_console,
    "memory": _send_memory,
}


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------


def send_email(*, to: str, subject: str, html: str, text: str) -> str:
    """Deliver one message. Returns the provider message id (may be empty).

    Raises EmailSendError if the configured transport rejects it, or if
    EMAIL_PROVIDER names a transport that does not exist — an unknown value is
    a configuration error, never a reason to quietly fall back to logging.
    """
    provider = (settings.email_provider or "").strip().lower()
    transport = _TRANSPORTS.get(provider)
    if transport is None:
        raise EmailSendError(
            f"EMAIL_PROVIDER={provider!r} is not a known transport. "
            f"Valid values: {', '.join(sorted(_TRANSPORTS))}."
        )
    message_id = transport(to, subject, html, text)
    # No address, no subject, no body (see "WHAT IS LOGGED" above).
    logger.info(
        "email sent provider=%s recipient=%s message_id=%s",
        provider,
        recipient_ref(to),
        message_id or "-",
    )
    return message_id
