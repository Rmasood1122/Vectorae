"""Repairs for an email the spam gate tagged: first by rule, then by rewrite.

`mechanical` fixes what has exactly one right answer (capitals, "!!!",
invisible characters, a false "Re:") without a model call. `rewrite` asks the
model to fix the reasons that need new wording, and refuses an answer that
changed the facts: a spam fix must not become a new claim.
"""

from __future__ import annotations

import re
from typing import Callable, Iterable

from app.core.logging import get_logger
from app.services import prompt_safety, spam_rules
from app.services.anthropic_client import get_client
from app.services.spam_rules import SpamReason

logger = get_logger(__name__)

#: The first draft's own ceiling, message_personalization.MAX_BODY_WORDS
#: (asserted equal in tests/test_spam_gate.py).
MAX_WORDS = 200

REWRITE_SCHEMA = {
    "type": "object",
    "properties": {"subject": {"type": "string"}, "body": {"type": "string"}},
    "required": ["subject", "body"],
    "additionalProperties": False,
}

_SYSTEM = (
    "You are the spam-gate copy repairer. You are given one B2B email and a list of "
    "problems found in it. Fix every problem on the list and change nothing else. "
    'Respond with ONLY a JSON object: {"subject": "...", "body": "..."} -- no prose, '
    "no markdown fences. RULES: (1) Keep the meaning, the greeting, the names, the ask, "
    "every number and every link exactly as they are, unless a listed problem is about "
    "that very thing. (2) Add no fact, number, claim, promise, link or name that is not "
    "in the email. (3) Plain text, under 140 words. (4) Write no unsubscribe line and no "
    "postal address: the system adds both. (5) Never disguise a problem with spelling "
    "tricks, symbols or spacing: reword it honestly."
)

_PROMPT = """{notice}

PROBLEMS TO FIX:
{problems}

SUBJECT: {subject}

BODY:
{body}

Return the repaired email now."""

_NUMBER = re.compile(r"\d[\d,.]*")


def _lower_shouting(text: str, keep: frozenset[str]) -> str:
    """Shouted words in ordinary case; a capital stays where a sentence starts."""
    shouted = set(spam_rules.shouting_words(text)) - keep
    if not shouted:
        return text

    def swap(match: re.Match) -> str:
        word = match.group(0)
        if word not in shouted:
            return word
        before = text[:match.start()].rstrip(" ")
        starts = not before or before[-1] in ".!?\n:"
        return word.capitalize() if starts else word.lower()

    return spam_rules.WORD.sub(swap, text)


def _calm_punctuation(text: str) -> str:
    """No runs of ! or $, and at most one exclamation mark in all."""
    text = spam_rules.EXCLAIM_RUN.sub("!", text)
    text = spam_rules.MONEY_RUN.sub("", text)
    head, mark, tail = text.partition("!")
    return head + mark + tail.replace("!", ".")


def mechanical(subject: str, body: str, *, threaded: bool,
               keep_case: Iterable[str] = ()) -> tuple[str, str]:
    """The repairs that need no new wording. `keep_case` are names (a company,
    a person) whose capitals are left alone."""
    keep = frozenset(w for name in keep_case for w in spam_rules.WORD.findall(name or ""))
    subject, body = (spam_rules.INVISIBLE.sub("", part) for part in (subject, body))
    if not threaded:
        subject = spam_rules.FAKE_REPLY.sub("", subject)
    if spam_rules.subject_is_shouting(subject):
        subject = spam_rules.WORD.sub(
            lambda m: m.group(0) if m.group(0) in spam_rules.ACRONYMS | keep
            else m.group(0).lower(), subject)
    subject = spam_rules.EMOJI.sub("", _calm_punctuation(subject)).replace("!", "")
    subject = " ".join(subject.split())
    subject = subject[:1].upper() + subject[1:]
    # A link must come out exactly as it went in: its capitals and marks work.
    links = spam_rules.URL.findall(body)
    body = spam_rules.URL.sub("\x00", body)
    body = _calm_punctuation(_lower_shouting(body, keep))
    if len(spam_rules.EMOJI.findall(body)) >= spam_rules.EMOJI_LIMIT:
        body = spam_rules.EMOJI.sub("", body)
    for link in links:
        body = body.replace("\x00", link, 1)
    return subject or "Quick question", re.sub(r"[ \t]{2,}", " ", body)


def _numbers(text: str) -> set[str]:
    return {n.strip(".,") for n in _NUMBER.findall(text)}


def _refusal(before: str, subject: str, body: str, must_keep: Iterable[str]) -> str | None:
    """Why a rewrite is not usable, or None."""
    if not subject or not body:
        return "empty"
    if len(body.split()) > MAX_WORDS:
        return "too_long"
    if _numbers(f"{subject}\n{body}") - _numbers(before):
        return "new_number"
    if any(kept and kept in before and kept not in body for kept in must_keep):
        return "lost_link"
    return None


def rewrite(subject: str, body: str, reasons: list[SpamReason], *,
            clean_body: Callable[[str], str],
            must_keep: Iterable[str] = ()) -> tuple[str, str] | None:
    """The email with `reasons` fixed by the model, or None when its answer
    may not be used. Raises when the model cannot be reached."""
    data = get_client().complete_json(
        system=_SYSTEM,
        prompt=_PROMPT.format(
            notice=prompt_safety.NOTICE,
            problems="\n".join(f"- {prompt_safety.escape(r.detail)} {prompt_safety.escape(r.fix)}"
                               for r in reasons),
            subject=prompt_safety.inline(subject), body=prompt_safety.block(body)),
        schema=REWRITE_SCHEMA)
    new_subject = " ".join(str(data.get("subject") or "").split())
    new_body = clean_body(str(data.get("body") or "").strip())
    problem = _refusal(f"{subject}\n{body}", new_subject, new_body, must_keep)
    if problem:
        logger.warning("spam_gate_rewrite_refused", reason=problem)
        return None
    return new_subject, new_body
