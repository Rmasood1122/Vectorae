"""File a copy of an outgoing message in a custom SMTP mailbox's Sent folder.

WHY THIS EXISTS. SMTP hands a message to the recipient's side and writes
NOTHING to the sender's own mailbox -- the protocol has no Sent folder. Gmail
files a copy server-side for mail sent through its own SMTP, which is why the
gap went unnoticed; Microsoft 365 SMTP AUTH and Namecheap Private Email do
not, so every email sent through a custom SMTP mailbox was invisible in that
mailbox: the owner could not see what went out, and a bounce notice arrived
with nothing to sit under. The copy is filed by IMAP APPEND (RFC 3501
6.3.11), which is legal in the authenticated state, so nothing is SELECTed.

WHAT IS FILED. The EXACT bytes the SMTP conversation sent, handed in by the
caller. Not a rebuild: a second render could differ from what the recipient
received, and the compliance headers (R-L2's one-click unsubscribe pair among
them) are already on those bytes. This module adds no header and changes no
byte.

THIS IS NOT A SEND PATH (R-L1). It runs only AFTER the send has already
succeeded, it transmits to nobody, and every failure here is swallowed: a
mailbox whose IMAP refuses the credentials still sends, and the only
consequence is an uncopied message and a coarse reason on the row. It must
never fail a message or cause a resend -- the recipient already has it.

FOLDER DISCOVERY. RFC 6154 SPECIAL-USE first: the server itself says which
folder is `\\Sent`, which no name list can know (localised names, `INBOX.`
prefixes, "Sent Items" vs "Sent"). Only if the server advertises no such
folder are the names in SENT_FOLDER_CANDIDATES tried, and only names the
server's own LIST reply contains -- never a blind APPEND, which on some
servers CREATES the folder it was given. The result is cached on
`custom_smtp_accounts.sent_folder` so the LIST runs once per mailbox.

MICROSOFT 365 CANNOT BE SERVED HERE. `outlook.office365.com` has refused
basic authentication for IMAP since 2022, so a Microsoft mailbox added as
custom SMTP gets ERROR_LOGIN however correct its password is. Connecting it
through Microsoft 365 (app/integrations/microsoft365.py) is the only route
that files a Sent copy there -- Graph's /me/sendMail does it itself, its
`saveToSentItems` defaulting to true.
"""
from __future__ import annotations

import imaplib
import re
import time
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import CustomSmtpAccount
from app.services import smtp_inbox
from app.services.smtp_inbox import ImapUnavailable

logger = get_logger(__name__)

#: A sent copy is worth one short connection, never a long one: the message
#: is already delivered, so a slow IMAP server must not hold the send task.
APPEND_TIMEOUT = 15

#: Tried, in order, only when the server advertises no `\Sent` SPECIAL-USE
#: folder, and only when the server's own LIST reply contains the name.
SENT_FOLDER_CANDIDATES = (
    "Sent",
    "INBOX.Sent",
    "Sent Items",
    "INBOX.Sent Items",
    "Sent Messages",
    "INBOX.Sent Messages",
)

#: Coarse reasons written to `sent_copy_last_error`. A server's own reply is
#: never stored or logged: it names the mailbox and can quote the message
#: (R-S5).
ERROR_DISABLED = "filing sent copies is switched off"
ERROR_NO_FOLDER = "no Sent folder found on the server"
ERROR_APPEND = "the server refused the APPEND"
ERROR_NEEDS_OAUTH = ("this provider's IMAP needs OAuth; connect the mailbox "
                     "as Microsoft 365 to get a Sent copy")

#: IMAP hosts that refuse a password outright, so an attempt is not a gamble
#: worth taking once per send: it is a guaranteed failed connection plus its
#: timeout on every message. Microsoft turned basic authentication off for
#: IMAP and POP in 2022; `/me/sendMail` files its own Sent copy, so the route
#: that works for these mailboxes is the Microsoft 365 connection, not this.
IMAP_NEEDS_OAUTH = frozenset({"outlook.office365.com", "outlook.office.com"})
#: Reasons that come from the login attempt itself, reused unchanged so one
#: vocabulary covers reading and filing.
ERRORS = (
    ERROR_DISABLED,
    ERROR_NO_FOLDER,
    ERROR_APPEND,
    ERROR_NEEDS_OAUTH,
    smtp_inbox.ERROR_NO_PASSWORD,
    smtp_inbox.ERROR_NO_HOST,
    smtp_inbox.ERROR_DECRYPT,
    smtp_inbox.ERROR_LOGIN,
    smtp_inbox.ERROR_CONNECT,
)

#: One LIST line: flags, delimiter, name. The name is quoted or bare.
_LIST_LINE = re.compile(rb'^\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$')

SETTING_ENABLED = "smtp_save_to_sent_enabled"


def _enabled(session: Session) -> bool:
    """Whether sent copies are filed at all. ON by default: a mailbox with no
    record of what it sent is the defect this module exists to fix. An
    operator can switch it off in /admin/settings with no deploy."""
    from app.services import system_settings  # noqa: PLC0415

    try:
        return bool(system_settings.get(session, SETTING_ENABLED))
    except Exception:  # noqa: BLE001 - a settings read must never fail a send
        return True


def _decode_name(raw: bytes) -> str:
    name = raw.strip()
    if name.startswith(b'"') and name.endswith(b'"') and len(name) >= 2:
        name = name[1:-1]
    try:
        return name.decode("imap4-utf-7")  # type: ignore[arg-type]
    except (LookupError, UnicodeDecodeError):
        return name.decode("utf-8", "replace")


def parse_folders(lines) -> list[tuple[str, set[str]]]:
    """[(name, flags)] from an IMAP LIST reply, flags lower-cased.

    Tolerant on purpose: a line this regex cannot read is skipped rather than
    raising, because one odd folder name must not cost the copy.
    """
    out: list[tuple[str, set[str]]] = []
    for line in lines or []:
        if isinstance(line, tuple):  # a literal: (metadata, name)
            line = b" ".join(part for part in line if isinstance(part, bytes))
        if not isinstance(line, bytes):
            continue
        match = _LIST_LINE.match(line.strip())
        if not match:
            continue
        flags = {flag.lower() for flag in
                 match.group("flags").decode("ascii", "replace").split()}
        out.append((_decode_name(match.group("name")), flags))
    return out


def choose_folder(folders) -> str | None:
    """The folder a sent copy belongs in, or None.

    `\\Sent` (RFC 6154) wins wherever the server offers it -- the server knows
    its own layout and a name list does not. A folder flagged `\\Noselect` is
    never chosen: it is a container, not a mailbox, and an APPEND to it fails.
    """
    selectable = [(name, flags) for name, flags in folders
                  if "\\noselect" not in flags]
    for name, flags in selectable:
        if "\\sent" in flags:
            return name
    by_lower = {name.lower(): name for name, _ in selectable}
    for candidate in SENT_FOLDER_CANDIDATES:
        found = by_lower.get(candidate.lower())
        if found:
            return found
    return None


def discover_folder(conn) -> str | None:
    """Ask the server which folder is its Sent folder."""
    try:
        status, lines = conn.list()
    except Exception:  # noqa: BLE001 - treated as "no folder found"
        return None
    if status != "OK":
        return None
    return choose_folder(parse_folders(lines))


def _append(conn, folder: str, raw: bytes, sent_at: datetime) -> bool:
    """APPEND the bytes as an already-read message. True when the server
    accepted it."""
    stamp = imaplib.Time2Internaldate(time.mktime(
        sent_at.astimezone(timezone.utc).timetuple()))
    try:
        status, _ = conn.append(f'"{folder}"', r"(\Seen)", stamp, raw)
    except Exception:  # noqa: BLE001 - the message is already delivered
        return False
    return status == "OK"


def file_sent_copy(session: Session, account: CustomSmtpAccount, raw: bytes, *,
                   sent_at: datetime | None = None) -> str | None:
    """File `raw` in this mailbox's Sent folder. Returns the folder it went
    to, or None.

    Never raises. The caller has already sent the message, so there is no
    failure here worth propagating: the outcome is recorded on the row
    (`sent_folder`, `sent_copy_last_error`) and that is all.
    """
    try:
        return _file(session, account, raw, sent_at or datetime.now(timezone.utc))
    except Exception as exc:  # noqa: BLE001 - a copy must not break a send
        logger.warning("smtp_sent_folder: filing a sent copy failed",
                       account_id=str(account.id), error=type(exc).__name__)
        return None


def _file(session: Session, account: CustomSmtpAccount, raw: bytes,
          sent_at: datetime) -> str | None:
    if not _enabled(session):
        _record(session, account, error=ERROR_DISABLED)
        return None
    try:
        host, _port = smtp_inbox.imap_endpoint(account)
    except ImapUnavailable as exc:
        _record(session, account, error=exc.reason)
        return None
    if host.lower() in IMAP_NEEDS_OAUTH:
        logger.info("smtp_sent_folder: this provider's IMAP needs OAuth",
                    account_id=str(account.id))
        _record(session, account, error=ERROR_NEEDS_OAUTH)
        return None
    try:
        conn = smtp_inbox.login(account, timeout=APPEND_TIMEOUT)
    except ImapUnavailable as exc:
        logger.info("smtp_sent_folder: no IMAP connection for a sent copy",
                    account_id=str(account.id), reason=exc.reason)
        _record(session, account, error=exc.reason)
        return None
    try:
        folder = (account.sent_folder or "").strip() or discover_folder(conn)
        if not folder:
            logger.warning("smtp_sent_folder: no Sent folder on the server",
                           account_id=str(account.id))
            _record(session, account, error=ERROR_NO_FOLDER)
            return None
        if _append(conn, folder, raw, sent_at):
            _record(session, account, folder=folder, error=None)
            return folder
        # A cached folder can go stale (renamed, or the account moved
        # provider). Re-discover ONCE and try the fresh name, so a rename
        # costs one failed append and not every future copy.
        fresh = discover_folder(conn)
        if fresh and fresh != folder and _append(conn, fresh, raw, sent_at):
            _record(session, account, folder=fresh, error=None)
            return fresh
        logger.warning("smtp_sent_folder: the server refused the APPEND",
                       account_id=str(account.id))
        _record(session, account, error=ERROR_APPEND)
        return None
    finally:
        smtp_inbox._close(conn)  # noqa: SLF001 - the teardown this module shares


def _record(session: Session, account: CustomSmtpAccount, *,
            folder: str | None = None, error: str | None = None) -> None:
    """Write the outcome onto the row and COMMIT NOTHING.

    This runs inside `SmtpChannel.send`, which `send_message_impl` calls with
    work already pending on this session and inside a `try` whose handlers
    call `session.rollback()` (the erasure branch among them). A commit here
    would persist the caller's half-finished transaction and put part of it
    beyond the reach of that rollback -- the send path's own business, not a
    sent copy's. So the attributes are set and the caller's next commit
    carries them; a transaction that rolls back loses the cached folder and
    re-discovers it on the next send, which costs one LIST.
    """
    if folder is not None:
        account.sent_folder = folder
    account.sent_copy_last_error = error
