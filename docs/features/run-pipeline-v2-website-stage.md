# The website reader as a stage of the lead run

Phase P6 of `docs/program/run-pipeline-v2/STEPS.yaml`, steps **P6.1** and
**P6.2**. P6.3 — searching a domain for a lead that has none — is a separate
PR and is **not** in this change.

The owner's words: *"Then open every Website of those who have leads and
search domain for those who don't have websites"*. This is the first half.

## What already existed

Almost all of it. `app/services/lead_website.py` shipped 2026-12-07
(`docs/features/lead-website-reader.md`): it asks a host for `robots.txt`,
then its home page and at most two of its own linked pages, through
`safe_fetch.fetch_page` (R-L7), storing a fixed set of plain facts under
`enrichment_json["website"]`; it refuses a social host without a request
(R-L3), strips email addresses out of everything it stores, turns every
failure into a `status` with a fixed `reason`, and settles **one lead
completely before the next**. None of that is rewritten. What this change adds
is **where it runs**: the same reader, over the leads of **one batch**, as a
stage of the run, with a bound of its own.

## The stage

In `app/workers/lead_tasks.py`: `read_lead_websites_impl`, the task
`read_lead_websites` (`leadpilot.leads.websites`), which hands over with
`self.replace(...)` exactly as `find_missing_emails` does, and its place in
`start_lead_chain` — **after `verify_emails`, before `finalize_lead_batch`**.

Why there: the company domain the reader needs is put on the lead by the
find-emails stage, and `finalize_lead_batch` closes the batch and scores it, so
reading before it keeps the batch open while the reading happens. The import,
resume and recovery chains are deliberately **not** changed (R-C1): each
finishes one stalled thing cheaply, and adding a network stage to them is its
own decision. Reported, not done.

## It is still off by default

`website_reader_enabled` still defaults to **False**, and the stage returns
`{"skipped": "disabled"}` and fetches nothing while it is off. The default is
not changed here: moving a paid, network-touching path into the click is an
operator's decision, not a deploy's (M-81) — it is switched on in
`/admin/settings` with no deploy. No **sealed** test pins that default
(`tests/test_lead_website.py` asserts it and `evals/compliance_testset.yaml`
does not list that file), but it states the decision, and it stands.

## The per-batch budget (P6.2)

New setting `website_stage_fetch_budget`, default **100**, ceiling
`lead_website.STAGE_BUDGET_CEILING` (500).

* **0 means off.** `system_settings._coerce` refuses a negative integer, so
  `-1` is not storable and is unusable as an "unlimited" sentinel; `0` is what
  every numeric setting in that file already means by "off" (M-82). With a
  budget of 0 the stage fetches nothing, changes no lead, and still reports
  what it did not open.
* A bool or a negative in the row — only a hand edit or a migration can put
  one there — falls back to the **default**, never to "unlimited"
  (`lead_website.whole_number`, now shared by the sweep and the stage).
* The budget bounds the **batch**, not one run. There is no counter column:
  the leads that already hold a record carry the proof of what was spent, so
  the stage reads `budget - lead_website.batch_opened_count(...)`. A handover
  therefore cannot spend the budget a second time.

## Leads it did not open are reported, not dropped

`lead_website.batch_not_opened` returns two numbers, carried in the result.
`not_opened`: leads of this batch with a domain and still no record, because
the budget, the time share or the chunk stopped short of them. `no_domain`:
leads with no domain at all, so nothing to open — **P6.3's** input. Neither is
a failure and neither changes a lead; one the stage did not reach is exactly
as the verify stage left it. A DROPPED lead is in neither figure and is never
opened.

## One lead at a time, and the handover (M-92)

`WEBSITE_CHUNK` (100) and `WEBSITE_TIME_SHARE` (0.6 of
`settings.pipeline_step_timeout_seconds`) are the two bounds the find and
verify stages already carry. A run that uses its share, or fills its chunk,
raises `StageIncomplete` and the task replaces itself.

**There is no cursor, and that is the point.** The stored record *is* the
cursor: a lead already read no longer matches `batch_due_lead_ids`, so a
handover, a retry and a later run all pay for nothing they already have. The
first lead of a run is always settled before the clock is consulted, so a
handover cannot loop. `tests/test_website_stage.py` runs a 500-lead batch to
the end across five handovers, asserting every host was asked once.

## Why this stage can never fail a batch, and reads no breaker

`_run_stage` marks a batch `FAILED` on a stage's last retry, and a `FAILED`
batch stops that strategy being sourced (GAP-LV-18, M-46). A website that will
not load must not cost that: `lead_website.read` turns **every** failure into
a stored status and raises nothing but `SoftTimeLimitExceeded`, and one lead's
unexpected exception is caught in the loop and counted in `errors`. The
batch's heartbeat is written by `_stage_may_run` at the start (M-107) and
again on every per-lead commit, so a long read is not mistaken for a stall,
and a batch a person cleared is refused with `{"skipped": "cleared"}` before
any fetch.

M-90's rule is: stop on an open breaker or a 429, drop one lead on any other
4xx. Here there is **no provider** — every fetch goes to a *different* host
through `safe_fetch`, which has no circuit breaker, no shared quota and no
retry budget of its own. A 429 is that one site's answer about that one site,
stored as `http_4xx`, and the batch carries on; a retry budget shorter than a
breaker cooldown cannot arise here.

## UK Computer Misuse Act s.1, and R-L5

Unchanged, and restated because the reader now runs on every batch rather than
on an operator's hourly sweep: this is a plain `GET` of pages the site itself
links. `robots.txt` is read first and obeyed. No admin path is probed, no URL
is guessed, nothing is scanned and no login is attempted — a page carrying a
password input is recorded as `login_page` and abandoned. Only a **path** is
ever taken from a page's own anchors; the host is always the lead's own.

Nothing here puts page text in front of a model: `lead_website.prompt_context`
is still called by nobody, and `tests/test_lead_website.py` now asserts that
directly.

## The one existing test that changed

`tests/test_lead_website.py::TestPromptContext::test_it_is_wired_into_no_prompt_and_no_score`
pins which modules may import `lead_website`. The allowlist grew by exactly
one entry, `workers/lead_tasks.py`, and the requirement that changed is named
in the test (M-62): P6.1 moves the reader into the run. What the test protects
is unchanged and now asserted more tightly — a prompt or scoring caller still
turns it red, and it also asserts `lead_website.prompt_context` is called by
nothing. This is a deviation from P6.1's acceptance wording, which asked for
that file green **unchanged**: adding a caller and leaving an allowlist of
callers untouched is not possible. The command is green and the assertion is
stricter, not weaker (R-G2).

## Open, reported not fixed (R-C1)

* The import, resume and recovery chains do not read websites.
* Nothing reads the stored record yet: no score, no prompt, no copy. P5
  (`website_problem`) is the phase that would.
* The record still lives in `enrichment_json["website"]`, which
  `app/workers/lead_tasks.py` can rewrite wholesale (M-52, M-57). A dated
  evidence store (`app/services/lead_evidence.py`) is being built separately;
  the record should move there, and this change deliberately does not touch
  that file or import from it.
* A lead with no domain is counted and left alone — P6.3 answers it.

## Amended 2026-12-13: it is now unable to fail a batch, and a run stores something or stops

A review found the heading above was a statement, not a property. Two defects,
both fixed with a test that failed first
(`tests/test_run_pipeline_v2_lead_chain.py`):

* **A. An escaping error still failed the batch.** `SoftTimeLimitExceeded` with
  nothing stored, and any exception outside the per-lead `try`, reached
  `_run_stage`, which wrote `batch.error`, retried, and on the last retry set
  `BatchStage.FAILED`. The task now runs through
  `app/workers/lead_tasks.py` (_run_stage) with `optional=True`: the error is
  rolled back, logged by its class only, and answered as
  `{"stopped": "time_limit" | "stage_error", "error_class": ...}`. No retry, no
  `batch.error`, never FAILED, and the chain goes on to finalize. Mandatory
  stages are unchanged (a control test pins that they still fail their batch).
* **B. A lead whose read raised left no record**, so a chunk of such leads was
  selected again on every handover, for ever. Such a lead now gets the reader's
  own failure record, status `error`, reason `unexpected`
  (`app/services/lead_website.py` (mark_unreadable)), in a commit of its own.
  A handover is raised only when the run stored at least one record; a run
  that stored none (even the mark failed, counted as `unmarked`) ends with
  `stopped: "no_progress"` instead of handing over. Every stored record spends
  the per-batch budget, so the handovers of one batch are bounded by it.

Not changed: the result's keys on a clean run, the reader, the budget, the
flag (still off).
