"""BM25 retrieval over code documents, tuned for identifiers.

A question says "daily cap" and the code says `send_daily_cap` or `DailyCap`,
so tokens are split on underscores and camel-case boundaries, lowercased and
lightly stemmed. The module path is indexed too, weighted twice, because a
question often names the area ("the webhook handler") before the symbol.

Standard library only: no new dependency (R-C3).
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from app.services.code_support.documents import CodeDocument

__all__ = ["CodeIndex", "Hit", "tokenize", "MIN_SCORE"]

# Below this, a match is noise, not "related code". Tuned on the test corpus
# in tests/code_support; an unrelated question must score under it.
MIN_SCORE = 1.0

_STOP = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for",
    "from", "how", "i", "if", "in", "is", "it", "of", "on", "or", "the", "this",
    "to", "what", "when", "where", "which", "who", "why", "with", "you", "your",
    "my", "we", "our", "they", "their", "that", "there", "get", "work", "works",
})
_WORD = re.compile(r"[A-Za-z0-9]+")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")


def _stem(token: str) -> str:
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def tokenize(text: str) -> list[str]:
    out: list[str] = []
    for word in _WORD.findall(text):
        for piece in word.split("_"):
            for part in _CAMEL.findall(piece):
                token = _stem(part.lower())
                if len(token) > 1 and token not in _STOP:
                    out.append(token)
    return out


@dataclass(frozen=True)
class Hit:
    document: CodeDocument
    score: float


class CodeIndex:
    """An immutable BM25 index over a fixed set of documents."""

    def __init__(self, documents: list[CodeDocument], k1: float = 1.5, b: float = 0.75):
        self._documents = list(documents)
        self._k1 = k1
        self._b = b
        self._term_freqs: list[Counter[str]] = []
        self._lengths: list[int] = []
        doc_freq: Counter[str] = Counter()
        for doc in self._documents:
            # Path tokens are counted twice: the module a question names is a
            # stronger signal than a word that happens to appear in the body.
            tokens = tokenize(doc.rel_path) * 2 + tokenize(doc.text)
            counts = Counter(tokens)
            self._term_freqs.append(counts)
            self._lengths.append(len(tokens))
            doc_freq.update(counts.keys())
        n = len(self._documents)
        self._avg_len = (sum(self._lengths) / n) if n else 0.0
        self._idf = {
            term: math.log(1 + (n - df + 0.5) / (df + 0.5)) for term, df in doc_freq.items()
        }

    def __len__(self) -> int:
        return len(self._documents)

    def search(self, query: str, k: int = 4, min_score: float = MIN_SCORE) -> list[Hit]:
        terms = set(tokenize(query))
        if not terms or not self._documents:
            return []
        scored: list[Hit] = []
        for doc, freqs, length in zip(self._documents, self._term_freqs, self._lengths):
            score = 0.0
            norm = 1 - self._b + self._b * (length / self._avg_len if self._avg_len else 1)
            for term in terms:
                tf = freqs.get(term, 0)
                if tf == 0:
                    continue
                score += self._idf[term] * (tf * (self._k1 + 1)) / (tf + self._k1 * norm)
            if score >= min_score:
                scored.append(Hit(document=doc, score=round(score, 4)))
        scored.sort(key=lambda h: (-h.score, h.document.rel_path))
        return scored[:k]
