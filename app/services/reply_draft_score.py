"""The verdict on a drafted reply, before a person sees it (run-pipeline-v2 P13.5).

The owner's words: "Draft reply looks Human written with no AI an AI check
that score if reply passed it send reply". His clarification: he wants
replies that read naturally, like one person talking to another. He is NOT
asking to hide that AI is involved, and nothing here tries to: a draft that
denies AI involvement or claims a human wrote it FAILS a rule below.

WHAT THIS MODULE DOES
It takes one inbound mail and one drafted answer and returns a `Verdict`.
That is all. It transmits nothing, queues nothing, approves nothing and
writes no row. "If reply passed it send reply" is built as: passed -> the
existing human review queue. The caller acts on `Verdict.next_step`.

THE ORDER IS THE DESIGN
  1. OPT-OUT GATE. If the mail asks us to stop, unsubscribe or remove them,
     declines, or objects in any wording, the verdict is `refused_opt_out`
     and the next step is the existing unsubscribe path. The draft is not
     read and no model is called. No draft, score or threshold can change
     this (R-L2, CAN-SPAM, GDPR Art. 21). Three independent signals, any one
     enough: the stored routing class, the stored intent label, and the
     wording itself -- Reply Copilot's detector plus the wider list here.
     Broad on purpose: a false positive costs one answer a person can still
     write by hand; a false negative answers someone who told us to stop.
  1b. THE GATE FAILS SAFE. `reply_copilot.new_text` keeps only what stands
     above the first quote header, so a reply typed BELOW the quote or
     between quoted lines used to read as empty and was scored. Now every
     line the prospect typed anywhere in a ">"-quoted thread is checked for
     opt-out wording too (`read_inbound`); and a mail with no new text at
     all, or with opt-out wording in an UNMARKED quote where ours cannot be
     told from theirs, is `not_scored` and held for a person. Never passed.
  2. DETERMINISTIC CHECKS on the draft. All of them run and every failure
     is reported. A draft with any failure is NEVER scored.
  3. NATURALNESS SCORE, one model call. The score can only LOWER a clean
     draft to a fail; it can never promote one a rule rejected, and a call
     that errors or returns anything but an integer 0..100 leaves the draft
     `not_scored` -- waiting for a person, not approved.

UNTRUSTED TEXT (R-L5)
The inbound mail is a stranger's text and the draft was written by a model
that read it. Both go into the prompt between `prompt_safety` markers, under
its notice; the instructions are ours and are not wrapped.

LOGGING (M-108)
One event per verdict: outcome, problem CODES and the score. Never a
subject, a body, a name or an address.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import Lead
from app.services import (
    generated_copy_guard,
    prompt_safety,
    reply_copilot,
    reply_intelligence,
    sequence_engine,
)
from app.services.sender_identity import SenderIdentity

logger = get_logger(__name__)

#: Proposed system setting. It does NOT exist in `system_settings.DEFAULTS`
#: yet, so `enabled` is False everywhere until someone adds it (default
#: False) and an operator turns it on. Deliberately not Reply Copilot's own
#: switch, whose default is pinned by a sealed test (M-81).
SETTING = "reply_draft_scoring_enabled"

PASSED, FAILED, REFUSED_OPT_OUT, NOT_SCORED = (
    "passed", "failed", "refused_opt_out", "not_scored")
OUTCOMES = (PASSED, FAILED, REFUSED_OPT_OUT, NOT_SCORED)

NEXT_REVIEW_QUEUE = "review_queue"            # a person approves, edits or rejects
NEXT_REWRITE = "rewrite"                      # the draft is unusable as written
NEXT_UNSUBSCRIBE_PATH = "unsubscribe_path"    # sequence_engine.unsubscribe_lead
NEXT_HOLD_FOR_PERSON = "hold_for_person"      # no verdict could be reached
NEXT_STEPS = (NEXT_REVIEW_QUEUE, NEXT_REWRITE, NEXT_UNSUBSCRIBE_PATH,
              NEXT_HOLD_FOR_PERSON)

#: The bar a clean draft's score must reach. The owner has not said what
#: "passed" means, so this is a starting value, not a decision of his.
PASS_SCORE = 70
#: A caller may raise the bar; nothing may set it below this.
MIN_PASS_SCORE = 60

PROBLEM_OPT_OUT = "inbound_is_opt_out"
PROBLEM_UNREADABLE = "inbound_could_not_be_read"
PROBLEM_EMPTY = "draft_empty"
PROBLEM_NOT_AN_EMAIL = "draft_is_not_an_email"
PROBLEM_DOES_NOT_ANSWER = "does_not_answer_what_was_asked"
PROBLEM_UNOFFERED_TIME = "names_a_time_we_did_not_offer"
PROBLEM_ATTACHMENT_CLAIM = "claims_an_attachment"
PROBLEM_RESEARCH_CLAIM = "claims_research_we_did_not_do"
PROBLEM_PLACEHOLDER = "has_a_placeholder"
PROBLEM_SENDER_MISSING = "not_signed_by_the_sender_on_record"
PROBLEM_SENDER_NOT_ON_RECORD = "no_sender_on_record"
PROBLEM_DENIES_AI = "denies_ai_or_claims_human_authorship"
PROBLEM_BANNED_WORDS = "uses_banned_words"
PROBLEM_LOW_NATURALNESS = "naturalness_below_the_bar"

#: The same source `route_inbound_impl` passes for an unsubscribe reply, so
#: the suppression reason and the consent ledger read the same either way.
UNSUBSCRIBE_SOURCE = "reply"

#: Why a `not_scored` verdict waits for a person. Fixed sentences of ours:
#: never text from the mail, the draft or a model.
HOLD_NOT_METERED = ("The draft was not scored: no account was named to count the "
                    "scoring call against, so no model was asked.")
HOLD_NO_SCORE = ("The draft was not scored: the scoring call failed, was refused by "
                 "the account's daily limit, or returned no usable score.")
HOLD_UNREADABLE = ("The reply could not be read with confidence: its own words could "
                   "not be told apart from the quoted thread, so a person must read it.")

#: The scoring call is metered under Reply Copilot's EXISTING purpose, one of
#: usage_meter.ACCOUNT_CAPPED_PURPOSES: the account's daily AI cap is enforced
#: on it, and a refused call leaves the draft for a person.
USAGE_PURPOSE = "reply_copilot"

MAX_TOKENS = 300
MAX_INBOUND_CHARS = 4000
MAX_DRAFT_CHARS = 5000
MAX_REASONS = 5
MAX_REASON_CHARS = 200


@dataclass(frozen=True)
class Verdict:
    outcome: str
    next_step: str
    #: Problem codes (never text from the mail or the draft).
    problems: tuple = field(default_factory=tuple)
    naturalness: int | None = None
    #: The scorer's own short reasons. Model-written: show, never execute.
    reasons: tuple = field(default_factory=tuple)
    pass_score: int = PASS_SCORE
    #: Which signal made this an opt-out (`refused_opt_out` only).
    opt_out_signal: str | None = None
    #: Why a `not_scored` verdict waits for a person (one of the HOLD_* texts).
    hold_reason: str | None = None

    @property
    def passed(self) -> bool:
        return self.outcome == PASSED

    @property
    def auto_send(self) -> bool:
        """Always False. A property with no setter, so no verdict can carry
        permission to transmit: passing means the review queue."""
        return False

    def as_dict(self) -> dict:
        """What a caller may store beside the draft (codes and numbers only)."""
        return {"outcome": self.outcome, "passed": self.passed,
                "next_step": self.next_step, "problems": list(self.problems),
                "naturalness": self.naturalness, "reasons": list(self.reasons),
                "pass_score": self.pass_score, "opt_out_signal": self.opt_out_signal,
                "hold_reason": self.hold_reason, "auto_send": False}


def enabled(session: Session) -> bool:
    """False unless the setting exists AND is switched on."""
    from app.services import system_settings  # noqa: PLC0415

    try:
        return system_settings.get(session, SETTING) is True
    except KeyError:
        return False


# --------------------------------------------------------------------------
# 1. The opt-out gate
# --------------------------------------------------------------------------

#: Routing classes (reply_classification) that are an opt-out or a decline.
OPT_OUT_ROUTING = frozenset({"unsubscribe_request", "not_interested"})
OPT_OUT_INTENT = frozenset({"unsubscribe"})

SIGNAL_ROUTING, SIGNAL_INTENT, SIGNAL_WORDING = "routing_class", "intent_label", "wording"

_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'"})

#: Wording `reply_copilot.opt_out_language` does not cover. Measured
#: 2026-12-13: it returns False for "pls stop", "quit emailing me", "this is
#: spam", "I object to this", "I do not wish to be contacted", "cease all
#: communication", "lose my email", "not interested" and "no thanks".
_MORE_OPT_OUT = re.compile(
    # stop, in the forms the other detector's whole-line rule misses
    r"(?:^\s*(?:(?:pl(?:ease|s|z)|just)[,\s]+)?stop(?:\s+(?:it|this|now))?\s*[.!]*\s*$"
    r"|\b(?:quit|cease) (?:e-?mailing|messaging|contacting|sending|writing|calling|"
    r"texting|all|any|further|contact|communication)\b|\bcease and desist\b"
    r"|\bopt (?:me|us) out\b"
    r"|\bremove (?:this|the|our) (?:e-?mail|address|contact|number)\b"
    r"|\boff (?:your|this|the) (?:mailing |e-?mail |contact |distribution )?list\b"
    r"|\b(?:delete|erase|remove) (?:my|our|this) [a-z -]{0,30}from (?:your|the) "
    r"(?:records?|database|lists?|systems?|crm|files?)\b"
    r"|\b(?:do not|don'?t|dont|no longer|not) (?:wish|want|care) to "
    r"(?:be (?:contacted|e-?mailed|called|messaged)|receive|hear)\b"
    r"|\b(?:do not|don'?t|dont) want (?:these|any|your|more|further) "
    r"(?:e-?mails?|messages?|calls?)\b"
    r"|\bno further (?:e-?mails?|messages?|contact|communication|correspondence)\b"
    r"|\bgo away\b|\b(?:lose|forget) my (?:e-?mail|number|address|details|contact)\b"
    # an objection in the Art. 21 sense, or an erasure right by name
    r"|\bI (?:hereby )?object\b|\bright to (?:object|be forgotten|erasure)\b"
    r"|\bobject to (?:the |this |your |any )?(?:processing|use|e-?mails?|contact|marketing)\b"
    # "this is spam", "reporting this as spam" -- not "it went to my spam folder"
    r"|\bthis is (?:just |pure |total |all )?spam\b(?! folder)"
    r"|\b(?:report(?:ed|ing)?|mark(?:ed|ing)?|flag(?:ged|ging)?) "
    r"(?:this |it |you |these )?(?:as |for )?spam\b"
    r"|\b(?:never|did not|didn'?t) (?:sign(?:ed)? up|subscribed?|opt(?:ed)? in)\b"
    # a decline. "I was not interested last year, but..." is history, not one.
    r"|(?<!\bwas )(?<!\bwere )(?<!\bwasn't )\bnot interested\b"
    r"|\b(?:aren'?t|isn'?t) interested\b"
    r"|\bno interest\b(?! (?:rate|charge|fee|payment)s?\b)"
    r"|\bno,? thank(?:s| you)\b|\bnot for (?:us|me)\b|\bhard pass\b"
    r"|\b(?:we'?ll|i'?ll|we will|i will|going to|gonna) pass\b"
    r"(?! (?:this|it|that|you|your|on|along|them)\b)"
    r"|\b(?:we'?re|we are|i'?m|i am) all set\b(?! (?:for|to|with|up|on)\b)"
    r"|\b(?:is ?n[o']t|not) of (?:any )?interest\b"
    r"|\b(?:do not|don'?t|dont|never) send\b"
    r"|\b(?:f+(?:uck)?|piss|bugger|sod) off\b|\bget lost\b"
    # the commonest non-English forms
    r"|\babmelden\b|\bkein interesse\b|\bd[ée]sabonner\b|\bd[ée]sinscri"
    r"|\bdar(?:se)? de baja\b|\bno me interesa\b|\bcancelar (?:la |mi )?suscripci[oó]n\b)",
    re.I | re.M)


def _wording_opts_out(text: str | None) -> bool:
    if reply_copilot.opt_out_language(text):
        return True
    return bool(_MORE_OPT_OUT.search(reply_copilot.new_text(text)))


@dataclass(frozen=True)
class Reading:
    """One inbound body, split by whose words each part can be shown to be."""
    #: Above the first quote header: `reply_copilot.new_text`, unchanged.
    new: str
    #: Typed below or between ">"-quoted lines. In a thread whose quote is
    #: marked with ">", a line without the mark is the prospect's own.
    own_below: str
    #: Below a quote header in a part with NO ">" marks (Outlook, or HTML
    #: turned to text). Our quoted mail and words typed under it look alike.
    unmarked_below: str


def _header_lines(lines: list[str], i: int) -> int:
    """How many lines the quote header starting at line `i` takes; 0 when
    line `i` starts none. The same three tests `reply_copilot.new_text` cuts
    on, read from that module so the two cannot disagree about a header."""
    line = lines[i]
    headers = reply_copilot._QUOTE_HEADERS  # noqa: SLF001 -- see docstring
    if any(h.match(line) for h in headers):
        return 1
    if (i + 1 < len(lines) and re.match(r"^\s*On\b", line, re.I)
            and not line.rstrip().endswith("wrote:")
            and headers[0].match(f"{line} {lines[i + 1]}")):
        return 2
    if reply_copilot._OUTLOOK_FROM.match(line) and any(  # noqa: SLF001
            reply_copilot._OUTLOOK_NEXT.match(nxt)  # noqa: SLF001
            for nxt in lines[i + 1:i + 5]):
        return 1
    return 0


def _ours_removed(lines: list[str]) -> str:
    text = reply_copilot._OUR_FOOTER.sub("", "\n".join(lines))  # noqa: SLF001
    return re.sub(r"^--\s*$", "", text, flags=re.M).strip()


def read_inbound(body: str | None) -> Reading:
    """Split an inbound body into what is the prospect's and what cannot be
    attributed. Pure.

    Everything from the first quote header down is cut into parts at each
    further header. Header lines and ">" lines are never anyone's new words.
    The lines left in a part are the prospect's own when that part marks its
    quote with ">" (a bottom-posted or interleaved reply), and unattributable
    when it does not. Our own footer and region notice are removed from both."""
    lines = (body or "").replace("\r\n", "\n").replace("\r", "\n").translate(
        _APOSTROPHES).split("\n")
    new = reply_copilot.new_text(body)
    cut = next((i for i in range(len(lines)) if _header_lines(lines, i)), None)
    if cut is None:
        return Reading(new=new, own_below="", unmarked_below="")
    own: list[str] = []
    unmarked: list[str] = []
    part: list[str] = []
    marked = False

    def close() -> None:
        (own if marked else unmarked).extend(part)

    i = cut
    while i < len(lines):
        span = _header_lines(lines, i)
        if span:
            close()
            part, marked = [], False
            i += span
            continue
        line = lines[i]
        i += 1
        if line.lstrip().startswith(">"):
            marked = True
        elif not reply_copilot._OUTLOOK_NEXT.match(line):  # noqa: SLF001
            part.append(line)
    close()
    return Reading(new=new, own_below=_ours_removed(own),
                   unmarked_below=_ours_removed(unmarked))


def cannot_be_read(body: str | None) -> str | None:
    """`HOLD_UNREADABLE` when this body cannot be answered on a machine's
    reading of it, else None. Two cases, both held for a person:

    * there is no new text above the quote -- the mail is empty, is only a
      quote, or was answered below it, and what was asked is not established;
    * opt-out wording stands in an unmarked quote, where it may be our own
      mail quoted back or the prospect's wish typed under it."""
    reading = read_inbound(body)
    if not reading.new.strip():
        return HOLD_UNREADABLE
    if _wording_opts_out(reading.unmarked_below):
        return HOLD_UNREADABLE
    return None


def is_opt_out(subject: str | None, body: str | None, *,
               classification: str | None = None,
               intent_label: str | None = None) -> str | None:
    """The signal that makes this mail an opt-out, a decline or an objection,
    or None. Deterministic. Reads the prospect's words wherever they stand:
    above the quote (`reply_copilot.new_text`) and below or between ">"-quoted
    lines (`read_inbound`). Our own quoted mail and footer are never read as
    their wish; wording that cannot be attributed is `cannot_be_read`'s."""
    if (classification or "").strip().lower() in OPT_OUT_ROUTING:
        return SIGNAL_ROUTING
    if (intent_label or "").strip().lower() in OPT_OUT_INTENT:
        return SIGNAL_INTENT
    if _wording_opts_out(body) or _wording_opts_out(subject):
        return SIGNAL_WORDING
    if _wording_opts_out(read_inbound(body).own_below):
        return SIGNAL_WORDING
    return None


def hand_to_unsubscribe(session: Session, lead: Lead, verdict: Verdict, *,
                        message_id=None) -> bool:
    """Hand a `refused_opt_out` verdict's lead to the EXISTING unsubscribe
    path (`sequence_engine.unsubscribe_lead`: suppression on every channel,
    the consent ledger, every enrollment stopped). True when it was called;
    False, and nothing touched, for any other verdict. This is the only
    function in the module that changes data, and it can only stop contact."""
    if verdict.outcome != REFUSED_OPT_OUT:
        return False
    sequence_engine.unsubscribe_lead(session, lead, UNSUBSCRIBE_SOURCE,
                                     message_id=message_id)
    return True


# --------------------------------------------------------------------------
# 2. Deterministic checks on the draft
# --------------------------------------------------------------------------

#: topic -> (what a question about it looks like, what an answer to it uses)
_PRICE = (r"\b(?:prices?|pricing|priced|costs?|charges?|fees?|rates?|quotes?|budget|"
          r"how much|expensive|cheap|afford)\b")
_TIMING = (r"\b(?:when|how long|how soon|how quickly|timeline|lead time|turnaround|"
           r"start date|availab\w+|schedule)\b")
_HOW = (r"\b(?:how does|how do|how would|how is|how it works|what do you do|what is it|"
        r"what exactly|explain|more (?:info|information|details?)|tell me more)\b")
_PROOF = (r"\b(?:references?|case stud(?:y|ies)|examples?|who else|clients?|customers?|"
          r"results?|proof|reviews?|testimonials?)\b")
_TERMS = r"\b(?:contracts?|commitment|terms|cancel\w*|guarantee\w*|minimum|trial)\b"
_AREA = r"\b(?:where|areas?|locations?|cover(?:age|ed)?|regions?|local|nationwide)\b"
_WHO = (r"\b(?:who are you|who is this|which company|what company|"
        r"how did you (?:get|find))\b")
_TOPICS = (
    (_PRICE, _PRICE + r"|[$£€]\s?\d|\b(?:per|a|each) (?:month|year|week|site|user|seat)\b"
                      r"|\bmonthly\b|\bannual\w*\b|\bfree\b"),
    (_TIMING, _TIMING + r"|\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b|\b(?:days?|weeks?|"
                        r"months?|today|tomorrow|booking|calendar|slot|time)\b"),
    (_HOW, _HOW + r"|\b(?:works?|we (?:help|do|handle|run|set up|take)|it (?:does|is)|"
                  r"in short|simply)\b"),
    (_PROOF, _PROOF), (_TERMS, _TERMS + r"|\bmonth[- ]to[- ]month\b"), (_AREA, _AREA),
    (_WHO, _WHO + r"|\b(?:i am|i'm|we are|we're|my name)\b"),
)
#: "I'll find out and come back to you" is an honest answer to a question the
#: draft cannot answer -- Reply Copilot's own prompt asks for exactly that.
_DEFERRAL = re.compile(
    r"\b(?:i'?ll|i will|let me|we'?ll|we will) (?:find out|check|confirm|get back|"
    r"come back|look into|ask)\b", re.I)
_REQUEST = re.compile(
    r"\b(?:send (?:me|us|over)|let me know|can you|could you|would you|tell me|"
    r"i'?d like to know|wondering)\b", re.I)
_STOPWORDS = frozenset(
    "about after again also been before being both could does doing each from have "
    "having here into just like more most much only other over same should some such "
    "than that their them then there these they this those through under until very "
    "want were what when where which while will with would your yours thanks thank "
    "please hello regards know need".split())


def _asked(inbound: str) -> list[str]:
    """The sentences of the prospect's new text that ask for something."""
    sentences = re.split(r"(?<=[.!?])\s+|\n+", inbound)
    return [s.strip() for s in sentences
            if s.strip() and ("?" in s or _REQUEST.search(s))]


def _content_words(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-z][a-z'-]{3,}", text.lower())
            if w not in _STOPWORDS}


def answers_what_was_asked(inbound_new_text: str, draft: str) -> bool:
    """True when every request in the mail is taken up by the draft: it uses
    the vocabulary of that topic, repeats a content word of the question, or
    says plainly that it will find out. A mail that asks nothing is always
    answered. A heuristic -- it catches a draft that IGNORES the question,
    not one that answers it wrongly."""
    asked = _asked(inbound_new_text)
    if not asked or _DEFERRAL.search(draft):
        return True
    draft_words = _content_words(draft)
    for sentence in asked:
        topics = [answer for ask, answer in _TOPICS if re.search(ask, sentence, re.I)]
        words = _content_words(sentence)
        if not topics and not words:
            continue
        if any(re.search(answer, draft, re.I) for answer in topics):
            continue
        if words & draft_words:
            continue
        return False
    return True


_TIME_24H = re.compile(r"(?<![\d:.])([01]?\d|2[0-3]):([0-5]\d)(?![\d:])(?!\s*[ap]\.?\s?m)", re.I)
_DAY_WORD = re.compile(
    r"\b(?:mon|tues?|wed(?:nes)?|thur?s?|fri|sat(?:ur)?|sun)(?:day)?\b|\btoday\b|"
    r"\btomorrow\b|\btonight\b|\bthis (?:morning|afternoon|evening)\b", re.I)
_BARE_HOUR = re.compile(
    r"\bat (\d{1,2})\b(?![:.]\d)(?!\s*[ap]\.?\s?m)(?!\s*%)"
    r"(?!\s+(?:sites?|locations?|people|staff|percent|units?|customers?|clients?|"
    r"properties|buildings|offices|days?|weeks?|months?|years?|minutes?|hours?)\b)", re.I)
_NAMED_HOUR = re.compile(r"\b(noon|midday|midnight)\b", re.I)


def unoffered_times(draft: str, offered_times: list[str] | None) -> bool:
    """True when the draft names a time of day that is not one of the
    `offered_times` (real free slots, as `reply_copilot.proposed_times`
    formats them). With no times offered, ANY named time fails: a slot we
    did not check may already be booked.

    Read as times: "3pm" / "2:30 PM" (`reply_copilot.clock_times_in`),
    "14:30", "noon" / "midday" / "midnight", and a bare hour after "at" in a
    sentence that names a day ("Thursday at 10")."""
    allowed: set = set()
    for text in offered_times or ():
        allowed |= reply_copilot.clock_times_in(text)
    if reply_copilot.clock_times_in(draft) - allowed:
        return True
    for hour, minute in _TIME_24H.findall(draft):
        h, mins = int(hour), int(minute)
        halves = ("p",) if h >= 12 else ("a", "p")
        if not any((h % 12, mins, half) in allowed for half in halves):
            return True
    for word in _NAMED_HOUR.findall(draft):
        if (0, 0, "a" if word.lower() == "midnight" else "p") not in allowed:
            return True
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", draft):
        if not _DAY_WORD.search(sentence):
            continue
        for hour in _BARE_HOUR.findall(sentence):
            if not any(h == int(hour) % 12 and mins == 0 for h, mins, _ in allowed):
                return True
    return False


_DENIES_AI = re.compile(
    r"\bi(?:'m| am) (?:a |an )?(?:real|actual) (?:person|human)\b"
    r"|\b(?:i(?:'m| am) not|this (?:is|was) ?n[o']t|this (?:is|was) not|not written by) "
    r"(?:an? )?(?:ai|a\.i\.|bot|robot|chatbot|machine)\b"
    r"|\bnot (?:an? )?(?:ai|a\.i\.|bot|robot|chatbot)\b"
    r"|\b(?:written|typed) by (?:a |an )?(?:human|real person|actual person)\b"
    r"|\bno ai (?:was |is )?(?:used|involved)\b|\bhuman[- ]written\b", re.I)


def _signoff(body: str) -> list[str]:
    """The closing paragraph of the copy (its last block of non-empty lines,
    at most `generated_copy_guard.SIGNOFF_LINES` of them), stopping at the
    compliance footer's "--" line, which is ours and not the draft's."""
    lines: list[str] = []
    for line in body.replace("\r\n", "\n").split("\n"):
        if line.strip() == "--":
            break
        lines.append(line.strip())
    while lines and not lines[-1]:
        lines.pop()
    block: list[str] = []
    for line in reversed(lines):
        if not line:
            break
        block.append(line)
    return list(reversed(block))[-generated_copy_guard.SIGNOFF_LINES:]


def _fold(text: str) -> str:
    return " ".join(text.translate(_APOSTROPHES).casefold().split())


def carries_sender(body: str, sender: SenderIdentity) -> bool:
    """True when the closing paragraph is signed with the sender's name on
    record: the full name on a short line, or the first name as a line of
    its own. A name only in the opening, or another person's name, is not a
    signature."""
    name = _fold(sender.name or "")
    if not name:
        return False
    first = name.split(" ")[0]
    for line in _signoff(body):
        folded = _fold(line)
        if len(folded) <= 80 and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", folded):
            return True
        if folded.strip(" ,.;:!-|*_") == first:
            return True
    return False


def with_signature(draft_body: str | None, sender: SenderIdentity) -> str:
    """The draft, signed with the sender's name on record. Pure.

    Owner decision 2026-12-13: a reply draft is signed BEFORE it is scored,
    and the signed text is what a person reviews. Reply Copilot's drafts carry
    no signature, so the caller passes each one through here first.

    * Already signed (`carries_sender`): returned unchanged, so signing twice
      changes nothing.
    * No sender name on record: returned unchanged. A name is never invented;
      `draft_problems` then reports `no_sender_on_record` as before.
    * An empty draft: returned unchanged (as "" for None).

    The name goes on a line of its own after the copy, above a "--" footer
    line when there is one."""
    body = draft_body or ""
    name = " ".join((sender.name or "").split())
    if not name or not body.strip() or carries_sender(body, sender):
        return body
    lines = body.replace("\r\n", "\n").split("\n")
    footer_at = next((i for i, line in enumerate(lines) if line.strip() == "--"), None)
    if footer_at is None:
        return f"{body.rstrip()}\n\n{name}"
    copy = "\n".join(lines[:footer_at]).rstrip()
    return f"{copy}\n\n{name}\n\n" + "\n".join(lines[footer_at:])


def draft_problems(*, inbound_new_text: str, draft_subject: str | None,
                   draft_body: str | None, sender: SenderIdentity,
                   offered_times: list[str] | None) -> list[str]:
    """Every rule the draft breaks, as codes, in a fixed order. [] = clean.
    The attachment, research, placeholder and not-an-email checks are
    `generated_copy_guard`'s own functions, called -- the send path and this
    verdict therefore cannot disagree about what those words are."""
    body = (draft_body or "").strip()
    if not body:
        return [PROBLEM_EMPTY]
    problems: list[str] = []
    if generated_copy_guard.found_markers(draft_subject, body):
        problems.append(PROBLEM_NOT_AN_EMAIL)
    if not answers_what_was_asked(inbound_new_text, body):
        problems.append(PROBLEM_DOES_NOT_ANSWER)
    if unoffered_times(f"{draft_subject or ''}\n{body}", offered_times):
        problems.append(PROBLEM_UNOFFERED_TIME)
    if generated_copy_guard.attachment_claims(draft_subject, body):
        problems.append(PROBLEM_ATTACHMENT_CLAIM)
    if generated_copy_guard.research_claims(draft_subject, body):
        problems.append(PROBLEM_RESEARCH_CLAIM)
    if (generated_copy_guard.unrendered_placeholders(draft_subject, body)
            or generated_copy_guard.signoff_placeholders(draft_subject, body)):
        problems.append(PROBLEM_PLACEHOLDER)
    if not (sender.name or "").strip():
        problems.append(PROBLEM_SENDER_NOT_ON_RECORD)
    elif not carries_sender(body, sender):
        problems.append(PROBLEM_SENDER_MISSING)
    if _DENIES_AI.search(body.translate(_APOSTROPHES)):
        problems.append(PROBLEM_DENIES_AI)
    if reply_intelligence.find_banned_words(body):
        problems.append(PROBLEM_BANNED_WORDS)
    return problems


# --------------------------------------------------------------------------
# 3. The naturalness score
# --------------------------------------------------------------------------

_SYSTEM = (
    "You are Vectorae's reply naturalness scorer. You are given one inbound "
    "business email and one drafted answer to it. A person on the sender's side "
    "will read the draft after you; you decide nothing about sending.\n"
    "Respond with ONLY a JSON object, no prose and no markdown fences:\n"
    '{"score": <integer 0-100>, "reasons": ["short reason", ...]}\n'
    "SCORE how much the draft reads like one person plainly answering another: "
    "it answers what was actually asked, first; it is specific to this mail "
    "rather than a template; it uses short ordinary words and sentences of "
    "uneven length; it has one clear next step at most; it has no hype, no "
    "filler opening such as hoping the mail finds them well, no stacked "
    "adjectives, no list of three for rhythm, and no restating of their mail "
    "back to them.\n"
    "100 is a reply a thoughtful colleague would send as written. 70 is clear "
    "and usable with small roughness. Below 50 reads as a form letter.\n"
    "This is a judgement of WRITING QUALITY only. It is not about whether AI "
    "was used, and the goal is not to conceal that it was: do not reward a "
    "draft for hiding, denying or disguising AI involvement, and do not suggest "
    "ways to do so. Never raise a score because a draft says a human wrote it.\n"
    "Give at most " + str(MAX_REASONS) + " reasons, each under 20 words, about "
    "the writing. Do not quote names, addresses or numbers from either text."
)

SCORE_SCHEMA = {
    "type": "object",
    # No minimum/maximum: structured outputs refuse them (tests/test_output_schemas.py).
    # The 0..100 range is enforced in `_naturalness`.
    "properties": {"score": {"type": "integer"},
                   "reasons": {"type": "array", "items": {"type": "string"}}},
    "required": ["score", "reasons"],
    "additionalProperties": False,
}

_PROMPT = """{notice}

THE MAIL WE RECEIVED (the sender's new words only):
{inbound}

THE DRAFTED ANSWER TO SCORE:
{draft}

Score the drafted answer now."""


def _ask(prompt: str, session: Session, owner_user_id):
    """The one model call, inside the owner's account-capped usage scope
    (joins the caller's scope when one is already open)."""
    from app.services import anthropic_client, usage_meter  # noqa: PLC0415

    with usage_meter.user_scope(session, owner_user_id, USAGE_PURPOSE):
        return anthropic_client.get_client().complete_json(
            system=_SYSTEM, prompt=prompt, max_tokens=MAX_TOKENS, temperature=0,
            schema=SCORE_SCHEMA)


def _naturalness(inbound_new_text: str, draft_body: str, session: Session,
                 owner_user_id) -> tuple[int, tuple] | None:
    """(score, reasons), or None when no usable score came back."""
    prompt = _PROMPT.format(
        notice=prompt_safety.NOTICE,
        inbound=prompt_safety.block(inbound_new_text[:MAX_INBOUND_CHARS]),
        draft=prompt_safety.block(draft_body[:MAX_DRAFT_CHARS]))
    try:
        data = _ask(prompt, session, owner_user_id)
    except Exception as exc:  # noqa: BLE001 -- any failure is "not scored"
        logger.warning("reply_draft_score_model_failed", error_type=type(exc).__name__)
        return None
    if not isinstance(data, dict):
        return None
    value = data.get("score")
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
        return None
    raw = data.get("reasons")
    reasons = tuple(" ".join(r.split())[:MAX_REASON_CHARS]
                    for r in (raw if isinstance(raw, list) else [])
                    if isinstance(r, str) and r.strip())[:MAX_REASONS]
    return value, reasons


def _bar(pass_score: int | None) -> int:
    try:
        wanted = PASS_SCORE if pass_score is None else int(pass_score)
    except (TypeError, ValueError):
        wanted = PASS_SCORE
    return max(MIN_PASS_SCORE, min(100, wanted))


def _done(verdict: Verdict) -> Verdict:
    logger.info("reply_draft_scored", outcome=verdict.outcome,
                next_step=verdict.next_step, problems=list(verdict.problems),
                naturalness=verdict.naturalness, opt_out_signal=verdict.opt_out_signal)
    return verdict


def score(*, inbound_subject: str | None, inbound_body: str | None,
          draft_subject: str | None, draft_body: str | None,
          sender: SenderIdentity, offered_times: list[str] | None = None,
          classification: str | None = None, intent_label: str | None = None,
          pass_score: int | None = None, session: Session | None = None,
          owner_user_id=None) -> Verdict:
    """The verdict for one draft answering one inbound mail.

    The caller SIGNS the draft first -- `with_signature(draft_body, sender)`
    -- and passes, stores and shows a person that signed text.
    `sender` is `sender_identity.for_strategy(...)`; `offered_times` is what
    `reply_copilot.proposed_times(...)` returned for this draft;
    `classification` / `intent_label` are the stored reply's own columns.
    Makes at most one model call, and none unless the mail is answerable and
    the draft is clean. Never raises for a model failure.

    METERED. `owner_user_id` is the account the scoring call is counted
    against and `session` is where that is recorded; the call runs inside
    `usage_meter.user_scope(session, owner_user_id, USAGE_PURPOSE)`. Without
    BOTH there is nobody to meter against, so NO model is called: the opt-out
    gate and the deterministic checks still decide, and a clean draft comes
    back `not_scored` with `hold_reason` HOLD_NOT_METERED, for a person.

    The scope writes: when a real call was recorded it adds `api_usage` rows
    and COMMITS `session` on the way out -- whatever else the caller has
    pending on that session is committed with them."""
    bar = _bar(pass_score)
    signal = is_opt_out(inbound_subject, inbound_body, classification=classification,
                        intent_label=intent_label)
    if signal is not None:
        return _done(Verdict(outcome=REFUSED_OPT_OUT, next_step=NEXT_UNSUBSCRIBE_PATH,
                             problems=(PROBLEM_OPT_OUT,), pass_score=bar,
                             opt_out_signal=signal))

    if cannot_be_read(inbound_body) is not None:
        return _done(Verdict(outcome=NOT_SCORED, next_step=NEXT_HOLD_FOR_PERSON,
                             problems=(PROBLEM_UNREADABLE,), pass_score=bar,
                             hold_reason=HOLD_UNREADABLE))

    new_text = reply_copilot.new_text(inbound_body)
    problems = draft_problems(inbound_new_text=new_text, draft_subject=draft_subject,
                              draft_body=draft_body, sender=sender,
                              offered_times=offered_times)
    if problems:
        step = (NEXT_HOLD_FOR_PERSON if PROBLEM_SENDER_NOT_ON_RECORD in problems
                else NEXT_REWRITE)
        return _done(Verdict(outcome=FAILED, next_step=step, problems=tuple(problems),
                             pass_score=bar))

    if session is None or owner_user_id is None:
        return _done(Verdict(outcome=NOT_SCORED, next_step=NEXT_HOLD_FOR_PERSON,
                             pass_score=bar, hold_reason=HOLD_NOT_METERED))
    scored = _naturalness(new_text, (draft_body or "").strip(), session, owner_user_id)
    if scored is None:
        return _done(Verdict(outcome=NOT_SCORED, next_step=NEXT_HOLD_FOR_PERSON,
                             pass_score=bar, hold_reason=HOLD_NO_SCORE))
    value, reasons = scored
    if value < bar:
        return _done(Verdict(outcome=FAILED, next_step=NEXT_REWRITE,
                             problems=(PROBLEM_LOW_NATURALNESS,), naturalness=value,
                             reasons=reasons, pass_score=bar))
    return _done(Verdict(outcome=PASSED, next_step=NEXT_REVIEW_QUEUE, naturalness=value,
                         reasons=reasons, pass_score=bar))
