"""The words a person reads out when they phone a lead from the call sheet.

Fixed sentences only (docs/features/daily-call-sheet.md). No model writes or
rewords anything here, no database is read and no setting is read: `build`
takes six plain values and returns the sentences whose values are fit to be
spoken. A value that is missing or unsafe removes its own sentence; nothing is
shortened, guessed or filled in.

No lawyer has read these sentences.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

#: The caller says their own real name here. The account holder's name is
#: never printed: the person on the phone is not the account holder.
CALLER = "[your name]"
MAX_VALUE_CHARS = 120
#: A business fact is a few words. More than this reads as a sentence.
MAX_VALUE_WORDS = 10

#: Markup, template braces, addresses and links have no place in a sentence
#: read aloud, and a value carrying one is not a business fact.
_BANNED = ("<", ">", "{", "}", "@", "http", "www.")
#: A licence file says who holds the licence, not who runs the business, so a
#: value that would make the caller say the word, on its own or inside another
#: word ("Homeowner"), is treated as missing.
_ROLE_WORD = re.compile(r"owner", re.IGNORECASE)
#: A value is put inside one fixed sentence. One that ends a sentence itself
#: would let lead data add a sentence of its own: a question or exclamation
#: mark anywhere, or a stop after a word of five letters or more with more
#: text behind it. "St. Louis" and "Smith Bros. Heating" stay usable. This
#: narrows what lead data can say; it cannot make a business name harmless.
_ENDS_A_SENTENCE = re.compile(r"[?!]|[^\W\d_]{5,}[.:;]\s+\S|[:;]")

_GREETING_NAMED = "Hello {first_name}, my name is " + CALLER + "."
_GREETING_PLAIN = "Hello, my name is " + CALLER + "."
#: (sentence, the one field it needs or None when it is always spoken)
_OPTIONAL: tuple[tuple[str, str], ...] = (
    ("I am calling from {seller_company}.", "seller_company"),
    ("Am I speaking with someone at {lead_company}?", "lead_company"),
    ("I am calling about {product}.", "product"),
    ("Our records list your business under {trade}.", "trade"),
    ("Our records list your business in {city}.", "city"),
)
_ALWAYS: tuple[str, ...] = (
    "I would like to set up a short meeting to show you what we do.",
    "I am not asking you to buy anything on this call.",
    "What day would suit you?",
    "If you do not want calls from us, tell me now and we will not call again.",
)

#: Every sentence that may be spoken, in the order it is spoken.
TEMPLATES: tuple[str, ...] = (
    _GREETING_NAMED, _GREETING_PLAIN, *(text for text, _ in _OPTIONAL), *_ALWAYS)

#: For the caller only; never read aloud.
NOTES: tuple[str, ...] = (
    "Say your own real name where the script shows " + CALLER + ".",
    "Say only what is written here. Do not add facts about this business.",
    "Do not take payment and do not agree a sale on this call.",
    'If the person says "do not call", say "I will take you off our list", end the call, '
    'and press "Do not call" on this lead in Vectorae the same day.',
)


@dataclass(frozen=True)
class Script:
    spoken: tuple[str, ...]
    notes: tuple[str, ...]


def usable(value: str | None) -> str:
    """`value` as one clean line, or "" when it must not be spoken."""
    if not isinstance(value, str):
        return ""
    # Every "other" category: control characters, and the format characters
    # nobody can see (zero-width space, right-to-left override), unassigned
    # and private-use code points.
    if any(unicodedata.category(ch).startswith("C") for ch in value):
        return ""
    text = " ".join(value.split())
    if not text or len(text) > MAX_VALUE_CHARS or len(text.split(" ")) > MAX_VALUE_WORDS:
        return ""
    lowered = text.lower()
    if any(mark in lowered for mark in _BANNED) or _ROLE_WORD.search(text):
        return ""
    if _ENDS_A_SENTENCE.search(text):
        return ""
    return text


def build(*, first_name: str | None, lead_company: str | None, trade: str | None,
          city: str | None, product: str | None, seller_company: str | None) -> Script:
    """The script for one lead. Each value is screened by `usable` here, so a
    caller cannot hand in something that gets spoken unchecked."""
    values = {
        "first_name": usable(first_name), "lead_company": usable(lead_company),
        "trade": usable(trade), "city": usable(city), "product": usable(product),
        "seller_company": usable(seller_company),
    }
    first = values["first_name"]
    spoken = [_GREETING_NAMED.replace("{first_name}", first) if first else _GREETING_PLAIN]
    spoken += [text.replace("{" + field + "}", values[field])
               for text, field in _OPTIONAL if values[field]]
    spoken += _ALWAYS
    return Script(spoken=tuple(spoken), notes=NOTES)


def _pattern(template: str) -> re.Pattern[str]:
    parts = re.split(r"\{[a-z_]+\}", template)
    return re.compile("[^?!]+".join(re.escape(part) for part in parts))


_PATTERNS = tuple(_pattern(template) for template in TEMPLATES)


def is_allowed_sentence(sentence: str) -> bool:
    """True when `sentence` is, in full, one of the fixed templates."""
    return any(pattern.fullmatch(sentence) for pattern in _PATTERNS)
