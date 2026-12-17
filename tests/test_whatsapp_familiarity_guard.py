"""A cold template may not claim a relationship that does not exist
(GAP-WA-02).

`_GENERATE_SYSTEM` rule 6 says "no misleading familiarity" and NOTHING
enforced it: `generated_body_problems` checked links, guarantees, urgency
and invented numbers, so a drafted first-touch body reading "following up
on our call last week" passed every deterministic check and could be
submitted to Meta. M-86: a prohibition in a prompt is advisory, and it
was broken by the very next render on the email side.

The hard part here is PRECISION, not detection. These templates go to
contractors, and ordinary trade copy talks about jobs, quotes and
callbacks; matching the word "call" or "quote" would refuse legitimate
mail. So the guard matches first-person CLAIMS of a prior interaction.
"""

from __future__ import annotations

import pytest

from app.services import whatsapp_templates as wt


FALSE_CLAIMS = [
    "Hi, following up on our call last week about your service area.",
    "As we discussed, here is the audit. Reply STOP to opt out.",
    "Per our conversation, I have the figures ready.",
    "Great speaking with you yesterday -- here is what I promised.",
    "Thanks for your time on the phone earlier today.",
    "Just circling back on my last message.",
    "Since we last spoke, two more slots opened up.",
    "As promised, sending the details across now.",
    "Checking back in after your enquiry.",
    "You asked me to send over pricing, so here it is.",
    "Thanks for signing up -- here are your next steps.",
    "About your recent booking with us.",
]

# Real B2B copy to a contractor that must STILL be sendable.
LEGITIMATE = [
    "Hi, I'm Rehan from TopLine Media. I saw your HVAC licence on the "
    "Texas register. Reply STOP to opt out.",
    "I'm Rehan at TopLine. Most plumbers in Dallas get no callback from "
    "their website. Worth a look? Reply STOP to opt out.",
    "Rehan here from TopLine Media. If you want a quote for local search "
    "work, just reply. Reply STOP to opt out.",
    "I'm Rehan from TopLine. Happy to walk through it on a call this week "
    "if that suits. Reply STOP to opt out.",
    "Rehan at TopLine Media. Your competitors are discussed in the report "
    "I can send over. Reply STOP to opt out.",
    "I'm Rehan from TopLine. Following up is easy -- just reply here. "
    "Reply STOP to opt out.",
    "Rehan from TopLine Media. I will not call you unless you ask me to. "
    "Reply STOP to opt out.",
    "I'm Rehan at TopLine. We discussed this problem with other "
    "electricians and built a fix. Reply STOP to opt out.",
    "Rehan here. Thanks for reading this far. Reply STOP to opt out.",
    "I'm Rehan from TopLine Media. Your recent reviews mention response "
    "time. Reply STOP to opt out.",
]


class TestFalseFamiliarity:
    @pytest.mark.parametrize("body", FALSE_CLAIMS)
    def test_a_claimed_prior_interaction_is_caught(self, body):
        found = wt.check_false_familiarity(body)
        assert found, f"not caught: {body!r}"

    @pytest.mark.parametrize("body", LEGITIMATE)
    def test_real_cold_copy_still_sends(self, body):
        found = wt.check_false_familiarity(body)
        assert found == [], f"false positive on {body!r}: {found}"


class TestWiredIntoTheDrafter:
    def test_generated_body_problems_now_reports_it(self):
        body = ("Hi, as we discussed last week, here is the audit. "
                "Reply STOP to opt out.")
        problems = wt.generated_body_problems(body, source="")

        assert any("familiar" in p or "relationship" in p for p in problems), \
            problems

    def test_a_clean_cold_body_has_no_problem(self):
        body = ("I'm Rehan from TopLine Media. I saw your HVAC licence on "
                "the Texas register. Reply STOP to opt out.")
        assert wt.generated_body_problems(body, source="") == []
