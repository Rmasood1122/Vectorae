# Strategy audit panel — `app/services/audit_panel/`

Phase P14 of `docs/program/run-pipeline-v2/STEPS.yaml`. Package
`app/services/audit_panel/`, tests `tests/test_audit_panel.py`. No migration,
no route. The package is a library; since 2026-12-13 one scheduled task calls
it, behind a switch that is off (see "Wiring").

## What the owner asked for, and what was decided

> a Very Strict Daily audit must run on every Strategy by minimum 7 Agents every
> Agent check every single thing in very detail and make very detailed easy to
> understand report and send to Manager only

His later decisions, verbatim, which this build follows where they differ:

> so use 2 agents instead of 7 and check after 3 Days

> act and report also to Manager only if No Manager on Vectorae then report to Owner

| Decision | In the code |
|---|---|
| Two auditors, not seven | `app/services/audit_panel/report.py:57` (PASSES): pass A reads leads and spend, pass B reads sending and compliance |
| Every three days | `app/services/audit_panel/contract.py:16` (AUDIT_EVERY_DAYS) and `app/services/audit_panel/report.py:79` (due) |
| To the Manager; the Owner when there is no Manager | `app/services/audit_panel/contract.py:117` (Recipient), taken as a parameter; the report states which, or states that there is no recipient |
| "act" | off by default; when switched on, only to pause a campaign. See "Act" below |

An "auditor" here is a pass of this Python package.
The seven files under `.claude/agents/` are Claude Code roles for building this
repository; they are not a runtime feature and nothing in `app/` runs them.

## What it reads

Four collectors, each `collect(db, strategy_id, owner_id, *, now, window_days)`.
They return **numbers only** (`app/services/audit_panel/contract.py:94` (Facts));
no lead name, address, company or message text leaves a collector, so none can
reach the report, a log line or a model prompt (R-S5, M-108).

| Collector | Facts |
|---|---|
| `app/services/audit_panel/collectors_leads.py:20` (collect) | leads at every `LeadStatus`, total, added in the window; lead searches running, stalled, failed in the window. "Stalled" is `app/services/pipeline_run.py:158` (stalled_since), the product's one test, so what the audit calls stuck is what "Clear stuck search" acts on |
| `app/services/audit_panel/collectors_sending.py:48` (collect) | sent, bounced, refused by the receiver, replies and failures in the window; messages waiting for approval now and how long the oldest has waited; messages held by a guard; queued messages; the campaign state |
| `app/services/audit_panel/collectors_compliance.py:44` (collect) | unsubscribes in the window and in total; this strategy's leads on the suppression list; queued messages addressed to a suppressed lead; messages a copy guard holds; emails sent with no unsubscribe token on record; sends a compliance rule refused |
| `app/services/audit_panel/collectors_spend.py:23` (collect) | the account's model spend today, the plan's daily cap and the percentage used; this strategy's spend today and in the window; whether a monthly cap is set |

Three things that are easy to get wrong and are pinned by a test:

* A message is counted as sent by `sent_at`, never `created_at` (M-70): step-1
  rows are created at enrolment and sent later.
* A message reaches its strategy through `Sequence`; `Message` has no
  `strategy_id` (M-88). `app/services/audit_panel/collectors_sending.py:31` (messages_of) is the one join.
* The suppression list is deployment-wide and has no owner column, so it is
  never counted whole: only this strategy's leads that appear on it.

The daily cap is read through `app/services/usage_meter.py:271` (account_daily_cap), the function enforcement uses, which reads
`max_ai_spend_usd_per_day` from `app/core/plans.py`.

## Tenant isolation (R-C4)

Every query filters through `app/services/audit_panel/_scope.py:27` (owned_ids):
the strategy's id, and only if `owner_id` owns its product. Each collector and
`run_panel` first call `app/services/audit_panel/_scope.py:37` (owned_strategy),
which raises `StrategyNotFound` for a strategy the owner does not own; a
missing strategy and another account's are the same answer. Spend rows are
filtered on the account id as well as the strategy id.
`tests/test_audit_panel.py` builds two accounts and proves both directions.

## Findings and wording

Fixed rules turn the numbers into findings
(`app/services/audit_panel/report.py:144` (_lead_findings) and the three beside
it). A finding is an area, a severity (`critical`, `warning`, `info`), one
plain sentence, the evidence numbers the sentence rests on and, sometimes, a
suggested action. The audit is complete without a model, and by default none
is called.

With `use_model=True` a model may **reword** findings: one call per pass, two
per run, through `app/services/anthropic_client.py` only. It is given the
finding codes, severities, evidence numbers and the rule's own sentence, and
nothing else. `app/services/audit_panel/report.py:116` (wording_ok) then checks
its text in code: one line, at most 400 characters, no address or link, no
spelled-out quantity, and **every number in it equal to one of that finding's
evidence numbers**. A sentence that fails keeps the rule's wording. A model
error, an empty answer or a malformed one keeps the rule's wording for the
whole pass. The model cannot add, remove or re-grade a finding.

No wording call is made once the account's daily cap is spent, or when the
spend check itself failed. The calls are metered under the purpose `review`,
which is in `app/services/usage_meter.py:69` (ACCOUNT_CAPPED_PURPOSES), so the
daily cap is enforced on them.

Thresholds: a bounce finding uses the product's own
`bounce_rate_pause_threshold` and `bounce_min_sends` (`app/config.py`); "near
the cap" is 80% and a review queue is a warning after 24 hours, both constants
in `report.py` chosen for this build and not measured against anything.

## The report

One plain-text document (`app/services/audit_panel/report.py:411` (render)):
who it is for, an overall line, then findings worst first under
`NEEDS ACTION NOW`, `WORTH A LOOK` and `FOR INFORMATION`, each with its
numbers; then every number each auditor read; then what the audit did itself
(`Nothing.` unless it paused the campaign); then the suggested next steps; and
a closing statement that the audit changed nothing — or, after a pause, that
it paused sending and changed nothing else. A check that failed to
run is reported as **not checked**, never as healthy, and the others still
run. The failed check's exception text is neither logged nor printed.

## Act: what the panel may propose, and the one thing it may do

**Owner decision, 2026-12-13:** the audit may act by itself only to pause a
campaign — reversible, and protective. The other four actions remain
proposals for a person.

`run_panel` takes `actions_enabled`, default `False`. With the default the
panel executes nothing and writes nothing: a test snapshots every row of
every table before and after.

With `actions_enabled=True`, and only when the findings propose
`pause_campaign`, the panel pauses the campaign
(`app/services/audit_panel/actions.py:61` (execute)):

- **Through the existing control.** It calls
  `app.services.campaign_control.pause(db, strategy, owner)`, the function the
  REST route and the connector call. The dispatcher and the send step then
  skip the strategy exactly as they do for a person's pause. No send-path code
  is added (R-L1); nothing here can send, resume, approve or delete.
- **Owner-scoped.** The strategy is re-read through `owned_strategy`; another
  account's strategy is `StrategyNotFound` (R-C4).
- **Only an active campaign.** The control writes `paused_manual` over
  whatever it finds, so a campaign already paused, paused for its bounce rate
  or permanently `stopped` is left alone — pausing a stopped one would make a
  terminal state resumable.
- **What is written.** One row, the strategy's: `campaign_state` and
  `campaign_pause_reason`. The control sets the reason to "paused by user";
  the panel corrects it to "paused by the strategy audit", because no user did
  it. A test asserts no other table changes. The control also queues its own
  `campaign_paused` outbound-webhook event.
- **What records it.** `campaign_control.pause` keeps no audit trail of its
  own. This pause is recorded by the reason on the strategy row, the report's
  `executed_actions` and its "WHAT THE AUDIT DID" section, and one log line
  with ids and the action code.
- **A pause that fails** is in `failed_actions`, the report says the campaign
  is still sending and that a person should pause it, and the report is still
  written.
- **No other action is executed.** `execute` raises
  `ActionExecutionNotBuilt` for the other four and `run_panel` never asks for
  them (`app/services/audit_panel/actions.py:54` (EXECUTABLE)).

The complete list (`app/services/audit_panel/contract.py:64` (ACTIONS)). Each
names a control that already exists and that a person reaches today:

| Action | Existing control | Proposed when |
|---|---|---|
| `pause_campaign` | `app.services.campaign_control.pause` | the bounce rate is over the limit, the receiving side refused mail for sender reputation, or an email went out with no unsubscribe token on record — and only while the campaign is active |
| `clear_stalled_search` | `app.services.lead_search_recovery.clear_stalled` | a lead search stopped and never finished |
| `resume_lead_verification` | `app.services.lead_batch_resume.resume_strategy` | leads hold an unchecked address and no search is running. Costs verification credits; the report says so |
| `review_held_messages` | `app.services.send_review (the Needs approval queue)` | messages are waiting for a person's approval. The audit approves and rejects nothing |
| `set_monthly_spend_cap` | `app.services.spend_guard.set_cap` | the day's spend is at 80% or more of the plan cap and the account has no monthly cap. It can only stop work earlier |

The panel never deletes, never sends, never resumes sending, never approves a
message, never changes a suppression, consent or other compliance setting and
never reads another account. A test refuses an action whose control names one
of those, and a second test parses the package and fails if it imports a
send-path, erasure, mail or worker module or writes through the session —
with one named exception: `actions.py` may import `campaign_control`, may use
nothing of it but `pause`, and may commit the session.

## Wiring (done 2026-12-13, off by default)

One task, `app.workers.run_report_tasks.strategy_audit_panel`
(`app/workers/run_report_tasks.py` (audit_panel_impl)), and one beat entry,
`strategy-audit-panel`, daily at 12:32 UTC, queue `default`. Tests:
`tests/test_run_pipeline_v2_reports.py`.

- **Switch.** `audit_panel_enabled`, default off. Off = the task returns
  `{"status": "disabled"}` after one settings read: no strategy is read, no
  claim taken, nobody mailed. `audit_panel_model_enabled` (default off) is
  passed as `use_model=`.
- **Which strategies.** Every strategy with at least one ACTIVE sequence whose
  campaign is not `stopped`, of every account; each panel is handed that
  strategy's own owner (R-C4).
- **Every three days.** No column holds "last audited". The task takes a
  `pipeline_claims` slot `audit:<UTC date>` under the strategy before the
  panel runs; the newest such key is the last audit, and `due` is asked with
  it. Two sweeps on one day cannot audit twice.
- **Its own session.** Each panel runs on a session opened for it; the sweep's
  session holds only its reads and claims.
- **Who is mailed.** Every manager of the owner's workspace
  (`app/services/run_recipients.py`); the owner when there is no manager and
  the owner's address is verified; otherwise nobody, and a warning is logged.
- **What it may do.** The task passes `actions_enabled=True`, so with the
  switch on the audit may pause a campaign by itself and nothing else; the
  report says so. Every other action stays a proposal.
- **Failures.** A panel that raises gives its slot back, so the next daily
  sweep tries again. A mail that fails KEEPS the slot: the panel already ran
  and may have paused the campaign, so it is not run again to retry a mail,
  and that report is not sent (the next audit is three days later).

## Limits

* The number check sees digits and a fixed list of number words. It does not
  catch "one", "a few", "most" or a wrong claim that contains no number.
* `emails_sent_without_unsubscribe_in_window` reads the stored token. It does
  not open the delivered email.
* Bounces and replies are only as complete as inbound reading for the
  mailbox type (GAP-OUT-19, GAP-OUT-22).
* Spend is model spend. Paid lead-data credits are not in this report.
* Run it on its own session: a failed check rolls the session back, and a
  pause commits it.
* The `campaign_paused` webhook event for an audit's pause carries the
  control's own payload: `trigger: manual` and the reason "paused by user".
  `campaign_control.py` was not to be edited here.
* The pause is decided from findings computed a moment earlier. The campaign's
  state is re-read before acting; the numbers are not.
* PostgreSQL behaviour is not exercised; the suite is SQLite (R-G6).
