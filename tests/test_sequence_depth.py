"""Sequence depth: 4 to 7 steps, each a different angle.

WHY THIS FILE EXISTS. `autopilot.MAX_STEPS` was 3, which capped every
Autopilot sequence at three sends -- BELOW every plan's own
`max_sequence_steps` (5 on free, 10-15 above), so paying for a bigger plan
bought no extra steps and the limit was invisible to anyone reading
app/core/plans.py. Instantly's 2026 outbound report measures step 1 carrying
58% of replies and later steps the other 42%, so a three-step cadence leaves
roughly a third of the reachable replies unasked for.

The risk of a longer cadence is repetition, so the two rules are tested
together: a cadence may be long only if every step is new to the reader.
"""

from __future__ import annotations

import re

import pytest

from app.core.plans import PLANS
from app.services import autopilot


def _answer(briefs: list[str], delay: int = 3) -> dict:
    return {"steps": [{"brief": b, "delay_days": delay} for b in briefs]}


FOUR_ANGLES = [
    "Open on the inspection backlog their role owns and ask for a reply.",
    "Lead with the measured outcome a comparable district recorded last year.",
    "Describe the pattern at organisations that leave this unowned, as a pattern.",
    "Ask, in one line, who signs off fire safety budgets at that employer.",
]


class TestTheCapIsNoLongerThree:
    def test_the_ceiling_is_seven_and_the_email_floor_is_four(self):
        assert autopilot.MAX_STEPS == 7
        assert autopilot.MIN_STEPS["email"] == 4

    def test_the_ceiling_is_at_or_above_every_plans_own_limit(self):
        """The old cap of 3 silently overrode the plans; it must not again.

        This reads the CONSTANT only. It never calls `_max_steps`, so it
        cannot see a lookup that resolves the wrong plan -- which is what
        TestEachPlanGetsItsOwnCeiling below exists to catch.
        """
        from app.core.plans import PLANS

        sold = [p for p in PLANS.values() if p.get("max_sequence_steps")]
        assert sold, "no plan declares a step limit"
        # Every plan's limit is now reachable up to MAX_STEPS, instead of all
        # of them collapsing to 3.
        assert autopilot.MAX_STEPS >= min(
            int(p["max_sequence_steps"]) for p in sold if int(p["max_sequence_steps"]) > 0)


class TestEachPlanGetsItsOwnCeiling:
    """`_max_steps(owner)` must resolve the OWNER'S plan, not a default.

    WHY THIS CLASS EXISTS. `_max_steps` called
    `get_plan(owner)` -- the User row -- while `app/core/plans.get_plan`
    takes a plan-name STRING and ends in `PLANS.get(plan_name, PLANS["free"])`.
    A SQLAlchemy instance is hashable, so the lookup MISSED and silently
    returned the free plan: every paid tier collapsed to the free ceiling of
    5 (starter 10->5, growth 15->5, scale 20->5) and a paying customer got
    free-tier entitlements. It was the only one of the nine `get_plan()` call
    sites in `app/` not passing the plan name.

    The constant test above passed throughout, because it never called
    `_max_steps` with a user at all. These do.
    """

    @staticmethod
    def _owner(db_session, plan):
        from app.db import models as m

        user = m.User(email=f"{plan.value}@leadpilot.dev", email_verified=True, plan=plan)
        db_session.add(user)
        db_session.commit()
        db_session.refresh(user)
        return user

    @pytest.mark.parametrize("plan_name", sorted(PLANS))
    def test_a_users_ceiling_is_their_own_plans_limit_capped_at_max_steps(
            self, db_session, plan_name):
        from app.db.models import PlanTier

        declared = int(PLANS[plan_name]["max_sequence_steps"])
        expected = (autopilot.MAX_STEPS if declared in (None, -1)
                    else max(1, min(autopilot.MAX_STEPS, declared)))
        owner = self._owner(db_session, PlanTier(plan_name))
        assert autopilot._max_steps(owner) == expected, plan_name

    def test_a_paid_plan_is_never_silently_given_the_free_ceiling(self, db_session):
        """The reported symptom, stated as the customer experienced it: a
        Growth account getting exactly what a free account gets."""
        from app.db.models import PlanTier

        free_ceiling = autopilot._max_steps(self._owner(db_session, PlanTier.FREE))
        assert free_ceiling == min(autopilot.MAX_STEPS,
                                   int(PLANS["free"]["max_sequence_steps"]))

        # Every tier that SELLS more steps than free must deliver more than
        # free, up to MAX_STEPS. leads_only (0 steps) sells fewer, so it is
        # not in this set -- it is covered by the parametrised test above.
        richer = [p for p, d in PLANS.items()
                  if int(d["max_sequence_steps"]) > int(PLANS["free"]["max_sequence_steps"])]
        assert "growth" in richer and "starter" in richer and "scale" in richer
        for plan_name in richer:
            owner = self._owner(db_session, PlanTier(plan_name))
            assert autopilot._max_steps(owner) > free_ceiling, (
                f"{plan_name} sells {PLANS[plan_name]['max_sequence_steps']} steps but "
                f"_max_steps gave it the free ceiling of {free_ceiling}")

    def test_a_growth_sequence_is_built_with_more_steps_than_a_free_one(
            self, db_session, verified_strategy):
        """Observable behaviour, not the helper: the sequence that gets
        written carries the extra steps."""
        from app.db.models import PlanTier

        briefs = FOUR_ANGLES + [
            "Share the checklist another county uses for quarterly sprinkler work.",
            "Offer a fifteen minute walkthrough with nothing to prepare beforehand.",
            "Close the loop politely and offer to stop if timing is wrong.",
        ]
        steps = [{"brief": b, "delay_days": 3} for b in briefs]

        built = {}
        for plan in (PlanTier.FREE, PlanTier.GROWTH):
            owner = self._owner(db_session, plan)
            sequence = autopilot.create_sequence(
                db_session, verified_strategy, owner, "email", steps)
            built[plan] = len(sequence.steps)

        assert built[PlanTier.FREE] == 5
        assert built[PlanTier.GROWTH] == autopilot.MAX_STEPS == 7

    def test_seven_distinct_angles_survive_validation(self):
        briefs = FOUR_ANGLES + [
            "Share the checklist another county uses for quarterly sprinkler work.",
            "Offer a fifteen minute walkthrough with nothing to prepare beforehand.",
            "Close the loop politely and offer to stop if timing is wrong.",
        ]
        steps = autopilot._valid_steps(_answer(briefs), "email")
        assert steps is not None and len(steps) == 7

    def test_an_eighth_step_is_dropped_not_refused(self):
        briefs = FOUR_ANGLES + [
            "Share the checklist another county uses for quarterly sprinkler work.",
            "Offer a fifteen minute walkthrough with nothing to prepare beforehand.",
            "Close the loop politely and offer to stop if timing is wrong.",
            "Mention the conference keynote about municipal procurement reform.",
        ]
        steps = autopilot._valid_steps(_answer(briefs), "email")
        assert steps is not None and len(steps) == autopilot.MAX_STEPS


class TestTooShortIsABadAnswer:
    @pytest.mark.parametrize("count", [1, 2, 3])
    def test_email_below_the_floor_is_refused(self, count):
        assert autopilot._valid_steps(_answer(FOUR_ANGLES[:count]), "email") is None

    def test_linkedin_keeps_its_own_floor_of_two(self):
        """R-L3: every LinkedIn touch is a person's own manual action, so depth
        costs the user time rather than the system a send."""
        assert autopilot._valid_steps(_answer(FOUR_ANGLES[:2]), "linkedin") is not None
        assert autopilot._valid_steps(_answer(FOUR_ANGLES[:1]), "linkedin") is None

    def test_whatsapp_still_gets_exactly_one(self):
        steps = autopilot._valid_steps(_answer(FOUR_ANGLES), "whatsapp")
        assert steps is not None and len(steps) == 1

    def test_a_short_answer_falls_back_to_the_fixed_briefs(self, db_session,
                                                           verified_strategy, monkeypatch):
        class _Model:
            def complete_json(self, system, prompt, **kw):
                return _answer(FOUR_ANGLES[:2])

        monkeypatch.setattr("app.services.anthropic_client.get_client", lambda: _Model())
        steps, source = autopilot.plan_steps(db_session, verified_strategy, "email")
        assert source == "fixed"
        assert len(steps) == len(autopilot.FIXED_STEPS["email"])


class TestEveryStepIsANewAngle:
    def test_the_same_angle_twice_is_refused(self):
        repeated = [
            "Open on the inspection backlog their role owns and ask for a reply.",
            "Open on the inspection backlog that role owns and ask them for a reply.",
            "Share the checklist another county uses for quarterly sprinkler work.",
            "Ask, in one line, who signs off fire safety budgets at that employer.",
        ]
        assert autopilot._angles_differ(repeated) is False
        assert autopilot._valid_steps(_answer(repeated), "email") is None

    def test_four_real_angles_pass(self):
        assert autopilot._angles_differ(FOUR_ANGLES) is True

    def test_a_padded_cadence_cannot_buy_length_with_repetition(self):
        """Raising the cap must not let the model pad to seven: a long
        repetitive cadence costs the sender's domain and buys no replies."""
        padded = FOUR_ANGLES + [FOUR_ANGLES[1], FOUR_ANGLES[2], FOUR_ANGLES[3]]
        assert autopilot._valid_steps(_answer(padded), "email") is None

    def test_repetition_is_caught_even_when_not_adjacent(self):
        alternating = [
            "Open on the inspection backlog their role owns and ask for a reply.",
            "Share the checklist another county uses for quarterly sprinkler work.",
            "Open on that inspection backlog their role owns and ask for a reply.",
            "Ask, in one line, who signs off fire safety budgets at that employer.",
        ]
        assert autopilot._angles_differ(alternating) is False

    def test_a_brief_of_pure_filler_words_has_no_angle_at_all(self):
        assert autopilot._angle_tokens("you and your the it is to be") == set()
        assert autopilot._angles_differ(["you and your the it is to be"]) is False


class TestTheFallbackBriefsAreShippable:
    """The fallback is what every strategy gets when the model is down, so it
    has to satisfy the same rules the model's answer does -- and pass the
    pre-send review, which is what refused the first draft of these briefs."""

    def test_the_fixed_briefs_meet_their_channel_floor(self):
        for channel, floor in autopilot.MIN_STEPS.items():
            assert len(autopilot.FIXED_STEPS[channel]) >= floor, channel

    def test_the_fixed_email_briefs_are_five_distinct_angles(self):
        briefs = [s["brief"] for s in autopilot.FIXED_STEPS["email"]]
        assert len(briefs) == 5
        assert autopilot._angles_differ(briefs) is True

    def test_the_fixed_briefs_validate_as_a_model_answer_would(self):
        for channel in ("email", "linkedin"):
            steps = [{"brief": s["brief"], "delay_days": s["delay_days"] or 1}
                     for s in autopilot.FIXED_STEPS[channel]]
            assert autopilot._valid_steps({"steps": steps}, channel) is not None, channel

    def test_no_fixed_brief_asks_for_a_claim_about_the_prospect(self):
        """app/services/adversarial_review.py BLOCKs a brief that asks for an
        unverifiable fact about the prospect. The third email angle ("what it
        costs to leave this alone") tripped it on the word 'revenue' and had
        to be rewritten -- so the gate is asserted here, not assumed."""
        from app.services.adversarial_review import _PROSPECT
        from app.services.claim_verification import CATEGORY_PATTERNS

        for channel, steps in autopilot.FIXED_STEPS.items():
            for i, step in enumerate(steps, start=1):
                brief = step["brief"]
                if not _PROSPECT.search(brief):
                    continue
                hits = [c for c, pattern in CATEGORY_PATTERNS.items()
                        if pattern.search(brief)]
                assert not hits, f"{channel} step {i} asks for claims: {hits}"

    def test_no_fixed_brief_carries_a_blocking_spam_phrase(self):
        from app.services.adversarial_review import _DROP_UNSUBSCRIBE, _SPAM_BLOCK

        for channel, steps in autopilot.FIXED_STEPS.items():
            for i, step in enumerate(steps, start=1):
                brief = step["brief"].lower()
                hits = [p for p in _SPAM_BLOCK if p in brief]
                assert not hits, f"{channel} step {i}: {hits}"
                assert not _DROP_UNSUBSCRIBE.search(step["brief"])


class TestThePlannerPromptAsksForIt:
    def test_the_prompt_asks_for_four_to_seven_and_a_new_angle_each(self):
        system = autopilot._PLAN_SYSTEM
        assert "4 to 7 steps" in system
        assert "NEW ANGLE" in system
        # The bare-nudge follow-up is the thing a longer cadence degrades into.
        assert "checking in" in system

    def test_the_prompt_no_longer_asks_for_at_most_three(self):
        assert not re.search(r"at most 3 steps", autopilot._PLAN_SYSTEM)
