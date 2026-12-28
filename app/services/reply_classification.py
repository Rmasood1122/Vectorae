"""Reply classification — one Claude call per inbound message.

Classes and their routing (implemented in app/services/sequence_engine.py
+ app/workers/outreach_tasks.py):
    interested / question / objection / not_interested
        -> sequence stops, lead becomes REPLIED, reply stored for the user
    unsubscribe_request  -> EXACTLY like an unsubscribe click: suppression
                            + hard stop, immediately
    out_of_office        -> sequence pauses and reschedules (does not stop)
    bounce               -> bounce outcome + campaign bounce-rate check

A delivery notice is decided BEFORE the model is asked, from the status the mail
server states or from its wording (app/services/delivery_status.py): a model that
is down, or that reads the footer our own email carries, must not decide whether
an address is dead or a person has opted out.

Vectorae does NOT auto-reply to humans in M3.
"""

import logging
import re

from celery.exceptions import SoftTimeLimitExceeded

from app.services import delivery_status, prompt_safety
from app.services.anthropic_client import JUDGE_TEMPERATURE, get_client

logger = logging.getLogger(__name__)

REPLY_CLASSES = [
    "interested",
    "question",
    "objection",
    "not_interested",
    "unsubscribe_request",
    "out_of_office",
    "bounce",
    # Feature Group 9: a machine, not a person (see app/services/reply_fraud.py).
    "automated_response",
]

_SYSTEM = (
    "You are Vectorae's inbound reply classifier. Classify one inbound "
    "email into exactly one class. Respond with ONLY a JSON object: "
    '{"classification": "<class>"} where <class> is one of: '
    + ", ".join(REPLY_CLASSES) + ". "
    "Rules: any request to stop contacting (e.g. 'stop emailing me', "
    "'remove me', 'take me off your list') is unsubscribe_request. "
    "Automated delivery-failure notices (mailer-daemon, 'address not "
    "found', 'undeliverable') are bounce. Auto-replies about absence are "
    "out_of_office. Other automatic messages -- receipt acknowledgements, "
    "helpdesk tickets, no-reply bots -- are automated_response."
)

# Output contract (Phase 3 item 2): the class set the prompt names, which is
# exactly the set _classify maps. Sent only to models that support it.
CLASSIFICATION_SCHEMA = {
    "type": "object",
    "properties": {"classification": {"type": "string", "enum": list(REPLY_CLASSES)}},
    "required": ["classification"],
    "additionalProperties": False,
}

# F-AI-02: the sender, subject and body are written by whoever sent the email.
# They go in as delimited, escaped data, under an explicit notice.
_PROMPT = """{notice}

FROM: {from_address}
SUBJECT: {subject}

BODY:
{body}

Classify this inbound email."""


def classify_reply(from_address: str, subject: str | None, body: str,
                   session=None, *, bounce: dict | None = None) -> str:
    """Returns one of REPLY_CLASSES; unparseable/unknown answers degrade to
    'question' (safe: stops the sequence and asks the human to look).

    `bounce` is what the reader found in the email's own delivery-status part
    (delivery_status.read). When it states what happened, that is the answer.

    Feature Group 9: an engaged class then gets the automated-reply second
    pass (reply_fraud.second_pass), unless the admin turned
    `reply_fraud_detection_enabled` off."""
    from app.services import reply_copilot, reply_fraud  # noqa: PLC0415

    # What the sender wrote now: no quoted thread, no signature, no footer of ours.
    own_words = reply_copilot.new_text(_without_signature(body))
    stated = delivery_status.decide(bounce)
    if stated is not None and not (
            bounce.get("loose") and delivery_status.asks_in_person(own_words)):
        return stated
    asks = reply_copilot.opt_out_language(own_words)
    from_system = delivery_status.is_mail_system(from_address)
    worded = delivery_status.decide_in_words(from_address, subject, own_words)
    if worded is not None and from_system:
        return worded

    if _stop_is_in_the_subject(subject, own_words):
        return "unsubscribe_request"

    label = _classify(from_address, subject, body)
    # A plain opt-out ("stop emailing me", "unsubscribe", "remove me", "delete
    # my data") is an unsubscribe_request whatever the model said AND whoever
    # writes: postmaster@ or no-reply@ can be a person at a small company. A
    # mislabel would leave the lead unsuppressed and the sequence running. Same
    # detector as Reply Copilot and reply intelligence. Only when a mail system
    # writes and the model too reads a bounce does it take a person speaking
    # about themselves: a notice in an unknown format can quote a footer.
    if asks and label == "bounce" and from_system:
        asks = delivery_status.asks_in_person(own_words)
    if asks and label != "unsubscribe_request":
        logger.warning("reply classified %r but asks to opt out; recorded as "
                       "unsubscribe_request", label)
        return "unsubscribe_request"
    # Not from a mail system, but it reads like a notice. Only now: a PERSON can
    # answer under such a subject and ask to stop in words no list has, and that
    # the model understood them counts for more than the wording.
    if worded is not None and label != "unsubscribe_request":
        return worded

    enabled = True
    if session is not None:
        from app.services import system_settings  # noqa: PLC0415

        enabled = bool(system_settings.get(session, "reply_fraud_detection_enabled"))
    return reply_fraud.second_pass(label, from_address, subject, body, enabled=enabled)


_REPLY_MARK = re.compile(r"^\s*(?:(?:re|aw|wg|sv|tr|rv|fwd?)\s*:\s*)+", re.I)
_ONLY_A_STOP = re.compile(
    r"\W*(?:(?:please|bitte|merci|por favor)\W+)?(?:stop|unsubscribe|unsub|opt[ -]?out|"
    r"remove(?: me)?|no more e-?mails?)(?:\W+(?:please|bitte|merci|por favor))?\W*", re.I)
_SENT_FROM_A_PHONE = re.compile(
    r"^[^\S\n]*(?:sent from|get outlook for|(?:von meinem|gesendet von)|envoy[ée] (?:de|depuis)|"
    r"enviado desde)\b.{0,60}$", re.I | re.M)


def _stop_is_in_the_subject(subject: str | None, own_words: str) -> bool:
    """The whole request is the subject of an email that says nothing else.
    After "Re:" the subject is ours ("Re: Stop losing leads"), so there it has
    to be the stop word alone."""
    from app.services import reply_copilot  # noqa: PLC0415

    if _SENT_FROM_A_PHONE.sub("", own_words).strip():
        return False
    typed = _REPLY_MARK.sub("", subject or "")
    if _ONLY_A_STOP.fullmatch(typed):
        return True
    # A one-word subject in another language is a line of its own there too.
    return reply_copilot.opt_out_language(typed) and (
        typed == (subject or "") or len(typed.split()) == 1)


# A signature starts at a line that is "--" (the "-- " delimiter, often
# without its trailing space). A newsletter footer in it is not an opt-out.
_SIGNATURE = re.compile(r"^--[ \t]*$", re.M)


def _without_signature(body: str | None) -> str:
    return _SIGNATURE.split(body or "", maxsplit=1)[0]


def _classify(from_address: str, subject: str | None, body: str) -> str:
    try:
        data = get_client().complete_json(
            temperature=JUDGE_TEMPERATURE,
            system=_SYSTEM,
            prompt=_PROMPT.format(
                notice=prompt_safety.NOTICE,
                from_address=prompt_safety.inline(from_address),
                subject=prompt_safety.inline(subject or "(none)"),
                body=prompt_safety.block((body or "")[:4000]),
            ),
            schema=CLASSIFICATION_SCHEMA,
        )
        cls = str(data.get("classification", "")).strip().lower()
        if cls in REPLY_CLASSES:
            return cls
        logger.warning("classifier returned unknown class %r — using 'question'", cls)
    except SoftTimeLimitExceeded:
        raise            # the poll is out of time, not a verdict: read it again later
    except Exception:
        logger.exception("reply classification failed — using 'question'")
    return "question"
