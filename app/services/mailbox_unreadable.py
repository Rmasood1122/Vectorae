"""Telling an owner that a connected mailbox cannot be read.

While it cannot, a reply, a stop request and a bounce in that mailbox are not
seen: the sequence goes on writing to somebody who asked it to stop. Until this
existed the reason went to a column and a log line that nobody reads. Now the
owner gets ONE notice per mailbox and outage, in the app and Slack (event_bus) and
by email, because an owner with neither would hear nothing. It says what is being
missed and how to repair it. The next successful read ends the
outage, so a later one is reported again.

A refused sign-in is reported at once, because waiting does not repair it. A
server that did not answer is reported when it has not answered three times.

State lives in Redis (no column, no migration); when Redis cannot be reached,
this process remembers. Nothing here stops a mailbox from sending, and nothing
raises. No address reaches a log (R-S5): only the kind, the id and the reason.
Spec: docs/features/reply-and-bounce-reading.md
"""

from __future__ import annotations

import json
from html import escape

import httpx
from sqlalchemy.orm import object_session

from app.config import settings
from app.core import redis_client
from app.core.logging import get_logger
from app.db.models import User

logger = get_logger("services.mailbox_unreadable")

EVENT = "deliverability_warning"
LINK = "/settings?tab=integrations"
#: Renewed by every failing poll; it only clears what a deleted mailbox left.
TTL_SECONDS = 30 * 24 * 3600
#: Polls in a row before a server that does not answer is worth a notice.
PATIENCE = 3
#: A message that fails this many polls (a day of them) is passed, and reported:
#: held for ever it would hide everything behind it.
GIVE_UP_AFTER = 48

GMAIL_REFUSED = "Google refused the stored sign-in"
GMAIL_UNAVAILABLE = "Gmail could not be read"

#: This process's copy of the counters, for when Redis is down.
_local: dict[str, int] = {}


def refused_sign_in(exc: BaseException) -> bool:
    """Whether a failed read is one only the owner can repair: the provider
    refused the refresh token, or the stored one cannot be used."""
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (400, 401)
    if getattr(exc, "status", None) == 401:
        return True
    return isinstance(exc, (ValueError, KeyError)) and not isinstance(exc, json.JSONDecodeError)


def _key(kind: str, account_id, what: str) -> str:
    return f"mailbox-unreadable:{kind}:{account_id}:{what}"


def _count(key: str) -> int:
    """This failure's number, counted from the last success."""
    try:
        store = redis_client.get_sync_redis()
        number = int(store.incr(key))
        store.expire(key, TTL_SECONDS)
        return number
    except Exception:  # noqa: BLE001 -- Redis is down: what this process knows
        _local[key] = _local.get(key, 0) + 1
        return _local[key]


def _known(key: str) -> int:
    """How often this was counted since the last success, without counting."""
    try:
        return int(redis_client.get_sync_redis().get(key) or 0)
    except Exception:  # noqa: BLE001
        return _local.get(key, 0)


def _forget(*keys: str) -> None:
    for key in keys:
        _local.pop(key, None)
    try:
        redis_client.get_sync_redis().delete(*keys)
    except Exception as exc:  # noqa: BLE001
        logger.warning("mailbox_notice_not_cleared", error_type=type(exc).__name__)


# --------------------------------------------------------------------------
# What to say
# --------------------------------------------------------------------------


def _remedy(kind: str, account, reason: str) -> tuple[str, str, bool]:
    """(why, how to repair it, whether waiting may repair it)."""
    from app.services import ms365_inbox, smtp_inbox  # noqa: PLC0415

    if kind == "gmail":
        if reason == GMAIL_REFUSED:
            return ("Google no longer accepts the connection to it",
                    "Open Settings, Integrations and press Reconnect next to Gmail.", False)
        return ("Gmail has not answered", "If this lasts, open Settings, Integrations and "
                "press Reconnect next to Gmail.", True)
    if kind == "ms365":
        press = "Open Settings, Integrations and press Reconnect next to Microsoft 365"
        if reason == ms365_inbox.ERROR_NO_CONSENT:
            return ("the connection does not include permission to read mail",
                    f"{press}, and accept the permission to read mail.", False)
        if reason == ms365_inbox.ERROR_TOKEN:
            return "Microsoft no longer accepts the connection to it", f"{press}.", False
        return "Microsoft has not answered", f"If this lasts: {press[0].lower()}{press[1:]}.", True
    try:
        host = smtp_inbox.imap_endpoint(account)[0].lower()
    except smtp_inbox.ImapUnavailable:
        host = ""
    if host == "outlook.office365.com":
        return ("Microsoft does not let a password read mail",
                "Open Settings, Integrations and connect this mailbox under Microsoft 365.",
                reason != smtp_inbox.ERROR_LOGIN)
    password = ("open Settings, Integrations, pause this mailbox, press Re-enter password and "
                "switch it back on.")
    server = ("Ask your mail provider for the IMAP server of this mailbox. To change it, open "
              "Settings, Integrations, remove the mailbox and add it again with that server as "
              "the reply inbox host.")
    if reason == smtp_inbox.ERROR_LOGIN:
        return ("its mail server refused the login for reading (IMAP)",
                "Check that IMAP is switched on at your mail provider. If the password has "
                f"changed, {password}", False)
    if reason in (smtp_inbox.ERROR_NO_PASSWORD, smtp_inbox.ERROR_DECRYPT):
        return "its stored password cannot be used", f"To repair it, {password}", False
    if reason == smtp_inbox.ERROR_NO_HOST:
        return "it has no server for reading (IMAP)", server, False
    return "its mail server for reading (IMAP) has not answered", server, True


# --------------------------------------------------------------------------
# The outage
# --------------------------------------------------------------------------


def failed(kind: str, account, reason: str) -> bool:
    """One poll could not read this mailbox. True when the owner was told now."""
    why, repair, may_pass = _remedy(kind, account, reason)
    failures = _count(_key(kind, account.id, "failures"))
    if reason == GMAIL_REFUSED:
        _count(_key(kind, account.id, "refused"))     # GmailAccount has no error column
    if may_pass and failures < PATIENCE:
        return False
    # Two marks, so an email that fails is tried again and the app is not.
    told, mailed = _key(kind, account.id, "told"), _key(kind, account.id, "mailed")
    in_app, by_mail = _count(told) == 1, _count(mailed) == 1
    if not in_app and not by_mail:
        return False
    title, lines = "Replies are being missed", [
        f"Vectorae cannot read the inbox of {account.email_address or 'a connected mailbox'}: "
        f"{why}.",
        "Replies and stop requests that arrive there are being missed, and people who asked "
        "you to stop may be written to again.",
        repair,
        "Until it works, read that inbox yourself and unsubscribe everyone who asks to stop."]
    if in_app:
        in_app = _tell(account, title, lines, {"mailbox": kind, "accountId": str(account.id)})
        if not in_app:
            _forget(told)             # nobody heard it: the next poll tries again
    if by_mail:
        by_mail = _mail(account, title, lines)
        if by_mail is None:
            _forget(mailed)
    if in_app or by_mail:
        logger.warning("mailbox_unreadable_notice", kind=kind, account_id=str(account.id),
                       reason=reason, in_app=in_app, by_mail=bool(by_mail))
    return bool(in_app or by_mail)


def outage(kind: str, account, reason: str | None) -> tuple[str, str] | None:
    """(why, how to repair it) while this mailbox cannot be read, else None.
    `reason` is what its row stores; Gmail's row stores none. For the Doctor."""
    failures = _known(_key(kind, account.id, "failures"))
    if kind == "gmail" and failures:
        refused = _known(_key(kind, account.id, "refused"))
        reason = GMAIL_REFUSED if refused else GMAIL_UNAVAILABLE
    if not reason:
        return None
    why, repair, may_pass = _remedy(kind, account, reason)
    return None if may_pass and failures < PATIENCE else (why, repair)


def recovered(kind: str, account_id) -> None:
    """The mailbox was read: the outage, if there was one, is over."""
    _forget(*(_key(kind, account_id, what)
              for what in ("failures", "refused", "told", "mailed")))


def give_up(kind: str, account, message_ref) -> bool:
    """One message failed again. True when it has failed for a day and the poll
    should pass it; its owner is told to look at it."""
    key = _key(kind, account.id, f"message:{message_ref}")
    if _count(key) < GIVE_UP_AFTER:
        return False
    title, lines = "One email could not be read", [
        f"An email in the inbox of {account.email_address or 'a connected mailbox'} could not "
        "be processed, and Vectorae has stopped trying.",
        "Open that inbox and look at the emails of the last two days. If somebody replied or "
        "asked you to stop, handle it by hand."]
    _tell(account, title, lines, {"mailbox": kind, "accountId": str(account.id)})
    _mail(account, title, lines)
    logger.error("mailbox_message_given_up", kind=kind, account_id=str(account.id))
    _forget(key)
    return True


def _tell(account, title: str, lines: list[str], data: dict) -> bool:
    """True when the notice was handed over for delivery."""
    from app.workers import notification_tasks  # noqa: PLC0415

    try:
        # No webhook payload: the mailbox address is for its owner only.
        return bool(notification_tasks.enqueue_event(
            account.user_id, EVENT, title=title, body=" ".join(lines), deep_link=LINK,
            data=data, webhook_payload=None))
    except Exception as exc:  # noqa: BLE001
        logger.warning("mailbox_notice_not_sent", account_id=str(account.id),
                       error_type=type(exc).__name__)
        return False


def _mail(account, title: str, lines: list[str]) -> bool | None:
    """The same words by email to the account's owner. True when sent, False
    when there is nobody to mail (suspended, address not proven), None when it
    failed and is worth another try. A service mail: no marketing, no lead."""
    from app.services import email_sender, run_recipients  # noqa: PLC0415

    try:
        session = object_session(account)
        owner = session.get(User, account.user_id) if session is not None else None
        if not run_recipients.mailable(owner):
            return False
        page = f"{settings.frontend_url.rstrip('/')}{LINK}"
        email_sender.send_email(
            to=owner.email, subject=f"Vectorae: {title[0].lower()}{title[1:]}",
            text="\n\n".join([*lines, f"Settings: {page}"]),
            html="".join(f"<p>{escape(line)}</p>" for line in lines)
            + f'<p><a href="{escape(page, quote=True)}">Open Settings</a></p>')
        return True
    except Exception as exc:  # noqa: BLE001 -- the text of the error can hold an address
        logger.warning("mailbox_notice_not_mailed", account_id=str(account.id),
                       error_type=type(exc).__name__)
        return None
