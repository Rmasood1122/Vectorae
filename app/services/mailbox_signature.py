"""The signature of the mailbox an email leaves from, put on by code.

Spec: docs/features/mailbox-signature.md.

The copy model was told which name to sign with and signed with another one
often enough to need a guard (generated_copy_guard.check_sender_match), and an
email approved in the review queue can leave from a different mailbox than the
one it was written for. So the signature is not left to the model: whatever
known sign-off the copy ends with is taken off, and the sending mailbox's own
is put on. Only custom SMTP mailboxes have a name on record; an email from any
other account is returned unchanged.

NOT TOUCHED: the compliance footer and region notice (everything from the
"--" line down, and the notice above it), and copy signed by a name no mailbox
on the account owns -- replacing a stranger's name would hide exactly what
check_sender_match exists to hold.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.db.models import CustomSmtpAccount, Strategy
from app.services import generated_copy_guard as guard
from app.services import sender_identity

logger = logging.getLogger(__name__)

SIGNATURE_MAX_CHARS = 500
SIGNATURE_MAX_LINES = 8


def problem(text: str) -> str | None:
    """Why `text` cannot be a signature, or None. A "--" line is where the
    unsubscribe footer starts, so a signature may not carry one."""
    if len(text) > SIGNATURE_MAX_CHARS:
        return f"signature must be at most {SIGNATURE_MAX_CHARS} characters"
    lines = text.splitlines()
    if len(lines) > SIGNATURE_MAX_LINES:
        return f"signature must be at most {SIGNATURE_MAX_LINES} lines"
    if any(line.strip() == "--" for line in lines):
        return "signature must not contain a line that is only --"
    if guard.signoff_placeholders(None, text):
        return "signature must not contain a placeholder such as [Your Name]"
    return None


def text_for(account, company: str | None) -> str | None:
    """The signature of `account`: the one its owner wrote, else its display
    name over the company. None when nothing on record names the sender."""
    if not isinstance(account, CustomSmtpAccount):
        return None
    own = "\n".join(line.rstrip() for line in (account.signature or "").strip().splitlines())
    if own:
        return own
    name = " ".join((account.display_name or "").split())
    if not name:
        return None
    return f"{name}\n{company}" if company else name


def _split_footer(lines: list[str]) -> tuple[list[str], list[str]]:
    """(the copy, everything of ours below it)."""
    cut = max((i for i, line in enumerate(lines) if line.strip() == "--"), default=None)
    if cut is None:
        return lines, []
    while True:
        end = cut
        while end and not lines[end - 1].strip():
            end -= 1
        start = end
        while start and lines[start - 1].strip():
            start -= 1
        opener = " ".join(" ".join(lines[start:end]).split()).casefold()
        if start < end and opener.startswith(guard._OURS):
            cut = start
            continue
        return lines[:end], lines[end:]


def _is_company(line: str, company: str | None) -> bool:
    """The company's own name, or a variant opening with the same two words
    ("TopLine Media Group" for "TopLine Media Agency")."""
    mine, theirs = (company or "").casefold().split(), line.casefold().split()
    if not mine or not theirs:
        return False
    return mine == theirs or (len(mine) > 2 and len(theirs) == len(mine)
                              and mine[:2] == theirs[:2])


def _known_name(line: str, pool) -> bool:
    tokens = guard._name_tokens(line)
    if not tokens:
        return False
    for box in pool:
        name = " ".join((box.display_name or "").split())
        if name and guard._agrees_with_name(tokens, name):
            return True
        if guard._agrees_with_address(tokens, box.email_address or "") is True:
            return True
    return False


def apply(body: str | None, account, *, company: str | None, pool=()) -> str | None:
    """`body` signed as `account`. Idempotent. `pool` is every mailbox the
    account has had, so a signature of any of them is recognised."""
    signature = text_for(account, company)
    if not signature or not (body or "").strip():
        return body
    boxes = [account, *(b for b in pool if b is not account)]
    copy, footer = _split_footer(body.replace("\r\n", "\n").split("\n"))
    text = "\n".join(copy).rstrip()

    for old in filter(None, (text_for(b, company) for b in boxes)):
        if text == old or text.endswith("\n" + old):
            text = text[: len(text) - len(old)].rstrip()
            break
    else:
        lines = text.split("\n")
        end = len(lines)
        if end > 1 and _known_name(lines[end - 2], boxes) and not lines[end - 1].rstrip(
                ).endswith((".", "?", "!")):
            end -= 2             # a name over a company or title line
        else:
            if _is_company(lines[end - 1], company):
                end -= 1
                while end and not lines[end - 1].strip():
                    end -= 1
            if end and _known_name(lines[end - 1], boxes):
                end -= 1
            elif end and guard.sender_candidate("\n".join(lines[:end])):
                return body      # signed by someone we do not know
        text = "\n".join(lines[:end]).rstrip()

    last = guard._fold(text.rsplit("\n", 1)[-1].strip(" ,.;:!\u2014-"))
    joint = "\n" if last in guard._CLOSINGS else "\n\n"
    signed = f"{text}{joint}{signature}" if text else signature
    return "\n".join([signed, *footer]) if footer else signed


def sign(session: Session, strategy: Strategy, account, body: str | None, *,
         pool=None) -> str | None:
    """`apply` with the facts read from the database. Never raises: a lookup
    that breaks leaves the copy as it is."""
    if not isinstance(account, CustomSmtpAccount):
        return body
    try:
        from app.services import custom_smtp_service  # noqa: PLC0415

        if pool is None:
            pool = custom_smtp_service.list_accounts(
                session, account.user_id, include_inactive=True, include_removed=True)
        company = sender_identity.for_strategy(session, strategy, account).company
        return apply(body, account, company=company, pool=pool)
    except Exception:  # noqa: BLE001 -- see the docstring
        logger.warning("could not sign an email as mailbox %s",
                       getattr(account, "id", None), exc_info=True)
        return body
