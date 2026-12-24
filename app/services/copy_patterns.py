"""The writing patterns an email can carry, each with the rule for finding it
and the plain instruction for using or avoiding it.

A fixed, readable list on purpose: each entry is something a writer can act
on, is found the same way every time, and holds no words from any email. Used
by reply_patterns (which ones get replies?) and by the send path (does this
draft carry one that does not?).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

from app.services import spam_rules


@dataclass(frozen=True)
class CopyPattern:
    key: str
    label: str
    found_in: Callable[[str, str], bool]   # (subject, message text)
    prefer: str
    avoid: str
    #: False = measured and shown, never applied to new emails.
    applies: bool = True


_GREETING = re.compile(r"^\s*(?:hi|hello|hey|dear|good (?:morning|afternoon))\b[^\n]{0,60}\n+",
                       re.I)
_STOCK_OPENER = re.compile(
    r"\b(?:hope (?:this|you)|i'?m reaching out|i am reaching out|reaching out (?:to|because)|"
    r"my name is|just (?:checking in|following up)|i wanted to (?:reach|introduce))", re.I)
_LINK = re.compile(r"(?i)\bhttps?://")


def _opening(text: str) -> str:
    """The first sentence after the greeting."""
    rest = _GREETING.sub("", text, count=1).strip()
    return re.split(r"(?<=[.?!])\s|\n", rest, maxsplit=1)[0]


def _words(text: str) -> int:
    return len(text.split())


PATTERNS: tuple[CopyPattern, ...] = (
    CopyPattern("subject_question", "Subject is a question",
                lambda s, _t: s.rstrip().endswith("?"),
                "Write the subject as a question.", "Do not write the subject as a question."),
    CopyPattern("subject_short", "Subject of 5 words or fewer",
                lambda s, _t: 0 < _words(s) <= 5,
                "Keep the subject to 5 words or fewer.", "Use more than 5 words in the subject."),
    CopyPattern("body_short", "Email under 75 words",
                lambda _s, t: _words(t) < 75,
                "Keep the email under 75 words.", "Write at least 75 words."),
    CopyPattern("asks_question", "Asks a question",
                lambda _s, t: "?" in t,
                "End with one clear question.",
                "Close with a statement instead of a question."),
    CopyPattern("many_questions", "Three questions or more",
                lambda _s, t: t.count("?") >= 3,
                "Ask three short questions.", "Ask no more than two questions."),
    CopyPattern("opens_about_sender", "Opens with I, we or our",
                lambda _s, t: bool(re.match(r"(?:i|i'?m|we|we'?re|my|our)\b", _opening(t), re.I)),
                "Open with a sentence about yourself.",
                "Do not open with I, we, my or our: open with the reader."),
    CopyPattern("stock_opener", "Stock opening line",
                lambda _s, t: bool(_STOCK_OPENER.search(_opening(t))),
                "Open with a short, familiar line.",
                "Do not open with a stock line such as “hope this finds you well” or "
                "“I'm reaching out”."),
    CopyPattern("has_number", "Mentions a number",
                lambda _s, t: bool(re.search(r"\d", t)),
                "Include one number, only if it is in the facts you were given.",
                "Leave numbers out of the email."),
    # Whether an email carries the booking link is the sequence owner's
    # setting, so this one is reported and never applied.
    CopyPattern("has_link", "Carries a link", lambda _s, t: bool(_LINK.search(t)),
                "", "", applies=False),
)

#: Asked for together these contradict each other; the second one yields.
CONFLICTS = (("asks_question", "many_questions"),)

BY_KEY = {p.key: p for p in PATTERNS}


def found(subject: str | None, body: str | None) -> frozenset[str]:
    """Keys of the patterns this email carries. The system's footer is not
    part of the email's writing and is left out."""
    subject, text = subject or "", spam_rules.message_text(body)
    return frozenset(p.key for p in PATTERNS if p.found_in(subject, text))
