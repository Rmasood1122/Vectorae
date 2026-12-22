"""Every email is signed as the mailbox it leaves from, and the review queue
says which mailbox that is. Spec: docs/features/mailbox-signature.md."""

from __future__ import annotations

import uuid

import pytest

from app.db import models as m
from app.services import mailbox_signature as sig
from app.services import send_review
from tests.conftest import NOW
from tests.test_approved_mail_sender import _hold, review_on  # noqa: F401
from tests.test_sender_account_priority import _smtp, wired  # noqa: F401

COMPANY = "Acme Media Agency"
FOOTER = "\n\n--\n1 Main St, Austin, TX\nDon't want these emails? Unsubscribe instantly: https://x/u/t"


def box(name=None, address="dana@example.com", signature=None, **kw):
    return m.CustomSmtpAccount(id=uuid.uuid4(), email_address=address, display_name=name,
                               signature=signature, **kw)


DANA, KIM = box("Dana"), box("Kim", "kim@example.com")
POOL = [DANA, KIM]


def signed(body, account=DANA, pool=POOL):
    return sig.apply(body, account, company=COMPANY, pool=pool)


class TestApply:
    @pytest.mark.parametrize("signoff", [
        "", "\n\nKim\nAcme Media Agency", "\n\nKim\nAcme Media Group", "\n\nKim Lee\n\nAcme Media Group",
        "\n\nAcme Media Agency", "\n\nKim", "\n\nDana\nAcme Media Agency", "\n\nKim\nHead of Growth"])
    def test_any_known_sign_off_becomes_the_sending_mailboxs(self, signoff):
        out = signed("Hi Al,\n\nWould a check help?" + signoff + FOOTER)
        assert out == "Hi Al,\n\nWould a check help?\n\nDana\nAcme Media Agency" + FOOTER

    def test_it_is_idempotent_and_the_footer_is_untouched(self):
        once = signed("Hi Al,\n\nWould a check help?" + FOOTER)
        assert signed(once) == once and once.endswith(FOOTER)

    def test_a_closing_stays_directly_above_the_signature(self):
        assert signed("Hi Al,\n\nJust reply yes.\n\nThanks,\nKim") == (
            "Hi Al,\n\nJust reply yes.\n\nThanks,\nDana\nAcme Media Agency")

    def test_the_region_notice_stays_below_the_signature(self):
        notice = "\n\nYou are receiving this because of your public role."
        assert signed("Hi Al,\n\nJust reply yes.\n\nKim" + notice + FOOTER) == (
            "Hi Al,\n\nJust reply yes.\n\nDana\nAcme Media Agency" + notice + FOOTER)

    def test_the_last_sentence_is_never_taken_for_a_sign_off(self):
        for last in ("If you'd like that, just reply yes.", "Does Dana run marketing?",
                     "I can send it to Acme Media Agency clients too."):
            assert signed(f"Hi Al,\n\n{last}") == f"Hi Al,\n\n{last}\n\nDana\nAcme Media Agency"

    def test_a_custom_signature_is_used_and_replaced_when_the_mailbox_changes(self):
        own = box("Dana", signature="Dana Cole\nAccount lead, Acme\n+1 512 555 0100")
        pool = [own, KIM]
        first = signed("Hi Al,\n\nJust reply yes.\n\nKim", own, pool)
        assert first.endswith("yes.\n\nDana Cole\nAccount lead, Acme\n+1 512 555 0100")
        assert signed(first, own, pool) == first
        assert signed(first, KIM, pool) == "Hi Al,\n\nJust reply yes.\n\nKim\nAcme Media Agency"

    def test_a_stranger_is_left_for_the_sender_guard_to_hold(self):
        body = "Hi Al,\n\nJust reply yes.\n\nRobert\nAcme Media Agency"
        assert signed(body) == body

    def test_a_mailbox_with_no_name_on_record_signs_nothing(self):
        assert signed("Hi Al,\n\nJust reply yes.", box(None)) == "Hi Al,\n\nJust reply yes."

    @pytest.mark.parametrize("said, sent", [
        ("Hi Al, I'm Kim from Acme.", "Hi Al, I'm Dana from Acme."),
        ("I am Kim Lee and I run audits.", "I am Dana and I run audits."),
        ("My name is Kim.", "My name is Dana."),
        ("This is Kim from Acme.", "This is Dana from Acme."),
        ("I\u2019m Kim, in Austin.", "I\u2019m Dana, in Austin."),
        ("I'm Dana from Acme.", "I'm Dana from Acme."),
        ("I am happy to help. I'm based in Austin.", "I am happy to help. I'm based in Austin."),
        ("Could you ask Kim? This is Kim's idea.", "Could you ask Kim? This is Kim's idea.")])
    def test_an_introduction_names_the_sending_mailbox(self, said, sent):
        """Founder question 2026-12-22: "I am Carla" must leave from Carla."""
        assert signed(f"{said}\n\nKim") == f"{sent}\n\nDana\nAcme Media Agency"

    @pytest.mark.parametrize("text", ["Dana\n--\nAcme", "x" * 501, "a\n" * 9 + "b", "[Your Name]"])
    def test_a_signature_that_would_break_the_email_is_refused(self, text):
        assert sig.problem(text)

    def test_an_ordinary_signature_is_accepted(self):
        assert sig.problem("Dana Cole\nAcme Media Agency\nhttps://example.com") is None


def _named(db, strategy, address, name):
    account = _smtp(db, strategy, name=address)
    account.display_name = name
    db.commit()
    return account


class TestSendPathAndQueue:
    def test_the_queue_names_the_mailbox_and_shows_its_signature(
            self, db_session, fake_claude, wired, email_sequence, verified_leads,  # noqa: F811
            verified_strategy):
        dana = _named(db_session, verified_strategy, "one", "Dana")
        message, review = _hold(db_session, wired, email_sequence)
        page = send_review.queue(db_session, review.user_id)
        item = page["items"][0]
        assert item["sender"] == {"id": str(dana.id), "email_address": dana.email_address,
                                  "display_name": "Dana", "state": "ready"}
        assert [b["id"] for b in page["mailboxes"]] == [str(dana.id)]
        assert "\n\nDana" in item["body"].split("\n--\n")[0]

        send_review.approve(db_session, review, now=NOW)
        assert wired.send_message_impl(db_session, message.id, now=NOW) == "sent"
        assert message.body == item["body"]      # shown == sent

    def test_a_mailbox_switched_off_is_reported_and_the_replacement_signs(
            self, db_session, fake_claude, wired, email_sequence, verified_leads,  # noqa: F811
            verified_strategy):
        dana = _named(db_session, verified_strategy, "one", "Dana")
        message, review = _hold(db_session, wired, email_sequence)
        kim = _named(db_session, verified_strategy, "two", "Kim")
        dana.is_active = False
        db_session.commit()
        assert send_review.review_out(db_session, review)["sender"]["state"] == "off"
        send_review.approve(db_session, review, now=NOW)
        assert wired.send_message_impl(db_session, message.id, now=NOW) == "sent"
        assert wired.used == [kim]
        copy = message.body.split("\n--\n")[0]
        assert "\n\nKim" in copy and "Dana" not in copy

    def test_a_reviewer_can_choose_the_mailbox(
            self, db_session, fake_claude, wired, email_sequence, verified_leads,  # noqa: F811
            verified_strategy):
        _named(db_session, verified_strategy, "one", "Dana")
        message, review = _hold(db_session, wired, email_sequence)
        kim = _named(db_session, verified_strategy, "two", "Kim")
        send_review.approve(db_session, review, sender_account_id=kim.id, now=NOW)
        assert wired.send_message_impl(db_session, message.id, now=NOW) == "sent"
        assert wired.used == [kim]
        assert "\n\nKim" in message.body and "Dana" not in message.body.split("\n--\n")[0]

    def test_another_accounts_or_a_switched_off_mailbox_is_refused_and_nothing_changes(
            self, db_session, fake_claude, wired, email_sequence, verified_leads,  # noqa: F811
            verified_strategy):
        _named(db_session, verified_strategy, "one", "Dana")
        _, review = _hold(db_session, wired, email_sequence)
        off = _named(db_session, verified_strategy, "two", "Kim")
        off.is_active = False
        stranger = m.User(email="other@example.com", password_hash="x")
        db_session.add(stranger)
        db_session.flush()
        theirs = box("Lee", "lee@example.com", user_id=stranger.id, smtp_host="h",
                     smtp_username="u", smtp_password_ciphertext="x", is_active=True)
        db_session.add(theirs)
        db_session.commit()
        for account in (off, theirs):
            with pytest.raises(Exception) as caught:
                send_review.approve(db_session, review, sender_account_id=account.id, now=NOW)
            assert caught.value.detail["error"] == "sender_mailbox_unavailable"
            assert review.status == send_review.PENDING

    def test_the_html_part_carries_the_approved_words(
            self, db_session, fake_claude, wired, email_sequence, verified_leads,  # noqa: F811
            verified_strategy, fake_channel, monkeypatch):
        """It was built from a fresh render, so an edit reached only the text part."""
        from app.services import open_tracking

        monkeypatch.setattr(open_tracking, "tracking_enabled", lambda *a, **k: True)
        _named(db_session, verified_strategy, "one", "Dana")
        message, review = _hold(db_session, wired, email_sequence)
        send_review.approve(db_session, review, body="Hi,\n\nOnly these words." + FOOTER, now=NOW)
        assert wired.send_message_impl(db_session, message.id, now=NOW) == "sent"
        twin = fake_channel.sent[-1].metadata["html_body"]
        assert "Only these words." in twin and "Dana" in twin
