# Standing sequence: new verified leads enrol themselves

**Routes** `POST /strategies/{id}/sequences` (`auto_enroll` + confirmation), `PATCH /sequences/{id}` (switch on / off), `GET /launch/standing-lawful-basis` (the text) · **Service** `app/services/standing_enrollment.py` (`has_standing_sequence`, `enroll_new_leads`, `set_auto_enroll`, `check_switch_on`) · **Worker** `app/workers/lead_tasks.py` (`_enroll_standing`, called by the `leadpilot.leads.finalize` task) · **Migration** `0120_sequence_auto_enroll` · **Tests** `tests/test_standing_enrollment.py` · **Rules** R-C4, R-C5, R-C6, R-C7, R-L1, R-L4

## The requirement

"I create ONE sequence ONE time; from then on every newly verified lead of that strategy is automatically enrolled into that sequence, for a month."

Before this, nothing enrolled a lead that the daily sourcing job or a manual batch produced. `sequence_engine.enroll_leads` was reached only from Autopilot, from `POST /sequences/{id}/enroll` and from two connector tools, and the manual route asks for a lawful-basis confirmation on every call. A person with one sequence had to press Enroll after every batch.

## What shipped

- `sequences.auto_enroll` (boolean, NOT NULL, default false) and four nullable columns holding the confirmation given when it was switched on: `auto_enroll_confirmed_by_user_id`, `auto_enroll_confirmed_at`, `auto_enroll_text_version`, `auto_enroll_confirmed_text`. Same shape as `autopilot_launches` (who, when, the version and the exact text).
- `standing_enrollment.enroll_new_leads(db, strategy, *, now=None)` returns `{"sequence_id", "enrolled", "held_back", "reason"}`. It takes the strategy's `verified` leads that are in **no** sequence of that strategy, drops the ones enrolment would skip anyway (no address for the first step, suppressed, excluded, left the company), applies `outreach_segment.select_for` (50 per run, 3 per employer by default) and enrols the result through `sequence_engine.enroll_leads(lead_ids=...)`. A `draft` standing sequence becomes `active` on its first enrolment, as a manual launch does.
- The hook: when the `leadpilot.leads.finalize` task has finished a batch, `_enroll_standing` calls `enroll_new_leads` for that batch's strategy, in its own session, after the stage has returned. An exception there is logged (`standing_enrollment_failed batch=<id>`) and never fails or retries the stage. The success log line carries ids and counts only.
- "For a month" is the existing campaign duration: create the sequence with `campaign_duration_days: 30`. The hourly `end_expired_campaigns` sweep marks it `completed`, and a completed sequence enrols nothing. `enroll_new_leads` also refuses a sequence whose `campaign_ends_at` has passed but which the sweep has not marked yet (`campaign_ended`).

## The confirmation is given once and stored, never skipped

Switching `auto_enroll` on needs `auto_enroll_confirmed: true` and `auto_enroll_text_version` equal to the current `standing_enrollment.VERSION`. Otherwise the answer is 422 `standing_confirmation_required` and nothing changes. The confirmation is written to the sequence row and to `compliance_audit_log` (`standing_enrollment_on`) and `security_audit_events` (`sequence.auto_enroll_on`) in the same commit. Switching it off is audited too.

The manual launch text is **not** reused. It says "I have read the list of leads", and a standing sequence enrols people nobody has read yet, so that sentence would be false. `standing_enrollment.TEXT` says so plainly: it covers people found after today who were not reviewed one by one. **This text is new legal wording and has not been reviewed by a lawyer.**

`enroll_new_leads` enrols only when the stored version equals the current one. When the text changes, bump `VERSION`: every standing sequence then returns `confirmation_stale` and enrols nothing until a person switches it off and on again with the new text. A row with the flag set and no stored confirmation returns `confirmation_missing`.

Who may switch it on follows the Autopilot opt-in: the account owner or a workspace manager, signed in. An SDR and a personal API key get 403 `standing_enrollment_forbidden`, because an SDR's launch needs a manager's approval and a standing sequence would enrol without one. Anyone who can edit the sequence may switch it off.

## Reasons it enrols nothing

`reason` is `None` when leads were enrolled. Otherwise:

| `reason` | Meaning |
|---|---|
| `no_standing_sequence` | No sequence of the strategy has `auto_enroll` on |
| `no_new_leads` | Every verified lead is already in a sequence, or none is reachable |
| `sequence_paused`, `sequence_completed` | The sequence is stopped (the GAP-LV-08 gate) |
| `sequence_pending_approval` | An SDR's launch of it is waiting for a manager |
| `campaign_ended` | `campaign_ends_at` has passed |
| `confirmation_missing`, `confirmation_stale` | No stored confirmation, or one for an older text |
| `campaign_paused` | `Strategy.campaign_state` is not `active` |
| `owner_not_found` | The strategy's owning account could not be resolved |
| `launch_refused: <text>` | `autopilot.launch_gate` refused, in the words a person pressing Launch would read (phone not verified, strategy not verified, deliverability preflight, plan, pre-send review) |

None of these raises.

## One per strategy per channel

A second standing sequence on the same strategy and channel is refused with 409 `standing_sequence_exists`, on creation (nothing is created) and on `PATCH`. A win-back (`audience: customers`) sequence or a stopped one is refused with 409 `standing_sequence_unavailable`. An email standing sequence and a LinkedIn one may coexist; they are served oldest first from one paced segment, each taking the leads it has an address for.

## Tenancy

Every query in the service is scoped by `strategy.id`. The routes resolve the strategy or sequence through `_owned_strategy` / `_owned_sequence`, so another account's id answers 404. The worker takes the strategy from the batch being finalized.

## What this does not do

- **It does not run on a timer.** Enrolment happens when a lead batch finalizes and at no other time. Leads the caps hold back wait for the next finalized batch of that strategy. With the default 50 per run and one daily sourcing batch, a 1,000-lead batch takes about twenty days to enrol. A periodic sweep would close this and is not built.
- **It does not see a lead that becomes `verified` outside a batch** (a person moving a `flagged` lead to `verified` on the board) until the next batch finalizes.
- **It does not enrol anything at the moment it is switched on.** Existing verified leads are picked up by the next finalized batch, or by pressing Enroll once.
- **It does not enrol `flagged` leads**, including dataset leads that Autopilot will take when flagged. Only `verified` is enrollable (`sequence_engine.ENROLLABLE_STATUSES`).
- **It does not bypass or change any send-time check** (R-L1). Suppression, exclusions, consent, unsubscribe, the copy guards and daily send approval all apply to each message as before. It also does not require daily send approval to be on, where Autopilot does; its text makes no promise about approval.
- **It does not notify anyone when it stops.** A stale confirmation, a paused campaign or a refused launch gate is returned and logged. Autopilot emails the owner in the same situation; this does not.
- **It does not hold the per-employer cap across runs.** Three per employer applies to each run, as it does for Autopilot, so a fourth colleague can be enrolled by a later run.
- **It does not coordinate with Autopilot.** Both read "verified and in no sequence of this strategy", so a lead is never enrolled twice, but with both switched on the standing sequence usually takes a batch's leads first because it runs at finalize and Autopilot runs on its sweep.
- **It does not stop two concurrent requests from each switching a sequence on.** The one-per-channel rule is checked in the service, not by a database constraint. If it happened, the older sequence takes the leads.
- **It has no connector (MCP) tool and no web UI yet.**
- **It does not extend, restart or re-open a sequence** after its campaign duration ends, and gives a sequence no manual pause (GAP-LV-15 is unchanged).
