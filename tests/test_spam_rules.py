"""spam_rules: what is tagged, and -- the harder half -- what must stay sendable.

A false tag stops a real email, so SENDABLE is a corpus of ordinary trade and
B2B copy that has to read clean. All copy is synthetic (R-S5)."""

from __future__ import annotations

import pytest

from app.services import adversarial_review, spam_rules
from app.services.spam_rules import THRESHOLD, score

BODY = ("Hi Dana,\n\nMost fire protection firms near you lose inspection work to whoever "
        "shows up first in a late search.\n\nWould a ten minute call next week be useful?\n\n"
        "Best,\nSam Reed")
FOOTER = ("\n\n--\n100 Example Street, Springfield, GA 30000\nDon't want these emails? "
          "Unsubscribe instantly: https://app.leadpilot.dev/unsubscribe/abc")

SENDABLE = [
    ("Quick question", BODY),
    ("HVAC callbacks at Northwind", "Hi Dana,\n\nYour HVAC techs hold NATE and EPA cards, and "
     "NFPA 25 inspections come due in March. Is OSHA paperwork still done by hand?\n\nSam"),
    ("Estimates", "Hi Dana,\n\nWe offer a no obligation walk-through for shops with 5 to 20 "
     "vans. Would Tuesday suit?\n\nSam Reed"),
    ("The $450 callback", "Hi Dana,\n\nA missed $450 repair call usually goes to the next shop "
     "on the list. Do yours go to voicemail after 5?\n\nSam"),
    ("Panel work", "Hi Dana,\n\nWe measured 10kΩ and 47kΩ across the panel. Is that normal for "
     "a building of that age?\n\nSam"),
    ("Thanks!", "Hi Dana,\n\nThanks for the note! Here is the page: "
     "https://northwind.example.com/pricing and my calendar https://cal.example.com/sam\n\nSam"),
    ("Same-day repairs", "Hi Dana,\n\nWhen a boiler call is urgent, who answers at night?\n\nSam"),
    ("Café refit", "Hi Zoë,\n\nThe naïve option is to repaint; the façade needs more than "
     "that. Shall I send notes?\n\nSøren"),
    (None, None),
]

TAGGED = [
    ("Re: our call", BODY, "subject_fake_reply"),
    ("Quick question", BODY + "\nhttps://bit.ly/3abc", "link_shortener"),
    ("Quick question", BODY + "\nhttp://203.0.113.9/login", "link_disguised"),
    ("Quick question", BODY.replace("fire", "fi\u200bre"), "invisible_characters"),
    ("Quick question", BODY.replace("search", "sea\u0440ch"), "look_alike_letters"),
    ("ACT NOW FREE AUDIT", "Guaranteed results! Act now! Buy now!", "subject_all_caps"),
]


@pytest.mark.parametrize("subject,body", SENDABLE)
def test_ordinary_copy_is_not_tagged(subject, body):
    report = score(subject, body)
    assert not report.tagged, report.reasons


@pytest.mark.parametrize("subject,body,code", TAGGED)
def test_spam_signals_are_tagged_and_named(subject, body, code):
    report = score(subject, body)
    assert report.tagged and code in report.codes
    assert all(r.detail and r.fix for r in report.reasons)


@pytest.mark.parametrize("phrase", spam_rules.HIGH_RISK_PHRASES + spam_rules.SALESY_PHRASES)
def test_one_salesy_phrase_is_never_enough_alone(phrase):
    report = score("Quick question", BODY.replace("useful", f"useful, {phrase},"))
    assert 0 < report.score < THRESHOLD


def test_a_reply_subject_is_honest_on_a_follow_up():
    assert score("Re: your question", BODY, threaded=True).score == 0


def test_the_systems_own_footer_never_counts():
    assert score("Quick question", BODY + FOOTER) == score("Quick question", BODY)


def test_the_pre_launch_review_reads_the_same_phrases():
    assert adversarial_review._SPAM_BLOCK is spam_rules.HIGH_RISK_PHRASES
    assert adversarial_review._SPAM_WARN is spam_rules.SALESY_PHRASES
