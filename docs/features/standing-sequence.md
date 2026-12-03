# Standing sequence: verified leads enrol themselves, for a month

**Routes** `POST /strategies/{id}/sequences` (`auto_enroll`, `auto_enroll_days` + confirmation), `PATCH /sequences/{id}` (switch on / off, change the end date), `GET /launch/standing-lawful-basis` (the text) · **Service** `app/services/standing_enrollment.py` (`has_standing_sequence`, `enroll_new_leads`, `set_auto_enroll`, `check_switch_on`) · **Worker** `app/workers/lead_tasks.py` (`_enroll_standing`, called by the `leadpilot.leads.finalize` task) · **Migration** `0120_sequence_auto_enroll` · **Tests** `tests/test_standing_enrollment.py` · **Rules** R-C4, R-C5, R-C6, R-C7, R-L1, R-L4

## The requirement

"I create one sequence one time only; from then every lead auto-enrolls in that sequence for a month."

Before this, nothing enrolled a lead that the daily sourcing job or a manual batch produced. `sequence_engine.enroll_leads` was reached only from Autopilot, from `POST /sequences/{id}/enroll` and from two connector tools, and the manual route asks for a lawful-basis confirmation on every call. A person with one sequence had to press Enroll after every batch.

## Product decisions in this version (the founder can change any of them)

| # | Decision | Where it lives |
|---|---|---|
| A | "For a month" bounds **enrolment only**. Auto-enrol runs for `auto_enroll_days` (1 to 365, default 30) from the moment it is switched on. After that nobody new is enrolled; the sequence is **not** completed, so people already enrolled receive their remaining steps. | `DEFAULT_DAYS`, `MAX_DAYS`, `_refusal` |
| B | It never stops silently: the last run is stored on the sequence and the owner is told, once per distinct reason. | `_record_run`, `_notify_stopped` |
| C | Email only for now. A sequence whose channel, or any step's channel, is not email cannot be a standing one. | `EmailOnly`, `channel_not_email` |
| D | Never beside Autopilot. Switch-on is refused while the strategy's Autopilot is enabled, and a run enrols nobody if Autopilot is enabled at that moment. | `AutopilotIsOn`, `autopilot_on` |
| E | The backlog is enrolled too: every `verified` lead of the strategy that is in no sequence, including ones verified before switch-on. The confirmation text says so. | `_candidates`, `TEXT` |

## What shipped

Columns on `sequences` (migration `0120_sequence_auto_enroll`, all additive):

| Column | Meaning |
|---|---|
| `auto_enroll` (boolean, NOT NULL, default false) | The switch |
| `auto_enroll_confirmed_by_user_id`, `auto_enroll_confirmed_at`, `auto_enroll_text_version`, `auto_enroll_confirmed_text` | The confirmation given at switch-on: who, when, the version and the exact text (the shape of `autopilot_launches`) |
| `auto_enroll_ends_at` | After this instant nobody new is enrolled |
| `auto_enroll_last_run_at`, `auto_enroll_last_reason`, `auto_enroll_last_enrolled` | The last run's outcome. `last_reason` is null when that run enrolled someone |
| `auto_enroll_notified_json` | `{"<reason>": "<iso time>"}`: what the owner has been told |

`SequenceOut` returns `auto_enroll`, `auto_enroll_confirmed_at`, `auto_enroll_text_version`, `auto_enroll_ends_at` and the three `auto_enroll_last_*` fields.

`standing_enrollment.enroll_new_leads(db, strategy, *, now=None)` returns `{"sequence_id", "enrolled", "held_back", "reason", "already_enrolled", "detail"}`. A run:

1. Takes a row lock on the strategy (`SELECT ... FOR UPDATE`), so a second standing run for the same strategy waits.
2. Checks every refusal in the table below. A refused run enrols nobody.
3. Takes the lock again (the launch gate may have ended the transaction) and reads the strategy's `verified` leads that are in **no** sequence of that strategy, whenever they were verified.
4. Drops the ones enrolment would skip anyway: no email address, suppressed, on an exclusion list, known to have left the company.
5. Applies `outreach_segment.select_for` (50 per run and 3 per employer by default). Leads beyond the caps are counted in `held_back`; they are not marked and a later run reaches them.
6. Enrols the result through `sequence_engine.enroll_leads(lead_ids=...)`, which re-checks suppression and exclusions and schedules step 1. A `draft` standing sequence becomes `active` on its first enrolment, as a manual launch does.
7. Writes one audit row if anyone was enrolled, stores the outcome on the sequence, and tells the owner if it was refused.

The hook: when the `leadpilot.leads.finalize` task has finished a batch, `_enroll_standing` calls `enroll_new_leads` for that batch's strategy, in its own session, after the stage has returned. An exception there is logged and never fails or retries the stage.

## "For a month"

Switching auto-enrol on sets `auto_enroll_ends_at` to now plus `auto_enroll_days`, 30 when the field is omitted. From that instant `enroll_new_leads` returns `auto_enroll_ended` and enrols nobody. It does not change `Sequence.status`, so:

- a lead enrolled on day 29 keeps an `active` enrolment and its later steps are sent on their normal schedule, after day 30;
- `campaign_ends_at` and the hourly `end_expired_campaigns` sweep are untouched and independent. A campaign duration, if one is set, still completes the whole sequence and stops its sends.

To change the end date, `PATCH /sequences/{id}` with `auto_enroll_days` and the confirmation again. The period is counted from the moment of that call, not from the first switch-on. `auto_enroll_days` without the confirmation is 422 `standing_confirmation_required`; on a sequence whose auto-enrol is off it is a plain 422. A row with `auto_enroll` on and no end date (only possible by a hand edit) enrols nobody.

## The confirmation is given once and stored, never skipped

Switching `auto_enroll` on needs `auto_enroll_confirmed: true` and `auto_enroll_text_version` equal to the current `standing_enrollment.VERSION`. Otherwise the answer is 422 `standing_confirmation_required` and nothing changes. The confirmation is written to the sequence row and to `compliance_audit_log` (`standing_enrollment_on`, with the text, the number of days and the end date) and `security_audit_events` (`sequence.auto_enroll_on`) in the same commit. Switching it off is audited too.

The manual launch text is **not** reused. It says "I have read the list of leads", and a standing sequence enrols people nobody has read, so that sentence would be false.

**The text below is new legal wording and has NOT been reviewed by a lawyer.** Version `standing-lawful-basis-2026-12-03-v2`:

> I confirm that I have a lawful basis to contact by email (CAN-SPAM, GDPR, CASL, PDPA as they apply) the people Vectorae finds and verifies for this strategy. That includes people already verified for this strategy who are not yet in any of its sequences, and people found after today. I have not reviewed these people one by one. Until the automatic-enrolment end date recorded with this confirmation and shown on this sequence, Vectorae enrols verified leads of this strategy into this sequence automatically, a limited number at a time and only those it can reach, so not every lead is enrolled and not straight away, and real emails are sent to them from my connected accounts. Switching automatic enrolment off, or reaching its end date, stops new enrolments only: people already enrolled keep receiving the remaining steps of this sequence unless I remove them or pause the campaign.

Each sentence is held to the code by `TestTheConfirmationSaysWhatTheCodeDoes`. The first version promised things the code does not do, and these were removed: "each newly verified lead" (the caps and the reachability filter mean not every lead, and not at once; the backlog is enrolled as well as new leads), "until the sequence ends" (the bound is the end date), "this sequence's channels" (email only) and "switch off at any time" without saying that switching off leaves enrolled people in the sequence.

`enroll_new_leads` enrols only when the stored version equals the current one. When the text changes, bump `VERSION`: every standing sequence then returns `confirmation_stale` and enrols nobody until a person confirms the new text. A row with the flag set and no stored confirmation returns `confirmation_missing`.

Who may switch it on follows the Autopilot opt-in: the account owner or a workspace manager, signed in. An SDR and a personal API key get 403 `standing_enrollment_forbidden`. Anyone who can edit the sequence may switch it off.

## One audit row per enrolling run

A run that enrolled at least one lead writes one `compliance_audit_log` row (`channel: standing_enrollment`, `decision: standing_enrollment_run`) and one `security_audit_events` row (`sequence.auto_enroll_run`): the sequence, the strategy, who confirmed and when, the confirmation version, the number enrolled and the time. No lead id, name, address or company is in either row. A run that enrolled nobody writes none. The row is committed immediately after the enrolments, in a second transaction (`enroll_leads` commits its own).

## It does not stop silently

Every run writes `auto_enroll_last_run_at`, `auto_enroll_last_reason` and `auto_enroll_last_enrolled` to the sequence, from the service, so every caller gets it.

When a run is refused for any reason except `no_new_leads`, `no_standing_sequence` and `owner_not_found`, the account owner gets an email and a push through the event bus (event `campaign_paused`, the mechanism Autopilot uses for its pause). The owner is resolved from the strategy (`notifications.owner_of_strategy`). They are told **once per distinct reason**: the reason is stored in `auto_enroll_notified_json` and later runs with the same reason send nothing. The stored reasons are cleared by a run that was not refused and by a fresh switch-on, so a stop that comes back after things worked is told again. The notice names the sequence and the reason and no lead. For `launch_refused` the reason includes the gate's own text, so a different refusal text is a different reason.

## Reasons it enrols nothing

`reason` is `None` when leads were enrolled. Otherwise, in the order they are checked:

| `reason` | Meaning | Owner told |
|---|---|---|
| `no_standing_sequence` | No sequence of the strategy has `auto_enroll` on | no |
| `sequence_paused`, `sequence_completed` | The sequence is stopped (the GAP-LV-08 gate) | yes |
| `sequence_pending_approval` | An SDR's launch of it is waiting for a manager | yes |
| `campaign_ended` | `campaign_ends_at` has passed and the sweep has not marked it yet | yes |
| `confirmation_missing`, `confirmation_stale` | No stored confirmation, or one for an older text | yes |
| `auto_enroll_ended` | `auto_enroll_ends_at` has passed (or is missing) | yes |
| `channel_not_email` | A non-email step was added after switch-on | yes |
| `autopilot_on` | Autopilot is enabled for the strategy | yes |
| `campaign_paused` | `Strategy.campaign_state` is not `active` | yes |
| `owner_not_found` | The strategy's owning account could not be resolved | no (nobody to tell) |
| `launch_refused: <text>` | `autopilot.launch_gate` refused. `<text>` is the whole refusal a person pressing Launch would read (phone not verified, strategy not verified, deliverability preflight, plan, pre-send review); it is also returned alone as `detail` | yes |
| `no_new_leads` | Every verified lead is already in a sequence, or none is reachable | no |

None of these raises.

## Refusals at switch-on

| Code | Status | When |
|---|---|---|
| `standing_confirmation_required` | 422 | Confirmation missing or for an old text |
| `standing_sequence_unavailable` | 409 | A win-back (`audience: customers`) sequence, or one that is paused or completed |
| `standing_email_only` | 409 | The sequence's channel, or any step's, is not email |
| `standing_autopilot_on` | 409 | The strategy's `autopilot_launches.enabled` is true. The message says to turn Autopilot off first |
| `standing_sequence_exists` | 409 | The strategy already has a standing email sequence |
| `standing_enrollment_forbidden` | 403 | An SDR or an API key |

On creation, a refusal creates nothing.

## Two runs at once

A second standing run for the same strategy waits on the strategy row lock, then finds the first run's leads already enrolled. If two runs still pick the same lead (SQLite ignores the lock; a rollback inside the launch gate releases it), the unique constraint on `(sequence_id, lead_id)` refuses the second insert. That `IntegrityError` is caught: each lead of the segment is then tried alone, the raced one is counted in `already_enrolled`, and the rest are enrolled.

## Tenancy

Every query in the service is scoped by `strategy.id`. The routes resolve the strategy or sequence through `_owned_strategy` / `_owned_sequence`, so another account's id answers 404. The worker takes the strategy from the batch being finalized. Notifications and audit rows go to the owner resolved from that strategy.

## What this does not do

- **It does not enrol every lead, or enrol at once.** The caps hold leads back for a later run, and a lead with no email address, a suppressed or excluded lead, and one known to have left its company are never enrolled.
- **It does not run on a timer.** Enrolment happens when a lead batch finalizes (or another caller invokes the service). Leads the caps hold back wait for the next run. With the default 50 per run and one daily sourcing batch, a 1,000-lead backlog takes about twenty days, and the 30-day end date can pass before a large backlog is finished. A periodic sweep would close this and is not built.
- **It does not see a lead that becomes `verified` outside a batch** (a person moving a `flagged` lead to `verified` on the board) until the next run.
- **It does not enrol anything at the moment it is switched on.** The backlog is picked up by the next run.
- **It does not remove anyone when it is switched off or reaches its end date.** People already enrolled keep receiving their remaining steps. To stop them, remove the leads, pause the campaign, or let a campaign duration complete the sequence.
- **It does not enrol `flagged` leads**, including dataset leads that Autopilot will take when flagged. Only `verified` is enrollable (`sequence_engine.ENROLLABLE_STATUSES`).
- **It does not support LinkedIn, WhatsApp or phone steps.** Autopilot checks a WhatsApp opt-in before assigning a lead to that channel; this path has no such check, so those channels are refused outright.
- **It does not bypass or change any send-time check** (R-L1). Suppression, exclusions, consent, unsubscribe, the copy guards and daily send approval all apply to each message as before. It does not require daily send approval to be on, where Autopilot does; its text makes no promise about approval.
- **It does not stop Autopilot from being switched on afterwards.** The Autopilot opt-in does not look for a standing sequence. If that happens, standing runs return `autopilot_on`, enrol nobody and tell the owner.
- **It does not stop a person from manually launching a different sequence for the same leads.** `POST /sequences/{id}/enroll` on another sequence of the strategy can enrol a lead that is already in the standing one. That is how manual launch behaved before this feature and it is unchanged.
- **It does not hold the per-employer cap across runs.** Three per employer applies to each run, as it does for Autopilot, so a fourth colleague can be enrolled by a later run.
- **It does not stop two concurrent requests from each switching a sequence on.** The one-per-strategy rule is checked in the service, not by a database constraint. If it happened, both are served from one paced segment, the older first.
- **It does not write the run's audit row in the same transaction as the enrolments.** A crash between the two commits leaves enrolments with no run row; the switch-on confirmation row and the enrolments themselves remain.
- **It does not notify by a dedicated event.** The push uses the existing `campaign_paused` event, so a user who muted that event gets the email only.
- **It has no connector (MCP) tool and no web UI yet.** Nothing in the web app shows the confirmation text, the end date or the last run; the API returns them.
- **It does not extend or restart itself** after the end date; a person switches it on again with a new confirmation. It gives a sequence no manual pause (GAP-LV-15 is unchanged).
