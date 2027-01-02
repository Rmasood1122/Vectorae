"""The full test of a custom mailbox: can it send, be read, and answer?

A login proves only that the password is right. A mailbox that sends but cannot
be read misses every reply and every "stop". So the test does what a
conversation does, with the Gmail connected in the same workspace:

  1. the mailbox emails that Gmail        (stage to_gmail until it arrives)
  2. that Gmail replies                   (stage to_mailbox until it arrives)
  3. Vectorae reads the reply over IMAP, as the reply poll does
  4. the mailbox answers it, and the test has passed

NOTHING WAITS HERE. Mail takes seconds to minutes and there is one worker slot,
so `start` and `advance` each do one short step and the page calls `advance`
until the test ends. Closing the page ends the test: nothing more is sent.

State is one Redis key per mailbox with a short life. A stage is written BEFORE
the email it sends, so a call that dies half-way ends the test instead of
sending twice.

Both emails go only between two mailboxes of one owner (the senders enforce it),
have no `messages` row and so do not count against the daily limit. A failed
test never switches a mailbox off.

Spec: docs/features/mailbox-round-trip-test.md
"""

from __future__ import annotations

import json
import time
import uuid

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import redis_client
from app.core.logging import get_logger
from app.db.models import CustomSmtpAccount, GmailAccount
from app.integrations import gmail as gmail_api
from app.services import email_threading, mailbox_unreadable, smtp_inbox
from app.services.smtp_channel import SmtpChannel

logger = get_logger(__name__)

#: How long one email may take to arrive before the test gives up on it.
ARRIVAL_SECONDS = 300
STATE_TTL_SECONDS = 1800
LOCK_SECONDS = 180

RUNNING, PASSED, FAILED = "running", "passed", "failed"
TO_GMAIL, REPLYING, TO_MAILBOX, ANSWERING = "to_gmail", "replying", "to_mailbox", "answering"

_UNREADABLE = {
    smtp_inbox.ERROR_LOGIN: "the mail server refused the login for reading (IMAP). "
                             "Many providers keep IMAP switched off until you turn it on in "
                             "the mailbox's settings",
    smtp_inbox.ERROR_CONNECT: ("the reply inbox server (IMAP) did not answer. Check the "
                               "reply inbox host and port"),
    smtp_inbox.ERROR_NO_HOST: "no reply inbox host (IMAP) is set",
    smtp_inbox.ERROR_SELECT: "the inbox could not be opened",
}
_GMAIL_REFUSED = ("Google refused the connection to {gmail}. Reconnect Gmail in Settings, "
                  "Integrations, then test again.")


class RoundTripNotFound(Exception):
    """No such test for this mailbox: it ended, expired or was replaced."""


class RoundTripUnavailable(Exception):
    """The state store did not answer, so nothing was sent."""


def _key(account_id, what: str = "state") -> str:
    return f"mailbox-round-trip:{account_id}:{what}"


def _store(call):
    try:
        return call(redis_client.get_sync_redis())
    except Exception as exc:  # noqa: BLE001 -- any Redis failure means the same here
        logger.warning("mailbox_round_trip_store_failed", error_type=type(exc).__name__)
        raise RoundTripUnavailable from None


def _save(account_id, state: dict, stage: str) -> None:
    state.update(stage=stage, since=time.time())
    _store(lambda r: r.set(_key(account_id), json.dumps(state), ex=STATE_TTL_SECONDS))


def _view(state: dict, message: str, status: str = RUNNING) -> dict:
    return {"run_id": state.get("run_id"), "status": status, "message": message,
            "warning": state.get("warning")}


def _end(account_id, state: dict, status: str, message: str) -> dict:
    """The verdict. The state goes with it, so a finished test cannot go on."""
    _store(lambda r: r.delete(_key(account_id)))
    logger.info("mailbox_round_trip_ended", account_id=str(account_id), status=status,
                stage=state.get("stage"))
    return _view(state, message, status)


def _own_gmail(session: Session, account: CustomSmtpAccount) -> GmailAccount | None:
    return session.execute(select(GmailAccount).where(
        GmailAccount.user_id == account.user_id)).scalar_one_or_none()


def _code(exc: Exception) -> str:
    """The numeric code only: a server's own text can name an address (R-S5)."""
    code = getattr(exc, "smtp_code", None)
    return f" (code {code})" if isinstance(code, int) else ""


def _unreadable(reason: str) -> str:
    return ("Vectorae cannot read replies in this mailbox: "
            f"{_UNREADABLE.get(reason, 'the stored password could not be used')}. "
            "Replies and stop requests sent to it would be missed.")


def start(session: Session, account: CustomSmtpAccount) -> dict:
    """Check both logins and the Gmail connection, then send the first email.
    What can be ruled out without sending an email is ruled out first."""
    none: dict = {}
    channel = SmtpChannel(account)
    if not channel.health_check():
        return _view(none, "The login for sending failed. " + (
            channel.login_problem or "Check the host, port, password and encryption setting."),
            FAILED)
    try:
        smtp_inbox._close(smtp_inbox.connect(account))
    except smtp_inbox.ImapUnavailable as exc:
        return _view(none, "The login for sending works, but " + _unreadable(exc.reason),
                     FAILED)
    logins = "Both logins work, but the test needs "
    gmail = _own_gmail(session, account)
    if gmail is None or not gmail.email_address:
        return _view(none, logins + "a Gmail to exchange emails with, and none is connected "
                     "in this workspace. Connect one in Settings, Integrations.", FAILED)
    if gmail.email_address.lower() == account.email_address.lower():
        return _view(none, logins + "a different Gmail: the connected one is this same "
                     "mailbox.", FAILED)
    try:
        gmail_api.get_valid_access_token(session, gmail)
    except Exception as exc:  # noqa: BLE001 -- a refusal or an outage, told apart below
        return _view(none, _gmail_problem(exc, gmail), FAILED)

    token = "vtest" + uuid.uuid4().hex[:16]
    state = {"run_id": uuid.uuid4().hex, "token": token, "warning": None}
    _save(account.id, state, TO_GMAIL)
    try:
        SmtpChannel(account).send_to_own_gmail(
            gmail, subject=f"Vectorae mailbox test {token}",
            body=("This is a test of your mailbox in Vectorae. It replies to itself; "
                  f"you do not need to do anything.\n\nTest code: {token}\n"))
    except OSError as exc:          # every smtplib error is one
        return _end(account.id, state, FAILED,
                    f"The mailbox logged in, but its server did not send the email{_code(exc)}.")
    return _view(state, f"Email sent. Waiting for it to arrive in {gmail.email_address}.")


def _gmail_problem(exc: Exception, gmail: GmailAccount) -> str:
    if mailbox_unreadable.refused_sign_in(exc) or (
            isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 403):
        return _GMAIL_REFUSED.format(gmail=gmail.email_address)
    return f"Google did not answer for {gmail.email_address}. Try the test again in a minute."


def advance(session: Session, account: CustomSmtpAccount, run_id: str) -> dict:
    """One look at the test, and the next email if the last one has arrived."""
    raw = _store(lambda r: r.get(_key(account.id)))
    state = json.loads(raw) if raw else {}
    if not state or state.get("run_id") != run_id:
        raise RoundTripNotFound
    if not _store(lambda r: r.set(_key(account.id, "lock"), run_id, nx=True, ex=LOCK_SECONDS)):
        return _view(state, "Still checking.")
    try:
        # Read again: another call may have finished between the two lines above.
        raw = _store(lambda r: r.get(_key(account.id)))
        state = json.loads(raw) if raw else {}
        if state.get("run_id") != run_id:
            raise RoundTripNotFound
        gmail = _own_gmail(session, account)
        if gmail is None or not gmail.email_address:
            return _end(account.id, state, FAILED, "Gmail was disconnected during the test.")
        if state["stage"] == TO_GMAIL:
            return _at_gmail(session, account, gmail, state)
        if state["stage"] == TO_MAILBOX:
            return _at_mailbox(account, gmail, state)
        return _end(account.id, state, FAILED,
                    "The test was interrupted while sending. Start it again.")
    finally:
        _store(lambda r: r.delete(_key(account.id, "lock")))


def _late(state: dict) -> bool:
    return time.time() - state["since"] > ARRIVAL_SECONDS


def _at_gmail(session: Session, account: CustomSmtpAccount, gmail: GmailAccount,
              state: dict) -> dict:
    token, waiting = state["token"], f"Waiting for the email to arrive in {gmail.email_address}."
    minutes = ARRIVAL_SECONDS // 60
    try:
        mail = gmail_api.find_test_mail(session, gmail, sender=account.email_address,
                                        token=token)
    except Exception as exc:  # noqa: BLE001 -- only a refusal ends the test at once
        logger.warning("mailbox_round_trip_gmail_read_failed", account_id=str(account.id),
                       error_type=type(exc).__name__)
        problem = _gmail_problem(exc, gmail)
        if _late(state) or problem == _GMAIL_REFUSED.format(gmail=gmail.email_address):
            return _end(account.id, state, FAILED, problem)
        return _view(state, waiting)
    if mail is None:
        if _late(state):
            return _end(account.id, state, FAILED,
                        f"The mailbox's server accepted the email, but it did not reach "
                        f"{gmail.email_address} within {minutes} minutes, not even in Spam.")
        return _view(state, waiting)
    if mail["in_spam"]:
        state["warning"] = ("Gmail put this mailbox's email in Spam. Emails to your leads "
                            "may land there too.")
    _save(account.id, state, REPLYING)
    try:
        gmail_api.reply_to_own_mailbox(
            session, gmail, account, subject=f"Re: Vectorae mailbox test {token}",
            body=f"This is the automatic reply of the mailbox test.\n\nTest code: {token}\n",
            thread_ref=mail["thread_id"],
            reply_headers=email_threading.reply_headers(mail["message_id"], mail["references"]))
    except Exception as exc:  # noqa: BLE001 -- never retried: it may have been sent
        return _end(account.id, state, FAILED,
                    "The email arrived, but the reply could not be sent. "
                    + _gmail_problem(exc, gmail))
    _save(account.id, state, TO_MAILBOX)
    return _view(state, "The email arrived and Gmail replied. Waiting for Vectorae to read "
                        "the reply.")


def _at_mailbox(account: CustomSmtpAccount, gmail: GmailAccount, state: dict) -> dict:
    token, waiting = state["token"], "Waiting for Vectorae to read the reply in this mailbox."
    try:
        reply = smtp_inbox.find_test_reply(account, sender=gmail.email_address, token=token)
    except smtp_inbox.ImapUnavailable as exc:
        if exc.reason != smtp_inbox.ERROR_CONNECT or _late(state):
            return _end(account.id, state, FAILED, _unreadable(exc.reason))
        return _view(state, waiting)
    if reply is None:
        if _late(state):
            return _end(account.id, state, FAILED,
                        "Gmail replied, but the reply did not reach this mailbox's inbox within "
                        f"{ARRIVAL_SECONDS // 60} minutes. Look in its Spam folder: Vectorae "
                        "reads the inbox only.")
        return _view(state, waiting)
    _save(account.id, state, ANSWERING)
    try:
        SmtpChannel(account).send_to_own_gmail(
            gmail, subject=f"Re: Vectorae mailbox test {token}",
            body=f"Vectorae read your reply. This mailbox works.\n\nTest code: {token}\n",
            headers=email_threading.reply_headers(reply["message_id"], reply["references"]))
    except OSError as exc:          # every smtplib error is one
        return _end(account.id, state, FAILED,
                    f"Vectorae read the reply, but could not answer it{_code(exc)}.")
    return _end(account.id, state, PASSED,
                "Mailbox works: it sent an email, Vectorae read the reply and answered it.")
