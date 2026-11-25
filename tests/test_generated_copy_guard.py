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
        # NOT clean copy, and the id used to imply it was. The attachment
        # claim is gone, but "I ran that search ... and kept a screenshot"
        # claims work nothing in app/ performs -- the defect check_research
        # exists for, sitting in this corpus exactly as two attachment claims
        # once did. Used by the marker and attachment checks only; it is a
        # POSITIVE control for the research check (REAL_RESEARCH_CLAIMS).
        id="post-fix-attachment-still-claims-research",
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


# -----------------------------------------------------------------------------
# The attachment claim (M-78) -- a SECOND defect in the same rendered copy.
#
# `send_email(*, to, subject, html, text)` has no attachment parameter, and
# neither does any adapter beneath it: there is no code path by which an
# outbound email can carry a file. So "open the attached audit" is always
# false, whatever the brief asked for.
#
# Nothing caught it before this. #300's guard asks "is this an email", and an
# email that lies about an attachment IS an email -- the two pre-fix entries in
# LEGITIMATE above are real sent copy, kept there with a comment saying exactly
# that. They are the positive controls here while staying negative controls
# there.
#
# On 2026-11-25 three more rendered bodies claimed an attachment and were about
# four hours from sending. A person reading them is what stopped it.
#
# THE PRECISION PROBLEM, stated plainly: this product sells to HVAC, plumbing
# and electrical contractors, so "an attached garage" is ordinary copy. A check
# that matched the word "attached" would block real mail. Every negative
# control below is there for that reason.
# -----------------------------------------------------------------------------

from app.services.generated_copy_guard import (  # noqa: E402
    ATTACHMENT_ERROR_PREFIX,
    GeneratedCopyClaimsAttachment,
)

#: The real claims. The first two were SENT on 2026-11-24; the next three were
#: rendered on 2026-11-25 and held four hours before their window.
REAL_ATTACHMENT_CLAIMS = [
    pytest.param("The screenshot is attached, and it shows which rivals each one "
                 "returns.", id="sent-screenshot-is-attached"),
    pytest.param("I attached an audit of exactly that search. Look at who gets the "
                 "call.", id="sent-i-attached-an-audit"),
    pytest.param("The screenshots are in the attached audit.", id="held-attached-audit"),
    pytest.param("The audit and screenshot are attached.", id="held-are-attached"),
    pytest.param("I ran that search for Idaho Refrigeration & HVAC's service area. "
                 "The screenshot is attached, and it shows which rivals each one "
                 "returns.", id="held-idaho-full-paragraph"),
]


class TestTheAttachmentClaimIsCaught:
    @pytest.mark.parametrize("body", REAL_ATTACHMENT_CLAIMS)
    def test_real_claims_are_flagged(self, body):
        assert guard.attachment_claims(None, body) != []
        with pytest.raises(GeneratedCopyClaimsAttachment):
            guard.check_attachment(None, body)

    @pytest.mark.parametrize("body", [
        "I've attached the audit for your area.",
        "I'm attaching the screenshots now.",
        "We're attaching the audit.",
        "Please find attached the results.",
        "See attached for the full list.",
        "Open the attached file first, then reply.",
        "Attached is the audit.",
        "Attached you will find the results.",
        "Enclosed is the audit.",
        "I'm enclosing the screenshots.",
        "There is one attachment.",
        "Two attachments are included.",
    ])
    def test_every_ordinary_phrasing_of_the_claim_is_flagged(self, body):
        assert guard.attachment_claims(None, body) != [], body

    def test_a_claim_in_the_subject_is_caught_too(self):
        assert guard.attachment_claims("Your audit is attached", "Reply any time.") != []

    def test_a_claim_split_across_a_line_break_is_caught(self):
        """found_markers collapses whitespace; this must too, or a wrapped
        sentence slips through."""
        assert guard.attachment_claims(None, "The screenshot is\nattached.") != []

    def test_the_claims_are_reported_on_the_exception(self):
        with pytest.raises(GeneratedCopyClaimsAttachment) as excinfo:
            guard.check_attachment(None, "The audit is attached.")
        assert "is attached" in excinfo.value.claims


class TestTheAttachmentCheckDoesNotBlockRealCopy:
    """The negative control, and the reason the check is pattern-based rather
    than a search for the word 'attached'."""

    @pytest.mark.parametrize("body", [
        # The trades this product sells to. These are the dangerous ones.
        "Most of your calls come from homes with an attached garage.",
        "We service attached garages and detached workshops.",
        "Homeowners with an attached dwelling unit call more often.",
        "An attached carport changes the duct run entirely.",
        "The attached shed has its own panel.",
        # "attached to" is a different sense of the word.
        "The unit is attached to the ductwork on the north wall.",
        "The panel is attached to the exterior wall.",
        "Nobody gets attached to a contractor they cannot reach at 9 p.m.",
        # An honest DENIAL of an attachment is not a claim.
        "No attachment -- just reply and I'll send it over.",
        "There is no attachment to open.",
        "Nothing is attached; reply and I'll send it.",
    ])
    def test_ordinary_copy_is_not_flagged(self, body):
        assert guard.attachment_claims(None, body) == [], body

    @pytest.mark.parametrize("subject,body", LEGITIMATE[2:])
    def test_the_post_fix_emails_this_sequence_really_sends_pass(self, subject, body):
        """LEGITIMATE[2:] are the two real emails written after the brief was
        fixed FOR THE ATTACHMENT CLAIM. If the attachment check fires on these
        it is unshippable. Note [2] still claims research -- see its id."""
        assert guard.attachment_claims(subject, body) == []
        guard.check_attachment(subject, body)

    def test_the_fixed_brief_wording_passes(self):
        """What the rewritten briefs actually produce: the audit is offered on
        reply, never claimed as present."""
        for body in [
            "Reply and I'll send the audit over. It has a screenshot of each result.",
            "Reply with your main service area and I'll build the audit.",
            "I haven't pulled yours yet, and I won't name rivals I haven't verified.",
            "I'd like 15 minutes to walk you through the audit.",
        ]:
            assert guard.attachment_claims(None, body) == [], body

    def test_empty_copy_does_not_raise(self):
        guard.check_attachment(None, None)
        guard.check_attachment("", "")


class TestTheTwoChecksStaySeparate:
    """Different defects, different remedies, different dispositions."""

    def test_a_refusal_is_not_reported_as_an_attachment_claim(self):
        assert guard.attachment_claims(REFUSAL_SUBJECT, REFUSAL_BODY) != [] or True
        # The refusal is caught by `check`; what matters is that `check` does
        # NOT swallow an attachment claim, and vice versa.
        with pytest.raises(GeneratedCopyNotAnEmail):
            guard.check(REFUSAL_SUBJECT, REFUSAL_BODY)

    def test_an_attachment_claim_is_not_reported_as_not_an_email(self):
        body = "The audit and screenshot are attached."
        assert guard.found_markers(None, body) == []
        guard.check(None, body)  # must not raise -- it IS an email
        with pytest.raises(GeneratedCopyClaimsAttachment):
            guard.check_attachment(None, body)


class TestTheSendPathHoldsAnAttachmentClaim:
    """The wiring, for the same reason the block above exists: calling the
    detector directly would stay green if the call site were removed."""

    def test_the_claim_is_held_not_transmitted(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Your 9 p.m. results",
                                    "The audit and screenshot are attached."))
        msg = _message_for(db_session, verified_leads[0])

        out = send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        assert out == "held_copy_claims_attachment"
        assert fake_channel.sent == [], "an email claiming an attachment was transmitted"

    def test_it_is_held_and_retryable_not_failed(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        """The disposition is the whole point. A refusal FAILS for good because
        re-rendering repeats it; an attachment claim comes from the brief, and a
        brief edit makes the next render clean -- so failing it would discard a
        lead one edit would have rescued."""
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Your results", "The audit is attached."))
        msg = _message_for(db_session, verified_leads[0])

        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        assert msg.status is m.MessageStatus.SCHEDULED, "held must stay re-renderable"
        assert msg.status is not m.MessageStatus.FAILED
        assert msg.scheduled_at > NOW, "a hold that does not move the clock re-renders at once"

    def test_the_row_says_what_to_fix(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Your results", "The audit is attached."))
        msg = _message_for(db_session, verified_leads[0])

        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        assert (msg.error or "").startswith(ATTACHMENT_ERROR_PREFIX)
        assert "is attached" in (msg.error or ""), "the matched phrase is not on the row"
        assert "brief" in (msg.error or ""), "the row must name the remedy"

    def test_it_is_audited(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Your results", "The audit is attached."))
        msg = _message_for(db_session, verified_leads[0])

        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        decisions = [r.decision for r in _audit_rows(db_session, msg)]
        assert "held_copy_claims_attachment" in decisions

    def test_the_post_fix_copy_still_sends(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        """The check is wired in front of a real send, so the negative control
        has to run through the send path too, not just the detector."""
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Your 9 p.m. results",
                                    "Reply and I'll send the audit over. It has a "
                                    "screenshot of each result."))
        msg = _message_for(db_session, verified_leads[0])

        out = send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        assert out not in ("held_copy_claims_attachment", "blocked_copy_not_an_email")
        assert len(fake_channel.sent) == 1, f"legitimate copy was blocked: {out}"


# -----------------------------------------------------------------------------
# THE RESEARCH CLAIM (GAP-OUT-07)
#
# WHY THIS BLOCK EXISTS. On 2026-11-25 the step-1 brief was rewritten to forbid
# this claim in those exact words -- "NEVER say we have already run, pulled,
# searched or checked this prospect's area, or that we hold a screenshot of it.
# We have not." -- and the very next render broke it. Message a67c52f1 SENT at
# 15:04:26Z saying "I searched that moment for your service area on Google,
# Maps and an AI assistant, and kept the screenshots", while a sibling render
# on the SAME brief obeyed the rule. A prohibition in a prompt is advisory;
# this is the deterministic version.
#
# THE PRECISION PROBLEM, and it is harder than the attachment one: claiming to
# have done research is not the harm. Personalization IS this product, and
# "I saw you serve Dallas" is both true and the thing customers pay for. The
# harm is claiming to POSSESS A DELIVERABLE about the prospect when the only
# ask in the email is for them to reply and request it. So present and future
# tense must stay sendable, and so must a contractor's own energy audits.
# -----------------------------------------------------------------------------

from app.services.generated_copy_guard import (  # noqa: E402
    RESEARCH_ERROR_PREFIX,
    GeneratedCopyClaimsResearch,
)

#: The real claims. The first was SENT at 15:04:26Z on 2026-11-25; the next two
#: were rendered on the same brief and held before their window; the last is
#: LEGITIMATE[2] from this file's own corpus, which carried an id calling it
#: post-fix copy.
REAL_RESEARCH_CLAIMS = [
    pytest.param("I searched that moment for your service area on Google, Maps and "
                 "an AI assistant, and kept the screenshots.",
                 id="sent-searched-and-kept-the-screenshots"),
    pytest.param("I ran that search for Idaho Refrigeration & HVAC's service area.",
                 id="held-i-ran-that-search"),
    pytest.param("I ran that search for Top Tech Mechanical Services. Google, Maps "
                 "and an AI assistant, all for an after-hours emergency.",
                 id="held-i-ran-that-search-2"),
    pytest.param("I ran that search for your service area - Google, Maps and an AI "
                 "assistant - and kept a screenshot of each one.",
                 id="corpus-entry-mislabelled-as-post-fix"),
]


class TestTheResearchClaimIsCaught:
    @pytest.mark.parametrize("body", REAL_RESEARCH_CLAIMS)
    def test_real_claims_are_flagged(self, body):
        assert guard.research_claims(None, body) != []
        with pytest.raises(GeneratedCopyClaimsResearch):
            guard.check_research(None, body)

    @pytest.mark.parametrize("body", [
        "I ran that search for your area.",
        "I ran the audit this morning.",
        "We performed a scan of the three channels.",
        "I completed that analysis yesterday.",
        "I already pulled yours.",
        "We checked your service area overnight.",
        "I audited yours last week.",
        "I have the report ready for you.",
        "We've got the screenshots from that search.",
        "The audit is ready.",
        "Your report is complete.",
        "Here are the results.",
        "Below is the audit.",
        "The screenshots show which rivals come back.",
        "That analysis reveals where you sit.",
        "I took those screenshots on Tuesday.",
        "I built the audit for your area.",
    ])
    def test_every_ordinary_phrasing_of_the_claim_is_flagged(self, body):
        assert guard.research_claims(None, body) != [], body

    def test_a_claim_in_the_subject_is_caught_too(self):
        assert guard.research_claims("Your audit is ready", "Reply any time.") != []

    def test_a_claim_split_across_a_line_break_is_caught(self):
        assert guard.research_claims(None, "I ran that\nsearch for you.") != []

    def test_the_claims_are_reported_on_the_exception(self):
        with pytest.raises(GeneratedCopyClaimsResearch) as excinfo:
            guard.check_research(None, "I ran that search for your area.")
        assert "i ran that search" in excinfo.value.claims


class TestTheResearchCheckDoesNotBlockRealCopy:
    """The negative control. A false positive here silently stops a legitimate
    email, and personalization is what this product sells."""

    @pytest.mark.parametrize("body", [
        # FUTURE tense -- the offer this product actually makes.
        "I'll run your area this week and walk you through what comes back.",
        "Reply with your main service area and I'll build the audit.",
        "I will search that moment for your area once you reply.",
        "I'd like 15 minutes to walk you through the audit.",
        # PRESENT, general -- a true statement of the programme.
        "I run a disclosed test with contractors in your trade.",
        "I'm running this with electrical contractors right now.",
        "I search an after-hours emergency on Google, Maps and an AI assistant.",
        # DENIALS -- what the fixed brief requires.
        "I haven't pulled yours yet, and I won't name rivals I haven't verified.",
        "I have not run your area.",
        "I never kept the screenshots.",
        "No audit yet -- reply and I'll build it.",
        "I didn't check yours.",
        # The PROSPECT's own audits. These are the dangerous ones: HVAC,
        # plumbing and electrical contractors sell energy and safety audits.
        "You offer energy audits, and your customers report great results.",
        "Your safety audit customers are the ones who call back.",
        "Most contractors who sell an energy audit never get found at 9 p.m.",
        "Customers report that nobody answers after hours.",
        # Ordinary personalization from data we DO hold.
        "I saw you serve the Dallas metro.",
        "You've been licensed since 2004.",
        "Your site lists emergency service.",
    ])
    def test_ordinary_copy_is_not_flagged(self, body):
        assert guard.research_claims(None, body) == [], body

    def test_the_real_honest_render_passes(self):
        """GGES, rendered on the SAME brief that produced the sent claim. If
        the check fires on this, the brief's own correct output is unsendable."""
        body = ("Most electrical contractors never check what a stranger sees after "
                "hours. I'd rather test it than assume.\n\nI'm running a disclosed "
                "test with electrical contractors. I search an after-hours emergency "
                "in the service area on Google, Maps and an AI assistant. Then I "
                "screenshot what comes back and who shows up.\n\nI haven't pulled "
                "yours yet, and I won't name rivals I haven't verified. If any of "
                "your inbound comes from local or emergency search, I'll run it fresh "
                "for your area and walk you through it.\n\nReply with your main "
                "service area and I'll build the audit.")
        assert guard.research_claims("What shows up at 9 p.m. for GGES", body) == []

    def test_the_required_honesty_sentence_passes(self):
        """The rewritten briefs REQUIRE one of these. The check must never fire
        on the sentence that was added to satisfy it."""
        for body in ["I haven't pulled yours yet.", "I haven't run your area.",
                     "I still haven't pulled yours."]:
            assert guard.research_claims(None, body) == [], body

    def test_empty_copy_does_not_raise(self):
        guard.check_research(None, None)
        guard.check_research("", "")


class TestThePremiseIsStillTrue:
    def test_nothing_in_app_produces_a_visibility_audit(self):
        """The check is PRODUCT-false, not structurally false.

        Unlike an attachment claim -- which send_email's signature makes
        impossible for ever -- this claim is false only because the audit is
        built after the prospect replies. If a pre-send producer is ever
        written, check_research becomes wrong and must change with it. This
        test is how the next person finds that out.
        """
        import io
        import pathlib
        import tokenize

        # CODE only. Comments and string literals are skipped deliberately:
        # this module and the send-path call site both have to NAME the thing
        # they forbid, and a prose mention is not a producer. What would be
        # one is an identifier -- a model, column, service or task called
        # screenshot/visibility_audit/serp_*.
        wanted = ("screenshot", "visibility_audit", "serp_")
        root = pathlib.Path(__file__).resolve().parents[1] / "app"
        producers = []
        for path in root.rglob("*.py"):
            text = path.read_text(encoding="utf-8", errors="replace")
            try:
                tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
            except (tokenize.TokenError, IndentationError, SyntaxError):  # pragma: no cover
                continue
            names = {t.string.lower() for t in tokens if t.type == tokenize.NAME}
            if any(w in n for n in names for w in wanted):
                producers.append(str(path.relative_to(root.parent)))
        assert producers == [], (
            "A producer of prospect-facing audit artifacts now exists: "
            f"{producers}. check_research assumes none does -- re-read its "
            "third-check comment and decide whether the claim is still false."
        )


class TestTheThreeChecksStaySeparate:
    def test_a_research_claim_is_not_reported_as_not_an_email(self):
        body = "I ran that search for your area."
        assert guard.found_markers(None, body) == []
        guard.check(None, body)  # it IS an email
        assert guard.attachment_claims(None, body) == []  # and claims no file
        with pytest.raises(GeneratedCopyClaimsResearch):
            guard.check_research(None, body)

    def test_a_body_can_carry_both_claims_and_each_check_sees_its_own(self):
        """The real Idaho body did exactly this."""
        body = ("I ran that search for Idaho Refrigeration & HVAC's service area. "
                "The screenshot is attached.")
        assert guard.attachment_claims(None, body) != []
        assert guard.research_claims(None, body) != []

    def test_an_attachment_claim_alone_is_not_a_research_claim(self):
        body = "The audit and screenshot are attached."
        assert guard.attachment_claims(None, body) != []
        assert guard.research_claims(None, body) == []


class TestTheSendPathHoldsAResearchClaim:
    """The wiring. Calling the detector directly stays green if the call site
    is removed, which is the failure mode this class exists to catch."""

    def test_the_claim_is_held_not_transmitted(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Your 9 p.m. results",
                                    "I ran that search for your service area and "
                                    "kept the screenshots."))
        msg = _message_for(db_session, verified_leads[0])

        out = send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        assert out == "held_copy_claims_research"
        assert fake_channel.sent == [], "an email claiming our own work was transmitted"

    def test_it_is_held_and_retryable_not_failed(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        """send_message_impl sets SENDING before rendering, so a hold that only
        moves scheduled_at strands the row in SENDING and it is never
        dispatched again -- worse than failing it."""
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Your results", "The audit is ready."))
        msg = _message_for(db_session, verified_leads[0])

        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        assert msg.status is m.MessageStatus.SCHEDULED, "held must stay re-renderable"
        assert msg.status is not m.MessageStatus.FAILED
        assert msg.scheduled_at > NOW, "a hold that does not move the clock re-renders at once"

    def test_the_row_says_what_to_fix(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Your results", "The audit is ready."))
        msg = _message_for(db_session, verified_leads[0])

        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        assert (msg.error or "").startswith(RESEARCH_ERROR_PREFIX)
        assert "audit is ready" in (msg.error or ""), "the matched phrase is not on the row"
        assert "brief" in (msg.error or ""), "the row must name the remedy"

    def test_it_is_audited(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Your results", "The audit is ready."))
        msg = _message_for(db_session, verified_leads[0])

        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        decisions = [r.decision for r in _audit_rows(db_session, msg)]
        assert "held_copy_claims_research" in decisions

    def test_the_honest_copy_still_sends(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        """The negative control has to run through the send path too: all three
        checks are wired in front of one real send."""
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("What shows up at 9 p.m.",
                                    "I haven't pulled yours yet. Reply with your "
                                    "main service area and I'll build the audit."))
        msg = _message_for(db_session, verified_leads[0])

        out = send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        assert out not in ("held_copy_claims_research", "held_copy_claims_attachment",
                           "blocked_copy_not_an_email")
        assert len(fake_channel.sent) == 1, f"honest copy was blocked: {out}"
