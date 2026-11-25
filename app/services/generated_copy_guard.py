"""Refuse to send generated copy that is not an email, that lies about an
attachment, or that claims work on the prospect we have not done.

THREE CHECKS, TWO REMEDIES
--------------------------
``check``            the copy is an operator note or a refusal, not an email.
                     Terminal: the message is FAILED and never retried.
``check_attachment`` the copy tells the recipient a file is attached. Held,
                     not failed: the claim comes from the step brief and a
                     brief edit makes the next render clean (M-78).
``check_research``   the copy claims we already ran, pulled or hold a search,
                     audit or screenshot OF THIS PROSPECT. Held, for the same
                     reason as the attachment claim and with the same remedy.

WHY THIS EXISTS
---------------
On 2026-11-23 the first real batch of 16 emails was rendered. One of them
(lead: a Co-owner at an HVAC company) came out as the generator's own refusal
to write the email, addressed to the operator, with the subject line
``HOLD - do not send: ...`` and a numbered list of the inputs it was missing.

The model behaved correctly -- the brief demanded competitor names, a ledger
slot status and an audit date that are not in the lead data, and it declined to
invent them. The PIPELINE was wrong: it stored that refusal as the message body
and queued it for delivery. Nothing anywhere checked that the generator had
actually produced an email.

It did not reach anyone, but only by luck: an unrelated review trigger (the
recipient's executive title) held every message in that batch for a human. A
lead without that title would have been emailed an internal engineering note.

WHAT THIS DOES
--------------
``check`` looks at the FINAL rendered subject and body for wording that an
outbound sales email does not contain but an operator note does. A hit raises
``GeneratedCopyNotAnEmail``; the send path marks the message FAILED and never
retries it, because re-rendering the same brief against the same data produces
the same refusal.

WHY THE ATTACHMENT CHECK EXISTS
-------------------------------
``send_email(*, to, subject, html, text)`` has no attachment parameter, and
neither does any adapter beneath it: there is no code path by which an
outbound email can carry a file. So "open the attached audit" is always
false, whatever the brief asked for.

Nothing caught it. ``check`` asks "is this an email", and an email that lies
about an attachment IS an email -- two of the four entries in this module's
own negative-control corpus are real SENT copy making that claim, kept there
with a comment saying exactly that. Three more were rendered on 2026-11-25
and were about four hours from sending; a person reading them is what
stopped it.

The precision problem, stated plainly: this product sells to HVAC, plumbing
and electrical contractors, for whom "an attached garage" is ordinary copy.
A check that matched the word "attached" would block real mail. So
``_ATTACHMENT_CLAIMS`` lists the claim CONSTRUCTIONS, ``_ATTACHED_INNOCENT``
drops the architectural sense, and ``_DENIED_BEFORE`` keeps an honest
denial ("no attachment -- just reply and I'll send it") sendable.

FAILS CLOSED, DELIBERATELY
--------------------------
Unlike ``guardrails.send_copy_block`` -- which returns [] when its feature flag
is off or the product row is missing -- this check has no flag and no early
return. A refusal is never legitimate copy, so there is no configuration in
which sending one is correct.

CHOSEN TO AVOID FALSE POSITIVES
-------------------------------
Every marker below is a phrase that real outbound copy does not use. A false
positive stops a legitimate email, so the list is deliberately narrow and
evidence-driven: ``tests/test_generated_copy_guard.py`` replays the real
refusal (blocked) AND all fifteen real emails from that same batch, asserting
none of them trips it. Add a marker only with a negative-control test proving
it does not fire on genuine copy.
"""

from __future__ import annotations

import re
from datetime import timedelta

#: Phrases that appear in an operator note or a refusal and effectively never
#: in outbound sales copy. Matched case-insensitively against subject + body.
#: Each entry is (marker, why it is safe) -- the reason is kept next to the
#: marker so a later reader can judge it without digging through git history.
_MARKERS: tuple[tuple[str, str], ...] = (
    ("do not send", "a send instruction aimed at the operator"),
    ("do-not-send", "same, hyphenated"),
    ("pre-send gate", "names this system's internals"),
    ("missing inputs", "a defect report, not a message to a person"),
    ("missing input:", "singular form of the same"),
    ("can't go out", "talks ABOUT the email instead of being one"),
    ("cannot go out", "same"),
    ("as briefed", "refers to the brief, which the recipient cannot see"),
    ("the brief's requirement", "quotes the instruction back at the operator"),
    ("i won't invent", "a refusal to fabricate, addressed to the operator"),
    ("i will not invent", "same"),
    ("enrichment is empty", "names an internal data field"),
)


#: A claim that THIS message carries a file. POSITIVE patterns only: the rule
#: at the top of this module is that a marker must be wording real outbound
#: copy does not use, so this deliberately does NOT match the bare word
#: "attached". Each entry is (pattern, why it is a claim and not ordinary
#: English), kept together for the same reason as _MARKERS.
_ATTACHMENT_CLAIMS: tuple[tuple[str, str], ...] = (
    (r"\b(?:is|are|'s)\s+attached\b",
     "'the screenshot is attached' -- states this message carries it"),
    (r"\battached\s+(?:is|are|you)\b",
     "'attached is the audit', 'attached you will find'"),
    (r"\bthe\s+attached\b",
     "'in the attached audit' -- refers to a file as if present"),
    (r"\b(?:i|we)(?:'ve|'ll|'m|'re| have| will| am| are)?\s*attach(?:ed|ing)\b",
     "'I attached an audit', 'I'm attaching' -- a first-person claim"),
    (r"\b(?:see|find|open)\s+(?:the\s+)?attached\b",
     "'see attached', 'open the attached' -- tells them to open a file"),
    (r"\bplease\s+find\b",
     "'please find attached' and its truncations"),
    (r"\battachments?\b",
     "the noun names a file on this message; nothing can be"),
    (r"\benclos(?:ed|ing|ure|ures)\b",
     "the postal form of the same claim"),
)

#: A DENIAL is honest copy, not a claim: "no attachment -- just reply and
#: I'll send it over", "I never kept the screenshots", "no audit yet" are
#: exactly the shape the fixed briefs produce. Looks BACKWARDS from a match
#: for a negation still inside the same clause, so it is SHARED by the
#: attachment and research checks rather than written twice -- the question
#: it answers ("is this occurrence being denied?") is identical in both.
_DENIED_BEFORE = re.compile(
    r"\b(?:no|not|never|without|isn't|aren't|none|zero|nothing)\b[^.!?]{0,24}$",
    re.I)

#: Words that make "attached" ARCHITECTURAL rather than epistolary. An
#: attached garage is ordinary copy for an HVAC, plumbing or electrical
#: prospect -- the exact trades this product sells to -- so none of these may
#: trip the guard. "attached to" is excluded as a separate sense entirely
#: ("attached to the ductwork", "attached to the idea").
_ATTACHED_INNOCENT = re.compile(
    r"attached\s+(?:to\b|"
    r"garages?|carports?|dwellings?|units?|homes?|houses?|buildings?|"
    r"structures?|sheds?|decks?|porch(?:es)?|rooms?|suites?|apartments?|"
    r"sun\s*rooms?|workshops?)",
    re.I)


class GeneratedCopyNotAnEmail(Exception):
    """The rendered copy is an operator note or a refusal, not an email.

    ``outreach_tasks`` catches this and marks the message FAILED. Never
    retried: the same brief and the same data produce the same output.
    """

    def __init__(self, markers: list[str]) -> None:
        super().__init__(", ".join(markers))
        self.markers = markers


#: Marks a held row so it is distinguishable from a transient send failure
#: (M-72 counts those) and from daily_send_approval's hold.
ATTACHMENT_ERROR_PREFIX = "copy_claims_attachment: "

#: How long a held message waits. A day, not an hour: the same brief over the
#: same data renders the same claim, so retrying sooner only spends model
#: budget while nobody has had a chance to edit the brief.
ATTACHMENT_RETRY = timedelta(hours=24)


class GeneratedCopyClaimsAttachment(Exception):
    """The copy tells the recipient a file is attached. None can be.

    ``outreach_tasks`` catches this and HOLDS the message (still SCHEDULED,
    pushed out) rather than failing it: the claim comes from the step brief,
    and a brief edit makes the next render clean. Failing it would discard a
    lead that one edit would have rescued.
    """

    def __init__(self, claims: list[str]) -> None:
        super().__init__(", ".join(claims))
        self.claims = claims


def found_markers(subject: str | None, body: str | None) -> list[str]:
    """Every marker present in the copy, in the order listed. [] when clean.

    Separate from ``check`` so a caller can report what matched without
    catching an exception (the review UI, a test, an audit row).
    """
    haystack = f"{subject or ''}\n{body or ''}".lower()
    # Collapse runs of whitespace so a line break inside a marker still hits.
    haystack = re.sub(r"\s+", " ", haystack)
    return [marker for marker, _why in _MARKERS if marker in haystack]


def check(subject: str | None, body: str | None) -> None:
    """Raise ``GeneratedCopyNotAnEmail`` when the copy is not an email."""
    markers = found_markers(subject, body)
    if markers:
        raise GeneratedCopyNotAnEmail(markers)


def attachment_claims(subject: str | None, body: str | None) -> list[str]:
    """Every phrase claiming this message carries a file. [] when clean.

    ``app/services/email_sender.py``'s ``send_email(*, to, subject, html,
    text)`` has no attachment parameter, and neither does any adapter beneath
    it -- there is no code path by which an outbound email can carry a file.
    So a sentence telling the recipient to open an attachment is always
    false, whatever the brief asked for.

    An innocent occurrence is dropped before the claim is reported: see
    ``_ATTACHED_INNOCENT``. That matters more here than it looks, because the
    leads this product sells to are HVAC, plumbing and electrical
    contractors, for whom "an attached garage" is ordinary copy.
    """
    haystack = re.sub(r"\s+", " ", f"{subject or ''}\n{body or ''}")
    found: list[str] = []
    for pattern, _why in _ATTACHMENT_CLAIMS:
        for match in re.finditer(pattern, haystack, re.I):
            # Judge the occurrence in context, not the pattern in isolation.
            window = haystack[match.start():match.end() + 24]
            if _ATTACHED_INNOCENT.search(window):
                continue
            before = haystack[max(0, match.start() - 32):match.start()]
            if _DENIED_BEFORE.search(before):
                continue
            phrase = " ".join(match.group(0).split()).lower()
            if phrase not in found:
                found.append(phrase)
    return found


def check_attachment(subject: str | None, body: str | None) -> None:
    """Raise ``GeneratedCopyClaimsAttachment`` when the copy promises a file.

    Separate from ``check`` because the REMEDY differs, and the send path
    depends on that difference. A refusal is terminal -- the same brief over
    the same data renders the same refusal, so the message is failed and
    never retried. An attachment claim is not: it comes from the brief, and
    editing the brief (``PATCH /sequences/{id}/steps/{step_no}``) makes the
    next render clean. So this one HOLDS the message instead of failing it.
    """
    claims = attachment_claims(subject, body)
    if claims:
        raise GeneratedCopyClaimsAttachment(claims)


# ---------------------------------------------------------------------------
# THIRD CHECK: copy that claims work on the prospect we have not done.
#
# WHY. On 2026-11-25 a step-1 brief was rewritten to forbid exactly this,
# in those words: "NEVER say we have already run, pulled, searched or checked
# this prospect's area, or that we hold a screenshot of it. We have not."
# The very next render broke it. Message a67c52f1 SENT at 15:04:26Z saying
# "I searched that moment for your service area on Google, Maps and an AI
# assistant, and kept the screenshots", and a sibling render on the SAME
# brief obeyed the rule ("I haven't pulled yours yet"). Same brief, same
# step, opposite behaviour -- which is the whole argument for a deterministic
# check: a brief is a prompt, and a prohibition in a prompt is advisory.
#
# WHAT MAKES IT FALSE. Nothing in app/ produces, stores or sends a search,
# audit or screenshot of a prospect's visibility. The only occurrence of
# "screenshot" in app/ is this module's own comment, and the three *Audit*
# models (ComplianceAuditLog, ActivityAuditEvent, SecurityAuditEvent) are
# internal event logs, unrelated to anything a prospect would be shown.
#
# HOW THIS DIFFERS FROM THE ATTACHMENT CHECK -- read this before relaxing it.
# The attachment claim is STRUCTURALLY false: send_email(*, to, subject,
# html, text) has no parameter that could carry a file, so no product
# decision can make "the audit is attached" true. This claim is only
# PRODUCT-false: it is false because the audit is built after the prospect
# replies, not before. If a pre-send audit step is ever built, this check
# becomes wrong and must be changed with it --
# tests/test_generated_copy_guard.py::test_the_premise_still_holds fails when
# a producer appears, so the next person is told rather than left to find out.
#
# THE PRECISION PROBLEM. Claiming to have done research is not itself the
# harm -- personalization IS this product, and "I saw you serve Dallas" is
# both true (it is in the lead data) and the thing customers pay for. The
# harm is narrower: claiming to POSSESS A DELIVERABLE about this prospect
# when the email's only ask is for them to reply and request it. So every
# pattern below requires a COMPLETED, FIRST-PERSON act, and all but the
# "it is ready" forms require an ARTIFACT NOUN behind a determiner. Present
# and future tense are left alone on purpose: "I run a disclosed test",
# "I'll build the audit" and "I'm running this with contractors" are all
# honest and all sendable.

#: Artifact nouns: a thing we would have to produce and hand over. "audit"
#: earns its place carefully -- these leads are HVAC, plumbing and electrical
#: contractors who SELL energy and safety audits, so "you offer energy
#: audits" must stay sendable. It does: every pattern below needs a
#: first-person completed verb or an explicit "is ready", never the bare noun.
_ARTIFACT = r"(?:screenshots?|audit|report|results?|findings?|analysis|scan|snapshot)"
#: A determiner, so "customers report that ..." (noun-less verb) cannot match.
_DET = r"(?:the|a|an|your|my|our|this|that|those|these|some)"
#: Positive auxiliaries only. "haven't", "won't" and "didn't" are single
#: tokens that cannot match `have\s+`, so a denial never reaches the verb --
#: which is why "I haven't pulled yours yet" needs no exception here.
_DONE = r"(?:(?:have|had|already|just|then)\s+)*"

#: A claim that we hold, or already produced, a deliverable about THIS
#: prospect. Each entry is (pattern, why it is a claim and not ordinary copy).
_RESEARCH_CLAIMS: tuple[tuple[str, str], ...] = (
    (rf"\b(?:i|we)\s+{_DONE}(?:ran|did|performed|completed|finished|conducted)\s+"
     rf"{_DET}\s+(?:search|audit|test|scan|check|analysis|research)\b",
     "'I ran that search' -- states the work is done; it is not"),
    (rf"\b(?:i|we)\s+{_DONE}searched\b[^.!?]{{0,40}}\byour\b",
     "'I searched ... for your service area' -- the real sent claim"),
    (rf"\b(?:i|we)\s+{_DONE}(?:ran|pulled|checked|searched|audited|scanned)\s+"
     r"(?:yours|your)\b",
     "'I pulled yours', 'I ran your area' -- done, about them"),
    (rf"(?<!you )\b(?:kept|took|grabbed|captured|saved|pulled|built|prepared)\s+"
     rf"{_DET}\s+{_ARTIFACT}\b",
     "'and kept the screenshots' -- claims possession of the deliverable"),
    (rf"\b(?:i|we)\s*(?:'ve|'ve got)?\s*{_DONE}(?:have|got)\s+{_DET}\s+{_ARTIFACT}\b",
     "'I have the report' -- same possession claim, stated directly"),
    (rf"\b{_DET}\s+{_ARTIFACT}\s+(?:is|are|'s)\s+"
     r"(?:ready|done|complete|completed|finished|waiting|below|here)\b",
     "'the audit is ready' -- offers a deliverable that does not exist"),
    (rf"\b(?:here|below)\s+(?:is|are)\s+(?:{_DET}\s+)?{_ARTIFACT}\b",
     "'here are the results' -- presents it as supplied with this email"),
    (rf"\b{_DET}\s+{_ARTIFACT}\s+(?:shows?|reveals?|confirms?)\b",
     "'the screenshots show which rivals' -- describes a result we lack"),
)


#: Marks a held row, like ATTACHMENT_ERROR_PREFIX and for the same reason:
#: so it is distinguishable from a transient send failure (M-72 counts those).
RESEARCH_ERROR_PREFIX = "copy_claims_research: "

#: A day, for the same reason as ATTACHMENT_RETRY: the same brief over the
#: same data renders the same claim, so retrying sooner only spends model
#: budget before anyone has had the chance to edit the brief.
RESEARCH_RETRY = timedelta(hours=24)


class GeneratedCopyClaimsResearch(Exception):
    """The copy says we already ran or hold work on this prospect. We do not.

    ``outreach_tasks`` catches this and HOLDS the message, exactly as it does
    for an attachment claim: the claim comes from the step brief, and editing
    the brief makes the next render clean.
    """

    def __init__(self, claims: list[str]) -> None:
        super().__init__(", ".join(claims))
        self.claims = claims


def research_claims(subject: str | None, body: str | None) -> list[str]:
    """Every phrase claiming completed work on this prospect. [] when clean.

    Deliberately blind to present and future tense: the offer this product
    actually makes ("I'll run your area and walk you through it") must stay
    sendable, and so must a general statement of the programme ("I run a
    disclosed test with contractors"). Only a COMPLETED first-person act, or
    an artifact presented as ready, is a claim.
    """
    haystack = re.sub(r"\s+", " ", f"{subject or ''}\n{body or ''}")
    found: list[str] = []
    for pattern, _why in _RESEARCH_CLAIMS:
        for match in re.finditer(pattern, haystack, re.I):
            before = haystack[max(0, match.start() - 32):match.start()]
            if _DENIED_BEFORE.search(before):
                continue
            phrase = " ".join(match.group(0).split()).lower()
            if phrase not in found:
                found.append(phrase)
    return found


def check_research(subject: str | None, body: str | None) -> None:
    """Raise ``GeneratedCopyClaimsResearch`` when the copy claims our work.

    Held rather than failed, like ``check_attachment``: the brief is the root
    cause and one brief edit rescues the lead. See this module's third-check
    comment for why this one is product-false rather than structurally false.
    """
    claims = research_claims(subject, body)
    if claims:
        raise GeneratedCopyClaimsResearch(claims)
