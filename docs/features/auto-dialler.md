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
  `ASSUMED_CALL_MINUTES` (**1.0 minute**). A call that was never placed
  (`status = failed`) costs nothing.
- **A call with no stored duration** is counted by whether the provider
  has reported it over (`calls.status`; the code writes `queued`, `ringing`,
  `in_progress`, `ended` and `failed`):

  | The call row | Counted at |
  |---|---|
  | `failed`: never placed | nothing |
  | a stored duration | that, and at least one minute |
  | `ended` by the provider with no duration (a no-answer: `record_end_of_call` stores none) | `ASSUMED_CALL_MINUTES`, one minute, $0.15 |
  | not ended (`queued`, `ringing`, `in_progress`), which includes an outcome nobody knows | **held at the provider's limit**: `MAX_CALL_MINUTES`, 15 minutes (`voice_providers.MAX_CALL_SECONDS`), $2.25, until the provider ends it |

  A held call is "in flight" for `UNSETTLED_AFTER` (30 minutes) and "never
  reported ended" after that; the money is the same. The dry run shows the
  month's **settled** spend and the money **held** separately.
- **An unknown outcome costs $2.25 of the month.** Its call row is never
  ended unless the provider's webhook arrives, so the hold stays to the end
  of the month. On $50 that is 4.5% of the month each: **22 unknown outcomes
  in one month stop the dialler for the rest of it** (22 x $2.25 = $49.50,
  leaving less than one call at the limit), and fewer if real calls were
  made. Nothing clears a hold; the circuit (section 7) is what keeps an
  outage from producing 22 of them.
- **Fails closed:** a budget of 0 or less, or one that is not a finite
  number (`inf`, `nan`), is "no budget set" (`no_budget`); a
  `voice_cost_per_minute` of 0 is refused too (`no_call_rate`): free calls
  would make any budget endless.
- **The month cannot be overshot by calls in flight:** the next call is
  dialled only when spend so far, plus calls in flight at $2.25 each, plus
  **one more call at $2.25**, fits the budget (`budget_spent`). So however
  long the calls in flight turn out to be, the month's estimate stays inside
  the budget.
- **Spread over the month:** what was left when today began is divided by
  the days left in the month, today included. That is today's share
  (`budget_share_spent` when it is used; tomorrow gets its own, and money a
  quiet day did not use rolls forward). The share is counted in calls at the
  limit, with one exception: while it has room for a one-minute call, **one**
  call may be placed. Without the exception a share smaller than $2.25 could
  never dial at all.

**The arithmetic, stated plainly.** At $0.15 a minute, $50 buys about **333
call-minutes a month**. Spread over a 30-day month that is $1.67 a day, about
**11 one-minute calls a day**. The founder's target is 273 dials a day:
273 one-minute calls cost $40.95 **a day**, about $1,230 a month, and at two
minutes a call twice that. **On a $50 monthly budget 273 dials a day is not
reachable; about 11 a day is the most, and in practice fewer:**

- $1.67 a day is less than one call held at the limit ($2.25), so the
  dialler places **one call at a time** and waits for that call's real
  duration before the next. With sweeps 30 minutes apart, that is at most
  one call a sweep.
- A one-minute call costs $0.15, so the day's share then allows the next;
  the day ends after about 11 such calls, or sooner if calls run long.
- A call nobody answered is ended by the provider with no duration and
  costs the assumed minute. A call that is never reported ended (an unknown
  outcome) stays at $2.25, which is more than a day's share: nothing more is
  dialled that day, and the following days' shares are smaller.
- Measured the other way: the month's $50 holds at most **22** calls at the
  limit.

The daily limit of 273 stays the ceiling it was; the budget is the binding
limit.

**The budget is per account, not per deployment.** Every entitled account
may spend up to the one amount in the setting, so the deployment's exposure
is **the number of entitled accounts x the budget**. Sign-up is open by
default (MEMORY M-1); entitlement needs Scale, or Growth with an
administrator's grant.

**It is an estimate, not a cap at the provider.** The rate is a setting
somebody typed, a call whose row was never written is not counted, and the
dialler cannot hang up a call or refuse a provider invoice. A hard ceiling
has to be set at the voice provider too.

## 5. Every gate, where it is enforced, and its test

`place` = `call_gate.place`, the function "Call now" also uses. "Dialler" =
`app/services/auto_dialler.py`. Tests are in `tests/test_auto_dialler.py`
unless a file is named ("outcomes file" =
`tests/test_auto_dialler_outcomes.py`). Each test names the refusal it
expects, and each gate was removed in turn to see its test fail (section 10).

### Account gates (`ACCOUNT_GATES`; the sweep reads no lead when one refuses)

| Gate | Refusal | Enforced in | Test |
|---|---|---|---|
| Dialler switch | `{"skipped": "disabled"}` / `dialler_off` | dialler (`sweep`, `_gate_dialler_on`) | `test_off_by_default_costs_one_settings_read` |
| Calling switch | `calling_off` | dialler + `place` | `test_calling_switch_off_dials_nothing` |
| Account suspended | `account_suspended` | dialler | `test_a_suspended_account_dials_nothing` |
| Plan entitlement, no exemptions | `plan_not_entitled` | dialler + `place` | `test_a_plan_without_calling_dials_nothing`, `test_a_growth_account_an_admin_allowed_dials` |
| Calls paused after a disclosure incident | `calls_paused` | dialler + `place` | `test_calls_paused_after_a_disclosure_incident` |
| A voice provider is configured | `no_provider` | dialler + `place` | `test_no_provider_configured` |
| **That provider is Vapi** (the only one whose call carries a maximum duration; an automatic call never fails over) | `no_capped_provider` | dialler (`_gate_provider`) + `place(automatic=True)` | `test_an_account_without_vapi_is_refused_and_nothing_is_asked`, `test_the_dial_function_itself_refuses_an_automatic_call_without_vapi` (outcomes file) |
| A budget is set | `no_budget` | dialler | `test_no_budget_dials_nothing_and_says_so` |
| A call rate is set | `no_call_rate` | dialler | `test_a_zero_rate_fails_closed` |
| Month's budget | `budget_spent` | dialler | `test_it_cannot_overshoot_by_a_call`, `test_a_budget_that_buys_n_calls_dials_at_most_n` |
| Today's share of the budget | `budget_share_spent` | dialler | `test_todays_share_spent_stops_the_day_not_the_month` |
| Daily call limit (273), shared counter | `daily_limit_reached` | dialler + `place` (`reserve_call_slot`) | `test_daily_limit_reached`, `test_the_273_is_shared_with_call_now_and_sequence_calls` |
| Daily send approval, phone channel | `awaiting_send_approval`, `send_approval_declined`, `channel_not_approved`; a lookup error is `send_approval_unavailable` | dialler (`daily_send_approval.channel_hold`) | `test_daily_send_approval_holds_the_phone_channel`, `test_an_approval_lookup_error_fails_closed`, `test_send_approval_declined` (outcomes file) |
| The provider is failing (section 7) | `circuit_open` | dialler (`_gate_circuit`, and inside the sweep) | `test_an_outage_stops_the_account_and_burns_no_lead`, `test_another_accounts_outage_does_not_open_this_circuit` (outcomes file) |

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
| Role data too old (Champion Tracker, when on) | `stale_role` | dialler | `test_a_role_that_may_be_stale_is_not_called` (outcomes file) |
| Imported customer | `customer_no_calls` | `call_gate.CHECKS` (dialler + `place`) | `test_an_imported_customer_is_never_called` |
| No dialable number | `no_number` | `call_gate.CHECKS` | `test_no_dialable_number` |
| Suppression list | `suppressed` | `call_gate.CHECKS`, and again in `PhoneChannel._guard` | `test_suppressed`, `test_the_suppression_check_at_the_adapter_still_runs` |
| Account's exclusion list | `excluded` | `call_gate.CHECKS` | `test_the_accounts_exclusion_list` |
| Person left the company | `left_company` | `call_gate.CHECKS` | `test_a_person_who_left_the_company` |
| Opt-out on an earlier record | `opted_out_earlier` | `call_gate.CHECKS` | `test_an_opt_out_on_an_earlier_record` |
| **Consent** (`phone_calls.consent_ok`) | `no_consent` | `call_gate.CHECKS` | `test_no_consent`, `test_consent_is_asked_of_phone_calls_consent_ok` |
| Lead's local send window (compliance rules for the phone channel; weekdays 9-17 by default) | `outside_window`, `no_send_window` | dialler | `test_outside_the_leads_send_window`, `test_no_permitted_window_under_the_compliance_rules` |
| **The lead's own time zone is known** (on its record, or from its own location) | `timezone_unknown` | dialler (`_window`) | `test_a_lead_with_no_zone_of_its_own_is_refused`, `test_a_zone_borrowed_from_the_strategy_or_the_account_is_refused`, `test_a_zone_from_the_leads_own_location_is_used`, `test_the_dry_run_counts_it` (outcomes file) |
| The account's own sending window, when set | `outside_owner_window` | dialler | `test_outside_the_accounts_own_sending_window` (outcomes file) |

### At the dial (`place(automatic=True)`)

| Gate | What happens | Test |
|---|---|---|
| Every check above, again | `CallRefused`; the claim is given back whole | `test_every_shared_gate_is_in_the_one_list` |
| Brief asks the AI to hide it is an AI | `ai_concealment` (the dialler's brief is a fixed sentence) | `tests/test_voice_twin_guards.py` (route) |
| AI disclosure opens the call | forced by `prepare_call`, `verify_script` and `PhoneChannel` | `test_all_three_on_with_a_budget_dials` |
| Claim check of the script | unsupported talking points dropped before the dial | `test_the_script_is_claim_verified_before_the_dial` |
| Forbidden phrases | not dialled; claim released, counted against the lead | `test_a_forbidden_phrase_is_never_spoken`, `test_a_script_refused_for_this_lead_counts_against_the_lead` |
| Suppression at the adapter | `ComplianceError`, not dialled | `test_the_suppression_check_at_the_adapter_still_runs` |

One list, two callers: `test_call_now_has_no_gate_list_of_its_own`,
`test_the_dialler_dials_only_through_the_shared_function`,
`test_the_sequence_path_and_the_dialler_share_the_script_check`,
`test_the_shared_gate_keeps_call_nows_answers`, `test_call_now_keeps_its_answer`.

**Calling hours and the time zone.** The email path resolves a lead's zone
as: its own record, its own location, the strategy's region, the account's
zone, then the deployment default (`settings.send_window_timezone`, UTC).
For a call the last three are refused: a lead with a +1 512 number and no
state on file would otherwise be rung at 09:30 UTC, 03:30 in Texas. The
dialler dials only when `lead_timezone.resolve` answers `lead_recorded` or
`lead_location`; anything else is `timezone_unknown` and the lead waits
until its record carries a state, a country or a zone. The number's area
code is **not** read as a location (a mobile number moves with its owner).
The email path and its sealed send-window tests are unchanged.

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
- A lead with any call row that was or may have been placed is refused
  whoever placed it. A row marked `failed` was never placed and does not
  count.

**What a dial that was not placed does** (`auto_dialler._settle_not_placed`,
`call_gate._automatic_failure`). The rule: **only a failure from before any
request left this process may release a claim.**

| What happened | Examples | Claim | Lead | Daily slot, call row | Circuit |
|---|---|---|---|---|---|
| **Unknown**: a request left and nobody can say whether a call was placed | read or write time-out, dropped connection, protocol error; **HTTP 5xx** (a gateway can time out after the provider queued the call); any other exception while the provider was being asked | `unknown` | **never dialled again** | slot **kept**; row kept, so the budget holds it at $2.25 | counts |
| **Refused, this call**: the provider answered no to the request | HTTP 400, 404, 422 and any other 4xx not in the next row (a number it will not dial) | `refused` | **never dialled again** | slot given back; row `failed`, costs nothing | **not counted** alone (a run: next row) |
| **Refused, five in a row with nothing connecting**: the provider is refusing us (a wrong phone-number id, a request shape it rejects), not five bad numbers | the fifth consecutive HTTP 400 / 404 / 422 of an account, counted across sweeps, with no placed call in between | every claim of that run: `released`, reason `provider_refusing_requests` | attempt **given back**, all `REFUSAL_STREAK` (5) of them | already given back / `failed` | **opens** |
| **Refused, the account**: the provider rejected us, not the number | HTTP **401, 403** (key), **402** (no credit), **429** (rate limit) | `released` | attempt **given back** | slot given back; row `failed` | **opens at once** |
| **Nothing sent, about this lead's call** | a forbidden phrase in its script; a suppression found by the adapter at the last moment | `released` | attempt **counted**; `MAX_ATTEMPTS` (2) in all | slot given back; row `failed` | not counted |
| **Nothing sent, an outage** | the script could not be written, the model spend cap, a database error before the dial; connection refused, DNS failure, connect or pool time-out | `released` | attempt **given back**: costs the lead nothing | slot given back; row `failed` | counts |

**Why giving a refused lead back is safe.** A 4xx is a definite answer that
nothing was placed: the provider read the request and said no, so nobody was
rung, and dialling that lead again later cannot ring anyone twice. That is
the difference from a 5xx or a lost reply, which stay final. A call that
connects ends the run (`refusal_run`); refusals before it stay final, as
bad numbers. An unknown outcome or an outage inside the run neither extends
it nor ends it, and keeps its own handling. After the cool-down the probe is
one dial: refused again, it re-opens the circuit and that lead is given back
too, so a misconfiguration costs 5 requests, then one per two hours, and no
lead.

(The last column is the circuit of section 7.) 402 was added to the
reviewer's 401 / 403 / 429 by the builder: "no credit" is about the account.

**One provider, no failover.** `PhoneChannel.send` tries ElevenLabs after
any Vapi provider error. For "Call now" and a sequence phone step that is
unchanged. An automatic call passes `capped_provider_only=True` and asks
**Vapi alone**: a Vapi 502 followed by a successful ElevenLabs call would
ring one number twice, and Vapi is the only provider whose request carries a
maximum duration (`maxDurationSeconds`), which is what the budget's hold
relies on. An account with ElevenLabs only is refused (`no_capped_provider`).
So the ElevenLabs agent-settings lookup (`require_overrides`, a GET before
the dial) never runs for the dialler, and at the channel a failure of that
lookup is always "nothing sent", whatever its transport error.

The channel also remembers the **worst** outcome it met
(`PhoneChannel.worst_outcome`), and `call_gate._automatic_failure` never
classes a failure milder than that: the exception that leaves `send` is the
last failure, not the worst.

Classification follows the exceptions the clients really raise: both
`create_call` methods POST outside `voice_providers._transport()`, so a
time-out or refused connection reaches `call_gate.place` as a raw `httpx`
exception (`phone_channel.transport_outcome`); an HTTP status arrives as a
`VoiceProviderError` (`phone_channel.outcome_of`, reported as
`raw["outcome"]`). `VoiceProviderError.maybe_placed` marks ElevenLabs'
"a callSid came back with no conversation" as unknown for any caller that
reads the outcome.

A 5xx therefore costs the lead for good, although the provider may have
placed nothing. That is the price of never ringing a person twice; the
circuit in section 7 bounds how many leads an outage can cost.

## 7. Pacing

Per account, per sweep:

1. **Today's allowance** = the smaller of the daily call limit's remaining
   room (`phone_daily_call_limit`, 273; the one counter
   `phone_calls.reserve_call_slot` keeps, shared with "Call now" and sequence
   calls) and the calls today's share of the budget allows (section 4).
2. **This sweep's share** = that allowance divided by the sweeps left in the
   UTC day, rounded up, never above `MAX_DIALS_PER_SWEEP` (**15**).
   **Every attempt counts toward it, placed or not**, so a failing provider
   is asked no more often than a working one.
3. Leads are read a **page** at a time: `SCAN_CAP` (2,000) per page, oldest
   first, in a total order (`created_at`, `id`) with the owner filter in
   every page, and ranked inside the page by `call_sheet.score_of` (the call
   score, best first; ties to the older lead). The sweep reads the next page
   while its quota is unfilled, its time is not used and nothing stopped the
   account, up to `MAX_SCAN_PAGES` (**5**, so 10,000 leads); reaching that
   limit is reported (`scan_limit_reached`). So a block of leads that are
   refused -- no time zone, do-not-call, an exclusion list, a stopped
   enrollment -- cannot hide the leads behind it, and none of those gates is
   re-implemented in SQL. The query itself leaves out only what can never
   lift: no phone, a status the dialler does not call, a paused campaign, a
   final claim, an earlier call, a phone step of a sequence and, while
   `phone_require_consent` is on, no recorded consent. **Ranking is per
   page**: an account with more than 2,000 candidates dials its best of the
   oldest 2,000 first.
4. **The circuit.** `BREAKER_FAILURES` (**3**) not-placed dials in a row
   stop the account (`circuit_open`), in the sweep and across sweeps (the
   run is read from the account's last claims, in the order the dials were
   made: each dial of a sweep is stamped a microsecond after the one
   before). A refusal of the **account** (401, 402, 403, 429) opens it at
   once. For `BREAKER_COOLDOWN` (**2 hours**) nothing is asked; then **one**
   probe is dialled, and a probe that fails re-opens it. A dial that
   connects closes it. Counted: unknown outcomes and outages. **Not
   counted:** a single refusal about one number (400, 404, 422) and a
   refusal about one lead's script, so a list with bad numbers cannot pause
   a provider that is working. **`REFUSAL_STREAK` (5) such refusals in a
   row with no call placed in between** open it too, and the leads of that
   run are given back (section 6). An outage therefore costs at most 3 dial attempts, 3
   scripts and 3 voicemail renders, then one of each per two hours; the
   leads it touched are given back unless a request had left (section 6).
5. **Time is shared out.** A sweep has `SWEEP_SECONDS` (150). Each account
   may start dials until its share is used, the time left divided by the
   accounts left, and the starting account moves on by one each sweep
   (deterministic from the sweep's time), so one busy account cannot leave
   the others undialled.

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
an applied change. Before it opens the database it refuses `nan`, `inf` and
any negative number, which the setting's own validation lets through for a
decimal setting. A **text** setting's value is never printed, on `get` or
`set`: the command prints `(text, N characters; not shown)`, because one
such setting holds an email address and a shell's output is kept. The audit
row carries the value for a switch or a number and leaves it out for text.

The dry run also prints, per account, the month's settled spend and the
money held for calls not ended, apart (section 4), names `circuit_open` and
`no_capped_provider` among what blocks an account, and counts
`timezone_unknown` with the other refusals. It prints `provider refusals in
a row: N of 5` for every account, and for an open circuit `circuit open
because:` one of `provider_refusing_requests` (the run of refusals),
`provider_rejected_account` (401, 402, 403, 429) or `dials_not_placed`
(outages and unknown outcomes).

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
- **A lead the dialler called can later get a sequence phone step.** The
  dialler refuses a lead that has a phone step; nothing refuses the other
  direction, so enrolling a dialled lead in a sequence with a phone step
  rings it again. Reported, not fixed: that gate belongs on the sequence
  send path.
- **The Vapi to ElevenLabs failover can ring one person twice** on "Call
  now" and on a sequence phone step: `PhoneChannel.send` tries ElevenLabs
  after ANY Vapi provider error, a 5xx included. Pre-existing; reported, not
  fixed. The dialler does not fail over (section 6).
- **An account with ElevenLabs only cannot use the dialler**
  (`no_capped_provider`). The ElevenLabs call request carries no maximum
  duration, so the budget's hold would not be a bound there.
- **A 5xx or a lost reply costs the lead for good** (section 6), and its
  call row stays held at $2.25 for the month unless the provider's webhook
  ends it. Nothing clears an `unknown` claim, a `refused` claim below a run of five, or a hold.
- **Overlapping sweeps each compute their own allowance, and no lock is
  taken** (MEMORY M-99: production's database endpoint is pooled, and a
  session lock is unsafe there). Two sweeps can overlap for an account
  during a deploy (two beats, MEMORY M-37) or when
  `scripts/auto_dialler.py --run-once --apply` is run beside the schedule.
  The claim stops them dialling the same lead and the daily counter is
  atomic, but each reads the money before the other's call is written. On
  $50 a sweep places at most one call, so two overlapping sweeps place two:
  the day's share is passed by one call, and at the very end of the month,
  when what is left holds exactly one call at the limit, the month can be
  passed by **one call, at most $2.25**, per extra overlapping sweep. On a
  larger budget the possible overshoot is one sweep's quota (at most 15
  calls, $33.75 at the limit) per extra overlapping sweep.
- **A call the provider ended with no duration is counted at one minute.**
  If a Vapi status update marks a call `ended` and the end-of-call report is
  lost, or carries no duration, an answered call of up to 15 minutes is
  charged `ASSUMED_CALL_MINUTES`: the month can be under-counted by up to
  **$2.10** per such call ($2.25 less $0.15).
- **A provider concurrency limit caps throughput.** A 429 is read as the
  provider refusing the account and pauses it for 2 hours each time, so a
  provider that answers 429 when too many calls are in progress holds an
  account far below 273 a day. Not measured against a live provider.
- **Fewer than five refusals in a row stay final.** A misconfiguration that
  refuses only some requests, with calls connecting in between, still
  retires the refused leads one by one; nothing clears a `refused` claim.
- **Ranking is per page** (section 7).
- **A lead with no zone of its own is never dialled**, however long it
  waits (`timezone_unknown`). How many leads that is was not measured; the
  dry run counts them.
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
- **A network error is not one thing, and `_transport` does not see a
  dial.** `voice_providers._transport` wraps an `httpx` error as
  `VoiceProviderError("network error (...)")` for the requests made inside
  it; both `create_call` methods POST **outside** it, so a real time-out or
  refused connection on a dial is a raw `httpx` exception. A refused
  connection sent nothing, a read time-out may have placed a call: the
  exception's type tells them apart (`phone_channel.transport_outcome`). A
  test that hand-builds `VoiceProviderError.__cause__` tests a shape a dial
  never produces; the outcome tests drive the real clients over a fake
  transport.
- **`VoiceProviderError.permanent` is not "nothing happened".** It is True
  for a 4xx and for ElevenLabs' "a callSid came back": the first rang
  nobody, the second may be ringing. `maybe_placed` separates them.
- **An update with `synchronize_session=False` leaves loaded rows stale**:
  a test that re-reads a claim after a sweep needs `expire_all()` first.
- **`ERRORS.md` cites `phone_calls.py` and `phone_channel.py` by line
  number**, so new code in those two files goes at the end of the file.
- **`_coerce` does not refuse a negative number, `nan` or `inf`** for a
  float setting (it refuses a negative whole number), so the budget gate
  treats anything that is not a finite amount above 0 as "not set", and the
  shell command refuses them.
- **On SQLite a released SAVEPOINT commits.** pysqlite opens no transaction
  before `SAVEPOINT`, so releasing the outermost one writes the row for good.
  `_claim`'s `db.commit()` therefore looks redundant in the offline suite and
  is not: on PostgreSQL the insert stays inside the open transaction until
  that commit. A test that only rolls back and re-reads cannot see the
  difference; `test_the_claim_is_committed_before_the_provider_is_asked`
  also asserts the session holds no open transaction on entry to
  `call_gate.place`.
