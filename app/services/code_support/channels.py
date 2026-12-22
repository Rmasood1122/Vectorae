"""Per-channel limits and formatting for an answer.

The same answer goes out by voice, WhatsApp, email and the web. What changes is
length and markup: a voice reply is read aloud and must be short and free of
symbols; a WhatsApp message is a phone screen; an email can carry more.
"""

from __future__ import annotations

import re
from enum import StrEnum

__all__ = ["Channel", "shape_reply", "LIMITS"]


class Channel(StrEnum):
    VOICE = "voice"
    WHATSAPP = "whatsapp"
    EMAIL = "email"
    WEB = "web"


# Voice is measured in words (spoken time); the rest in characters.
LIMITS: dict[Channel, tuple[str, int]] = {
    Channel.VOICE: ("words", 70),
    Channel.WHATSAPP: ("chars", 900),
    Channel.EMAIL: ("chars", 2000),
    Channel.WEB: ("chars", 1200),
}

_MARKUP = re.compile(r"[*_`#>|]+|^\s*[-•]\s+", re.MULTILINE)
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)")


def _truncate_words(text: str, max_words: int) -> str:
    words = text.split()
    if len(words) <= max_words:
        return text
    head = " ".join(words[:max_words])
    ends = list(_SENTENCE_END.finditer(head))
    if ends and ends[-1].end() > len(head) // 2:
        return head[: ends[-1].end()]
    return head.rstrip(",;:") + "."


def shape_reply(text: str, channel: Channel) -> str:
    """Fit an answer to one channel. Never returns an empty string for non-empty input."""
    unit, limit = LIMITS[channel]
    cleaned = " ".join(text.split())
    if channel is Channel.VOICE:
        cleaned = _MARKUP.sub("", cleaned)
        cleaned = " ".join(cleaned.split())
        return _truncate_words(cleaned, limit)
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if end > limit // 2:
        return cut[: end + 1]
    return cut.rstrip() + "…"
