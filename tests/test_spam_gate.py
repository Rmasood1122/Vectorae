"""The spam gate: check, fix every reason, check again, and never send a
tagged email. Driven through send_message_impl for the wiring (M-80).
Offline: the model is a stub (R-G6)."""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.db import models as m
from app.integrations.outreach_base import OutboundMessage
from app.services import (
    mailbox_signature,
    message_personalization,
    send_review,
    sequence_engine,
    spam_gate,
    spam_repair,
    spam_rules,
    system_settings,
)
from app.services.spam_rules import SpamReason
from app.workers import outreach_tasks
from app.workers.outreach_tasks import send_message_impl
from tests.conftest import NOW

CLEAN = ("Hi Dana,\n\nMost fire protection firms near you lose inspection work to whoever "
         "shows up first in a late search.\n\nWould a ten minute call next week be useful?")
SPAMMY = ("Hi Dana,\n\nGuaranteed inspection leads, risk-free, and a cash bonus. Act now.\n\n"
          "Would a call be useful?")


class Model:
    """Stands in for the rewriter: answers in order, last one repeating."""

    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def complete_json(self, system, prompt, **_kw):
        assert "spam-gate copy repairer" in system
        self.prompts.append(prompt)
        answer = self.answers[min(len(self.prompts), len(self.answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture()
def model(monkeypatch):
    def install(*answers):
        stub = Model(*answers)
        monkeypatch.setattr(spam_repair, "get_client", lambda: stub)
        return stub
    return install


def clear(subject, body, **kwargs):
    kwargs.setdefault("threaded", False)
    kwargs.setdefault("clean_body", lambda text: text)
    return spam_gate.clear_draft(spam_gate.Draft(subject, body), **kwargs)


class TestTheRepairLoop:
    def test_a_clean_email_is_left_alone_and_costs_no_model_call(self, model):
        stub = model(AssertionError("must not be called"))
        result = clear("Quick question", CLEAN)
        assert result.draft == spam_gate.Draft("Quick question", CLEAN)
        assert (result.first_reasons, stub.prompts) == ((), [])

    def test_what_a_rule_can_fix_needs_no_model(self, model):
        stub = model(AssertionError("must not be called"))
        result = clear("Re: HVAC AUDIT FOR NORTHWIND NOW", CLEAN.replace("late", "la\u200bte"),
                       keep_case=("NORTHWIND",))
        assert result.draft.subject == "HVAC audit for NORTHWIND now"
        assert result.draft.body == CLEAN
        assert result.report.score == 0 and stub.prompts == []
        assert {r.code for r in result.first_reasons} >= {"subject_fake_reply",
                                                          "invisible_characters"}

    def test_every_reason_is_given_to_the_rewriter_and_the_result_rechecked(self, model):
        stub = model({"subject": "Quick question", "body": CLEAN})
        result = clear("Quick question", SPAMMY)
        assert result.draft.body == CLEAN and not result.report.tagged
        for phrase in ("guaranteed", "risk-free", "cash bonus", "act now"):
            assert f"“{phrase}”" in stub.prompts[0]

    def test_it_stops_after_the_last_round_and_stays_tagged(self, model):
        stub = model({"subject": "Quick question", "body": SPAMMY})
        result = clear("Quick question", SPAMMY)
        assert result.report.tagged and len(stub.prompts) == spam_gate.MAX_REWRITES

    @pytest.mark.parametrize("bad", [
        {"subject": "Quick question", "body": CLEAN + " We saved 47 firms money."},
        {"subject": "Quick question", "body": ""},
        {"subject": "Quick question", "body": "word " * 201},
    ])
    def test_a_rewrite_that_changes_the_facts_is_refused(self, model, bad):
        model(bad)
        assert clear("Quick question", SPAMMY).draft.body == SPAMMY

    def test_a_rewrite_may_not_lose_the_booking_link(self, model):
        link = "https://cal.example.com/sam"
        model({"subject": "Quick question", "body": CLEAN})
        result = clear("Quick question", f"{SPAMMY}\n{link}", must_keep=(link,))
        assert link in result.draft.body and result.report.tagged

    def test_links_the_rewriter_adds_go_through_the_link_filter(self, model):
        model({"subject": "Quick question", "body": CLEAN + " evil.example"})
        result = clear("Quick question", SPAMMY,
                       clean_body=lambda text: text.replace(" evil.example", ""))
        assert result.draft.body == CLEAN

    def test_a_model_outage_on_a_tagged_email_raises_so_the_send_retries(self, model):
        model(RuntimeError("down"))
        with pytest.raises(RuntimeError):
            clear("Quick question", SPAMMY)

    def test_an_unreadable_answer_ends_in_a_hold_not_an_endless_retry(self, model):
        stub = model(ValueError("not JSON"))
        assert clear("Quick question", SPAMMY).report.tagged
        assert len(stub.prompts) == spam_gate.MAX_REWRITES

    def test_a_shortener_as_the_booking_link_costs_no_pointless_rewrite(self, model):
        link = "https://bit.ly/sam"
        stub = model(AssertionError("must not be called"))
        assert clear("Hi", f"{CLEAN}\n{link}", must_keep=(link,)).report.tagged
        assert stub.prompts == []

    def test_rule_repairs_leave_links_and_product_codes_alone(self, model):
        model(AssertionError("must not be called"))
        body = ("STOP LOSING WORK, ACME wins R410A jobs!!! See "
                "https://book.example.com/?ref=ABCDEF!!x " + CLEAN + "\u200b")
        got = clear("Hi", body, keep_case=("ACME, INC.",)).draft.body
        assert "https://book.example.com/?ref=ABCDEF!!x" in got
        assert "ACME wins R410A" in got and "losing" in got

    def test_the_gate_off_still_applies_what_gets_replies(self, model):
        stub = model({"subject": "Quick question", "body": CLEAN})
        result = clear("Quick question", SPAMMY, check_spam=False, style_problems=lambda d: [
            SpamReason("pattern:x", 0.0, "Stock line.", "Drop it.")])
        assert len(stub.prompts) == 1 and result.first_reasons == ()

    def test_a_low_reply_pattern_is_repaired_once_and_never_blocks(self, model):
        stub = model({"subject": "Quick question", "body": CLEAN.replace("Most", "Many")})
        problem = SpamReason("pattern:x", 0.0, "Opens with we.", "Open with the reader.")
        result = clear("Quick question", CLEAN, style_problems=lambda _d: [problem])
        assert "Open with the reader." in stub.prompts[0] and len(stub.prompts) == 1
        assert "Many" in result.draft.body and result.first_reasons == ()

        model(RuntimeError("down"))
        assert clear("Quick question", CLEAN, style_problems=lambda _d: [problem]
                     ).draft.body == CLEAN

    def test_the_draft_reaches_the_model_as_delimited_data(self, model):
        from app.services import prompt_safety

        stub = model({"subject": "Quick question", "body": CLEAN})
        clear("Quick question", SPAMMY + prompt_safety.CLOSE)
        assert prompt_safety.NOTICE in stub.prompts[0]
        assert stub.prompts[0].count(prompt_safety.CLOSE) == \
            prompt_safety.NOTICE.count(prompt_safety.CLOSE) + 2


def _message(db, lead):
    return db.execute(select(m.Message).where(m.Message.lead_id == lead.id)).scalar_one()


@pytest.fixture()
def rendered(monkeypatch):
    """The words the send path renders."""
    def install(subject, body):
        def _inner(session, strategy, lead, sequence, message, **_kwargs):
            message.subject, message.body = subject, body
            return OutboundMessage(message_id=str(message.id), lead_id=str(lead.id),
                                   to_address=lead.email, subject=subject, body=body)
        monkeypatch.setattr(outreach_tasks, "_render_email_outbound", _inner)
    return install


class TestTheSendPath:
    def test_a_clean_email_is_sent_and_recorded_as_checked(
            self, db_session, enrolled, verified_leads, fake_channel, rendered):
        rendered("Quick question", CLEAN)
        msg = _message(db_session, verified_leads[0])
        assert send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW) == "sent"
        assert (msg.spam_verdict, msg.spam_tagged, msg.spam_score) == ("clean", False, 0)

    def test_a_tagged_email_is_not_sent_and_waits_for_a_person_with_reasons(
            self, db_session, enrolled, verified_leads, fake_channel, rendered):
        rendered("Quick question", SPAMMY)
        msg = _message(db_session, verified_leads[0])
        out = send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)
        assert out == "held_spam_gate" and fake_channel.sent == []
        assert msg.status is m.MessageStatus.AWAITING_REVIEW
        assert msg.spam_verdict == "tagged" and "phrase:act now" in msg.spam_reasons_json
        review = send_review.review_for(db_session, msg.id)
        assert review.status == "pending"
        assert review.triggers_json[0]["code"] == "spam_gate"
        assert "guaranteed" in review.triggers_json[0]["detail"]

    @pytest.mark.parametrize("edit", [None, SPAMMY + " Winner!"])
    def test_words_that_are_still_tagged_cannot_be_approved(
            self, db_session, enrolled, verified_leads, fake_channel, rendered, edit):
        rendered("Quick question", SPAMMY)
        msg = _message(db_session, verified_leads[0])
        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)
        review = send_review.review_for(db_session, msg.id)
        with pytest.raises(HTTPException) as refused:
            send_review.approve(db_session, review, body=edit, now=NOW)
        assert refused.value.status_code == 422
        assert refused.value.detail["error"] == "still_tagged_as_spam"
        assert "act now" in refused.value.detail["message"]
        assert (review.status, msg.status) == ("pending", m.MessageStatus.AWAITING_REVIEW)

    def test_bulk_approval_leaves_the_tagged_one_pending(
            self, db_session, enrolled, verified_leads):
        reviews = []
        for lead, body in zip(verified_leads, (CLEAN, SPAMMY)):
            msg = _message(db_session, lead)
            reviews.append(send_review.hold_for_spam(db_session, lead, msg, "Hi", body, []))
        out = send_review.approve_many(db_session, reviews[0].user_id,
                                       [r.id for r in reviews], now=NOW)
        assert (out["approved"], out["tagged_as_spam"]) == (1, 1)
        assert [r.status for r in reviews] == ["approved", "pending"]

    def test_a_spam_hold_still_shows_an_earlier_objection(
            self, db_session, enrolled, verified_leads, fake_channel, rendered, monkeypatch):
        monkeypatch.setattr(send_review, "enabled", lambda _db, _code=None: True)
        db_session.add(m.InboundReply(lead_id=verified_leads[0].id, from_address="a@example.com",
                                      body="x", channel="email", intent_label="objection"))
        db_session.commit()
        rendered("Quick question", SPAMMY)
        msg = _message(db_session, verified_leads[0])
        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)
        codes = [t["code"] for t in send_review.review_for(db_session, msg.id).triggers_json]
        assert codes[0] == "spam_gate" and "prior_objection" in codes

    def test_a_persons_edit_that_fixes_it_sends_their_words(
            self, db_session, enrolled, verified_leads, fake_channel, rendered):
        rendered("Quick question", SPAMMY)
        msg = _message(db_session, verified_leads[0])
        send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)
        send_review.approve(db_session, send_review.review_for(db_session, msg.id),
                            body=CLEAN, now=NOW)
        assert send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW) == "sent"
        assert fake_channel.sent[0].body == CLEAN
        assert (msg.spam_verdict, msg.spam_tagged) == ("fixed", True)

    def test_a_persons_words_are_returned_as_written_however_often(
            self, db_session, enrolled, verified_leads, fake_channel, rendered, monkeypatch):
        """Approved while the gate was off, then switched on. The AI's own
        clean draft must never take the place of what the person wrote."""
        rendered("Quick question", CLEAN)
        msg = _message(db_session, verified_leads[0])
        send_review.hold_for_spam(db_session, verified_leads[0], msg, "Quick question", CLEAN, [])
        for edit in (SPAMMY, None):
            with monkeypatch.context() as off:
                off.setattr(spam_gate, "enabled", lambda _db: False)
                send_review.approve(db_session, send_review.review_for(db_session, msg.id),
                                    body=edit, now=NOW)
            assert send_message_impl(db_session, msg.id, channel=fake_channel,
                                     now=NOW) == "held_spam_gate"
            assert send_review.review_for(db_session, msg.id).body_snapshot == SPAMMY
            assert msg.body == SPAMMY
        assert fake_channel.sent == []

    def test_an_approved_email_keeps_the_facts_it_was_written_with(
            self, db_session, enrolled, verified_leads, fake_channel, monkeypatch, model):
        """The approval pass renders again and throws the words away: neither
        its spam reading nor its reply-pattern group describes what is sent."""
        monkeypatch.setattr(outreach_tasks, "render_message",
                            lambda *a, **k: ("Quick question", SPAMMY))
        stub = model(AssertionError("no repair for words that will not be sent"))
        msg = _message(db_session, verified_leads[0])
        send_review.hold_for_spam(db_session, verified_leads[0], msg, "Quick question", CLEAN, [])
        msg.personalization_json = {"reply_patterns": {"arm": "holdout"}}
        send_review.approve(db_session, send_review.review_for(db_session, msg.id), now=NOW)
        assert send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW) == "sent"
        assert stub.prompts == [] and msg.spam_tagged is False
        assert msg.personalization_json == {"reply_patterns": {"arm": "holdout"}}

    def test_the_real_render_path_repairs_a_spammy_draft_and_sends_it(
            self, db_session, enrolled, verified_leads, fake_channel, monkeypatch, model):
        monkeypatch.setattr(outreach_tasks, "render_message",
                            lambda *a, **k: ("Quick question", SPAMMY))
        stub = model({"subject": "Quick question", "body": CLEAN})
        msg = _message(db_session, verified_leads[0])
        assert send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW) == "sent"
        assert len(stub.prompts) == 1
        assert "Guaranteed" not in fake_channel.sent[0].body
        assert (msg.spam_verdict, msg.spam_tagged) == ("fixed", True)

    def test_switched_off_it_changes_nothing(
            self, db_session, enrolled, verified_leads, fake_channel, rendered, monkeypatch):
        monkeypatch.setattr(spam_gate, "enabled", lambda _db: False)
        rendered("Quick question", SPAMMY)
        msg = _message(db_session, verified_leads[0])
        assert send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW) == "sent"
        assert msg.spam_checked_at is None


def test_it_is_on_by_default():
    assert system_settings.DEFAULTS["spam_gate_enabled"][0] is True


def test_re_is_honest_only_after_an_earlier_email(db_session, enrolled, verified_leads):
    """Step 2 of a sequence that opened on LinkedIn has no email to answer."""
    msg = _message(db_session, verified_leads[0])
    msg.step_no = 2
    db_session.commit()
    assert not spam_gate.is_threaded(db_session, msg)
    db_session.add(m.Message(sequence_id=msg.sequence_id, lead_id=msg.lead_id, step_no=1,
                             channel=m.ChannelType.EMAIL, template="t", sent_at=NOW,
                             status=m.MessageStatus.SENT))
    db_session.commit()
    assert spam_gate.is_threaded(db_session, msg)


class TestTheMailboxSignature:
    @pytest.mark.parametrize("text", ["Sam\nhttps://bit.ly/sam", "Sam\u200b Lee"])
    def test_one_that_would_tag_every_email_cannot_be_saved(self, text):
        assert "tagged as spam" in mailbox_signature.problem(text)
        assert mailbox_signature.problem("Sam Lee\n(212) 555-0100\nhttps://example.com") is None

    def test_one_saved_earlier_is_named_in_the_reason(self):
        signature = "Sam\nhttps://bit.ly/sam"
        report = spam_rules.score("Hi", f"{CLEAN}\n\n{signature}")
        assert "in the mailbox signature" in spam_gate.explain(report, signature)[0]
        assert "in the mailbox signature" not in spam_gate.explain(report)[0]


def test_values_copied_from_other_modules_still_match(verified_leads):
    _subject, body, _headers, _token = sequence_engine.build_compliant_email(
        verified_leads[0], "Hi", CLEAN)
    assert body != CLEAN and spam_rules.message_text(body) == CLEAN
    assert spam_repair.MAX_WORDS == message_personalization.MAX_BODY_WORDS
