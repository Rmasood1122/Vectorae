# Four to seven steps, each a new angle

**Service** `app/services/autopilot.py` (`MAX_STEPS`, `MIN_STEPS`,
`_angles_differ`, `_valid_steps`, `FIXED_STEPS`, `_PLAN_SYSTEM`) · **Tests**
`tests/test_sequence_depth.py` · **Rules** R-C1, R-G2, R-L3

## The cap was 3, and it overrode the plans

`autopilot.MAX_STEPS` was **3**. Every Autopilot sequence — the only way a
sequence gets built without a person writing one — was capped at three sends.

`_max_steps(owner)` reads the plan and then clamps:

```python
limit = get_plan(owner).get("max_sequence_steps", MAX_STEPS)
return MAX_STEPS if limit in (None, -1) else max(1, min(MAX_STEPS, int(limit)))
```

`min(MAX_STEPS, ...)`, so **every plan collapsed to 3** — while
`app/core/plans.py` sells 5 on free, 10 on starter and growth, 15 on scale.
Upgrading a plan bought no extra steps, and nothing in `plans.py` said so.

Instantly's 2026 outbound report measures step 1 carrying 58% of replies and
the later steps the other 42%, so a three-step cadence leaves roughly a third
of the reachable replies unasked for.

`MAX_STEPS` is now **7**.
`test_the_ceiling_is_at_or_above_every_plans_own_limit` asserts the ceiling no
longer silently overrides what a plan sells.

## Length and non-repetition ship together

Raising a cap on its own would let the model pad: four sends of the same
argument is what makes follow-up read as nagging, and is what gets a mailbox
marked as spam. So both rules arrive in the same change, and both are enforced
in `_valid_steps`, which already decides whether a model answer is usable at
all.

### A floor per channel

```python
MIN_STEPS = {"email": 4, "linkedin": 2, "whatsapp": 1}
```

An answer below its channel's floor is a **bad answer**, not a short sequence
to ship: `_valid_steps` returns `None` and `plan_steps` falls back to
`FIXED_STEPS`, which carries five distinct angles of its own.

LinkedIn stays at 2 because of R-L3 — every LinkedIn touch is a person's own
manual action, so depth costs the user their time rather than the system a
send. WhatsApp stays at 1: template-gated, 24-hour window.

### A new angle every step

`_angles_differ` takes the content words of each brief (stripping filler that
says nothing about *which* angle a brief takes) and refuses the answer when any
**pair** overlaps by more than `ANGLE_OVERLAP_MAX` (0.6 Jaccard). Pairwise, not
against the previous step only, because padding tends to alternate —
`test_repetition_is_caught_even_when_not_adjacent` is that case. A brief made
only of filler has no angle at all and is refused too.

The planner prompt now asks for the same thing in words: 4 to 7 steps, every
step opening something the prospect has not been given yet, a varied ask, and
explicitly **no bare nudges** ("just checking in", "bumping this"). The check
exists because the prompt is a request and the validator is a rule.

## The fallback briefs are five angles, not one argument five times

`FIXED_STEPS["email"]` went from 3 to 5, and the five are deliberately
different: the problem the role owns → a measured outcome → the pattern when
nobody owns it → who the right owner is → a courteous close. They are worded
from different vocabulary so `_angles_differ` passes on the fallback itself.

This matters more than it looks: the fallback is what **every** strategy gets
when the model is down, so it has to satisfy the same rules a model answer
does. `TestTheFallbackBriefsAreShippable` runs them through `_valid_steps`.

### The pre-send review caught the first draft, and it was right

The first version of the third angle read "the cost of leaving it alone …
recurring waste, risk or **missed revenue**". That made
`tests/test_autopilot_launch.py` fail with `blocked` instead of `launched`, and
the reason was not a test artefact: `adversarial_review` BLOCKs a brief that
asks for an unverifiable claim about the prospect, and `revenue` matched the
`metrics` category. A brief telling the writer to describe this prospect's
missed revenue asks for a number that is not in the lead data — exactly the
failure mode the 2026-11-24 note in `_PLAN_SYSTEM` already describes for
attachments and competitor names.

Rewritten to describe the pattern **as a pattern**, never as a statement about
this operation, with no figure attached. The gate is now asserted directly by
`test_no_fixed_brief_asks_for_a_claim_about_the_prospect` rather than left to
be rediscovered by an end-to-end test's failure.

## Tests changed, and the requirement that changed them

Two assertions in `tests/test_autopilot_launch.py` encoded the old cap. Per
R-G2 and M-62 the requirement is named in both places:

* `test_pipeline_to_first_message_sent` — `[0, 3, 4]` → `[0, 3, 4, 4, 5]`
  (the fixed email briefs are five, not three).
* `test_a_valid_model_answer_is_used` — the two-step model answer it fed in is
  no longer a valid answer for email, so it supplies four distinct briefs. The
  refusal of the two-step answer is pinned by
  `test_a_short_answer_falls_back_to_the_fixed_briefs`.

## What this does not do

* It does not change `app/core/plans.py`. A free account still gets 5 steps,
  the difference being that 5 now means 5.
* It does not change step **delays** beyond the fixed briefs' own, nor
  send-time placement (`app/services/send_time.py`).
* `_angles_differ` compares vocabulary, not meaning. Two briefs that argue the
  same thing in entirely different words pass it. A model-judged check would
  cost a call per plan and is not justified by what this prevents.
