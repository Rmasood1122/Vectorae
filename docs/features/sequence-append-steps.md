# Appending steps to a sequence that is already live

**Route** `POST /sequences/{sequence_id}/steps` (`StepsAppend` of `sequence_admin.NewStep`) · **Service** `sequence_admin.append_steps` · **Connector** `append_sequence_steps` (write scope, audited) · **Tests** `tests/test_sequence_append_steps.py`, `tests/mcp/test_append_sequence_steps.py` · **Errors** `plan_limit_exceeded`, `sequence_step_cap_exceeded`, `sequence_step_review_blocked`, `sequence_step_conflict`, `rate_limit_exceeded` · **Rules** R-C4, R-C6, R-C7, R-L1

## The problem

A sequence that had sent once was frozen at its step count. Autopilot builds a channel's sequence only when none exists (`app/services/autopilot.py`, `if can_build and not sequences.get(channel)`), so an old one is never upgraded; `delete_sequence` refuses anything that has sent; the step PATCH locks shape after launch (`sequence-step-editing.md`); a `contacted` lead cannot be enrolled in a replacement; and an enrollment is COMPLETED when its last step sends. The live client-facing email sequence was built on 2026-11-19 with `autopilot.MAX_STEPS` at 3. It is now 7 and `MIN_STEPS["email"]` is 4, and nothing could carry that sequence from 3 steps to 4.

## What shipped

Add steps to the **end**: the one shape change that is safe on a live cadence, because no existing step moves, so no queued message is re-pointed.

- **Append-only by construction.** The request has no `step_no` (`NewStep` forbids unknown fields and cannot be given one, so naming it is a 422); the service numbers new steps from the current maximum + 1. Nothing can be inserted, reordered, overwritten or deleted.
- **Any status**, including ACTIVE and after sends. **All or nothing**: a refusal adds no step.
- **Same rules as creation.** The LinkedIn, AI-call and WhatsApp step checks moved out of `create_sequence` into `sequence_admin.validate_step_channels` / `validate_whatsapp_steps`, called from both, so they cannot drift.
- One model (`NewStep`) carries the bounds for the route and the connector. The connector tool takes `brief` and `delay_days` only; a new step sends on the sequence's own channel. Channel overrides are REST-only.
- A customer (win-back) sequence is **refused** (422): creation applies a legal guard to it that is not re-implemented here.

## Limits

| Check | Refusal |
|---|---|
| Last step number + new steps > `SEQUENCE_STEP_CAP` (20) | 422 `sequence_step_cap_exceeded` — the cap creation enforces through `StepIn.step_no`, held for an unlimited plan too |
| A brief longer than `sequence_admin.STEP_BRIEF_MAX_CHARS` (4,000, the one constant the connector's brief fields read too) | 422 — a 1,000,000-character brief used to be stored |
| More than `RATE_LIMIT_CRM_WRITE` writes in an hour (bucket `crm_write`, shared by the route and the tool; fails open when Redis errors, M-22) | 429 `rate_limit_exceeded`; the tool audits `refused_429`. A malformed body costs no slot |
| Total steps > the plan's `max_sequence_steps`, or a new step's channel is not in the plan | 402 `plan_limit_exceeded` — same check and body as creation and launch |

`autopilot.MAX_STEPS` is deliberately **not** applied. `_max_steps` is `min(MAX_STEPS, plan limit)` and bounds what *Autopilot writes*; a person appending is editing their own sequence, as `POST /strategies/{id}/sequences` lets them create one up to the plan limit. Clamping this to 7 would make a 10-step plan buy 7 (M-73). Pinned by `test_autopilots_ceiling_does_not_clamp_what_the_plan_sells`.

## Who receives the new steps

| Enrollment | What happens | Why |
|---|---|---|
| ACTIVE, old last step not yet sent | Receives them | `schedule_next_step` reads `sequence.steps` live when a message sends, finds step N+1 and schedules it instead of completing |
| PAUSED (out-of-office hold) | Receives them after resuming | `resume_due_enrollments` returns it to ACTIVE |
| COMPLETED | **Nothing. Not re-activated.** | Its last step sent before the new one existed. The engine acts only on a send, and the follow-up sweep (`check_followup_due_impl`) reads ACTIVE only, by design |
| STOPPED | Nothing | The send path cancels anything for a stopped enrollment |

Appending schedules no message. The response returns `enrollments.continuing`, `completed_not_resumed` and `stopped`. The one write to an enrollment: a *running* one's `planned_steps` snapshot is raised to the new total, because `sequence_completion` reports "received every step" as `steps_sent >= planned_steps` — left stale, an enrollment that stopped after old step 3 of a 5-step cadence would be reported complete.

**Not built: resuming completed enrollments.** That sends new mail to people whose cadence ended, on a lawful-basis confirmation recorded for a shorter one — a product and compliance decision (R-C1). Proposal if wanted: an explicit, off-by-default `resume_completed` flag that re-activates only enrollments with no `stop_reason` whose lead is still `contacted`, takes a maximum age for `completed_at`, schedules through `_schedule_step_message` so every send-time gate applies, is paced like enrolment (`outreach_segment`) and returns a dry-run count first.

## The copy gates

A new step's body is rendered at **send** time on the same path as every other step (`_schedule_step_message` → `send_message_impl`), so the send-time gates apply unchanged: suppression, dropped and stopped checks, daily send approval, the review queue, `generated_copy_guard` (`check`, `check_attachment`, `check_research`), the claim engine and the Guardrails phrase check.

The **launch review** (`adversarial_review`) runs when leads are *enrolled*, so a step added later would reach in-flight enrollments unreviewed. `append_steps` therefore runs that review's deterministic rules — the only ones that can block — and refuses with 409 `sequence_step_review_blocked` when one fires on a **new** step. Findings on existing steps are ignored (counting them would freeze the cadence again). It honours `sequence_review_enabled` and makes no model call. Appending also changes the review's content hash, so the next enrolment is reviewed afresh and an earlier override no longer applies.

## Limitations

- A blocked new step cannot be overridden the way a manager overrides a blocked launch; rewrite the brief.
- Two appends racing on one sequence can pick the same number; the `sequence_step` unique constraint fails the second, which is rolled back and answered 409 `sequence_step_conflict` (an audited refusal from the tool) — retry after re-reading. Forced, not timed, in `test_losing_a_race_for_the_step_number_is_a_409_and_a_retry_works`.
- An unknown sequence id and another account's answer the same 404 `sequence not found` (`_owned_sequence` in the router and in `sequence_ops`), on every route and tool that uses those helpers: two messages told a caller which ids exist.
- `PATCH .../steps/{step_no}` and `update_step_brief` still change a live step's brief with no review (pre-existing; reported, not changed).
- No web-app control yet: the route and the connector tool only.
