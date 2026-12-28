"""What a delivery notice says, read from the notice and never guessed.

A mail server reports a problem in a notice whose own `message/delivery-status`
part states the recipient, the action and an RFC 3463 status code. That part
decides (`decide`). A server that sends prose only is recognised by its wording
(`decide_in_words`). Neither asks a model, and neither can turn a person's stop
request into a bounce:

  * the status part must be the notice's OWN. A notice that somebody attached or
    forwarded is part of THEIR email, and what they wrote is what counts.
  * in prose, a request in the first person to stop always wins.

Shared by the IMAP, Microsoft and Gmail readers and by the classifier, so the
channels cannot disagree. Pure: no database, no network, no logging.
Spec: docs/features/reply-and-bounce-reading.md
"""

from __future__ import annotations

import re
from email import message_from_string
from email.message import Message
from email.utils import getaddresses, parseaddr

BOUNCE = "bounce"
AUTOMATED = "automated_response"

#: Addresses a mail system writes from. Exchange Online signs its notices as
#: MicrosoftExchange<32 hex digits> at the RECIPIENT's own domain. A person can
#: write from postmaster@ too, so this alone never decides anything.
_MAIL_SYSTEM = re.compile(
    r"^(?:mailer-daemon|postmaster|mail-daemon|mdaemon|bounces?|no-?reply-bounce|"
    r"microsoftexchange[0-9a-f]{32})@", re.I)
_NOTICE_SUBJECT = re.compile(
    r"^\s*(?:undeliver(?:able|ed)|delivery status notification \(fail|returned mail|"
    r"mail delivery failed|delivery has failed|failure notice)", re.I)

_MSG_ID = re.compile(r"<[^<>\s]{1,500}>")
_CODE = re.compile(r"(?<![\d.])([245])\.(\d{1,3})\.(\d{1,3})(?!\.?\d)")
_FIELD = re.compile(r"^([A-Za-z][A-Za-z-]*):[ \t]*(.*(?:\n[ \t]+.*)*)", re.M)
_STATUS_PARTS = ("message/delivery-status", "message/global-delivery-status")
_NOT_A_FAILURE = frozenset({"delayed", "relayed", "expanded", "delivered"})


# --------------------------------------------------------------------------
# Reading the parts
# --------------------------------------------------------------------------


def header(msg: Message, name: str) -> str:
    """A header as plain text. Python hands back an object, not a string, for
    one that holds raw 8-bit bytes, and every string operation on it raises."""
    value = msg.get(name)
    return "" if value is None else str(value)


def is_mail_system(address: str | None) -> bool:
    _, addr = parseaddr(address or "")
    return bool(_MAIL_SYSTEM.match((addr or "").strip()))


def own_parts(msg: Message):
    """The parts of this email itself. An email attached to it is handed over as
    one part and not entered: what is inside it was not written by this sender."""
    yield msg
    if msg.get_content_maintype() == "message" or not msg.is_multipart():
        return
    for part in msg.get_payload():
        yield from own_parts(part)


def part_text(part: Message) -> str:
    try:
        payload = part.get_payload(decode=True)
    except Exception:  # noqa: BLE001 -- a broken transfer encoding
        payload = None
    if payload is None:
        payload = part.get_payload()
        return payload if isinstance(payload, str) else ""
    try:
        return payload.decode(part.get_content_charset() or "utf-8", errors="replace")
    except (LookupError, AttributeError):
        return payload.decode("utf-8", errors="replace")


def _groups(part: Message) -> list[dict[str, str]]:
    """The status part's field groups, lower-cased names. Python parses each
    group into a message of its own; some servers and Gmail's JSON leave the
    fields as text. Both are read the same way."""
    payload = part.get_payload()
    blocks = payload if isinstance(payload, list) else [part]
    texts = []
    for block in blocks:
        fields = "" if block is part else "\n".join(f"{k}: {v}" for k, v in block.items())
        texts += [fields, *re.split(r"\n[ \t]*\n", part_text(block).replace("\r\n", "\n"))]
    return [{k.lower(): v.strip() for k, v in reversed(_FIELD.findall(text))}
            for text in texts if text.strip()]


def _address(value: str) -> str | None:
    _, parsed = parseaddr(value.split(";", 1)[-1].strip().strip("<>"))
    return parsed.strip().lower() if parsed and "@" in parsed else None


def _code(group: dict[str, str]) -> str | None:
    """The status code, or the one in the server's own answer when the status is
    missing or says nothing ("5.0.0")."""
    stated = _CODE.search(group.get("status", ""))
    if stated and not stated.group(0).endswith(".0.0"):
        return stated.group(0)
    answered = _CODE.search(group.get("diagnostic-code", ""))
    chosen = answered or stated
    return chosen.group(0) if chosen else None


def read(msg: Message) -> dict:
    """What a notice says: "recipient", "recipients", and when it states them
    "status", "action" and "original_message_id" (the email it is about).

    Status and action are read only from an email that IS a notice: a
    multipart/report, or one from a mail system. They are what `decide` acts on.
    "loose" marks the second kind: a person at postmaster@ can paste the parts of
    a notice into their own email, so there the words are looked at as well."""
    recipients: list[str] = []
    groups: list[dict[str, str]] = []
    original_id: str | None = None
    originals: list[str] = []
    report = msg.get_content_type() == "multipart/report"
    is_notice = report or is_mail_system(header(msg, "From"))
    for part in own_parts(msg):
        ctype = part.get_content_type()
        if ctype in _STATUS_PARTS:
            groups += [g for g in _groups(part)
                       if g.keys() & {"final-recipient", "original-recipient", "action", "status"}]
        elif ctype in ("message/rfc822", "message/global", "text/rfc822-headers",
                       "message/rfc822-headers", "message/global-headers"):
            payload = part.get_payload()
            inner = (payload[0] if isinstance(payload, list) and payload
                     else message_from_string(part_text(part)))
            ids = _MSG_ID.findall(header(inner, "Message-ID"))
            original_id = original_id or (ids[0] if ids else None)
            originals += [a.lower() for _, a in getaddresses([header(inner, "To")]) if "@" in a]
    # An email to several people is reported per recipient: the failure first.
    groups.sort(key=lambda g: not g.get("action", "").lower().startswith("failed"))
    for group in groups:
        for field in ("original-recipient", "final-recipient"):
            address = _address(group.get(field, ""))
            if address:
                recipients.append(address)
    recipients += originals
    out: dict = {"recipient": recipients[0] if recipients else None, "recipients": recipients}
    if groups and is_notice:
        code = _code(groups[0])
        action = re.match(r"[a-z]+", groups[0].get("action", "").lower())
        if code:
            out["status"] = code
        if action:
            out["action"] = action.group(0)
        if not report:
            out["loose"] = True
    if original_id:
        out["original_message_id"] = original_id
    return out


# --------------------------------------------------------------------------
# Deciding
# --------------------------------------------------------------------------


def decide(notice: dict | None) -> str | None:
    """The class of a notice that states what happened, or None when it does
    not. BOUNCE covers a dead address and a refusal of our own reputation: the
    router tells those two apart by the same status code (GAP-OUT-25)."""
    action = str((notice or {}).get("action") or "").strip().lower()
    found = _CODE.search(str((notice or {}).get("status") or ""))
    if action in _NOT_A_FAILURE:
        return AUTOMATED
    if action == "failed":
        return BOUNCE
    if found is None:
        return None
    if found.group(1) in "24" and found.group(2) != "7":
        return AUTOMATED         # "try again later" with no word that it gave up
    return BOUNCE


#: Where a prose notice stops talking and starts quoting the returned email.
_COPY_BELOW = re.compile(
    r"^[ \t>*-]*(?:below this line is (?:a|the) copy|(?:original|returned) message\b"
    r"|message headers?\b|original message headers|this is a copy of (?:the|your) message"
    r"|the (?:header|body) of the original message|forwarded message)", re.I | re.M)
_STILL_TRYING = re.compile(
    r"delivery incomplete|temporary problem deliver|warning message only"
    r"|do(?:es)? not need to resend|(?:delivery|message)\b[^.\n]{0,40}\bdelayed"
    r"|will (?:retry|keep trying|continue (?:to try|trying)|be retried)"
    r"|attempts will continue|\(delay\)", re.I)
_GAVE_UP = re.compile(
    r"(?:\bnot|cannot|n[’']t) (?:be(?:en)? )?delivered"
    r"|problem delivering your message|delivery (?:has |to [^\n]{1,120} |to the following "
    r"recipients? )?(?:has )?failed|undeliver(?:able|ed)|unable to deliver|failed permanently"
    r"|permanent(?:ly)? (?:fatal )?(?:error|fail)|address (?:was )?not found"
    r"|address couldn[’']t be found|returned to (?:the )?sender|user unknown|no such user"
    r"|unknown user|mailbox (?:unavailable|not found|does not exist)|recipient rejected"
    r"|this is the (?:mail system|qmail-send program|mail delivery) "
    r"|\b5\d\d[ -]5\.\d{1,3}\.\d{1,3}", re.I)

#: A person speaking about themselves. An email footer or a line of copy quoted
#: in a notice ("reply stop and I will not write again") does not talk this way.
_IN_PERSON = re.compile(
    r"^\s*stop\s*[.!]*\s*$|\bplease,? stop\b"
    r"|\bstop (?:e-?mailing|messaging|contacting|sending|writing|calling|texting|spamming|"
    r"bothering)(?: to)? (?:me|us|this|our|my)\b"
    r"|\b(?:remove|unsubscribe) (?:me|us|my|our|this address|[^\s@<>:]+@[^\s@<>]+)(?!\w)"
    r"|\btake (?:me|us) off\b|\boff (?:of )?your\b[^.\n]{0,20}\blists?\b"
    r"|\b(?:I|we)\b[^.\n]{0,40}(?:\bno longer|\bnot|n[’']t|\bnever)\b[^.\n]{0,20}"
    r"\b(?:wish|want|like|need|care)\b"
    r"|\b(?:do not|don[’']?t|never) (?:contact|e-?mail|message|call|write(?: to)?) (?:me|us)\b"
    r"|\b(?:want|wish|like|asking|ask) (?:to )?(?:be )?(?:unsubscribed?|removed|opt(?:ed)?[ -]?out)\b"
    r"|\bleave (?:me|us) alone\b|\b(?:delete|erase) (?:my|our)\b", re.I | re.M)
#: The whole of a line, or how the email opens.
_BARE_STOP = re.compile(
    r"^\s*(?:stop|unsubscribe|unsub|opt[ -]?out|remove|no more e-?mails?)\b[^\n:]{0,25}$",
    re.I | re.M)


def asks_in_person(text: str | None) -> bool:
    """Whether the writer of a mail-system email asks, in their own words, to
    stop. `text` is what they wrote, without the thread they quote."""
    own = _COPY_BELOW.split(text or "", maxsplit=1)[0]
    if _IN_PERSON.search(own):
        return True
    failure = _GAVE_UP.search(own) or _STILL_TRYING.search(own)
    return bool(_BARE_STOP.search(own[:failure.start()] if failure else own))


def decide_in_words(from_address: str | None, subject: str | None,
                    text: str | None) -> str | None:
    """The class of a notice that has only prose, or None when this is not one."""
    system = is_mail_system(from_address)
    titled = _NOTICE_SUBJECT.match(subject or "")
    if not (system or titled) or asks_in_person(text):
        return None
    said = _COPY_BELOW.split(text or "", maxsplit=1)[0][:4000]
    if _STILL_TRYING.search(f"{subject or ''}\n{said}"):
        return AUTOMATED
    # A mail system may write in any language under a subject we know. Anybody
    # else has to say it in the text as well.
    return BOUNCE if _GAVE_UP.search(said) or (system and titled) else None
