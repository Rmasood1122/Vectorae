"""What makes an email look like spam: a deterministic score with reasons.

Pure functions over the words that will be sent: no database, no network, no
model. `score` answers one question, "would a content filter tag this?", the
way rule-based filters do: each problem found adds points, and a total at or
above THRESHOLD is tagged. The 5.0 threshold is SpamAssassin's documented
default; the weights are OURS.

What this is not: Gmail's, Outlook's or Zoho's own filter. None of them offers
a way to ask for a verdict before sending, and all of them also weigh sender
reputation and recipient behaviour, which no reading of the text can see. A
clean result means "no content problem we know of", never "will reach the
inbox" (docs/features/spam-gate.md).

PRECISION matters as much as detection (MEMORY M-85): a false tag stops a real
email. One salesy word is never enough on its own, and trade copy ("HVAC",
"NFPA", "no obligation estimate") is pinned sendable in tests/test_spam_rules.py.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

THRESHOLD = 5.0

#: Phrases filters weigh heavily and a cold prospect reads as a scam. The
#: pre-launch sequence review (adversarial_review) reads the same two lists.
HIGH_RISK_PHRASES = (
    "guaranteed", "risk-free", "risk free", "100% free", "act now", "click here",
    "buy now", "earn money", "make money fast", "cash bonus", "winner",
    "once in a lifetime", "no obligation", "double your")
SALESY_PHRASES = (
    "limited time", "urgent", "special promotion", "exclusive deal", "free trial",
    "no cost", "apply now", "amazing", "incredible opportunity")

#: Words that are capitals in ordinary trade and B2B copy.
ACRONYMS = frozenset({
    "HVAC", "NFPA", "NATE", "OSHA", "EPA", "HIPAA", "GDPR", "CASL", "PECR", "SAAS", "HTML",
    "CRM", "API", "ROI", "KPI", "SEO", "PPC", "CEO", "CFO", "CTO", "COO", "USA", "LLC", "INC",
    "MEP", "ADA", "UL", "AC", "A/C", "B2B", "SOC2", "ISO", "FAQ", "PDF", "ASAP", "NYC"})

_SHORTENERS = ("bit.ly", "tinyurl.com", "goo.gl", "t.co", "ow.ly", "is.gd", "buff.ly",
               "rebrand.ly", "cutt.ly", "rb.gy", "shorturl.at", "tiny.cc")
_SHORTENER = re.compile(
    r"(?i)(?<![\w.-])(?:%s)/\S+" % "|".join(re.escape(h) for h in _SHORTENERS))
URL = re.compile(r"(?i)\bhttps?://[^\s<>\")]+")
_IP_LINK = re.compile(r"(?i)\bhttps?://\d{1,3}(?:\.\d{1,3}){3}")
_PUNYCODE_LINK = re.compile(r"(?i)\bhttps?://[^\s/]*xn--")

#: Zero-width and other invisible characters. U+200D is left out: it joins
#: ordinary emoji.
INVISIBLE = re.compile("[\u00ad\u200b\u200c\u2060\u2061\u2062\u2063\ufeff]")
#: A word mixing Latin letters with Cyrillic, or with the Greek letters that
#: look Latin. Other Greek is left out: "10kΩ" is ordinary electrical copy.
_MIXED_SCRIPT = re.compile(
    r"\b(?=\w*[A-Za-z])(?=\w*[\u0400-\u04ff\u0391\u0392\u0395-\u0397\u0399\u039a"
    r"\u039c\u039d\u039f\u03a1\u03a4\u03a5\u03a7\u03bf\u03c1\u03c5])\w+\b")
#: "F R E E": four or more single letters set apart by spaces.
_SPACED_WORD = re.compile(r"(?<!\w)(?:[A-Za-z] ){3,}[A-Za-z](?!\w)")
FAKE_REPLY = re.compile(r"^\s*(?:(?:re|fwd?)\s*:\s*)+", re.I)
EMOJI = re.compile("[\U0001f300-\U0001faff\u2600-\u27bf\ufe0f\u200d]")
WORD = re.compile(r"[A-Za-z][A-Za-z0-9/&'’-]*")
MONEY_RUN = re.compile(r"\${2,}")
EXCLAIM_RUN = re.compile(r"!{2,}")

#: From this many emoji on, the body reads as decorated.
EMOJI_LIMIT = 4

#: What sequence_engine.compliance_footer puts before the postal line
#: (asserted against the real footer in tests/test_spam_gate.py).
_FOOTER_MARK = "\n\n--\n"


@dataclass(frozen=True)
class SpamReason:
    """One thing a filter would hold against the email."""

    code: str
    points: float
    detail: str   # what was found, in words a person can act on
    fix: str      # what to change; also the instruction given to the rewriter


@dataclass(frozen=True)
class SpamReport:
    reasons: tuple[SpamReason, ...] = field(default_factory=tuple)

    @property
    def score(self) -> float:
        return round(sum(r.points for r in self.reasons), 2)

    @property
    def tagged(self) -> bool:
        return self.score >= THRESHOLD

    @property
    def codes(self) -> list[str]:
        return [r.code for r in self.reasons]


def message_text(body: str | None) -> str:
    """The body without the footer the system appends (postal address and the
    unsubscribe link), which must never count against the copy."""
    return (body or "").rsplit(_FOOTER_MARK, 1)[0]


def shouting_words(text: str) -> list[str]:
    """Capitalised words of four letters or more that are not trade acronyms
    or product codes ("R410A")."""
    return [w for w in WORD.findall(text)
            if len(w) >= 4 and w.isupper() and w not in ACRONYMS
            and not any(c.isdigit() for c in w)]


def subject_is_shouting(subject: str) -> bool:
    letters = [c for c in subject if c.isalpha()]
    return (len(WORD.findall(subject)) >= 2 and len(letters) >= 8
            and bool(shouting_words(subject))
            and sum(c.isupper() for c in letters) / len(letters) > 0.8)


def _phrases(text: str, phrases: tuple[str, ...]) -> list[str]:
    return [p for p in phrases
            if re.search(rf"(?<!\w){re.escape(p)}(?!\w)", text, re.I)]


def _subject_reasons(subject: str, *, threaded: bool) -> list[SpamReason]:
    out: list[SpamReason] = []
    if subject_is_shouting(subject):
        out.append(SpamReason("subject_all_caps", 2.5, "The subject line is in capitals.",
                              "Write the subject in ordinary sentence case."))
    if not threaded and FAKE_REPLY.match(subject):
        out.append(SpamReason(
            "subject_fake_reply", 5.0,
            "The subject starts with Re: or Fwd: but there is no earlier conversation.",
            "Remove Re: or Fwd: from the subject."))
    if EXCLAIM_RUN.search(subject) or MONEY_RUN.search(subject) or subject.count("!") >= 2:
        out.append(SpamReason("subject_punctuation", 1.5,
                              "The subject has repeated ! or $ signs.",
                              "Use no exclamation marks or dollar runs in the subject."))
    if len(subject) > 100:
        out.append(SpamReason("subject_too_long", 1.0,
                              f"The subject is {len(subject)} characters long.",
                              "Cut the subject to under 60 characters."))
    if EMOJI.search(subject):
        out.append(SpamReason("subject_emoji", 1.0, "The subject contains an emoji.",
                              "Remove the emoji from the subject."))
    return out


def _link_reasons(text: str) -> list[SpamReason]:
    out: list[SpamReason] = []
    if _SHORTENER.search(text):
        out.append(SpamReason("link_shortener", 5.0,
                              "A link goes through a URL shortener, which hides where it leads.",
                              "Use the full address of the page, or remove the link."))
    if _IP_LINK.search(text) or _PUNYCODE_LINK.search(text):
        out.append(SpamReason("link_disguised", 5.0,
                              "A link points at a bare IP address or a look-alike domain.",
                              "Remove that link."))
    links = len(URL.findall(text))
    if links > 3:
        out.append(SpamReason("too_many_links", 3.0 if links > 6 else 1.5,
                              f"The email carries {links} links.",
                              "Keep one link at most."))
    return out


def _disguise_reasons(text: str) -> list[SpamReason]:
    out: list[SpamReason] = []
    if INVISIBLE.search(text):
        out.append(SpamReason("invisible_characters", 5.0,
                              "The text contains invisible characters.",
                              "Remove the invisible characters."))
    if _MIXED_SCRIPT.search(text):
        out.append(SpamReason("look_alike_letters", 5.0,
                              "A word mixes Latin letters with look-alikes from another alphabet.",
                              "Retype the word in one alphabet."))
    if _SPACED_WORD.search(text):
        out.append(SpamReason("spaced_out_word", 3.0,
                              "A word is spelled out with spaces between its letters.",
                              "Write the word normally or remove it."))
    return out


def _tone_reasons(subject: str, body: str) -> list[SpamReason]:
    out: list[SpamReason] = []
    text = f"{subject}\n{body}"
    for phrase in _phrases(text, HIGH_RISK_PHRASES):
        out.append(SpamReason(f"phrase:{phrase}", 2.5, f"Contains the phrase “{phrase}”.",
                              f"Say it without “{phrase}”."))
    for phrase in _phrases(text, SALESY_PHRASES):
        out.append(SpamReason(f"phrase:{phrase}", 1.0, f"Contains the phrase “{phrase}”.",
                              f"Say it without “{phrase}”."))
    shouting = shouting_words(body)
    if len(shouting) >= 3:
        out.append(SpamReason("shouting", 2.0, "Several words are in capitals.",
                              "Write them in ordinary case."))
    if body.count("!") >= 3:
        out.append(SpamReason("exclamation_marks", 1.5,
                              f"The email has {body.count('!')} exclamation marks.",
                              "Use at most one exclamation mark."))
    if MONEY_RUN.search(body):
        out.append(SpamReason("dollar_run", 2.0, "The email has runs of $ signs.",
                              "Remove the repeated dollar signs."))
    if len(EMOJI.findall(body)) >= EMOJI_LIMIT:
        out.append(SpamReason("emoji_heavy", 1.0, "The email has several emoji.",
                              "Remove the emoji."))
    if body.strip() and len(body.split()) < 20 and URL.search(body):
        out.append(SpamReason("mostly_a_link", 2.0,
                              "The email is little more than a link.",
                              "Say in two or three sentences why you are writing."))
    return out


def score(subject: str | None, body: str | None, *, threaded: bool = False) -> SpamReport:
    """Every reason a content filter would hold against this email.

    `threaded`: the email follows an earlier one to the same person, so a
    "Re:" subject is honest."""
    subject, text = subject or "", message_text(body)
    return SpamReport(tuple(
        _subject_reasons(subject, threaded=threaded)
        + _link_reasons(text)
        + _disguise_reasons(f"{subject}\n{text}")
        + _tone_reasons(subject, text)))
