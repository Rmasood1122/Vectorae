# Automatic dialler

Founder's requirement, 2026-12-14: "build the automatic dialler for 273 dials
per day and give me commands to run in Render worker shell", and the same
day: "monthly calling budget is $50".

**It is OFF by default, it has placed no call, and on a $50 monthly budget it
cannot reach 273 dials a day.** Read sections 4 and 9 before switching it on.

**Code** `app/services/auto_dialler.py` (the sweep, the gates, the budget,
the dry run) · `app/services/call_gate.py` (the one gate list and the one
dial function, shared with "Call now") · `app/workers/call_tasks.py`
(`auto_dialler_sweep`) · `app/workers/celery_app.py` (beat entry
`auto-dialler-sweep`) · `scripts/auto_dialler.py` · `scripts/system_setting.py`
· migration `0137_auto_dial_claims`
**Tests** `tests/test_auto_dialler.py` · `tests/test_auto_dialler_scripts.py`
· `tests/test_auto_dialler_migration.py`
**Builds on** `docs/features/ai-calling.md`, `docs/features/cold-calling-access.md`,
`docs/features/call-only-leads.md`, `docs/features/do-not-call.md`

## 1. What it does

Every beat burst (every 30 minutes by default, three minutes into the burst)
one task makes one pass over every account that owns a strategy. For each
account that passes the account gates it reads that account's callable
leads, ranks them, and dials the best ones, one after another, up to that
sweep's share of the day. Each dial is an ordinary AI call: a script written
for that lead, the AI disclosure forced as its opening line, placed through
`PhoneChannel`, with the result arriving later on the provider's webhook
exactly as for any other call.

It calls a lead **once**. It does not follow up, leave a second voicemail or
call back.

Which leads: `verified` and `contacted` leads and call-only leads
(`flagged`, no email, the `call_only` hold) that have a phone on record, in a
strategy whose campaign is active. A lead that replied, booked, closed, was
disqualified or dropped is not called.

## 2. The design choice: no new send path (R-L1)

The preferred design was to route every dial through the sequence send path
(`send_message_impl`). It is **not possible for the leads that most need a
call**: a call-only lead is `flagged`, `sequence_engine.ENROLLABLE_STATUSES`
is exactly `{verified}`, and every route to `verified` refuses a call-only
lead on purpose (`docs/features/call-only-leads.md`). A dialler built on
sequences could never call one.

So the second design was taken:

1. "Call now"'s gate list was **moved out of the router** into
   `app/services/call_gate.py` (`CHECKS`, `refusal`, `place`). The route is
   now a rate limit, an ownership lookup and one call to `call_gate.place`;
   its statuses and sentences are unchanged. The dialler dials **only**
   through the same `place` (a test reads the dialler's code and fails if it
   names `PhoneChannel`, `prepare_call` or a provider client).
2. The dialler **adds** what the sequence path enforces and "Call now"
   deliberately skips: the lead's local send window, daily send approval for
   the phone channel, the plan check with no exemption, the claim check of
   the script, forbidden phrases, do-not-call, and the campaign, sequence and
   enrollment stop states.
3. The script check a sequence phone step gets was **moved, not copied**:
   `call_gate.verify_script` is called by
   `outreach_tasks._render_phone_outbound` and by `place(automatic=True)`.

"Call now" itself gains nothing and loses nothing: it still skips the send
window, daily approval and the claim check, as before.

## 3. Three switches and a budget

All of these must hold for one dial:

| # | What | Where | Default |
|---|---|---|---|
| 1 | `phone_calling_enabled` | Admin > System Settings | **off** (unchanged) |
| 2 | `auto_dialler_enabled` | Admin > System Settings (new) | **off** |
| 3 | The account's plan carries the phone channel: Scale, or Growth with an administrator's grant (`plans.check_send_channel`) | the account | per plan |
| 4 | `auto_dialler_monthly_budget_usd` above 0 and not used up | Admin > System Settings (new) | **0.0 = no budget, dial nothing** |

Consent is not a switch of the dialler: `phone_require_consent` keeps its
default (**on**) and the dialler dials a lead only when
`phone_calls.consent_ok` passes. Nothing in this change adds a way round it.

While `auto_dialler_enabled` is off the task returns `{"skipped":
"disabled"}` after that one settings read.

## 4. The monthly budget, and the arithmetic

Voice-provider minutes are **not** in `usage_meter`, so nothing else in the
product bounds what calls cost. `auto_dialler_monthly_budget_usd` does, per
**account**, per **calendar month in UTC**.

- **What counts:** every AI call row of the account in the month
  (`calls.user_id`), whoever placed it: "Call now", a sequence phone step, an
  inbound voice-twin call and the dialler all draw on the same money.
- **What a call costs:** stored `duration_seconds` / 60 x
  `voice_cost_per_minute` (default $0.15), and never less than
  `ASSUMED_CALL_MINUTES` (**1.0 minute**). A call with no duration yet (still
  ringing, in progress, or its webhook never came) counts at that assumed
  minute. A call that was never placed (`status = failed`) costs nothing.
- **Fails closed:** a budget of 0 or less is "no budget set" (`no_budget`),
  and a `voice_cost_per_minute` of 0 is refused too (`no_call_rate`): free
  calls would make any budget endless.
- **Cannot overshoot by a call:** the dialler stops for the rest of the
  month when spend + the assumed cost of the next call would pass the budget
  (`budget_spent`).
- **Spread over the month:** what was left when today began is divided by
  the days left in the month, today included. That is today's share; when it
  is used the dialler stops for the day (`budget_share_spent`) and tomorrow
  gets its own. Money a quiet day did not use rolls forward.

**The arithmetic, stated plainly.** At $0.15 a minute, $50 buys about **333
call-minutes a month**. Spread over a 30-day month that is $1.67 a day, about
**11 one-minute calls a day**. The founder's target is 273 dials a day:
273 one-minute calls cost $40.95 **a day**, about $1,230 a month, and at two
minutes a call twice that. **On a $50 monthly budget 273 dials a day is not
reachable; about 11 a day is.** The daily limit of 273 stays the ceiling it
was; the budget is the binding limit.

**It is an estimate, not a cap at the provider.** A call already in progress
can run longer than the assumed minute, up to the provider-side limit of 15
minutes (`voice_providers.MAX_CALL_SECONDS`, $2.25 at the default rate), and
the rate itself is a setting somebody typed. The dialler stops dialling when
its estimate reaches the budget; it cannot hang up a call or refuse a
provider invoice. A hard ceiling has to be set at the voice provider too.

## 5. Every gate, where it is enforced, and its test

`place` = `call_gate.place`, the function "Call now" also uses. "Dialler" =
`app/services/auto_dialler.py`. Tests are in `tests/test_auto_dialler.py`
unless a file is named. Each test names the refusal it expects, and each gate
was removed in turn to see its test fail (section 10).

### Account gates (`ACCOUNT_GATES`; the sweep reads no lead when one refuses)

| Gate | Refusal | Enforced in | Test |
|---|---|---|---|
| Dialler switch | `{"skipped": "disabled"}` / `dialler_off` | dialler (`sweep`, `_gate_dialler_on`) | `test_off_by_default_costs_one_settings_read` |
| Calling switch | `calling_off` | dialler + `place` | `test_calling_switch_off_dials_nothing` |
| Account suspended | `account_suspended` | dialler | `test_a_suspended_account_dials_nothing` |
| Plan entitlement, no exemptions | `plan_not_entitled` | dialler + `place` | `test_a_plan_without_calling_dials_nothing`, `test_a_growth_account_an_admin_allowed_dials` |
| Calls paused after a disclosure incident | `calls_paused` | dialler + `place` | `test_calls_paused_after_a_disclosure_incident` |
| Voice provider configured | `no_provider` | dialler + `place` | `test_no_provider_configured` |
| A budget is set | `no_budget` | dialler | `test_no_budget_dials_nothing_and_says_so` |
| A call rate is set | `no_call_rate` | dialler | `test_a_zero_rate_fails_closed` |
| Month's budget | `budget_spent` | dialler | `test_it_cannot_overshoot_by_a_call`, `test_a_budget_that_buys_n_calls_dials_at_most_n` |
| Today's share of the budget | `budget_share_spent` | dialler | `test_todays_share_spent_stops_the_day_not_the_month` |
| Daily call limit (273), shared counter | `daily_limit_reached` | dialler + `place` (`reserve_call_slot`) | `test_daily_limit_reached`, `test_the_273_is_shared_with_call_now_and_sequence_calls` |
| Daily send approval, phone channel | `awaiting_send_approval`, `send_approval_declined`, `channel_not_approved`; a lookup error is `send_approval_unavailable` | dialler (`daily_send_approval.channel_hold`) | `test_daily_send_approval_holds_the_phone_channel`, `test_an_approval_lookup_error_fails_closed` |

### Lead gates (`LEAD_GATES`, in this order; a check that cannot be read is `gate_error`)

| Gate | Refusal | Enforced in | Test |
|---|---|---|---|
| Dropped lead | `lead_dropped` | dialler | `test_dropped_lead` |
| Closed won / lost / disqualified | `lead_closed` | dialler | `test_closed_or_disqualified_lead` |
| Any other status the dialler does not call | `lead_status_not_diallable` | dialler | `test_a_status_the_dialler_does_not_call`, `test_a_flagged_lead_held_for_another_reason_is_not_dialled` |
| Campaign not active | `campaign_paused` | dialler | `test_paused_campaign` |
| Any earlier call to this lead | `already_called` | dialler | `test_already_called` |
| A phone step of a sequence owns this lead | `in_phone_sequence` | dialler | `test_a_lead_with_a_phone_step_in_a_sequence_is_left_to_it` |
| Already taken by the dialler | `already_claimed` | dialler + the unique `lead_id` | `test_a_worker_killed_mid_dial_does_not_redial`, `test_the_database_refuses_a_second_claim_on_one_lead` |
| "Do not call me" | `do_not_call` | dialler | `test_do_not_call` |
| Stopped or paused enrollment; paused or completed sequence | `enrollment_stopped`, `enrollment_paused`, `sequence_stopped` | dialler | `test_a_stopped_enrollment`, `test_a_paused_enrollment`, `test_a_stopped_sequence` |
| Role data too old (Champion Tracker, when on) | `stale_role` | dialler | none of its own (flag off by default; see section 9) |
| Imported customer | `customer_no_calls` | `call_gate.CHECKS` (dialler + `place`) | `test_an_imported_customer_is_never_called` |
| No dialable number | `no_number` | `call_gate.CHECKS` | `test_no_dialable_number` |
| Suppression list | `suppressed` | `call_gate.CHECKS`, and again in `PhoneChannel._guard` | `test_suppressed`, `test_the_suppression_check_at_the_adapter_still_runs` |
| Account's exclusion list | `excluded` | `call_gate.CHECKS` | `test_the_accounts_exclusion_list` |
| Person left the company | `left_company` | `call_gate.CHECKS` | `test_a_person_who_left_the_company` |
| Opt-out on an earlier record | `opted_out_earlier` | `call_gate.CHECKS` | `test_an_opt_out_on_an_earlier_record` |
| **Consent** (`phone_calls.consent_ok`) | `no_consent` | `call_gate.CHECKS` | `test_no_consent`, `test_consent_is_asked_of_phone_calls_consent_ok` |
| Lead's local send window (compliance rules for the phone channel; weekdays 9-17 by default) | `outside_window`, `no_send_window` | dialler | `test_outside_the_leads_send_window`, `test_no_permitted_window_under_the_compliance_rules` |
| The account's own sending window, when set | `outside_owner_window` | dialler | none of its own (see section 9) |

### At the dial (`place(automatic=True)`)

| Gate | What happens | Test |
|---|---|---|
| Every check above, again | `CallRefused`; the claim is given back whole | `test_every_shared_gate_is_in_the_one_list` |
| Brief asks the AI to hide it is an AI | `ai_concealment` (the dialler's brief is a fixed sentence) | `tests/test_voice_twin_guards.py` (route) |
| AI disclosure opens the call | forced by `prepare_call`, `verify_script` and `PhoneChannel` | `test_all_three_on_with_a_budget_dials` |
| Claim check of the script | unsupported talking points dropped before the dial | `test_the_script_is_claim_verified_before_the_dial` |
| Forbidden phrases | not dialled; claim released | `test_a_forbidden_phrase_is_never_spoken` |
| Suppression at the adapter | `ComplianceError`, not dialled | `test_the_suppression_check_at_the_adapter_still_runs` |

One list, two callers: `test_call_now_has_no_gate_list_of_its_own`,
`test_the_dialler_dials_only_through_the_shared_function`,
`test_the_sequence_path_and_the_dialler_share_the_script_check`,
`test_the_shared_gate_keeps_call_nows_answers`.

## 6. One lead, one dial

Table `auto_dial_claims` (migration `0137_auto_dial_claims`): one row per
lead, `lead_id` unique. No phone, name or address.

- The claim is **committed before** the provider is asked, so a worker killed
  mid-sweep leaves a `claimed` row and that lead is not dialled again
  (MEMORY M-110). The price is the other failure: a lead whose worker died
  before the dial is never called by the dialler. It shows in the dry run as
  `already_claimed`.
- Two sweeps at once (two beats overlap during a deploy, MEMORY M-37) cannot
  both take one lead: the second insert is refused by the unique constraint.
- **Definite failure** (the script could not be written, a forbidden phrase,
  the provider answered with an error, the connection never opened): the
  claim is `released`, the day's call slot is given back, and the lead may be
  dialled once more. `MAX_ATTEMPTS` is 2 dials in all.
- **Unknown outcome** (the request went out and no answer came back: a read
  timeout, a dropped connection): the claim becomes `unknown` and is **never**
  retried, and the call slot is **kept**, because the call may be ringing
  (MEMORY M-71's rule). `PhoneChannel.send` now reports this as
  `raw["outcome_unknown"]`.
- A lead with any call row that was or may have been placed is refused
  whoever placed it. A row marked `failed` was never placed and does not
  count.

## 7. Pacing

Per account, per sweep:

1. **Today's allowance** = the smaller of the daily call limit's remaining
   room (`phone_daily_call_limit`, 273; the one counter
   `phone_calls.reserve_call_slot` keeps, shared with "Call now" and sequence
   calls) and the calls today's share of the budget still buys.
2. **This sweep's share** = that allowance divided by the sweeps left in the
   UTC day, rounded up, never above `MAX_DIALS_PER_SWEEP` (**15**).
3. Leads are ranked by `call_sheet.score_of` (the call score, best first);
   ties go to the older lead. At most `SCAN_CAP` (2,000) leads are read per
   account, oldest first.
4. No new dial starts after `SWEEP_SECONDS` (150) of a sweep.

The day is UTC because the call counter is. A sweep outside every lead's
window dials nobody and its share rolls into the sweeps that follow.

## 8. Shell commands (Render worker shell)

Run from the repository root of the **worker** service. Lines 1 to 4 change
nothing.

```bash
# 1. What would happen now. Dials nothing, writes nothing.
python -m scripts.auto_dialler

# 2. Read the four settings.
python -m scripts.system_setting get phone_calling_enabled
python -m scripts.system_setting get auto_dialler_enabled
python -m scripts.system_setting get auto_dialler_monthly_budget_usd
python -m scripts.system_setting get phone_require_consent

# 3. Rehearse each change (a dry run: prints current, new and the description).
python -m scripts.system_setting set auto_dialler_monthly_budget_usd 50
python -m scripts.system_setting set phone_calling_enabled true
python -m scripts.system_setting set auto_dialler_enabled true

# 4. --- everything below CHANGES production ---
python -m scripts.system_setting set auto_dialler_monthly_budget_usd 50 --apply
python -m scripts.system_setting set phone_calling_enabled true --apply
python -m scripts.auto_dialler                      # dry run again: read it

# 5. Switch the dialler on. From here the schedule dials at every burst
#    (minutes 3 and 33 at the default), so this is the step that starts calls.
python -m scripts.system_setting set auto_dialler_enabled true --apply

# 6. Optional: ONE sweep now instead of waiting for the next burst.
#    This places real calls.
python -m scripts.auto_dialler --run-once --apply

# Stop: either switch off stops the next sweep.
python -m scripts.system_setting set auto_dialler_enabled false --apply
```

`--run-once --apply` runs `auto_dialler.sweep`, the function the beat task
runs, so it obeys every switch: with `auto_dialler_enabled` off it prints
"nothing was dialled: auto_dialler_enabled is off". There is therefore no
way to run one real sweep while the schedule stays off: step 6 works only
after step 5, and a scheduled burst may fall before or after it. To try a
single sweep, apply step 5, run step 6, then switch off again.

The dry run prints, per account: what blocks it (every reason), today's
calls, month-to-date estimated spend, the budget, today's share and how many
calls it allows; per strategy: leads, leads with a dialable number, leads
passing every lead gate, leads eligible now, and a count per refusal reason.
It prints ids and counts only: no name, address or number (R-S5).

`scripts/system_setting.py` stores through `system_settings.set`, so the
setting's own validation applies (MEMORY M-82), refuses an unknown key, and
writes one `security_audit_events` row (`admin.system_setting_changed`) for
an applied change. The value is in that row for a switch or a number and left
out for a text setting, one of which holds an address.

Before any of it: a voice provider must be connected (Admin > Integrations),
daily send approval must cover the phone channel for the day (it is ON by
default; nothing dials until the account approves automatic calling for that
day), and leads need recorded phone consent.

## 9. Not done / open

- **No call has been placed against a live provider.** Every test uses a
  fake voice client and FakeClaude. Provider behaviour (how many calls it
  will run at once, what it answers when refused, whether it honours the
  15-minute limit) is unverified.
- **No lawyer has reviewed calling.** An AI-voice call to a US mobile without
  the called party's prior express consent is unlawful under the TCPA as the
  FCC read it in February 2024. The dialler therefore dials **only leads with
  recorded consent**, unless the operator changes `phone_require_consent`.
  Changing it is a legal decision this change does not make.
- **Vectorae does not check Do-Not-Call registries**, national or state.
- **GAP-CALL-01 stays open** (do-not-call law for a sole owner's registered
  mobile, registry scrubbing, telephonic-seller registration, dialling
  method, call recording).
- **273 a day was not reached and cannot be on $50 a month** (section 4).
  Beyond the money, reaching it depends on how many leads have a number AND
  recorded consent; **that was not measured**. Run the dry run to see it.
- **The budget is an estimate held on our side** (section 4): not a cap at
  the provider, wrong if `voice_cost_per_minute` is wrong, and blind to a
  call whose row was never written.
- **Calls are dialled one after another inside a sweep**, seconds apart, up
  to 15 for one account. Whether the provider accepts that many at once is
  unverified. Nothing spaces them further.
- **A dialled lead keeps its status.** "Call now" does not move a lead to
  `contacted` and neither does the dialler, so a `verified` lead it called
  can still be enrolled in an email sequence. A call-only lead stays
  call-only.
- **The script brief is one fixed sentence** (`DIAL_BRIEF`, the one "Call
  now" defaults to). There is no per-strategy brief for the dialler.
- **Daily send approval does not notify for the dialler.** A held sweep
  reports `awaiting_send_approval`; the approval email is sent only when a
  queued message is held.
- **`plan_holds`' exemptions are not applied.** The dialler uses the plain
  plan check: an operator account or a grandfathered enrollment gets no
  exception here. Stricter than the sequence path, on purpose.
- **Two gates have no test of their own**: `stale_role` (Champion Tracker,
  off by default) and `outside_owner_window` (best-time override). Both are
  one line calling a function that has its own tests.
- **A stopped enrollment of any kind stops the dialler** for that lead, a
  duplicate-opener stop included. That errs towards not calling.
- **No web screen, no REST route, no connector tool.** The switches are in
  Admin > System Settings; the dry run is the shell command only.
- **PostgreSQL was not run** for the migration, the JSON call-only filter or
  the unique-constraint race; the offline suite is SQLite (R-G6).
- **None of the three test files is sealed** (R-G5 needs a gate PR;
  GAP-GATE-06).

## 10. Gotchas worth keeping

- **A pre-filter hides a missing gate.** The sweep's lead query leaves out
  dropped leads, paused campaigns and final claims so they do not use up the
  scan, which means a sweep-level test stays green when the gate behind it is
  deleted. The gate tests ask `lead_refusal` itself for the reason.
- **Defence in depth hides a missing gate too.** Five account gates are
  re-checked by `call_gate.place`, so a dialler that had lost its own check
  still "refused" -- after claiming a lead. `blocked_by` in the tests asserts
  that no claim row exists.
- **`calls.created_at` is the database's clock.** The budget reads it, so a
  test that pins `now` must pin the row too (MEMORY M-69);
  `place(automatic=True)` dates the row with the sweep's `now`.
- **A network error is not one thing.** `voice_providers._transport` wraps
  every `httpx` error as `VoiceProviderError("network error (...)")`; a
  refused connection sent nothing, a read timeout may have placed a call.
  The cause, not the message, tells them apart
  (`phone_channel._outcome_unknown`).
- **`ERRORS.md` cites `phone_calls.py` and `phone_channel.py` by line
  number**, so new code in those two files goes at the end of the file.
- **`_coerce` does not refuse a negative number** for a float setting (it
  does for a whole number), so the budget gate treats anything at or under 0
  as "not set".
- **On SQLite a released SAVEPOINT commits.** pysqlite opens no transaction
  before `SAVEPOINT`, so releasing the outermost one writes the row for good.
  `_claim`'s `db.commit()` therefore looks redundant in the offline suite and
  is not: on PostgreSQL the insert stays inside the open transaction until
  that commit. A test that only rolls back and re-reads cannot see the
  difference; `test_the_claim_is_committed_before_the_provider_is_asked`
  also asserts the session holds no open transaction on entry to
  `call_gate.place`.
