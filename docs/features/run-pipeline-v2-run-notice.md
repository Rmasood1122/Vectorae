# Run notice: the kickoff mails and the weekly update

Phase P2 of `docs/program/run-pipeline-v2/STEPS.yaml`, steps **P2.3**, the
send half of **P2.4**, and the compose-and-send half of **P2.5**. Nothing here
is wired into a run, a task or a schedule, and everything is **off by
default**: the owner said *"Build it But turn off in Production"*.

The owner's words: *"it sends mails to owner and Manager with full Details what
happen when happen ho do what will happen next what Manager or Owner do next
steps for Them and Tell That Vectorae send them weekly Update for This Run"*.
His answer 5: *"two tailored mails"*.

## The two kickoff mails

`app/services/run_notice.py:210` (send_kickoff) mails the strategy's owner and
**every** mailable manager of the owner's workspace, each their own mail. Who
they are is decided by `app/services/run_recipients.py:83` (recipients_for)
(`docs/features/run-pipeline-v2-run-recipients.md`).

**All managers (owner decision, 2026-12-13).** When a workspace has several
managers, all of them are mailed, not only the longest-standing one. A manager
whose account is suspended or whose address is unverified is not a recipient
and takes no claim.

Both mails have the same five sections, in the owner's order:

| Section | Source |
|---|---|
| What happened | The run's own result, through a whitelist |
| When | `started_at`, in the reader's time zone, the zone always named |
| Who started it | The starter's display name or their part in the workspace; never an address |
| What happens next | Fixed, conditional sentences, ending with the weekly-update promise |
| Your next steps | A list per reader, each a link to a page the web app has |

They differ by reader in the greeting, the opening line, the subject and the
next steps: `app/services/run_notice_template.py:54` (NEXT_STEPS).

**No manager.** The owner gets **one** mail that also carries the manager's
next steps and says the workspace has no manager. The owner is told in the
manager's place, not mailed twice.

## What a mail may say (D1/D4)

`app/services/run_notice_template.py:139` (happened_lines) writes a sentence
saying a step ran only when the result says it ran. A step that was off,
refused or failed gets no such sentence, and a failed step is named as failed.
With no result the mail says nothing else had finished. No model writes any of
it.

## What a mail never carries (R-S5)

No lead's name, company, address or phone, and no recipient's address. The
result is never copied as text: statuses are compared with known values,
numbers are coerced, and step names must match
`app/services/run_notice_template.py:93` (_STEP_NAME). The product's name and a
person's display name are flattened to one line by
`app/services/run_notice_template.py:112` (clean) before they reach a subject,
and escaped in the HTML part.

## Sending

- **Transport.** The account-email gateway,
  `app/services/email_sender.py:328` (send_email): the one that carries
  verification and onboarding mail. These are service messages to the
  account's own people. No lead is involved and no outreach channel is used.
- **Off by default.** `enabled` defaults to `False`; while it is `False`
  nothing is read and nothing is sent. The module reads no setting itself.
- **Never stops a run.** `app/services/run_notice.py:122` (deliver) does not
  raise. A failed lookup, render or send is an outcome in the returned dict,
  named by role (`failed: ["manager"]`) and, for managers, per person in
  `managers` (user id → outcome).
- **Once per run, recorded before the send (M-110).** The caller owns the run
  record, so the caller passes `claim(run_id, key) -> bool` and
  `release(run_id, key)`. `claim` runs before the mail is handed over; `False`
  means `already_sent`. A failed send calls `release`. **With no `claim` there
  is no once-only guarantee.**
- **One claim per recipient.** `app/services/run_notice.py:110` (claim_key):
  `kickoff:owner` and `weekly:<week>:owner` for the owner;
  `kickoff:manager:<user id>` and `weekly:<week>:manager:<user id>` for each
  manager. When one manager's send fails, only that manager's slot is
  released, so a retry mails that manager alone and nobody twice. The widest
  key is 56 characters (a four-digit week); the function refuses one over 60,
  the width of the key column the caller stores it in.

Outcomes: `off`, `sent`, `already_sent`, `partial`, `failed`, `no_recipient`
for the call. `owner` is the owner's own (also `not_eligible`); `manager` sums
up the managers (`no_manager` when there is none, `partial` when some were
sent and some failed); `managers` holds each manager's.

## The weekly update

`app/services/run_notice_template.py:49` (WEEKLY_PROMISE) is the sentence both
kickoff mails carry. `app/services/run_weekly_digest.py:255` (send_weekly) is
what keeps it, and a test fails if the sentence exists without the sender.

- **Per strategy, not per click (owner decision, 2026-12-13).** There is one
  weekly mail per **strategy**, however many times Run Pipeline was clicked
  for it. The claim enforces that and the caller owns the claim, so the
  caller must pass two things to `send_weekly`:
  `claim_scope=strategy_claim_scope(strategy)`
  (`app/services/run_weekly_digest.py:168` (strategy_claim_scope), the string
  `strategy:<id>`, 45 characters) — `claim` and `release` are then called
  with that scope in place of the run id, so every run of the strategy shares
  one slot per week and recipient — and **one** `started_at` per strategy
  (its first run's), or two runs would count different weeks. Without
  `claim_scope` the claim stays per run and two clicks are two weekly mails.
- **How long (owner decision, 2026-12-13): "until strategy is stopped ended
  or deleted".** `app/services/run_weekly_digest.py:126` (stop_reason) is a
  pure function of the strategy; `send_weekly` returns the status `ended`
  with a `reason`, sends nothing and takes no claim, when the strategy is:

  | `reason` | Read from |
  |---|---|
  | `deleted` | the strategy row is gone (or `None` was passed) |
  | `stopped` | `campaign_state == "stopped"`, the terminal state `campaign_control.stop` writes |
  | `ended` | `status` is `failed`, or the strategy has sequences and every one is `completed` |

  A **pause** (`paused_manual`, `paused_bounce_rate`) is resumable and is not
  a stop: updates continue through it. Nothing is remembered — the question
  is asked at every call, so a strategy that becomes live again is reported
  on again. Both kickoff mails and every update say so in words.
- **When.** `app/services/run_weekly_digest.py:115` (week_due): week N ends
  N x 7 days after the run started. The latest finished week not yet sent is
  due, so a sweep that missed three weeks sends one update. No week ending
  after `ends_at` is due.
- **Who.** The kickoff's readers — the owner and every manager — through the
  same `deliver`.
- **What.** `app/services/run_weekly_digest.py:181` (counts_for): counts for
  one strategy, filtered by the strategy and by its owner in every query
  (R-C4). Two are for the week (leads added, messages sent); six are where
  things stand now. Counts passed in by the caller go through the same
  whitelist, `app/services/run_weekly_digest.py:98` (COUNT_KEYS).

## Logging (R-S1)

Run id, strategy id, reader's role, outcome, and an exception's type. Never an
address, a name, a subject, a body or an exception's text. Asserted over
`caplog` and structlog's capture together (M-108).

## Limitations and open decisions

- **Wired 2026-12-13, both switches off.** `run_notice_enabled` and
  `run_weekly_digest_enabled` (`app/services/system_settings.py` (DEFAULTS)).
  The modules still read no setting themselves; their callers do.
  - *Kickoff.* `app/services/pipeline_run.py` (run) -- the one service behind
    the route, both connector tools and the daily auto-run -- sends it after
    the run's steps, when `run_notice_enabled` is on. Claims are
    `pipeline_claims` rows under the run (`kickoff:owner`,
    `kickoff:manager:<user id>`), so a retry mails nobody twice. A notice that
    fails is logged and never fails the run. A run that RAISES sends no
    kickoff. The mails are sent inside the request or task that ran the
    pipeline. Tests: `tests/test_run_pipeline_v2_run_record.py`.
  - *Weekly update.* Task `app.workers.run_report_tasks.weekly_run_digest`,
    beat entry `run-weekly-digest`, daily at 12:02 UTC
    (`app/workers/run_report_tasks.py` (weekly_digest_impl)). It walks
    strategies that have a recorded run; the strategy's clock is its FIRST
    recorded run and claims are under the strategy, so there is one update a
    week per reader however often Run Pipeline was pressed. Off = the task
    returns `{"status": "disabled"}`. Tests:
    `tests/test_run_pipeline_v2_reports.py`.
  - *The promise needs both switches.* The kickoff mail promises a weekly
    update; with `run_notice_enabled` on and `run_weekly_digest_enabled` off
    that promise is not kept. Switch them on together.
- **No stored "last week sent".** The task does not pass `last_week_sent`; the
  per-week claim is what stops a second send. A week whose every mail failed
  is tried again on the next daily sweep, until a later week is due.
- **The figures are the strategy's, not one run's.** No row records which run
  added a lead, so the update says so in its own text.
- **`ends_at` is still honoured** when a caller passes one: no week ending
  after it is due. With the lifetime rule above a caller has no need to.
- **What "ended" means is this build's reading of the owner's word.** No
  column says a strategy has ended. `failed` and "every sequence completed"
  are the two states in which nothing further can happen; if he means
  something else it is one function to change.
- **Per strategy holds only if the integrator passes `claim_scope`** and a
  durable `claim`. The mail still names the run id it was sent for.
- **A manager added after the kickoff** gets the next weekly update and,
  if the kickoff is retried under the same `claim`, the kickoff too: their
  slot was never taken.
- **Current-status counts move.** "Leads verified and waiting now" is a
  reading at send time, not a total for the week.
- **These mails pass no send cap, approval or review queue** (P2-A6 is open).
- Not sent through any real provider (R-S6).

## Tests

`python3 -m pytest tests/test_run_notice.py tests/test_run_weekly_digest.py -q`
(24 and 34 tests).
