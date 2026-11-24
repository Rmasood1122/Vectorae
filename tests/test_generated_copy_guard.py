"""The send path must refuse copy that is an operator note, not an email.

The positive case is modelled on a real 2026-11-23 render: the generator
declined to write the email because the brief demanded competitor names and a
status that were not in the lead data, and the pipeline queued that refusal for
delivery with the subject "HOLD - do not send: ...".

The negative controls matter more than the positive one. A guard that blocks a
legitimate email is worse than no guard, so every shape of copy this sequence
actually produces is replayed here and asserted CLEAN -- including the fixed
wording, which still discusses "the audit" and offers to send it.

Synthetic names and example.com addresses only (R-S5).
"""

from __future__ import annotations

import pytest

from app.services import generated_copy_guard as guard
from app.services.generated_copy_guard import GeneratedCopyNotAnEmail

# --- the defect, as it actually rendered -------------------------------------

REFUSAL_SUBJECT = "HOLD - do not send: Vance / Northwind Air"
REFUSAL_BODY = """Pre-send gate failed. This email can't go out as briefed.

Missing inputs:
1. No ledger row or written boundary for the service area, so I can't state
   the slot status exactly.
2. No audit screenshot or rival names, so the brief's requirement to name the
   rivals that appear in the results can't be met.
3. No audit date, so I can't confirm it is under 5 days old.
4. Enrichment is empty, and the state is unconfirmed.

I won't invent competitors or a slot status. Supply a fresh audit, the rivals
shown in the screenshot, and the ledger status with its boundary."""

# --- copy this sequence really sends -----------------------------------------
# Two before the 2026-11-24 brief change (they claimed an attachment, which is
# a DIFFERENT defect -- untrue, but still an email) and two after it.

LEGITIMATE = [
    pytest.param(
        "Northwind Air at 9 p.m.",
        "A homeowner's AC dies at 9 p.m. They don't call around. They search once "
        "and call whoever shows up first.\n\nI ran that search for Northwind Air on "
        "Google, Maps and an AI assistant. The screenshot is attached.\n\nI take one "
        "HVAC company per service area. Never two competitors in the same market.\n\n"
        "Open the screenshot first, then reply with a time that works.",
        id="pre-fix-claims-attachment",
    ),
    pytest.param(
        "What Northwind shows up as at 9 p.m.",
        "Dana, a homeowner's AC dies at 9 p.m. They search once and call whoever "
        "shows up.\n\nI attached an audit of exactly that search. Look at who gets "
        "the call and where Northwind sits.\n\nI never take two competitors in the "
        "same market, so the audit is only useful to one company in yours.",
        id="pre-fix-attached-audit",
    ),
    pytest.param(
        "Your 9 p.m. search results",
        "A homeowner's AC dies at 9 p.m. They don't call the company they know. They "
        "call whoever shows up first.\n\nI ran that search for your service area - "
        "Google, Maps and an AI assistant - and kept a screenshot of each one. It "
        "shows which competitors come back, and where you do or don't.\n\nI take one "
        "HVAC company per service area. I never work with two competitors in the same "
        "market.\n\nReply and I'll send the audit over, then we can put 15 minutes on "
        "the calendar to go through it.",
        id="post-fix-audit-on-reply",
    ),
    pytest.param(
        "What shows up at 9 p.m. for Northwind",
        "Most electrical contractors never check what a stranger sees after hours. "
        "I'd rather test it than assume.\n\nI haven't pulled yours yet, and I won't "
        "name rivals I haven't verified. Reply with your main service area and I'll "
        "build the audit.",
        id="post-fix-degraded-honestly",
    ),
]


class TestTheRefusalIsBlocked:
    def test_the_real_refusal_raises(self):
        with pytest.raises(GeneratedCopyNotAnEmail) as got:
            guard.check(REFUSAL_SUBJECT, REFUSAL_BODY)
        # Several independent markers, so removing any single phrase from a
        # future refusal would not slip it past the guard.
        assert len(got.value.markers) >= 3, got.value.markers

    def test_the_subject_alone_is_enough(self):
        """The body is the giveaway here, but the subject carried it too, and a
        refusal could be short enough to live entirely in the subject."""
        with pytest.raises(GeneratedCopyNotAnEmail):
            guard.check(REFUSAL_SUBJECT, "")

    def test_a_marker_split_across_a_line_break_still_hits(self):
        """Rendered copy wraps. A marker broken by a newline is the same words."""
        with pytest.raises(GeneratedCopyNotAnEmail):
            guard.check(None, "This email can't go\nout as briefed.")

    def test_markers_are_reported_for_the_audit_row(self):
        markers = guard.found_markers(REFUSAL_SUBJECT, REFUSAL_BODY)
        assert "do not send" in markers
        assert "missing inputs" in markers


class TestLegitimateCopyIsNeverBlocked:
    """The negative control. These are the shapes this sequence really sends."""

    @pytest.mark.parametrize("subject,body", LEGITIMATE)
    def test_real_outbound_copy_passes(self, subject, body):
        assert guard.found_markers(subject, body) == []
        guard.check(subject, body)  # must not raise

    def test_discussing_the_audit_and_sending_it_on_reply_is_fine(self):
        """The post-fix wording mentions the audit, screenshots and sending it
        later. None of that is an operator note."""
        guard.check("Audit for your area",
                    "Reply and I'll send the audit over. It has a screenshot of "
                    "each result and takes five minutes to read.")

    def test_the_word_brief_alone_does_not_trip_it(self):
        """'brief' is an ordinary English word. Only the operator-facing phrase
        'the brief's requirement' is a marker."""
        guard.check("Quick note", "I'll keep this brief: 15 minutes, that's the ask.")

    def test_saying_you_will_not_invent_results_to_a_prospect_is_allowed(self):
        """A seller may honestly say they won't make numbers up. The marker is
        the operator-facing 'I won't invent competitors or a slot status'."""
        assert guard.found_markers(
            None, "I won't guess at your numbers and I don't invent case studies.",
        ) == []


class TestEdges:
    def test_empty_copy_does_not_raise(self):
        """An empty render is a different failure, handled elsewhere. This guard
        must not claim it is a refusal."""
        guard.check(None, None)
        guard.check("", "")

    def test_case_is_ignored(self):
        with pytest.raises(GeneratedCopyNotAnEmail):
            guard.check("HOLD - DO NOT SEND", "whatever")
