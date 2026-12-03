# Standing sequence: verified leads enrol themselves, for a month

**Routes** `POST /strategies/{id}/sequences` (`auto_enroll`, `auto_enroll_days` + confirmation), `PATCH /sequences/{id}` (switch on / off, change the end date), `GET /launch/standing-lawful-basis` (the text) · **Service** `app/services/standing_enrollment.py` (`has_standing_sequence`, `enroll_new_leads`, `sweep`, `set_auto_enroll`, `check_switch_on`) · **Workers** `app/workers/lead_tasks.py` (`_enroll_standing`, called by the `leadpilot.leads.finalize` task), `app/workers/sequence_tasks.py` (`standing_enrollment_sweep`, beat entry `standing-enrollment-sweep`, hourly) · **Web** `frontend/src/components/campaigns/AutoEnroll.tsx`, `frontend/src/components/campaigns/CreateSequenceModal.tsx`, `frontend/src/app/(app)/campaigns/page.tsx` · **Migration** `0120_sequence_auto_enroll` · **Tests** `tests/test_standing_enrollment.py`, `tests/test_standing_sweep.py` · **Rules** R-C4, R-C5, R-C6, R-C7, R-L1, R-L4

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
| F | It runs unattended. An hourly sweep enrols into every standing sequence that is switched on and inside its auto-enrol period, so enrolment does not wait for a lead batch to finalize or for someone to press Run Pipeline. Decided by the project manager on 2026-12-03. Changing the interval is one line in the beat schedule; removing the entry returns the feature to batch-and-button only. | `sweep`, `standing_enrollment_sweep`, beat entry `standing-enrollment-sweep` |

## What shipped

Columns on `sequences` (migration `0120_sequence_auto_enroll`, all additive):

| Column | Meaning |
|---|---|
| `auto_enroll` (boolean, NOT NULL, default false, indexed as `ix_sequences_auto_enroll`) | The switch. The index serves the sweep's one discovery query |
| `auto_enroll_confirmed_by_user_id`, `auto_enroll_confirmed_at`, `auto_enroll_text_version`, `auto_enroll_confirmed_text` | The confirmation given at switch-on: who, when, the version and the exact text (the shape of `autopilot_launches`) |
| `auto_enroll_ends_at` | After this instant nobody new is enrolled |
| `auto_enroll_last_run_at`, `auto_enroll_last_reason`, `auto_enroll_last_enrolled` | The last run's outcome. `last_reason` is null when that run enrolled someone |
| `auto_enroll_last_held_back` | Eligible leads the pacing caps left for the next run ("N more waiting"). Null when the last run was refused before pacing |
| `auto_enroll_notified_json` | `{"<notice key>": "<iso time>"}`: what the owner has been told. The key is the reason code, or `launch_refused:<category>`; never free text |

`SequenceOut` returns `auto_enroll`, `auto_enroll_confirmed_at`, `auto_enroll_text_version`, `auto_enroll_ends_at` and the four `auto_enroll_last_*` fields (`run_at`, `reason`, `enrolled`, `held_back`).

`standing_enrollment.enroll_new_leads(db, strategy, *, now=None)` returns `{"sequence_id", "enrolled", "held_back", "reason", "already_enrolled", "detail"}`. A run:

1. Returns `no_standing_sequence` at once if the strategy has no sequence with `auto_enroll` on. Nothing is locked for that.
2. Takes the strategy's **run lock** (see "Two runs at once"). If another run holds it, this run does not wait: it returns `reason: run_in_progress` with `enrolled: 0`, having read and written nothing else. Nothing is stored on the sequence and nobody is told.
3. With the lock held, reloads the strategy and its standing sequences from the database and checks every refusal in the table below. A refused run enrols nobody.
4. Reads the strategy's `verified` leads that are in **no** sequence of that strategy, whenever they were verified. Imported customers (`source = customer_import`) are never candidates.
5. Drops the ones enrolment would skip anyway: no email address, suppressed, on an exclusion list, known to have left the company.
6. Applies `outreach_segment.select_for` (50 per run and 3 per employer by default). Leads beyond the caps are counted in `held_back`; they are not marked and a later run reaches them.
7. Commits a "run started" audit row (see "Two audit rows per run").
8. Enrols the segment through `sequence_engine.enroll_leads(lead_ids=...)`, which re-checks suppression and exclusions and schedules step 1.
9. Counts what this run wrote (see "What a run reports"), moves a `draft` standing sequence to `active` if it wrote at least one enrolment (as a manual launch does), commits the "run finished" audit row, stores the outcome on the sequence, and tells the owner if it was refused.
10. Releases the lock, also when the run raised.

Three callers:

- **The finalize hook.** When the `leadpilot.leads.finalize` task has finished a batch, `_enroll_standing` calls `enroll_new_leads` for that batch's strategy, in its own session, after the stage has returned, and only if the batch's stage is `FINALIZED`. An exception there is logged and never fails or retries the stage.
- **Run Pipeline** (`app/services/pipeline_run.py`).
- **The hourly sweep**, below.

## The hourly sweep (decision F)

`standing_enrollment.sweep(db, *, now=None)` finds, in one query over the `auto_enroll` index, the strategies that have a sequence with `auto_enroll` on and either `auto_enroll_ends_at` later than now, or an end date that has passed while `auto_enroll_last_reason` is not yet `auto_enroll_ended`, and calls `enroll_new_leads` for each. It returns `{"strategies", "enrolled", "held_back", "in_progress", "failed"}`: strategies visited, leads enrolled and held back in total, runs that found another run in progress, and strategies whose run raised.

- A strategy whose run raises is logged (its id and the exception's class, nothing else) and counted in `failed`; the others still run.
- A strategy that cannot enrol right now (paused campaign, stale confirmation, Autopilot on) **is** visited: the run refuses it, which is what stores the reason on the sequence and tells the owner once.
- A sequence past its end date is visited until its stored outcome is `auto_enroll_ended`, normally once: that run enrols nobody, stores the outcome and tells the owner. After that it is not visited. One that is refused for an earlier reason at that moment (paused, stale confirmation) keeps being visited, as a sequence inside its period is, and is told once per reason. A new end date makes it current again.
- A sequence with no end date is **not** visited.
- The discovery query spans every account, like the campaign-duration sweep. It yields strategy ids only; each run is scoped to its own strategy.

The Celery task `app.workers.sequence_tasks.standing_enrollment_sweep` runs it from beat entry `standing-enrollment-sweep`, once an hour in the same slot as `end-expired-campaigns`, on the `default` queue. The task is not retried: the next hourly run picks up whatever one run missed.

With the default 50 per run, the sweep enrols up to 1,200 leads a day per strategy.

## What a run reports

`sequence_engine.enroll_leads` is **not** one transaction. `_schedule_step_message` commits after every lead. So when one lead of the segment has been enrolled by someone else in the meantime, the unique constraint on `(sequence_id, lead_id)` raises on that lead **after** the leads before it were committed and their emails scheduled, and `enroll_leads`' return value is lost with the exception.

`enrolled` is therefore never taken from a return value or an exception. While `enroll_leads` runs, the run collects the enrolment rows its own session writes for the sequence. Afterwards it reads those rows back from the database, so a row that was rolled back is not counted, and counts their step-1 messages. That one number drives `enrolled`, the `draft` to `active` move, `auto_enroll_last_enrolled` and the audit rows.

After a unique-constraint error each lead of the segment is tried alone, so one raced lead does not cost the leads behind it. `already_enrolled` is the number of segment leads that are in a sequence of the strategy and were not written by this run.

If `enroll_leads` raises anything else, the run is finished and stored first (the finished audit row carries the exception's class name, never its text) and the exception is then re-raised to the caller. If nobody was enrolled the stored reason is `run_error`.

## "For a month"

Switching auto-enrol on sets `auto_enroll_ends_at` to now plus `auto_enroll_days`, 30 when the field is omitted. From that instant `enroll_new_leads` returns `auto_enroll_ended` and enrols nobody. It does not change `Sequence.status`, so:

- a lead enrolled on day 29 keeps an `active` enrolment and its later steps are sent on their normal schedule, after day 30;
- `campaign_ends_at` and the hourly `end_expired_campaigns` sweep are untouched and independent. A campaign duration, if one is set, still completes the whole sequence and stops its sends.

To change the end date, `PATCH /sequences/{id}` with `auto_enroll_days` and the confirmation again. The period is counted from the moment of that call, not from the first switch-on. `auto_enroll_days` without the confirmation is 422 `standing_confirmation_required`; on a sequence whose auto-enrol is off, and on creation without `auto_enroll: true`, it is 422 `standing_duration_invalid` with the message "auto_enroll_days needs auto_enroll: true". A row with `auto_enroll` on and no end date (only possible by a hand edit) enrols nobody.

## The confirmation is given once and stored, never skipped

Switching `auto_enroll` on needs `auto_enroll_confirmed: true` and `auto_enroll_text_version` equal to the current `standing_enrollment.VERSION`. Otherwise the answer is 422 `standing_confirmation_required` and nothing changes. The confirmation is written to the sequence row and to `compliance_audit_log` (`standing_enrollment_on`, with the text, the number of days and the end date) and `security_audit_events` (`sequence.auto_enroll_on`) in the same commit. Switching it off is audited too.

The manual launch text is **not** reused. It says "I have read the list of leads", and a standing sequence enrols people nobody has read, so that sentence would be false.

**The text below is new legal wording and has NOT been reviewed by a lawyer.** Version `standing-lawful-basis-2026-12-03-v2`:

> I confirm that I have a lawful basis to contact by email (CAN-SPAM, GDPR, CASL, PDPA as they apply) the people Vectorae finds and verifies for this strategy. That includes people already verified for this strategy who are not yet in any of its sequences, and people found after today. I have not reviewed these people one by one. Until the automatic-enrolment end date recorded with this confirmation and shown on this sequence, Vectorae enrols verified leads of this strategy into this sequence automatically, a limited number at a time and only those it can reach, so not every lead is enrolled and not straight away, and real emails are sent to them from my connected accounts. Switching automatic enrolment off, or reaching its end date, stops new enrolments only: people already enrolled keep receiving the remaining steps of this sequence unless I remove them or pause the campaign.

Each sentence is held to the code by `TestTheConfirmationSaysWhatTheCodeDoes`. The first version promised things the code does not do, and these were removed: "each newly verified lead" (the caps and the reachability filter mean not every lead, and not at once; the backlog is enrolled as well as new leads), "until the sequence ends" (the bound is the end date), "this sequence's channels" (email only) and "switch off at any time" without saying that switching off leaves enrolled people in the sequence.

`enroll_new_leads` enrols only when the stored version equals the current one. When the text changes, bump `VERSION`: every standing sequence then returns `confirmation_stale` and enrols nobody until a person confirms the new text. A row with the flag set and no stored confirmation returns `confirmation_missing`.

Who may switch it on follows the Autopilot opt-in: the account owner or a workspace manager, signed in. An SDR and a personal API key get 403 `standing_enrollment_forbidden`. Anyone who can edit the sequence may switch it off.

## Two audit rows per run

`compliance_audit_log` is append-only, so a run is recorded as two rows linked by `checks_json.run_id` (a UUID made for the run), both with `channel: standing_enrollment`:

| `decision` | Committed | `checks_json` |
|---|---|---|
| `standing_run_started` | **Before** the first enrolment | `run_id`, the sequence, the strategy, who confirmed and when, the confirmation version, `attempted` (the size of the segment about to be enrolled), the time |
| `standing_run_finished` | After the last enrolment | the same, plus `enrolled` and `messages_scheduled` (what this run wrote), `already_enrolled`, and `error` (an exception class name, or null) |

One `security_audit_events` row (`sequence.auto_enroll_run`, with the version and the number enrolled) is written with the finished row.

A started row with no finished row is a run that died in between: emails may have been scheduled, and the started row says under which confirmation and for how many leads. A run that attempts nobody (refused, or no reachable lead) writes neither row. A run that attempts leads and enrols none still writes both, with `enrolled: 0`. No lead id, name, address or company is in any of these rows.

The names are `standing_run_*`, not `standing_enrollment_run_*`: `compliance_audit_log.decision` is 30 characters wide and the longer names do not fit on PostgreSQL.

## It does not stop silently

Every run writes `auto_enroll_last_run_at`, `auto_enroll_last_reason` and `auto_enroll_last_enrolled` to the sequence, from the service, so every caller gets it.

When a run is refused for any reason except `no_new_leads`, `no_standing_sequence`, `owner_not_found`, `run_in_progress` and `run_error`, the account owner gets an email and a push through the event bus (event `campaign_paused`, the mechanism Autopilot uses for its pause). The owner is resolved from the strategy (`notifications.owner_of_strategy`). A suspended owner, or one with no address, gets the push only.

They are told **once per distinct stop**. What has been told is stored in `auto_enroll_notified_json`, and it is stored only **after a delivery succeeded**: the email was accepted by the provider, or the push was queued. If the email fails, that is logged and the push still counts. If both fail, nothing is stored and the next run tries again. The stored keys are cleared by a run that was not refused and by a fresh switch-on, so a stop that comes back after things worked is told again.

The notice is a **fixed sentence per stop** and names the sequence. It never contains a lead, and it never contains the launch gate's own words: that text is free-form and can quote a pause reason a user typed. A `launch_refused` stop is told under one of three categories, each with its own sentence and its own key:

| Key | When |
|---|---|
| `launch_refused:phone_not_verified` | The gate's "Verify your phone number" refusal |
| `launch_refused:review_blocked` | The gate's "The pre-send review blocked" refusal |
| `launch_refused:other` | Anything else the gate says. The notice says to open the sequence to read the reason |

The gate's full text is kept where the owner can read it signed in: `auto_enroll_last_reason` on the sequence and `detail` in the service's result.

## Reasons it enrols nothing

`reason` is `None` when leads were enrolled. Otherwise, in the order they are checked:

| `reason` | Meaning | Owner told |
|---|---|---|
| `no_standing_sequence` | No sequence of the strategy has `auto_enroll` on | no |
| `run_in_progress` | Another run for the same strategy holds the run lock. Nothing was read or stored | no |
| `sequence_paused`, `sequence_completed` | The sequence is stopped (the GAP-LV-08 gate) | yes |
| `sequence_pending_approval` | An SDR's launch of it is waiting for a manager | yes |
| `campaign_ended` | `campaign_ends_at` has passed and the sweep has not marked it yet | yes |
| `confirmation_missing`, `confirmation_stale` | No stored confirmation, or one for an older text | yes |
| `auto_enroll_ended` | `auto_enroll_ends_at` has passed (or is missing) | yes |
| `channel_not_email` | A non-email step was added after switch-on | yes |
| `autopilot_on` | Autopilot is enabled for the strategy | yes |
| `campaign_paused` | `Strategy.campaign_state` is not `active` | yes |
| `owner_not_found` | The strategy's owning account could not be resolved | no (nobody to tell) |
| `launch_refused: <text>` | `autopilot.launch_gate` refused. `<text>` is the whole refusal a person pressing Launch would read (phone not verified, strategy not verified, deliverability preflight, plan, pre-send review); it is also returned alone as `detail` | yes, with a fixed sentence, never `<text>` |
| `no_new_leads` | Every verified lead is already in a sequence, or none is reachable | no |
| `run_error` | `enroll_leads` raised and nobody was enrolled. The exception is re-raised to the caller | no (logged by the caller) |

None of these raises, except that `run_error` is stored and the original exception is then re-raised.

## Refusals at switch-on

| Code | Status | When |
|---|---|---|
| `standing_confirmation_required` | 422 | Confirmation missing or for an old text |
| `standing_sequence_unavailable` | 409 | A win-back (`audience: customers`) sequence, or one that is paused or completed |
| `standing_email_only` | 409 | The sequence's channel, or any step's, is not email |
| `standing_autopilot_on` | 409 | The strategy's `autopilot_launches.enabled` is true. The message says to turn Autopilot off first |
| `standing_sequence_exists` | 409 | The strategy already has a standing email sequence |
| `standing_enrollment_forbidden` | 403 | An SDR or an API key, on creation and on PATCH |
| `standing_duration_invalid` | 422 | `auto_enroll_days` sent while auto-enrol is off or not being switched on (creation and PATCH), or outside 1 to 365 when the service's own check refuses it. Over HTTP the request model refuses an out-of-range value first, with FastAPI's validation 422 |

On creation, a refusal creates nothing.

## Two runs at once

The finalize hook runs in the worker, Run Pipeline in the API process and the sweep from beat, so two runs for one strategy can overlap.

**One run per strategy at a time.** A run holds a PostgreSQL advisory lock keyed on the strategy (`pg_try_advisory_xact_lock` on the first 8 bytes of `sha256("vectorae.standing_enrollment:<strategy id>")`, read as a signed 64-bit number, so every process computes the same key). The lock is tried, never waited for: the run that does not get it returns `run_in_progress`.

The lock is held on **a connection of its own**, inside a transaction that stays open until the run is over, and is released by closing that connection. It is not held on the session's connection and it is not a session-level lock, for two reasons found in the code and the deploy configuration:

- `SessionLocal` (`app/db/base.py`) is a plain `sessionmaker` over a pooled engine. Every `commit()` returns the connection to the pool, and `enroll_leads` commits once per lead, so the session has no one connection for the length of a run. This is also why the earlier `SELECT ... FOR UPDATE` on the strategy row did not work: it was released by the first lead's commit.
- Production's `DATABASE_URL` is Neon's pooled endpoint (`render.yaml`). Behind a transaction pooler a session-level advisory lock can be taken on one backend and released on another. A transaction-level lock in a transaction that stays open is released by the server when that transaction ends, including when the process or the connection dies, so there is no unlock to miss.

A run therefore uses two pooled connections while it runs. On SQLite (the test suite) the lock is an in-process set with the same behaviour.

**Still possible, and what happens then:**

- **The lock connection is lost mid-run** (a network drop, or the database closing a connection that sat idle in a transaction too long; the limit on the production database is not verified here). The lock is released early and a second run can start. The unique constraint refuses a second enrolment of the same lead into the same sequence, and each run counts only what it wrote.
- **A person manually launches a different sequence for the same leads.** The run lock is taken only by standing runs. `POST /sequences/{id}/enroll` on another sequence of the strategy does not take it, and the unique constraint covers one sequence, not the strategy. A lead can end up in the standing sequence and in the manually launched one. That is how manual launch behaved before this feature and it is not prevented.
- **A person manually enrols into the standing sequence itself while a run is under way.** The unique constraint refuses the second insert; the run counts the lead as `already_enrolled` and carries on with the rest.
- **Autopilot** enrols the same pool, which is why a strategy cannot have both (decision D). Autopilot does not take the run lock; the refusal is the guard.

## Tenancy

Every query in the service is scoped by `strategy.id`. The routes resolve the strategy or sequence through `_owned_strategy` / `_owned_sequence`, so another account's id answers 404. The worker takes the strategy from the batch being finalized. The sweep's discovery query is the one cross-account read: it returns strategy ids only, and each run then works on its own strategy (`tests/test_standing_sweep.py` enrols two accounts and checks each lands only in its own sequence). Notifications and audit rows go to the owner resolved from that strategy.

## The web app

Added after the service, in `frontend/src/components/campaigns/AutoEnroll.tsx` (tests
`frontend/src/tests/standingSequence.test.tsx`, `frontend/src/tests/standingSequenceApi.test.ts`):

- **Creation.** `CreateSequenceModal.tsx` has the switch "Enrol new verified leads automatically"
  (`AUTO_ENROLL_LABEL`), a days field and the confirmation step (`AutoEnrollConfirmation`).
- **An existing sequence.** Each sequence card on the Campaigns page carries `AutoEnrollSwitch`
  (a `PATCH /sequences/{id}`) and `AutoEnrollStatus`.
- **The confirmation text is the server's.** It is fetched from `GET /launch/standing-lawful-basis`
  with `staleTime: 0` (`useStandingLawfulBasis`) and the version served with it is the one sent back;
  no copy of the wording is kept in the client.
- **Who sees a usable switch.** Switching ON is disabled with a hint for a sequence that is not email
  only (`AUTO_ENROLL_EMAIL_HINT`) and for a role known to be below manager
  (`useAutoEnrollForbidden`, `AUTO_ENROLL_ROLE_HINT`). While the role is unknown the control stays
  usable and the server decides (403 `standing_enrollment_forbidden`). Switching off is never
  disabled by either rule.
- **The status line** (`AutoEnrollStatus`, `headline`) shows "Auto-enrol on until <date>", "Auto-enrol
  period ended <date> — nobody new is enrolled", or "Auto-enrol off"; the last run's time with either
  the number enrolled or "enrolled nobody — <reason>" (`autoEnrollReasonText` in
  `frontend/src/lib/api/outreach.ts`); and "N more are waiting for the next run" from
  `auto_enroll_last_held_back`. A reason other than `no_new_leads` (`AUTO_ENROLL_QUIET_REASONS`) is
  shown in the destructive colour.

## What this does not do

- **It does not enrol every lead, or enrol at once.** The caps hold leads back for a later run, and a lead with no email address, a suppressed or excluded lead, and one known to have left its company are never enrolled.
- **It does not enrol faster than the sweep and the caps allow.** Leads the caps hold back wait for the next run, at most an hour later. With the default 50 per run a 1,000-lead backlog takes about twenty hourly runs.
- **It does not see a lead that becomes `verified` outside a batch** (a person moving a `flagged` lead to `verified` on the board) until the next run, at most an hour later.
- **It does not enrol anything at the moment it is switched on.** The backlog is picked up by the next run.
- **The sweep does not retry an end-date notice whose delivery failed.** It visits an expired sequence until `auto_enroll_ended` is stored, and the outcome is stored whether or not the email or push got through. A later batch finalizing, or Run Pipeline, still retries the notice. The end date itself is on the sequence from the moment it is switched on.
- **It does not wait for a run in progress.** A caller that gets `run_in_progress` is not queued; the next hourly sweep covers it.
- **It does not remove anyone when it is switched off or reaches its end date.** People already enrolled keep receiving their remaining steps. To stop them, remove the leads, pause the campaign, or let a campaign duration complete the sequence.
- **It does not enrol `flagged` leads**, including dataset leads that Autopilot will take when flagged. Only `verified` is enrollable (`sequence_engine.ENROLLABLE_STATUSES`).
- **It does not support LinkedIn, WhatsApp or phone steps.** Autopilot checks a WhatsApp opt-in before assigning a lead to that channel; this path has no such check, so those channels are refused outright.
- **It does not bypass or change any send-time check** (R-L1). Suppression, exclusions, consent, unsubscribe, the copy guards and daily send approval all apply to each message as before. It does not require daily send approval to be on, where Autopilot does; its text makes no promise about approval.
- **It does not stop Autopilot from being switched on afterwards.** The Autopilot opt-in does not look for a standing sequence. If that happens, standing runs return `autopilot_on`, enrol nobody and tell the owner.
- **It does not stop a person from manually launching a different sequence for the same leads.** `POST /sequences/{id}/enroll` on another sequence of the strategy can enrol a lead that is already in the standing one, or one a standing run is about to enrol. The run lock and the unique constraint do not cover this (see "Two runs at once"). That is how manual launch behaved before this feature and it is unchanged.
- **It does not hold the per-employer cap across runs.** Three per employer applies to each run, as it does for Autopilot, so a fourth colleague can be enrolled by a later run.
- **It does not stop two concurrent requests from each switching a sequence on.** The one-per-strategy rule is checked in the service, not by a database constraint. If it happened, both are served from one paced segment, the older first.
- **It does not write a run's audit rows in the same transaction as its enrolments.** `enroll_leads` commits per lead, so that is not possible. A run that dies leaves its started row and no finished row; how many of the attempted leads were enrolled is then read from the enrolments themselves.
- **It does not repair a started row left without a finished row.** Nothing sweeps for them.
- **It does not guarantee a notice arrives.** A notice is retried on the next run only when neither the email nor the push could be handed over. A push that is queued and then fails in the worker, with the email also refused, is marked as told.
- **It does not notify by a dedicated event.** The push uses the existing `campaign_paused` event, so a user who muted that event gets the email only.
- **It has no connector (MCP) tool.** No tool under `app/mcp/tools/` reads or writes `auto_enroll` (`grep -rn auto_enroll app/mcp` finds nothing); the two `run_outbound` tools only *run* an existing standing sequence through `pipeline_run.run`. Switching it on or off is the web app or the REST routes.
- **It does not extend or restart itself** after the end date; a person switches it on again with a new confirmation. It gives a sequence no manual pause (GAP-LV-15 is unchanged).
