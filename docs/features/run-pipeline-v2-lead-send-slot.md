# A proposed send time for every lead, with the reason

Phase P11 of `docs/program/run-pipeline-v2/STEPS.yaml`.

The owner's words: *"then a AI set a scheduled time for every lead then every
lead sent on that time"*.

This change builds **one module that proposes** — `app/services/lead_send_slot.py`.
Since 2026-12-13 the scheduler calls it, behind `lead_send_slot_model_enabled`,
which is **off**: with it off no slot code runs. See "Wiring" below.

## What was already true

- An AI already chooses the send-time **windows**, once per strategy:
  `app/services/send_time.py:461 (ensure_plan)`.
- The instant for each lead is then placed **deterministically** inside those
  windows, in the lead's own time zone: `app/services/send_time.py:844 (place)`,
  called from `app/services/sequence_engine.py:521 (_schedule_step_message)`.
- A cold opener is held for a better slot for at most
  `send_time_first_touch_max_delay_hours`:
  `app/services/send_time.py:831 (first_touch_horizon)`.

So "an AI sets a time for every lead" was half true: an AI set the windows and
arithmetic set the time. This module adds the per-lead model call as an
**option**, and records which of the two decided.

## What the module returns

`app/services/lead_send_slot.py:379 (propose)` returns one
`app/services/lead_send_slot.py:119 (Slot)` per lead and step:

| Field | Meaning |
|---|---|
| `when` | the proposed send time (UTC) |
| `basis` | `"baseline"`, `"model_within_limits"` or `"fallback"` |
| `reason` | one or two sentences saying why |
| `baseline` | what the scheduler itself would have chosen |
| `timezone`, `timezone_source` | the lead's zone and where it came from (`app/services/lead_timezone.py:415 (resolve)`) |
| `proposed` | the instant the model asked for, used or not |
| `rejected` | why the model's answer was not used |

`app/services/lead_send_slot.py:444 (propose_many)` does the same for a list
of leads and puts at most `MAX_MODEL_CALLS` (50) of them to the model.

### `"baseline"`

`app/services/lead_send_slot.py:172 (baseline)` **calls** the scheduler's
placement: `send_time.place` with the cold-opener horizon on step 1, then
`send_windows.next_smart_slot` unless the account set its own window — the same
two calls, same order, same arguments as `_schedule_step_message`. No placement
rule is written a second time. A test enrols a lead through the real engine and
asserts the proposal equals the row's `scheduled_at`.

The basis is `"baseline"` when the model was not asked: the caller did not ask,
the flag reads False, or `best_time_scheduling_enabled` is off (which means
"the previous scheduling, exactly", so the model is not consulted).

### `"model_within_limits"`

One model call per lead, through `app/services/anthropic_client.py:359 (complete_json)`
only, metered under the existing `send_time` purpose so the account's daily
model-spend cap applies (`app/services/usage_meter.py:69 (ACCOUNT_CAPPED_PURPOSES)`).
The answer is a local date and time in the lead's zone. It is used only when
`app/services/lead_send_slot.py:256 (refusal)` finds nothing wrong:

| Limit | Whose rule it is |
|---|---|
| not before the earliest time | the scheduler never places earlier than it |
| not after the later of the baseline and earliest + the horizon | `send_time.first_touch_horizon` for step 1, `send_time_max_delay_hours` for later steps |
| inside the permitted sending hours, in the lead's own zone | `app/services/sequence_engine.py:170 (in_send_window)` over `app/services/send_time.py:778 (resolved_window)` |
| inside the account's own sending window, when one is set | `app/services/send_time.py:326 (override_windows)` |
| a move to another UTC day must fit the owner's mailboxes | `app/services/lead_send_slot.py:205 (mailbox_room)`, from `app/services/custom_smtp_service.py:243 (warmup_limit)` and `app/services/custom_smtp_service.py:268 (sends_today)` |

An answer outside a limit is **discarded, not moved to the edge**. "Clamped"
in the phase plan means the limits win; this module never invents a time the
model did not give and the scheduler did not choose.

### `"fallback"`

The model was asked and its answer was not used: it raised, it returned
something that is not `YYYY-MM-DDTHH:MM` (an offset, seconds, a date that does
not exist, a local time skipped by a clock change), or the time was outside a
limit. `when` is the baseline and `reason` says which of these happened. The
provider's error text is never copied into the reason.

## What reaches the model

`app/services/lead_send_slot.py:317 (build_prompt)`: the lead's role, company,
industry and location, each through `app/services/prompt_safety.py:57 (inline)`
(R-L5), the lead's zone, the channel and step, the allowed span and the current
choice. **No name, email address or phone number.** The model's own reason is
cut to 300 characters and withheld when it carries a link or reads as an
instruction (`app/services/prompt_safety.py:84 (guidance_problem)`).

## "Every lead sent on that time" — this does not make that true

A proposed time, and equally a `scheduled_at`, is when a message becomes
**due**. It is not when it is transmitted. Between the two, in
`app/workers/outreach_tasks.py`, each of these can move or stop the message,
and this change touches none of them (R-L1):

| Gate | What it does |
|---|---|
| `_stagger_window_seconds` (first-touch stagger in the dispatch sweep) | spaces first emails per account; one past the window waits for the next sweep (M-102) |
| `campaign_paused`, a stopped sequence | the message stays queued |
| `first_touch_guard` | a second opener to the same person is cancelled or deferred |
| the sending hours, `deferred_window` | re-checked at send time in the lead's zone; outside → next window |
| `override_hold`, `deferred_override_window` | the account's own window is hard at send time too |
| `daily_send_approval.send_hold` | no approval for today → held |
| mailbox caps, `deferred_cap` | every mailbox at its cap → tomorrow's window |
| `deferred_sender_auth` | the mailbox's domain fails authentication → deferred |
| `generated_copy_guard.check` | a refusal stored as a body fails the message |
| `check_attachment`, `check_research`, `check_signoff`, `check_placeholder` | four copy guards that **hold** the message and move `scheduled_at` |
| `send_review.gate`, `held_for_review` | the review queue (on by default, VIP titles on) holds it for a person |

Making "sent on that time" literally true would mean weakening these. That is
a compliance decision for the owner, not something this module does.

## Wiring (done 2026-12-13, off by default)

- **Flag.** `lead_send_slot_model_enabled`, default **False**
  (`app/services/lead_send_slot.py` (FLAG), `app/services/system_settings.py`
  (DEFAULTS)). Off = one settings read per scheduled step and the stored row
  is the scheduler's own, column for column
  (`tests/test_run_pipeline_v2_send_slot.py`).
- **Call site.** One: `app/services/sequence_engine.py` (_apply_model_slot),
  called by `_schedule_step_message` AFTER the message row is committed. It
  calls `propose(..., use_model=True)` with the step's pre-placement time as
  the floor, and writes `scheduled_at` only when the answer came back
  `"model_within_limits"` and the message is still SCHEDULED. Any other basis,
  or any failure, leaves the time the scheduler stored. It is after the commit
  because the model call is metered and the meter commits the session: asked
  earlier it would commit an enrollment with no message.
- **Best-time scheduling must be on** (`best_time_scheduling_enabled`, the
  production default) or `propose` returns the baseline without a model call.
- **No gate changed (R-L1).** Only when a message is due moves; every
  send-time check listed above still runs on it.
- **Not done.** `send_time.reslot` does not consult the slot, so a reslot can
  replace a model's time with the scheduler's. The basis and reason are still
  not stored (that needs a column on `messages` and a migration).

## Limits of this change

- Wired behind a switch that is off, so no message's time changes today.
- With the switch on, enrolling N leads makes N model calls in sequence inside
  the enrolling request or task, and each later step makes one inside the
  send task that schedules it. `propose_many`'s cap of 50 is not used by the
  scheduler.
- One model call per lead per step. `propose_many` caps a run at 50; the
  account's daily spend cap is the other bound.
- A move to another day is refused whenever capacity cannot be shown — always,
  for an account that sends from Gmail or Microsoft 365 and has no custom SMTP
  mailbox. The model can still move a time within the baseline's day.
- `mailbox_room` is an estimate: it counts the owner's queued email for that
  UTC day against today's warm-up limits. It is not the send-time cap
  (`custom_smtp_service.pick_account`), which still decides.
- The model's metering scope commits the session when it records usage, as
  `ensure_plan`'s does. A caller must not hold unflushed work it is not ready
  to commit.
- Under an account's own window the latest allowed time is the baseline
  itself, so the model can only pick an earlier slot inside that window.
- The prompt's quality is unmeasured: there is no golden case and no live
  eval (GAP-EVAL-01).
- P11.2 (the basis stored on every message, and which guard moved a held one)
  is not built: it needs the column above and an edit to the scheduler.

## Tests

`tests/test_lead_send_slot.py`, offline, every instant pinned, the model
reached only through the `fake_claude` fixture.
