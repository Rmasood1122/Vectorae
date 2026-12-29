# Weekly send health and its diagnosis

P12 of `docs/program/run-pipeline-v2/STEPS.yaml`. Modules
`app/services/send_health.py` and `app/services/send_health_rca.py`, tests
`tests/test_send_health.py` and `tests/test_send_health_rca.py`.

**Wired 2026-12-13 behind `send_health_enabled`, which is off.** One daily task
measures the last finished week and mails the diagnosis. See "Wiring".

## The rule, in the owner's words

> if 22500 mails weekly is sending then Strategy is healthy and if mails are
> going less than 22500 a week then Strategy is un healthy it send a report to
> owner and Manager before sending mail very Ultra Advanced AI check why this
> happen is this affect more or less can this recover how to fix it for next
> week in how much is required to Fix

His answers (`docs/program/run-pipeline-v2/OWNER-ANSWERS.md`): 22,500 is **per
strategy** (answer 3), and an unhealthy week **never holds a send** (answer 7:
"no it never hold send because this reason").

## It is a report, never a gate (R-L1)

Neither module writes a row, and neither touches a send-path file. Three tests
in each file hold that:

| Claim | Test |
|---|---|
| Imports nothing from the dispatch path | `test_the_module_imports_nothing_from_the_dispatch_path` (both files; reads the source with `ast`) |
| Issues only `SELECT`, leaves every message, the campaign state, the audit log and the review queue as they were | `test_measuring_writes_nothing_at_all`, `test_an_unhealthy_report_writes_nothing_at_all` |
| No send-path file mentions either module | `test_nothing_on_the_dispatch_path_reads_the_verdict` |

So the hold and deferral prefixes the diagnosis reads are **literals**
(`app/services/send_health_rca.py:68` (HOLD_PREFIXES), `:73`
(DEFERRAL_PREFIXES)), and `test_the_hold_and_deferral_prefixes_match_the_send_paths_own`
keeps them equal to `send_holds` and `outreach_tasks._POOL_DEFERRED`. A prefix
changed on the send path without that test being run would make a count read 0.

## The measurement — `send_health.weekly`

`app/services/send_health.py:150` (weekly) returns a `WeeklySendHealth` for one
strategy and one window.

* **Sent** means `Message.sent_at` inside the window, never `created_at`
  (M-70); channel email; status `SENT`, `BOUNCED` or `REJECTED_DOWNSTREAM`
  (`app/services/send_health.py:57` (LEFT_STATUSES)) — the last two were
  transmitted and refused afterwards.
* **Scope** is `Sequence.strategy_id` (a `Message` has no strategy column,
  M-88) and `Product.user_id` (`app/services/send_health.py:111` (owned_strategy)). Another account's strategy raises the same
  `StrategyNotFound` as a missing one (R-C4).
* **Window** is `[now - 7 days, now)`, half-open. `now` must carry a zone and
  is the caller's choice of week end; this module does not pick an account
  zone (GAP-OUT-12 is open).
* **Verdict**: `sent >= threshold` is healthy
  (`app/services/send_health.py:100` (classify)). `threshold` is a parameter
  whose default is `DEFAULT_WEEKLY_THRESHOLD = 22500`. **Exactly 22,500 is
  healthy** — the owner wrote "22500 … is sending" for healthy and "less than
  22500" for unhealthy — tested with 22,499 and then 22,500 real rows.

Volume alone says nothing about sending badly, so the result also carries
`bounced`, `rejected_downstream`, `unsubscribed`, `bounce_rate` and
`complaint_rate`. A week can be healthy by volume with a 15% bounce rate
(`test_bounce_and_rejection_figures_ride_beside_the_volume`); the verdict is
the owner's volume rule and is not changed by them.

**There is no complaint feed in this product.** `complaint_rate` is
unsubscribe events over sends and `complaint_source` reads
`proxy_unsubscribes`. Rates are `None`, not 0, when nothing was sent.

## The diagnosis — `send_health_rca`

`app/services/send_health_rca.py:396` (diagnose) returns `None` for a healthy
week. For an unhealthy one it computes facts from rows and derives causes; each
cause carries the count it rests on, and `FACT_OF` names which fact that is.

| Cause | Fires when | Count |
|---|---|---|
| `campaign_paused` | `Strategy.campaign_state` is not `active` | queued (`SCHEDULED`) emails |
| `no_sending_mailbox` | no active custom mailbox, no Microsoft 365, no Gmail | 0 |
| `capacity_below_threshold` | the owner's mailboxes allow fewer than the bar in the window | that ceiling |
| `mailboxes_switched_off` | custom mailboxes inactive and not removed | how many |
| `mailboxes_at_cap` | an active custom mailbox sent `daily_limit x days` or more | how many |
| `held_in_review_queue` | emails in `AWAITING_REVIEW` | how many |
| `deferred_sends` | `SCHEDULED` emails carrying a deferral prefix | how many (split by kind in the facts) |
| `held_by_guard` | `FAILED` emails carrying a hold prefix | how many |
| `too_few_verified_leads` | verified leads + queued + held emails are below the bar | verified leads |
| `bounces` | bounce rate above `bounce_rate_pause_threshold`, at `bounce_min_sends` or more | bounced |
| `sender_reputation_rejections` | any `REJECTED_DOWNSTREAM` in the window | how many |

No cause found is `insufficient_evidence` and the answer to "why" says so; the
model is not called to invent one (`test_no_cause_means_no_model_story`).

The owner's five questions map to five answers
(`app/services/send_health_rca.py:421` (deterministic_summary)):

| His words | Key | From |
|---|---|---|
| why this happen | `why` | each cause's sentence |
| is this affect more or less | `impact` | shortfall, its share of the bar, the previous period's sends, and whether held and deferred mail would cover the gap |
| can this recover | `recovery` | the worst cause: `yes`, `only_with_more`, `not_by_next_week`, `unknown` |
| how to fix it for next week | `fix` | each cause's action |
| in how much is required to Fix | `needs` | counts: emails to approve, emails a day of allowance missing, leads missing |

**"How much" is counts, never money.** Nothing here measures a price, so
`estimated_cost_usd` is `None`, the answer says "No cost figure is given", and
a model answer containing a currency is discarded
(`test_no_cost_figure_is_emitted_without_a_measured_input`).

### The model pass

`build_report(..., use_model=True)` makes one call through
`anthropic_client.get_client().complete_json`
(`app/services/send_health_rca.py:503` (narrate)). The model receives
`model_facts`: numbers, booleans and cause codes. It receives no lead, no
address, no product name, no strategy id and no text a user typed —
`campaign_pause_reason` is deliberately left out (R-L5)
(`test_the_model_is_handed_numbers_and_codes_and_nothing_about_a_person`).

Its answer is used only if `app/services/send_health_rca.py:472` (violations)
returns nothing:

| Rejection | Meaning |
|---|---|
| `malformed` | a missing, empty, non-string or over-long answer, or `causes` not a list of strings |
| `number_not_in_facts` | a digit sequence whose value is not a number in the facts, or a magnitude word (hundred, thousand, half, double …) |
| `money_without_measured_input` | a currency symbol or word |
| `cause_not_found` | a cause code, or a word naming a cause (`CAUSE_TERMS`), that the deterministic half did not find |
| `model_error` | the call raised (a refusal by the account's daily AI cap included) |
| `not_metered` | `narrate` was called without a session or without the owner's id, so no model was asked |

Any rejection discards the whole answer and the deterministic summary is used.
The rejected text is not logged or returned. The report body always prints the
measured figures beside the answers and says which of the two wrote the wording.

**The call is metered (fixed 2026-12-13).** It used to run outside any usage
scope, so the account's daily AI cap never counted it. `narrate` now takes
`db` and `owner_user_id` (both optional, keyword-only) and makes the call
inside `usage_meter.scope` for that owner and strategy under the existing
purpose `drafting`, which is in `app/services/usage_meter.py:69` (ACCOUNT_CAPPED_PURPOSES), so the cap is enforced on it. `build_report` passes
its own. Called without both, `narrate` asks no model and returns the
deterministic summary with the rejection `not_metered`. The scope writes: a
recorded call adds `api_usage` rows and **commits the caller's session** on
the way out. That is the usage meter's write, not this module's, and it is
the only one a report can cause.

### The report

`app/services/send_health_rca.py:585` (build_report) returns a `Report`
(recipients, subject, text, answers, health, diagnosis) or `None` for a healthy
week. It **builds**; it does not send. `recipients` is a parameter — the
resolver is P2.1's `run_recipients`, which this module does not import — and is
carried through untouched and never logged. One string instead of a list is a
`TypeError`.

Logs carry ids, counts and codes only (M-108); both test files read `caplog`
and `structlog.testing.capture_logs()`.

## Limits

* **Capacity is the owner's, not the strategy's.** A mailbox serves every
  strategy of its owner, so the ceiling is an upper bound for one strategy. It
  also ignores the custom-mailbox warm-up ramp
  (`custom_smtp_service.warmup_limits`), a client's sending-domain pool, the
  first-touch stagger and whether a Microsoft 365 mailbox holds `Mail.Send`.
  The real ceiling is at or below the figure reported.
* `mailboxes_at_cap` means the whole window's allowance was used. A mailbox at
  its cap on some days only shows as `deferred_sends`, not here.
* `too_few_verified_leads` counts what is on hand now and does not count
  follow-up steps not yet created.
* The cause list is fixed. A week short for a reason not in the table reads
  `insufficient_evidence` — for example a strategy with no active sequence, or
  ordinary send failures.
* Queue counts (`queued`, `awaiting_review`, deferrals) are as of the moment
  the report is built, not as of the window end.
* The number check reads digits and a few magnitude words. "Three mailboxes"
  written out passes it.
* `CAUSE_TERMS` is deliberately broad, so a good answer can be rejected (the
  word "bounce" while only Bounce Shield holds are found). The cost is a
  fallback to the deterministic summary.
* The model touchpoint has no entry in `docs/program/ai/ai-inventory.md` and
  no golden set under `evals/ai/golden/`; both are outside this change.
* Not run against PostgreSQL (the offline suite is SQLite, R-G6).
* The owner's own numbers disagree: 22,500 a week is about 97,500 a month,
  against a Microsoft allowance he states as 10,000 a month (OWNER-NUMBERS in
  `STEPS.yaml`). `capacity_below_threshold` is how the report says the bar
  cannot be reached with the mailboxes connected; it does not change the bar.

## Wiring (done 2026-12-13, off by default)

Task `app.workers.run_report_tasks.send_health_report`
(`app/workers/run_report_tasks.py` (send_health_impl)), beat entry
`send-health-report`, daily at 12:03 UTC, queue `default`. Tests:
`tests/test_run_pipeline_v2_reports.py`.

- **Switches.** `send_health_enabled` (default off): off = the task returns
  `{"status": "disabled"}` after one settings read. `send_health_rca_model_enabled`
  (default off) is passed as `use_model=`.
- **Which week.** The last finished ISO week, ending Monday 00:00 **UTC** --
  not the account's zone. Whichever day the sweep runs it measures the same
  seven days.
- **Once a week.** A `pipeline_claims` slot `health:<year>W<week>` under the
  strategy is taken before the report is built. A healthy week keeps the slot
  and mails nobody. A week with nobody to mail, or whose every mail failed,
  gives the slot back so the next daily sweep tries again.
- **Who is mailed.** The owner and every manager whose address is verified
  (`app/services/run_recipients.py`).
- **Which strategies.** Those with at least one ACTIVE sequence whose campaign
  is not `stopped`. A paused campaign is reported: the pause is a cause.
- **Still a report, never a gate.** The task writes nothing but its claim
  (asserted over every table), and nothing on the dispatch path names the
  module (`tests/test_send_health_rca.py`).

## Not built

A screen, and a week boundary in the account's own zone. The bar is the
module default (22,500 a week) for every strategy; no setting changes it.
