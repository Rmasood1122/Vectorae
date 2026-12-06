"""The unrendered-placeholder backstop: copy carrying a template token is HELD.

A live step brief carried the literal ``[prospect_company]`` and
``[prospect_company_type]``, which nothing substitutes -- square brackets are
not this product's merge syntax -- so the token reaches the prospect as
written. Why, and why the four earlier guards miss it, is in
``docs/features/placeholder-guard.md`` and the fifth-check comment of
``app/services/generated_copy_guard.py``.

PRECISION IS THE WHOLE JOB (M-85). This product sells to HVAC, plumbing,
electrical and fire-protection contractors whose copy contains brackets
legitimately, and a false positive here SILENTLY STOPS A LEGITIMATE EMAIL. So
``SENDABLE`` below is an explicit negative-control corpus of real-sounding
trade copy, each entry carrying the reason it is ordinary, and every one must
stay sendable.

HELD, NOT FAILED (M-85): the status must go back to SCHEDULED because
``send_message_impl`` sets SENDING before rendering.

All names and copy are synthetic (R-S5); offline, no network, no clock (R-G6).
"""

from __future__ import annotations

import inspect

import pytest
from sqlalchemy import select

from app.db import models as m
from app.integrations.outreach_base import OutboundMessage
from app.services import generated_copy_guard as guard
from app.services.generated_copy_guard import (
    PLACEHOLDER_ERROR_PREFIX,
    GeneratedCopyHasPlaceholder,
)
from app.workers import outreach_tasks
from app.workers.outreach_tasks import send_message_impl
from tests.conftest import NOW

#: The real live copy. Long enough that the leaked tokens sit OUTSIDE the last
#: five lines -- the only reason check_signoff's broad sign-off rule caught one
#: of them by accident on the shorter render. A realistic email is this long.
LIVE_BRIEF_BODY = (
    "Hi Dana,\n\n"
    "You run [prospect_company]. I'll keep this short: most contractors near you "
    "lose after-hours inspection work to whoever shows up first in a 9 p.m. search.\n\n"
    "We've done this for 20 years for companies like [prospect_company_type].\n\n"
    "It takes ten minutes and there is no prep on your side.\n\n"
    "I can walk you through what we would look at before you decide anything.\n\n"
    "Would a ten-minute call next week be useful?\n\n"
    "Best,\nDana Whitfield\nWhitfield Fire Compliance"
)

#: Ordinary clean copy, used as the carrier for a single injected token.
BODY = ("Hi Dana,\n\nMost fire protection firms near you lose inspection work to "
        "whoever shows up first in a 9 p.m. search.\n\n"
        "It takes ten minutes and there is no prep on your side.\n\n"
        "I can walk you through what we would look at before you decide anything.\n\n"
        "Would a ten-minute call next week be useful?\n\n")

SIGNOFF = "Best,\nDana Whitfield\nWhitfield Fire Compliance"

#: What sequence_engine.build_compliant_email appends to every email.
FOOTER = ("\n\n--\n100 Example Street #5, Springfield, GA 30000\n"
          "Don't want these emails? Unsubscribe instantly: "
          "https://app.leadpilot.dev/unsubscribe/gAAAAABexampletoken==")


def _with(sentence: str) -> str:
    """Clean copy, the sentence spliced mid-body so its token is nowhere near
    the sign-off lines check_signoff reads."""
    return BODY.replace("It takes ten minutes", sentence + " It takes ten minutes", 1) + SIGNOFF


HELD = [
    pytest.param(LIVE_BRIEF_BODY, id="the-real-live-brief-text"),
    pytest.param(_with("You run [prospect_company]."), id="prospect_company"),
    pytest.param(_with("Companies like [prospect_company_type] see this."),
                 id="prospect_company_type"),
    pytest.param(_with("Hi [first_name], quick one."), id="snake-first_name"),
    pytest.param(_with("Your team at {{lead.company}} would see it first."),
                 id="dotted-lead.company"),
    pytest.param(_with("Your team at {first_name} would see it first."),
                 id="single-brace-snake"),
    pytest.param(_with("Your team at {{1}} would see it first."),
                 id="whatsapp-numeric-token"),
    pytest.param(_with("Most [industry] firms miss this."), id="vocabulary-industry"),
    pytest.param(_with("Contractors in [city] are the ones we hear from."),
                 id="vocabulary-city"),
    pytest.param(_with("Everyone at [company] gets the same question."),
                 id="vocabulary-company"),
    pytest.param(_with("Your team at <company_name> would see it first."),
                 id="angle-snake"),
    pytest.param(_with("Most [insert industry] firms miss this."), id="insert-prefix"),
    pytest.param(_with("Most [lead_title] owners say the same."), id="snake-lead_title"),
    pytest.param(_with("Your team at [prospect.company] would see it."),
                 id="dotted-prospect.company"),
    pytest.param(_with("TODO: confirm the city before this goes out."), id="author-note-todo"),
    pytest.param(_with("FIXME the opener here."), id="author-note-fixme"),
    pytest.param(_with("Most XXX firms miss this."), id="author-note-xxx"),
    pytest.param(_with("Most <placeholder> firms miss this."), id="angle-placeholder"),
    pytest.param(_with("Lorem ipsum dolor sit amet."), id="lorem-ipsum"),
    pytest.param("Hi Dana,\n\nWould a call help?\n\nBest,\nDana", id="clean-but-subject"),
    pytest.param(LIVE_BRIEF_BODY + FOOTER, id="the-real-live-brief-with-the-footer"),
]

#: LEGITIMATE trade copy containing brackets. A false positive here silently
#: stops a real email (M-85), so every one of these must stay sendable. Each
#: carries the reason it is ordinary rather than a leaked token.
SENDABLE = [
    # A genuine standards citation -- two words, so no identifier shape.
    pytest.param(_with("NFPA 25 [2023 edition] moved the five-year internal inspection."),
                 id="standards-citation"),
    # The editorial marker. A single plain word, not a merge field.
    pytest.param(_with('The licence reads "Master Electrician [sic]" on the portal.'),
                 id="sic"),
    # A format tag, in the body proper (check_signoff owns the sign-off lines).
    pytest.param(_with("I'll send the inspection checklist [PDF] on reply."),
                 id="format-tag-pdf"),
    # A bracketed part of a postal address.
    pytest.param(_with("Our office is at 100 Example Street [Suite 4], Springfield."),
                 id="address-fragment"),
    # A measurement. Digits and a unit, never an identifier.
    pytest.param(_with("Panels rated [200 A] and up need the arc-flash label."),
                 id="measurement"),
    # Comparison operators read as angle brackets if you are careless.
    pytest.param(_with("Jobs under <2 hours are where the margin goes, "
                       "and a panel rated >200 A changes the quote."),
                 id="less-than-greater-than"),
    # A booking link the renderer keeps, written in angle brackets.
    pytest.param(_with("Book here: <https://calendly.com/dana/intro>"),
                 id="url-in-angle-brackets"),
    # An email address in angle brackets -- the RFC 5322 display form.
    pytest.param(_with("Reply to Dana Whitfield <dana@whitfield-fire.example.com>."),
                 id="address-in-angle-brackets"),
    # A bare dotted host. This is why the dotted rule requires a known record
    # prefix instead of matching any dot.
    pytest.param(_with("We cover <calendly.com> booking links for contractors too."),
                 id="bare-host-in-angle-brackets"),
    # A braced aside. Spaces, so no identifier shape.
    pytest.param(_with("The quote covers duct sealing {not the condenser}."),
                 id="braced-aside"),
    # A code-cycle range: digits and a hyphen, no underscore, not vocabulary.
    pytest.param(_with("The code cycle [2021-2024] is what the inspector works from."),
                 id="date-range"),
    # A multi-word bracketed aside, the commonest legitimate use.
    pytest.param(_with("Three of your vans [the newer ones] carry the right gauge."),
                 id="multi-word-aside"),
    # A bracketed aside with a comma.
    pytest.param(_with("A furnace install [two technicians, half a day] is usual."),
                 id="aside-with-a-comma"),
    # A permit code: hyphenated, no underscore, not a merge field.
    pytest.param(_with("The permit number is [AB-1042] on the county record."),
                 id="permit-code"),
    # A hyphenated single bracketed word: this is why the snake rule needs an
    # UNDERSCORE and not merely "no spaces".
    pytest.param(_with("Our team runs a [walk-through] before any quote."),
                 id="hyphenated-single-word"),
    # A plain single bracketed word that is not in the merge vocabulary.
    pytest.param(_with("The attic unit [ductless] is the cheaper swap."),
                 id="plain-single-word"),
    # Lower-case "xxx" inside a word or a URL must not read as the fill marker.
    pytest.param(_with("The XXXL filter size is the one that keeps going missing."),
                 id="xxxl-is-a-size"),
    # Ordinary clean copy, as a control on the controls.
    pytest.param(BODY + SIGNOFF, id="clean-copy"),
    pytest.param(BODY + SIGNOFF + FOOTER, id="clean-copy-with-the-footer"),
]


class TestTheDefect:
    def test_the_live_brief_text_passed_every_earlier_guard(self):
        """The reason this guard had to be added: all four earlier checks
        return clean on the real copy, so it would have been transmitted."""
        assert guard.found_markers("Quick question", LIVE_BRIEF_BODY) == []
        assert guard.attachment_claims("Quick question", LIVE_BRIEF_BODY) == []
        assert guard.research_claims("Quick question", LIVE_BRIEF_BODY) == []
        assert guard.signoff_placeholders("Quick question", LIVE_BRIEF_BODY) == []

    def test_the_bracket_token_is_not_this_products_merge_syntax(self):
        """Nothing substitutes `[prospect_company]`. The only field map in the
        product (message_personalization._LEAD_FIELDS) holds five `lead.*`
        sources and no `industry`, and feeds WhatsApp, not email."""
        from app.services import message_personalization as mp

        assert set(mp._LEAD_FIELDS) == {
            "lead.full_name", "lead.first_name", "lead.title",
            "lead.company", "lead.email",
        }
        assert not any("industry" in k for k in mp._LEAD_FIELDS)
        assert not any("prospect" in k for k in mp._LEAD_FIELDS)
        # And `industry` is absent from check_signoff's vocabulary too.
        assert "industry" not in guard._FIELD


class TestTheDetector:
    @pytest.mark.parametrize("body", HELD)
    def test_an_unrendered_placeholder_is_caught(self, body):
        subject = "Quick question for [prospect_company]"
        assert guard.unrendered_placeholders(subject, body), body
        with pytest.raises(GeneratedCopyHasPlaceholder):
            guard.check_placeholder(subject, body)

    @pytest.mark.parametrize("body", SENDABLE)
    def test_legitimate_trade_copy_is_not_held(self, body):
        assert guard.unrendered_placeholders("Quick question", body) == [], body
        guard.check_placeholder("Quick question", body)

    def test_a_placeholder_in_the_subject_alone_is_caught(self):
        assert guard.unrendered_placeholders(
            "Quick question for [prospect_company]", BODY + SIGNOFF)

    def test_what_matched_is_reported_lower_case_and_deduplicated(self):
        found = guard.unrendered_placeholders(None, LIVE_BRIEF_BODY)
        assert found == ["[prospect_company]", "[prospect_company_type]"]

    def test_empty_copy_is_not_a_placeholder(self):
        guard.check_placeholder(None, None)
        guard.check_placeholder("", "")

    def test_the_real_footer_never_trips_it(self):
        """The check runs on the FINAL body, which carries the CAN-SPAM postal
        line and the unsubscribe link."""
        import uuid

        from app.services import sequence_engine

        for country in ("Germany", "Canada", "United States"):
            lead = m.Lead(id=uuid.uuid4(), email="lead@example.com",
                          full_name="Lead Zero", enrichment_json={"country": country})
            _s, body, _h, _t = sequence_engine.build_compliant_email(
                lead, "Quick question", BODY + SIGNOFF)
            assert guard.unrendered_placeholders("Quick question", body) == [], country

    def test_emptying_the_patterns_breaks_the_positive_cases(self, monkeypatch):
        """Mutation check: the positives are caught BY the patterns, not by
        something incidental in the fixture copy."""
        monkeypatch.setattr(guard, "_PLACEHOLDER_SHAPES", ())
        assert guard.unrendered_placeholders(None, LIVE_BRIEF_BODY) == []

    def test_every_shape_carries_its_reason(self):
        """Same rule as _MARKERS and _ATTACHMENT_CLAIMS: a pattern is kept
        next to the reason it is safe, so a later reader can judge it."""
        for pattern, why in guard._PLACEHOLDER_SHAPES:
            assert isinstance(pattern, str) and pattern
            assert isinstance(why, str) and len(why) > 10, pattern


class TestTheEarlierGuardsKeepTheirCases:
    """Added AFTER check_signoff, so a sign-off placeholder keeps its own,
    more specific, hold and message."""

    def test_a_signoff_placeholder_is_still_a_signoff_hold(self):
        body = BODY + "Best,\n[Your Name]"
        assert guard.signoff_placeholders(None, body) == ["[your name]"]

    def test_the_send_path_checks_signoff_before_placeholder(self):
        """Also pins the scope: the check lives inside
        `if model_written_email:`, which is set on the _render_email_outbound
        branch ALONE. That is load-bearing, not incidental -- a WhatsApp
        approved template legitimately holds `{{1}}` until
        preview_whatsapp_body substitutes it, and LinkedIn, phone, Reply
        Copilot, the local-business win-back (which substitutes
        `{first_name}` itself) and a saved opener are not model-written email
        either. Running this check on any of them would hold real traffic."""
        source = inspect.getsource(send_message_impl)
        guarded = source.split("if model_written_email:", 1)[1].split(
            "# ---- Part 1 Feature 5", 1)[0]
        assert "check_placeholder" in guarded
        assert guarded.index("check_signoff") < guarded.index("check_placeholder")
        # One assignment, and it is the model-written email branch.
        assert source.count("model_written_email = True") == 1
        assert "_render_email_outbound" in source.split(
            "model_written_email = True", 1)[0].rsplit("outbound = ", 1)[1]
        # And the shape a WhatsApp template carries IS what this guard targets.
        assert guard.unrendered_placeholders(None, "Hi {{1}}, Sam here.") == ["{{1}}"]


# -----------------------------------------------------------------------------
# The WIRING: driven through the real send path, like the other four checks.
# -----------------------------------------------------------------------------


def _render(subject, body):
    def _inner(session, strategy, lead, sequence, message, **_kwargs):
        message.subject, message.body = subject, body
        return OutboundMessage(message_id=str(message.id), lead_id=str(lead.id),
                               to_address=lead.email, subject=subject, body=body)
    return _inner


def _message_for(db, lead):
    return db.execute(select(m.Message).where(m.Message.lead_id == lead.id)).scalar_one()


class TestTheSendPathHoldsIt:
    def test_the_live_brief_copy_is_held_not_transmitted(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Quick question", LIVE_BRIEF_BODY))
        msg = _message_for(db_session, verified_leads[0])

        out = send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        assert out == "held_copy_placeholder"
        assert fake_channel.sent == [], "copy reading 'You run [prospect_company]' was sent"

    def test_the_held_row_returns_to_scheduled_with_a_later_time(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        """M-85: send_message_impl sets SENDING before rendering, so a hold
        that only moves scheduled_at strands the row in SENDING for ever."""
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Quick question", LIVE_BRIEF_BODY))
        msg = _message_for(db_session, verified_leads[0])

        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        db_session.refresh(msg)
        assert msg.status is m.MessageStatus.SCHEDULED
        assert msg.scheduled_at.replace(tzinfo=NOW.tzinfo) > NOW

    def test_the_row_says_what_matched_and_what_to_fix(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Quick question", LIVE_BRIEF_BODY))
        msg = _message_for(db_session, verified_leads[0])

        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        assert (msg.error or "").startswith(PLACEHOLDER_ERROR_PREFIX)
        assert "[prospect_company]" in msg.error
        assert "brief" in msg.error

    def test_it_is_audited(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Quick question", LIVE_BRIEF_BODY))
        msg = _message_for(db_session, verified_leads[0])

        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        rows = db_session.execute(select(m.ComplianceAuditLog).where(
            m.ComplianceAuditLog.message_id == msg.id)).scalars().all()
        assert "held_copy_placeholder" in [r.decision for r in rows]

    def test_the_audit_decision_fits_the_column(self):
        """M-100: compliance_audit_log.decision is String(30) and SQLite does
        not enforce it, so a longer name passes offline and fails on
        PostgreSQL at the first insert."""
        assert len("held_copy_placeholder") <= 30

    def test_a_held_row_sends_once_the_next_render_is_clean(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        """Held means retryable: the brief is the root cause and one edit
        rescues the lead."""
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Quick question", LIVE_BRIEF_BODY))
        msg = _message_for(db_session, verified_leads[0])
        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)
        db_session.refresh(msg)
        later = msg.scheduled_at.replace(tzinfo=NOW.tzinfo)

        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Quick question", BODY + SIGNOFF))
        out = send_message_impl(db_session, msg.id, channel=fake_channel, now=later)

        assert out == "sent", out
        assert len(fake_channel.sent) == 1
        assert msg.status is m.MessageStatus.SENT

    def test_clean_trade_copy_with_brackets_sends(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        """The negative-control corpus, driven end to end on one entry: a
        false positive here is a silently stopped real email."""
        body = _with("NFPA 25 [2023 edition] moved the five-year inspection.")
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Quick question", body))
        msg = _message_for(db_session, verified_leads[0])

        out = send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        assert out == "sent", out
        assert len(fake_channel.sent) == 1

    def test_the_hold_is_listed_for_the_operator(self):
        """pending_items shows a copy-guard hold under COPY_GUARD_HOLD; a
        prefix with no entry there would show no reason at all."""
        from app.services import pending_items

        assert PLACEHOLDER_ERROR_PREFIX in pending_items.COPY_GUARD_REASONS
