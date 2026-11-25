"""Refuse to send generated copy that is not an email.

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


class GeneratedCopyNotAnEmail(Exception):
    """The rendered copy is an operator note or a refusal, not an email.

    ``outreach_tasks`` catches this and marks the message FAILED. Never
    retried: the same brief and the same data produce the same output.
    """

    def __init__(self, markers: list[str]) -> None:
        super().__init__(", ".join(markers))
        self.markers = markers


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
