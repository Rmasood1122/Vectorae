"""The last check between source code and a reader: documents and answers.

Two kinds of finding, handled differently:

  blocking    the text contains code or key material in a form that cannot be
              safely masked (a fenced code block, a doctest, a private key
              block). A document with one is WITHHELD whole, and an answer with
              one is refused.
  redactable  a value shaped like a secret, an address, a connection string or
              a URL. It is replaced by a marker. A document is still usable; an
              answer containing one is refused, because a model that produced
              a credential-shaped string has been given the wrong material.

Nothing here is a substitute for not reading secret files (see reader.py). It
is the backstop for a secret that was written into an ordinary module.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

__all__ = ["Scan", "scan"]

MARKER = "[redacted]"


@dataclass(frozen=True)
class _Rule:
    name: str
    pattern: re.Pattern[str]
    blocking: bool


_RULES: tuple[_Rule, ...] = (
    _Rule("fenced-code", re.compile(r"```"), True),
    _Rule("doctest", re.compile(r"^\s*>>>", re.MULTILINE), True),
    _Rule("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), True),
    _Rule("token", re.compile(r"\b(?:sk|pk|rk|xox[abp])[-_][A-Za-z0-9_-]{16,}"), False),
    _Rule("aws-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b"), False),
    _Rule("connection-string",
          re.compile(r"\b(?:postgres(?:ql)?|mysql|rediss?|mongodb)(?:\+\w+)?://\S+", re.I),
          False),
    _Rule("assigned-secret",
          re.compile(r"(?i)\b(?:api[_-]?key|secret|token|password|passwd)\b"
                     r"\s*[:=]\s*['\"]?[^\s'\"]{8,}"),
          False),
    _Rule("long-hex", re.compile(r"\b[0-9a-f]{32,}\b", re.I), False),
    _Rule("email",
          re.compile(r"[A-Za-z0-9._%+-]+@(?!example\.(?:com|org)\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
          False),
    _Rule("url", re.compile(r"https?://\S+"), False),
)


@dataclass(frozen=True)
class Scan:
    text: str
    blocking: tuple[str, ...] = ()
    redacted: tuple[str, ...] = ()
    notes: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        """True when nothing was found at all: safe to use unchanged."""
        return not self.blocking and not self.redacted


def scan(text: str) -> Scan:
    """Find blocking material and mask redactable material. Never raises."""
    blocking: list[str] = []
    redacted: list[str] = []
    out = text or ""
    for rule in _RULES:
        if rule.blocking:
            if rule.pattern.search(out):
                blocking.append(rule.name)
            continue
        out, count = rule.pattern.subn(MARKER, out)
        if count:
            redacted.append(rule.name)
    return Scan(text=out, blocking=tuple(blocking), redacted=tuple(redacted))
