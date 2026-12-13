# Pain freshness — is the Pain live now, or old and already fixed

P7 of `docs/program/run-pipeline-v2/STEPS.yaml`. Service
`app/services/pain_freshness.py`, tests `tests/test_pain_freshness.py`. It
reads the store built in P0.3 (`docs/features/run-pipeline-v2-lead-evidence.md`).

**One module calls it: the scoring gate**, which takes its freshness decision
from `classify` so the two cannot disagree (`app/services/scoring_gate.py`
(rule_live_evidence)). No route, no task, no beat entry, no migration, no
setting registered. It makes no model call, opens no connection and **writes
no row**. The flag is a constant, default **off**. See WIRING at the end.

## The requirement

The owner, verbatim:

> it check The Problem The Problems It get the Pain it found is that real time
> or not because many time AI find Pain in leads but those are 3 -5 years old
> and already fixed Vectorae do no this Vectorae move forward with those leads
> who have Pain not solved yet and have fresh leads

and on the window (`docs/program/run-pipeline-v2/OWNER-ANSWERS.md`, `P7-A1`):

> < 90 days is correct

`app/services/pain_freshness.py` (FRESH_WINDOW_DAYS) is 90 and the comparison
is **strict**: 89 days is fresh, exactly 90 days is not. It is the same number
`app/services/job_posts.py` (WINDOW_DAYS) already uses for the same question,
and a test asserts the two agree.

## What it can and cannot know

This is the part not to skim.

`lead_evidence.observed_at` is when the thing was **seen** to be true. It is
**not** when the pain **began**. A broken booking form first noticed this
morning may have been broken for five years.

| The module CAN prove | How |
|---|---|
| "Seen unsolved within the last 90 days" | its **last unsolved sighting** is under 90 days before `now` (see "Which date an age is measured from"), no `fixed_at`, source has not reported it closed |
| "We saw it fixed" | `fixed_at` is set (`app/services/lead_evidence.py` (mark_fixed)) |
| "Its source says it is closed" | `detail_json["still_open"] is False` (a job post, `app/services/job_posts.py` (evidence_fields)) |

| The module CANNOT prove | Why |
|---|---|
| How old a pain is | Only a source that carries **its own** date says anything about that, and the only one today is a job post's employer-published date — which dates the **post**, not the need behind it |
| That a `stale` pain is fixed | `stale` means nobody has seen it unsolved for 90 days or more. An old problem nobody re-checked is stale and may be alive |
| That a `fresh_unsolved` pain is new | It was *seen* recently. The owner's "3 -5 years old" case is caught only when that old pain was **also** seen fixed, or has not been seen since |
| That an unsolved pain is still unsolved today | Nothing detects a fix yet (P5.4). `fixed_at` is empty on every row until something calls `mark_fixed` |

So the owner's bad case — old **and** already fixed — is refused when the fix
was recorded, or when the observation is itself 90 days old or more. A pain
that is five years old, never fixed and re-observed last week is
`fresh_unsolved`, and under his own sentence ("Pain not solved yet") that is a
lead to move forward with.

## Which date an age is measured from

A problem we keep seeing has two dates. `observed_at` is the **first**
sighting, and a re-sighting never moves it (`app/services/lead_evidence.py`
(record)). `detail_json["last_seen_at"]` is the **newest** sighting of it
still unsolved, which `app/services/website_problems.py` (reconcile) writes on
every reading that finds the problem again.

`classify` ages an unsolved item from the last time it was seen unsolved:
`last_seen_at` when present and usable, else `observed_at`. So a website
problem first seen 100 days ago and seen again this morning is
`fresh_unsolved` — it is exactly "Pain not solved yet". Before this fix it
was aged from `observed_at` alone, read `stale`, and the lead was held back.

Every result says which date was used and keeps both:

| Field | Meaning |
|---|---|
| `aged_from` | `last_seen_at`, `observed_at`, or `none` |
| `first_seen_at` | the row's `observed_at`: the first sighting, never lost |
| `seen_at` | the date the age was measured from |
| `last_seen_ignored` | why a stored `last_seen_at` was **not** used, when one was there |

A `last_seen_at` is ignored — and the row aged from `observed_at` — when it
is not a timestamp (`unreadable`), is earlier than the first sighting
(`before_first`), is after `now` beyond a day of zone skew (`in_the_future`),
or sits on a row whose date is the **source's** (`source_dated`): seeing a
200-day-old job post again today does not make it a new post, so an
`employer_posted` or `vendor_first_seen` row is aged by that date only. A
broken stamp can therefore never make an old pain fresh.

The scoring gate uses this same function and no rule of its own
(`docs/features/run-pipeline-v2-scoring-gate.md`, "One freshness rule").
Tested with the real writer in `tests/test_run_pipeline_v2_cross_module.py`.

## One observation: `classify`

`app/services/pain_freshness.py` (classify) takes one evidence row and an
injected `now`, and returns a verdict **with the basis of the date it used**.

| Verdict | Meaning |
|---|---|
| `fresh_unsolved` | seen unsolved strictly under 90 days ago |
| `stale` | not seen unsolved for 90 days or more |
| `solved` | seen fixed, or reported closed by its source. Decided **first**: solved beats fresh |
| `undated` | no date anybody stands behind. Never fresh |
| `future_dated` | dated more than a day after `now`. Not a date; never fresh |

| `basis` | What the date is | `source_dated` |
|---|---|---|
| `observed_at` | when **we** saw it. Says nothing about onset | False |
| `employer_posted` | the source's own publication date | **True** |
| `vendor_first_seen` | when a vendor's crawler first met it — can be long after it was posted | False |
| `none` | no date | False |

The last three are `job_posts.BASES` word for word (asserted equal; they are
literals here so the module imports no fetcher). A **vendor-first-seen date is
labelled as one** in every result and is never presented as the posting date.
A row whose detail says `date_basis: "none"` is `undated` even though the
column holds a timestamp, and an unrecognised basis string is read as
`observed_at`, never as something better.

The one-day future allowance is `job_posts`' own: a date-only stamp is
midnight in the source's zone, which can be most of a day ahead of UTC.

`now` must be timezone-aware and is always handed in. A test fails if the
module's source mentions a clock call. SQLite returns a UTC instant with no
offset, so a naive stored value is read as UTC.

## One lead, and a batch

`app/services/pain_freshness.py` (lead_verdict) and
`app/services/pain_freshness.py` (select). Only `pain`, `website_problem` and
`hiring_signal` rows count (`PAIN_KINDS`); funding, tech stack and news are
evidence about a company, not a problem it has.

| Decision | Reason | When |
|---|---|---|
| `advance` | `fresh_unsolved` | at least one fresh, unsolved pain |
| `hold_back` | `all_solved` | every pain on record was seen fixed or closed |
| `hold_back` | `all_stale` | setting the solved ones aside, a dated pain remains and none is fresh |
| `hold_back` | `only_undated` | setting the solved ones aside, nothing left has a usable date (undated or future-dated) |
| *policy* (default `advance`) | `no_evidence` | no pain observation on record at all |
| `hold_back` | `evidence_truncated` | the read stopped at the row cap and no fresh pain is in the part read (see "A truncated read") |

`select` returns the two lists in the order given, plus counts per decision
and per reason. It is two queries for the whole batch.

### A truncated read

One call reads at most `MAX_ROWS` (20,000) pain rows, newest first. It asks
for one row more than the cap, so "exactly the cap" and "more than the cap"
are told apart. When there were more:

* `Selection.truncated` is True, `truncated_reason` says so in words, and
  `counts["truncated"]` is how many leads are undecided;
* a lead with a fresh pain **in the part read** still advances — one is enough;
* every other lead is `hold_back` / `evidence_truncated` with
  `LeadVerdict.truncated` True. It is **never** `no_evidence`, `all_stale` or
  `all_solved`: its unread rows may include a fresh one.

Before this fix the cut was silent, and a lead whose rows fell beyond it read
as `no_evidence` — which under the owner's policy would advance it. The
caller settles the undecided leads by calling again with fewer of them; the
cap is a parameter (`max_rows=`) so a test can reach it with three rows.

**Tenancy (R-C4).** Both take `owner_user_id` and filter lead → strategy →
product → user before any evidence is read. `lead_verdict` raises
`LeadNotOwned` for another account's lead; `select` puts such a lead in
neither list and counts it under `not_owned`.

## The owner's decision, 2026-12-13 — the lead with no evidence

**A lead with no recorded pain moves forward.** Typed by the owner on 2026-12-13.
`app/services/pain_freshness.py` (NO_EVIDENCE_POLICY) is `advance`.

This is the common case: job posts are sparse for small contractors and most
leads have nothing on record. The first build defaulted to `hold_back`, the
literal reading of "move forward with those leads who have Pain not solved
yet", which would have held back nearly every lead — GAP-LV-16's shape, a
gate whose evidence the source cannot supply (M-52).

| Policy | What it does |
|---|---|
| `advance` (**default, the owner's decision**) | Holds back only what is **known** bad: solved, stale, undated. A lead nobody examined goes on, so "has a live pain" is not guaranteed for it |
| `hold_back` | The literal reading, still available: `no_evidence_policy="hold_back"` |

It stays a parameter of `lead_verdict` and `select`. Under either policy the
reason is `no_evidence`, so an advance of this kind is never counted as a
fresh pain, and the policy covers **only** the empty case: a lead whose only
pain is solved or stale is held back under both.

A read that was **cut short** is not the empty case; see "A truncated read".

## Not a send gate (R-L1)

This decides which leads a **pipeline stage** carries forward to enrichment
and scoring. It is not a send-time check and must not become one: every
freshness concept in this repo is a ranking or selection input that never
blocks a send (`app/services/signal_radar.py`, "NEVER BLOCKS A SEND").

* It changes no `Lead.status`, and cancels, holds or reschedules no message.
  A test snapshots every table before and after.
* The module contains no write call and no attribute assignment (AST test).
* It imports nothing from `app/workers`, `app/integrations` or the send-path
  services, and none of those files mentions it (source test).

"Held back" is therefore only a list the caller receives. What a stage does
with it is the caller's decision and must not be a status move to `dropped`:
a held-back lead today may have fresh evidence next run.

## Limitations

* Until the stages that write evidence are switched on, every lead on
  production data is `no_evidence`, and by the owner's decision advances.
* A wrong date in the store is trusted. The module checks shape, not truth.
* `fresh_unsolved` for a `hiring_signal` with `still_open: None` means nobody
  said it closed, not that it is open.
* A pain re-seen later stays fresh only if its writer records the
  re-sighting as `detail_json["last_seen_at"]`. `website_problems` does;
  an operator-entered `pain` row and a job post do not, and age from their
  own date.
* `last_seen_at` is trusted as written, within the checks above. A writer
  that stamps it without having re-observed the problem keeps a dead pain
  fresh.
* One call reads at most `MAX_ROWS` evidence rows; past that the result is
  marked truncated and the affected leads are undecided, not guessed.
* PostgreSQL was not run (offline suite is SQLite, R-G6); the queries are two
  plain `IN` selects.
* The test file is not sealed. If the stage ever refuses a lead in a way the
  founders class as a safety guard, sealing it is a gate PR (R-G5, R-G1).

## WIRING — what a later change must add

None of this is done here.

| What | Where | Default |
|---|---|---|
| Flag `pain_freshness_enabled` — **registered 2026-12-13** | `app/services/system_settings.py` (DEFAULTS); default pinned by `tests/test_run_pipeline_v2_flags.py` | **False** |
| The no-evidence policy, if the owner wants it switchable | same place, a string setting | `advance` (the owner's decision, 2026-12-13) |

`app/services/pain_freshness.py` (enabled) already reads the flag defensively:
an unregistered key, an unreadable table or any value that is not the bool
`True` is off.

The stage belongs in `app/workers/lead_tasks.py` (start_lead_chain), **after**
the stages that write evidence — the website stage (`read_lead_websites`),
then the job-post stage (P4.4) and the problem-detection stage (P5), neither
of which exists yet — and **before** `finalize_lead_batch`, which closes the
batch and scores it. Placed there, `select` tells finalize which leads to
score. It must start through `_run_stage` (M-107), return
`{"skipped": "disabled"}` while the flag is off, pass the batch's owner as
`owner_user_id` and one `now` for the whole batch, and record the counts on
the batch summary without overwriting `search_cursor` (M-107).

It must **not** be called from `app/workers/outreach_tasks.py`,
`app/services/sequence_engine.py` or anything else that schedules, renders or
dispatches a message, and when it is wired into `lead_tasks.py` that one file
is the single named exception to add to
`tests/test_pain_freshness.py::test_the_send_path_does_not_mention_the_module`
(`app.workers` is in its list) and
`::test_nothing_calls_it_yet` is replaced by a test of the stage.

## Wired 2026-12-13: RECORDED, acted on by nothing (still off)

`app/workers/lead_tasks.py` (record_pain_freshness_impl) runs as an optional
step of the finalize stage, before the batch is closed, only while
`pain_freshness_enabled` is stored `true`. It is not a Celery task of its own:
a new task name is unknown to the old worker during a deploy overlap (M-35),
and finalize already runs behind `_stage_may_run` (M-107).

* **Owner decision 2026-12-13: a lead with NO recorded pain moves forward.**
  The step passes `POLICY_ADVANCE` explicitly, which is also the module's own
  default since the same day. A verdict of `evidence_truncated` is stored as
  it is and is never read as "no evidence".
* Per lead, `leads.pain_freshness_json` (migration `0135_run_pipeline_v2_wiring`,
  not inside `enrichment_json`, M-52): `decision`, `reason`, `counts`,
  `no_evidence_policy`, `as_of`. Per batch, `summary_json["pain_freshness"]`
  with the selection's counts and `acted_on: false`; `search_cursor` is kept.
* **It changes no lead's status and holds nothing back.** What a HELD-BACK
  lead (every pain on record solved, stale or undated) then does is an OPEN
  owner decision; until it is made the verdict is only recorded.
* A step that raises is answered as `{"stopped": "stage_error"}` in the
  summary and the batch still finalizes (`app/workers/lead_tasks.py` (_v2_step)).
* It runs for every chain that ends in finalize: sourcing, import, resume and
  recovery.

`app/workers/lead_tasks.py` is the one send-path file that may name this
module (`tests/test_pain_freshness.py` names it).
