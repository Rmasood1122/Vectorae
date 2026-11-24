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
from sqlalchemy import select

from app.db import models as m
from app.integrations.outreach_base import OutboundMessage
from app.services import generated_copy_guard as guard
from app.services.generated_copy_guard import GeneratedCopyNotAnEmail
from app.workers import outreach_tasks
from app.workers.outreach_tasks import send_message_impl
from tests.conftest import NOW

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


# -----------------------------------------------------------------------------
# The WIRING, not just the detector.
#
# The advisory reviewer on #300 was right: everything above calls
# `guard.check` directly, so the suite would have stayed green if someone moved
# the call below `send_review.gate`, deleted it, or broke the `isinstance`
# branch in the handler -- and a refusal would then be queued for review or
# retried as SCHEDULED. Emptying `_MARKERS` does not cover any of that.
#
# These drive the real send path.
# -----------------------------------------------------------------------------


def _render(subject, body):
    """Stand-in renderer. Keyword-tolerant, like the real one (F02 passes now=)."""
    def _inner(session, strategy, lead, sequence, message, **_kwargs):
        message.subject, message.body = subject, body
        return OutboundMessage(message_id=str(message.id), lead_id=str(lead.id),
                               to_address=lead.email, subject=subject, body=body)
    return _inner


def _message_for(db, lead):
    return db.execute(select(m.Message).where(m.Message.lead_id == lead.id)).scalar_one()


def _audit_rows(db, message):
    return db.execute(select(m.ComplianceAuditLog)
                      .where(m.ComplianceAuditLog.message_id == message.id)).scalars().all()


class TestTheSendPathRefusesIt:
    def test_a_refusal_fails_the_message_and_never_transmits(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render(REFUSAL_SUBJECT, REFUSAL_BODY))
        msg = _message_for(db_session, verified_leads[0])

        out = send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        assert out == "blocked_copy_not_an_email"
        assert fake_channel.sent == [], "a refusal was transmitted to a prospect"
        assert msg.status is m.MessageStatus.FAILED
        assert "not an email" in (msg.error or "")
        assert "do not send" in (msg.error or ""), "the markers are not on the row"

    def test_it_is_audited(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render(REFUSAL_SUBJECT, REFUSAL_BODY))
        msg = _message_for(db_session, verified_leads[0])

        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        audit = _audit_rows(db_session, msg)
        assert [a.decision for a in audit] == ["blocked_copy_not_an_email"]
        assert "do not send" in audit[0].checks_json["markers"]

    def test_no_review_row_is_created(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        """The whole point of checking BEFORE send_review.gate. A refusal must
        never become a row a reviewer can approve with one click -- which is
        exactly how the real one survived on 2026-11-23.

        The lead is given an executive title ON PURPOSE. Without it the message
        would simply send, so no review row would exist either way and this
        test would pass with the guard removed -- proving nothing. `vip_title`
        is the very trigger that held the real refusal in the queue, so with
        the guard gone this reproduces that incident exactly.
        """
        from app.services import send_review

        # The queue is flag-gated and off in this fixture, so `evaluate` would
        # return [] and no row would be written whatever happened. Turn it on,
        # or this asserts nothing.
        monkeypatch.setattr(send_review, "enabled", lambda db, code=None: True)
        lead = verified_leads[0]
        lead.title = "Co-owner"
        db_session.commit()
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render(REFUSAL_SUBJECT, REFUSAL_BODY))
        msg = _message_for(db_session, lead)

        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        reviews = db_session.execute(
            select(m.SendReview).where(m.SendReview.message_id == msg.id)
        ).scalars().all()
        assert reviews == [], "a refusal reached the human review queue"

    def test_a_normal_email_still_sends(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        """The negative control at the integration level: the guard must not
        stand between legitimate copy and the provider."""
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Your 9 p.m. search results",
                                    "I ran that search for your service area and kept a "
                                    "screenshot of each result. Reply and I'll send the "
                                    "audit over."))
        msg = _message_for(db_session, verified_leads[0])

        out = send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        assert out != "blocked_copy_not_an_email"
        assert msg.status is not m.MessageStatus.FAILED

    def test_the_guard_is_not_applied_to_the_owners_own_words(self):
        """The advisory review on #300 found the guard first ran AFTER the
        whole render block, so it also judged the OWNER's words -- approved
        replies, saved openers, win-back copy -- on every channel. A person
        quoting a prospect's own "please do not send me more" would have been
        hard-FAILED with no override and no retry.

        The fix is SCOPE, not markers: `outreach_tasks` now calls the guard
        only where `model_written_email` is set. This pins why that gate is
        load-bearing -- the detector really does flag such a sentence, so
        without the gate a human's message would be destroyed.

        NOT COVERED: an end-to-end test of an owner-written path. Each one is
        gated before it renders (reply copilot needs its flag AND an approved
        draft; win-back needs a consent-ledger opt-in; a saved opener needs an
        opener row), so reaching one takes fixture setup this PR does not
        build. Reported in the PR rather than left implied.
        """
        human_reply = ("Understood - you asked me to do not send any more of "
                       "these, so I have stopped.")
        assert guard.found_markers(None, human_reply) == ["do not send"], (
            "if this stops matching, the model_written_email gate in "
            "outreach_tasks is no longer protecting anything and this test "
            "should be reconsidered"
        )
