"""SMTP outreach channel for custom email accounts.

Implements OutreachChannel for user-connected SMTP accounts
(CustomSmtpAccount). One instance per send call — no connection pooling
so we never leak an idle SMTP socket across Celery task boundaries.
"""

from __future__ import annotations

import logging
import re
import smtplib
import socket
import ssl
import uuid
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formataddr, formatdate

from sqlalchemy.orm import Session

from app.core.mime_policy import OUTBOUND_POLICY
from app.db.models import CustomSmtpAccount, GmailAccount
from app.integrations.outreach_base import (
    InboundMessage,
    OutboundMessage,
    OutreachChannel,
    SendResult,
)
from app.core.crypto import decrypt as decrypt_str, encrypt as encrypt_str
from app.services import unsubscribe_gate

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Signing in, and saying why a server refused
# (docs/features/mailbox-login-diagnosis.md)
#
# `smtplib.login` raises the LAST refusal: "535 wrong password" and then "554
# too many errors" was reported as 554. `sign_in` makes the same attempts and
# raises the first. `explain_login_failure` writes the owner's sentence: the
# server's numeric code, never its words, which can name an address (R-S5).
# ---------------------------------------------------------------------------

_ENHANCED_STATUS = re.compile(r"\b([245]\.\d{1,3}\.\d{1,3})\b")
#: "That method is not offered", not "wrong password": the next answer counts.
_METHOD_REFUSED = (500, 501, 502, 503, 504)
_BAD_PASSWORD = (534, 535)
#: Cloudflare Email signs every mailbox in with this name (`cloudflare_smtp`).
_FIXED_USERNAME = "api_token"

_TOO_MANY = re.compile(r"too many|\brate\b|throttl|try again|temporar", re.I)
_APP_PASSWORD = re.compile(r"app(?:lication)?[- ]?(?:specific )?password|2-?step|two-?factor", re.I)
_SWITCHED_OFF = re.compile(r"disabled|not enabled|not allowed|enable|suspend|blocked|restrict",
                           re.I)


def sign_in(conn: smtplib.SMTP, username: str, password: str) -> None:
    """`conn.login`, raising the first meaningful refusal instead of the last."""
    features = getattr(conn, "esmtp_features", None)
    if not isinstance(features, dict):      # a stand-in client, which has one answer
        conn.login(username, password)
        return
    conn.ehlo_or_helo_if_needed()
    features = conn.esmtp_features          # EHLO replaces the dict
    offered = features.get("auth")
    methods = offered.split() if offered else []
    usable = [m for m in ("CRAM-MD5", "PLAIN", "LOGIN") if m in methods]
    if len(usable) < 2:
        conn.login(username, password)
        return
    first: smtplib.SMTPAuthenticationError | None = None
    try:
        for method in usable:
            features["auth"] = method
            try:
                conn.login(username, password)
                return
            except smtplib.SMTPAuthenticationError as exc:
                if first is None or first.smtp_code in _METHOD_REFUSED:
                    first = exc
            except (smtplib.SMTPException, OSError):
                if first is None:
                    raise
                break       # it hung up after refusing us: the refusal is the reason
    finally:
        features["auth"] = offered
    raise first


def is_temporary(exc: Exception) -> bool:
    """A 4xx answer to a login: the server is busy or limiting us. It says
    nothing about the password."""
    code = getattr(exc, "smtp_code", None)
    return isinstance(code, int) and 400 <= code < 500


def enhanced_status(exc: Exception) -> str | None:
    """The RFC 3463 code in a refused login, such as 5.7.8."""
    if not isinstance(exc, smtplib.SMTPAuthenticationError):
        return None
    found = _ENHANCED_STATUS.search(_words(exc))
    return found.group(1) if found else None


def _words(exc: smtplib.SMTPAuthenticationError) -> str:
    raw = exc.smtp_error
    return raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw or "")


def explain_login_failure(exc: Exception, *, username: str, email_address: str) -> str:
    """Why the login failed and what to do, for the owner's screen."""
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return _refused(exc, username, email_address)
    if isinstance(exc, socket.gaierror):
        return "The SMTP host name does not exist. Check the host for a typing mistake."
    if isinstance(exc, ssl.SSLCertVerificationError):
        return ("The server's security certificate is not valid for this host name. Use the "
                "exact SMTP host your provider gives.")
    if isinstance(exc, (ssl.SSLError, smtplib.SMTPNotSupportedError)):
        return ("The encryption setting does not match the port. Use Implicit TLS / SSL with "
                "port 465, or STARTTLS with port 587.")
    if isinstance(exc, UnicodeEncodeError):
        return ("The username or password has a character that email servers do not accept, "
                "often an invisible one copied with it. Type it by hand.")
    if isinstance(exc, (smtplib.SMTPException, OSError)):
        return ("The mail server did not answer or closed the connection. Check the host, the "
                "port and the encryption setting. If they are right, the provider may be "
                "limiting logins from our server: wait 15 minutes and test again.")
    return "The stored password could not be used. Enter it again."


def _refused(exc: smtplib.SMTPAuthenticationError, username: str, email_address: str) -> str:
    text = _words(exc)
    who = ""
    if username.strip().lower() not in (email_address.strip().lower(), _FIXED_USERNAME):
        who = (f" It signed in with the username \"{username}\", which is not the mailbox "
               "address. Most providers need the full address: correct it in this mailbox's login.")
    if is_temporary(exc) or _TOO_MANY.search(text):
        why = ("The mail server is limiting logins just now. This does not mean the password is "
               "wrong. Wait 15 minutes, then test one mailbox at a time")
    elif _APP_PASSWORD.search(text):
        why = ("The mail server wants an app password, not the normal password. Create one in "
               "the mailbox's security settings")
    elif _SWITCHED_OFF.search(text):
        why = ("The mail server blocks outside apps for this mailbox. Switch on SMTP and IMAP "
               "access in the provider's settings")
    elif exc.smtp_code in _BAD_PASSWORD:
        why = ("The mail server says the username or password is wrong. If both are right, the "
               "provider may need an app password, or SMTP access switched on")
    else:
        why = ("The mail server refused the login, but not with the usual wrong-password code. "
               "Check that SMTP and IMAP access is switched on for this mailbox, then ask the "
               "provider what this code means")
    return f"{why} (code {exc.smtp_code}).{who}"


def _log_reason(exc: Exception) -> str:
    """What a LOG line says about an SMTP failure: the exception's type and
    the server's numeric codes. Never its text -- a server's reply names the
    mailbox (SMTPSenderRefused) or the recipient, and can quote the message
    (R-S5). What the send path decides from the exception is unchanged."""
    code = getattr(exc, "smtp_code", None)
    if not isinstance(code, int):
        return type(exc).__name__
    exact = enhanced_status(exc)
    return f"{type(exc).__name__} (SMTP {code}{' ' + exact if exact else ''})"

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
        #: Why the last `health_check` failed, for the owner's screen.
        self.login_problem: str | None = None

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
                sign_in(conn, self._account.smtp_username, password)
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

    def send_to_own_gmail(self, gmail: GmailAccount, *, subject: str, body: str,
                          headers: dict | None = None) -> None:
        """One mailbox-test email to the Gmail its owner connected
        (mailbox_round_trip.py). Raises what smtplib raises.

        Not a commercial email, so it carries no unsubscribe link. That is only
        safe because the recipient is not an argument: it is the address of a
        connected Gmail of the SAME owner, never a lead (R-L1, R-L2)."""
        if gmail.user_id != self._account.user_id or not gmail.email_address:
            raise SmtpChannelError("a mailbox test only writes to its owner's own Gmail")
        account = self._account
        password = decrypt_str(account.smtp_password_ciphertext)
        msg = EmailMessage(policy=OUTBOUND_POLICY)
        msg["From"] = (formataddr((account.display_name, account.email_address))
                       if account.display_name else account.email_address)
        msg["To"] = gmail.email_address
        msg["Subject"] = subject
        msg["Date"] = formatdate()
        msg["Message-ID"] = f"<{uuid.uuid4()}@{account.smtp_host}>"
        for name, value in (headers or {}).items():
            msg[name] = value
        msg.set_content(body)
        accepted = False
        try:
            with (smtplib.SMTP(account.smtp_host, account.smtp_port, timeout=30)
                  if account.use_tls
                  else smtplib.SMTP_SSL(account.smtp_host, account.smtp_port,
                                        timeout=30)) as conn:
                if account.use_tls:
                    conn.starttls(context=ssl.create_default_context())
                sign_in(conn, account.smtp_username, password)
                conn.send_message(msg)
                accepted = True
        except (smtplib.SMTPException, OSError):
            if not accepted:      # else only the QUIT failed; the email is on its way
                raise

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
        # A 4xx answer to the login ("try again later") is not a wrong password:
        # it falls through to a transient failure and the mailbox stays on.
        if isinstance(exc, smtplib.SMTPAuthenticationError) and not is_temporary(exc):
            logger.warning("smtp: auth failed for account %s: %s", self._account.id,
                           _log_reason(exc))
            return self._mailbox_unusable(f"SMTP auth failed: {exc.smtp_error}")
        if isinstance(exc, smtplib.SMTPRecipientsRefused):
            # The refusal's text IS the recipient address (a dict keyed by it).
            logger.warning("smtp: recipient refused by the server for account %s",
                           self._account.id)
            return _recipient_refused(exc.recipients)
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
        self.login_problem = None
        if not self._account.smtp_password_ciphertext:
            return False     # removed: the password was erased, nothing to try
        try:
            password = decrypt_str(self._account.smtp_password_ciphertext)
            if self._account.use_tls:
                ctx = ssl.create_default_context()
                with smtplib.SMTP(self._account.smtp_host, self._account.smtp_port,
                                  timeout=10) as conn:
                    conn.starttls(context=ctx)
                    sign_in(conn, self._account.smtp_username, password)
            else:
                with smtplib.SMTP_SSL(self._account.smtp_host, self._account.smtp_port,
                                      timeout=10) as conn:
                    sign_in(conn, self._account.smtp_username, password)
            return True
        except Exception as exc:
            # WARNING, not debug: production runs above debug level, so the
            # real cause (the thing health_check's fixed-text response hides
            # from the caller, by design) was never reaching the log stream
            # either -- every failure looked identical with no way to tell a
            # genuine bad host/password from, say, a blocked outbound port.
            # _log_reason never includes the exception's own text (R-S5).
            logger.warning("smtp health_check failed: %s", _log_reason(exc))
            self.login_problem = explain_login_failure(
                exc, username=self._account.smtp_username,
                email_address=self._account.email_address)
            return False


_ENHANCED_STATUS = re.compile(r"\b([245]\.\d{1,3}\.\d{1,3})\b")
#: Addresses that do not exist (5.1.x) or are switched off (5.2.1). 5.1.7 and
#: 5.1.8 are about the SENDER's address.
_DEAD_ADDRESS = re.compile(r"5\.(?:1\.(?![78]$)\d+|2\.1)$")
#: Replies that say "no such mailbox" when a server gives no enhanced code,
#: unless their text is about us.
_DEAD_ADDRESS_CODES = (550, 551, 553)
_ABOUT_THE_SENDER = re.compile(
    r"spam|block|black ?list|blocklist|policy|reputation|denied|relay|authenticat|spf|dkim|"
    r"dmarc|sender|sending|quota|limit|exceeded|too many|suspend", re.IGNORECASE)
#: Codes that are about us whatever the text says: security and policy (5.7.x)
#: and our own address (5.1.7, 5.1.8).
_OUR_CODES = re.compile(r"5\.(?:7\.\d+|1\.[78])$")
#: Codes about the recipient's address or mailbox ("5.2.2 over quota").
_THEIR_CODES = re.compile(r"5\.[12]\.\d+$")


def _recipient_refused(recipients: dict) -> SendResult:
    """The server refused the address before it took the email, so nothing was
    sent. A 4xx answer is temporary. So is a refusal because of OUR mailbox (a
    sending quota, a reputation or relay rule): it says nothing about the
    person, and the failure ranks this mailbox behind the healthy ones
    (custom_smtp_service.open_failures). Any other 5xx answer is final, and
    raw["dead_address"] says when it is about the address itself and not about
    a full mailbox. The address is never in the text."""
    answer = next(iter((recipients or {}).values()), None)
    code, text = answer if isinstance(answer, tuple) and len(answer) == 2 else (None, b"")
    text = text.decode("utf-8", "replace") if isinstance(text, bytes) else str(text or "")
    found = _ENHANCED_STATUS.search(text)
    status = found.group(1) if found else None
    said = " ".join(str(part) for part in (code, status) if part)
    if isinstance(code, int) and 400 <= code < 500:
        return SendResult(ok=False, error=f"recipient not accepted for now: {said}")
    if (_OUR_CODES.fullmatch(status or "")
            or not _THEIR_CODES.fullmatch(status or "") and _ABOUT_THE_SENDER.search(text)):
        return SendResult(ok=False, error=f"mailbox refused by its own server: {said}")
    dead = (bool(_DEAD_ADDRESS.fullmatch(status)) if status else code in _DEAD_ADDRESS_CODES)
    return SendResult(ok=False, permanent_failure=True,
                      error=f"recipient refused: {said}" if said else "recipient refused",
                      raw={"dead_address": status or str(code)} if dead else {})
