"""Refuse to send generated copy that is not an email, or that lies about an
attachment.

TWO CHECKS, TWO REMEDIES
------------------------
``check``            the copy is an operator note or a refusal, not an email.
                     Terminal: the message is FAILED and never retried.
``check_attachment`` the copy tells the recipient a file is attached. Held,
                     not failed: the claim comes from the step brief and a
                     brief edit makes the next render clean (M-78).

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
drops the architectural sense, and ``_ATTACHMENT_DENIED`` keeps an honest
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

#: A DENIAL that this message carries a file is honest copy, not a claim:
#: "no attachment -- just reply and I'll send it over" is exactly the shape
#: the fixed briefs produce. Only the noun needs this; the verb forms are
#: already first-person claims.
_ATTACHMENT_DENIED = re.compile(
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
            if _ATTACHMENT_DENIED.search(before):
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
