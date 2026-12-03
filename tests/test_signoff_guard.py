"""The sign-off backstop: an email signed with a placeholder is HELD.

`message_personalization` now tells the model who the sender is, and a prompt
rule is advisory (M-86): the brief that said "NEVER say ..." was broken by the
next render. So the deterministic half is `generated_copy_guard.check_signoff`,
with the same disposition as `check_attachment` / `check_research`: HELD, not
failed, status back to SCHEDULED (M-85).

PRECISION OVER RECALL. The check does not try to tell a wrong name from a
right one -- that cannot be done deterministically. It knows three things only:
a placeholder TOKEN ("[Your Name]", "{{first_name}}", "<company>"), any
bracketed token in the sign-off itself, and a short deny-list of literal
template defaults that make up a whole sign-off line ("Your Name").

All names and copy are synthetic (R-S5); offline (R-G6).
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.db import models as m
from app.integrations.outreach_base import OutboundMessage
from app.services import generated_copy_guard as guard
from app.services.generated_copy_guard import (
    SIGNOFF_ERROR_PREFIX,
    GeneratedCopySignoffPlaceholder,
)
from app.workers import outreach_tasks
from app.workers.outreach_tasks import send_message_impl
from tests.conftest import NOW

BODY = ("Hi Lead,\n\nMost fire protection firms near you lose inspection work to "
        "whoever shows up first in a 9 p.m. search. Would a ten-minute call next "
        "week be useful?\n\n")

#: What sequence_engine.build_compliant_email appends to every email.
FOOTER = ("\n\n--\n100 Example Street #5, Springfield, GA 30000\n"
          "Don't want these emails? Unsubscribe instantly: "
          "https://app.leadpilot.dev/unsubscribe/gAAAAABexampletoken==")

HELD = [
    pytest.param(BODY + "Best,\n[Your Name]", id="bracket-your-name"),
    pytest.param(BODY + "Best regards,\n[Name]\n[Title]\n[Company]", id="bracket-block"),
    pytest.param(BODY + "Thanks,\n{name}", id="brace-name"),
    pytest.param(BODY + "Thanks,\n{{sender_name}}", id="double-brace"),
    pytest.param(BODY + "Cheers,\nDana\n<company>", id="angle-company"),
    pytest.param(BODY + "Best,\nDana Whitfield\n[Your Title Here]", id="bracket-free-text"),
    pytest.param(BODY + "Best,\n[Insert signature]", id="bracket-insert"),
    pytest.param(BODY + "Best,\nYour Name", id="literal-your-name"),
    pytest.param(BODY + "Best,\nYour Name\nYour Company", id="literal-your-company"),
    pytest.param(BODY + "Regards,\n[YOUR NAME]", id="upper-case"),
    pytest.param("Hi [First Name],\n\nWould a ten-minute call be useful?\n\nBest,\nDana",
                 id="greeting-placeholder-anywhere"),
    pytest.param(BODY + "Best,\n[Your Name]" + FOOTER, id="with-the-compliance-footer"),
    pytest.param(BODY + "Best,\n[Your Name]\n\nYou are receiving this because your "
                 "professional role matches what we offer (legitimate interest). You can "
                 "object at any time: reply \"stop\" or use the link below." + FOOTER,
                 id="with-the-region-notice-and-footer"),
]

#: Legitimate copy. A false positive silently stops a real email, so every
#: one of these must stay sendable.
SENDABLE = [
    pytest.param(BODY + "Best,\nDana Whitfield", id="real-name"),
    pytest.param(BODY + "Thanks,\nPriya", id="first-name-only"),
    pytest.param(BODY + "Best,\nDana Whitfield\nWhitfield Fire Compliance",
                 id="name-and-company"),
    pytest.param(BODY + "Best,\nDana Whitfield" + FOOTER, id="real-name-with-footer"),
    pytest.param(BODY.rstrip(), id="no-sign-off-at-all"),
    pytest.param(BODY + "Thanks,", id="closes-without-a-name"),
    pytest.param("Hi Lead,\n\nNFPA 25 [2023 edition] moved the five-year internal "
                 "inspection. Worth a call?\n\nBest,\nDana Whitfield\nWhitfield Fire\n"
                 "Springfield\nGeorgia", id="a-bracketed-citation-in-the-body"),
    pytest.param(BODY + "Best,\nDana Whitfield <dana@whitfield-fire.example.com>",
                 id="address-in-angle-brackets"),
    pytest.param(BODY + "Book here: <https://calendly.com/dana/intro>\n\nBest,\nDana",
                 id="link-in-angle-brackets"),
    pytest.param("Hi Lead,\n\nJobs under <2 hours are where the margin goes, and a "
                 "panel rated >200 A changes the quote.\n\nBest,\nDana", id="less-than"),
    pytest.param("Hi Lead,\n\nSend me your name and your company name and I'll check "
                 "the listing for you.\n\nBest,\nDana", id="your-name-in-a-sentence"),
    pytest.param("Hi Lead,\n\nIs your company name spelled the same on the licence?"
                 "\n\nBest,\nDana", id="your-company-name-in-a-question"),
    pytest.param(BODY + "Best,\nDana (owner, Whitfield Fire)", id="parentheses"),
]


class TestTheDetector:
    @pytest.mark.parametrize("body", HELD)
    def test_a_placeholder_sign_off_is_caught(self, body):
        assert guard.signoff_placeholders("Quick question", body), body
        with pytest.raises(GeneratedCopySignoffPlaceholder):
            guard.check_signoff("Quick question", body)

    @pytest.mark.parametrize("body", SENDABLE)
    def test_legitimate_copy_is_not_held(self, body):
        assert guard.signoff_placeholders("Quick question", body) == [], body
        guard.check_signoff("Quick question", body)

    def test_any_bracketed_token_in_the_sign_off_itself_is_held(self):
        """The one deliberately broad rule, and only inside the sign-off: the
        last lines of an email are a name, a role and a company, and nothing a
        person signs with is written in square brackets."""
        body = BODY + "Best,\nDana\nP.S. happy to send the checklist [PDF] on reply."
        assert guard.signoff_placeholders(None, body) == ["[pdf]"]
        # ... while the same tag in the body proper is left alone.
        assert guard.signoff_placeholders(
            None, "Hi Lead,\n\nThe checklist [PDF] is two pages.\n\nWorth a call?\n\n"
                  "It takes ten minutes.\n\nNo prep needed.\n\nBest,\nDana") == []

    def test_a_placeholder_in_the_subject_is_caught(self):
        assert guard.signoff_placeholders("Quick question for [Company]",
                                          BODY + "Best,\nDana")

    def test_the_real_footer_never_trips_it(self):
        """The check runs on the FINAL body, which carries the CAN-SPAM footer
        (whatever settings.sender_identity says) and the unsubscribe link."""
        from app.services import sequence_engine

        for country in ("Germany", "Canada", "United States"):
            lead = m.Lead(id=uuid.uuid4(), email="lead@example.com", full_name="Lead Zero",
                          enrichment_json={"country": country})
            _subject, body, _headers, _token = sequence_engine.build_compliant_email(
                lead, "Quick question", BODY + "Best,\nDana Whitfield")
            assert "\n--\n" in body
            assert guard.signoff_placeholders("Quick question", body) == [], country

    def test_empty_copy_is_not_a_placeholder(self):
        guard.check_signoff(None, None)
        guard.check_signoff("", "")

    def test_what_matched_is_reported(self):
        found = guard.signoff_placeholders(None, BODY + "Best,\n[Your Name]\nYour Company")
        assert found == ["[your name]", "your company"]

    def test_the_deny_list_is_an_explicit_constant_of_whole_lines(self):
        assert "your name" in guard.SIGNOFF_DENYLIST
        assert all(entry == entry.lower().strip() for entry in guard.SIGNOFF_DENYLIST)

    def test_emptying_the_patterns_breaks_the_positive_cases(self, monkeypatch):
        """Mutation check: the positives above are caught BY the patterns."""
        monkeypatch.setattr(guard, "_PLACEHOLDER_TOKEN", guard.re.compile(r"(?!x)x"))
        monkeypatch.setattr(guard, "_SIGNOFF_BRACKETED", guard.re.compile(r"(?!x)x"))
        monkeypatch.setattr(guard, "SIGNOFF_DENYLIST", frozenset())
        assert guard.signoff_placeholders(None, BODY + "Best,\n[Your Name]") == []


# -----------------------------------------------------------------------------
# The WIRING: driven through the real send path, like the other two holds.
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
    def test_a_placeholder_sign_off_is_held_not_transmitted(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Quick question", BODY + "Best,\n[Your Name]"))
        msg = _message_for(db_session, verified_leads[0])

        out = send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        assert out == "held_copy_signoff_placeholder"
        assert fake_channel.sent == [], "an email signed [Your Name] was transmitted"

    def test_the_held_row_returns_to_scheduled_with_a_later_time(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        """M-85: send_message_impl sets SENDING before rendering, so a hold
        that only moves scheduled_at strands the row in SENDING for ever."""
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Quick question", BODY + "Best,\n[Your Name]"))
        msg = _message_for(db_session, verified_leads[0])

        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        db_session.refresh(msg)
        assert msg.status is m.MessageStatus.SCHEDULED
        assert msg.scheduled_at.replace(tzinfo=NOW.tzinfo) > NOW

    def test_the_row_says_what_matched_and_what_to_fix(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Quick question", BODY + "Best,\n[Your Name]"))
        msg = _message_for(db_session, verified_leads[0])

        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        assert (msg.error or "").startswith(SIGNOFF_ERROR_PREFIX)
        assert "[your name]" in msg.error
        assert "display name" in msg.error and "brief" in msg.error

    def test_it_is_audited(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Quick question", BODY + "Best,\n[Your Name]"))
        msg = _message_for(db_session, verified_leads[0])

        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        rows = db_session.execute(select(m.ComplianceAuditLog).where(
            m.ComplianceAuditLog.message_id == msg.id)).scalars().all()
        assert "held_copy_signoff_placeholder" in [r.decision for r in rows]

    def test_a_held_row_sends_once_the_next_render_is_clean(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        """Held means retryable: the second attempt, after the hold has run
        out, renders clean copy and goes out."""
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Quick question", BODY + "Best,\n[Your Name]"))
        msg = _message_for(db_session, verified_leads[0])
        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)
        db_session.refresh(msg)
        later = msg.scheduled_at.replace(tzinfo=NOW.tzinfo)

        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Quick question", BODY + "Best,\nDana Whitfield"))
        out = send_message_impl(db_session, msg.id, channel=fake_channel, now=later)

        assert out == "sent", out
        assert len(fake_channel.sent) == 1
        assert msg.status is m.MessageStatus.SENT

    def test_a_real_name_sends(
            self, db_session, enrolled, verified_leads, verified_strategy,
            fake_channel, monkeypatch):
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound",
                            _render("Quick question", BODY + "Best,\nDana Whitfield"))
        msg = _message_for(db_session, verified_leads[0])

        out = send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)

        assert out == "sent", out
        assert len(fake_channel.sent) == 1

    def test_the_owners_own_words_are_not_checked(self):
        """Same scope as the other copy guards: model-written email only. A
        saved opener or an approved reply is a person's text."""
        import inspect

        source = inspect.getsource(send_message_impl)
        guarded = source.split("if model_written_email:", 1)[1].split(
            "# ---- Part 1 Feature 5", 1)[0]
        assert "check_signoff" in guarded
