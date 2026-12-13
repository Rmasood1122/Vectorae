# Pain freshness — is the Pain live now, or old and already fixed

P7 of `docs/program/run-pipeline-v2/STEPS.yaml`. Service
`app/services/pain_freshness.py`, tests `tests/test_pain_freshness.py`. It
reads the store built in P0.3 (`docs/features/run-pipeline-v2-lead-evidence.md`).

**Nothing calls it.** No route, no task, no beat entry, no migration, no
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
| "Seen unsolved within the last 90 days" | `observed_at` under 90 days before `now`, no `fixed_at`, source has not reported it closed |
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
| *policy* | `no_evidence` | no pain observation on record at all |

`select` returns the two lists in the order given, plus counts per decision
and per reason. It is two queries for the whole batch.

**Tenancy (R-C4).** Both take `owner_user_id` and filter lead → strategy →
product → user before any evidence is read. `lead_verdict` raises
`LeadNotOwned` for another account's lead; `select` puts such a lead in
neither list and counts it under `not_owned`.

## OWNER DECISION — the lead with no evidence

This is the common case **today**: nothing writes `lead_evidence` yet, and job
posts will be sparse for small contractors. It is a named constant and a
parameter (`NO_EVIDENCE_POLICY`, `no_evidence_policy=`), not a silent choice.

| Policy | Reading | Consequence |
|---|---|---|
| `hold_back` (**default**) | Literal: "move forward with those leads who have Pain not solved yet". No pain on record is not that | With today's evidence supply this holds back **nearly every lead**. It is GAP-LV-16's shape — a gate whose evidence the source cannot supply (M-52). Nothing would be sourced onward until P5/P4.4 write evidence |
| `advance` | Hold back only what is **known** bad: solved, stale, undated | The pipeline keeps running; the stage removes leads with a known-dead pain. A lead nobody examined goes on, so "has a live pain" is not guaranteed for it |

Under `advance` the reason stays `no_evidence`, so it is never counted as a
fresh pain, and the policy covers **only** the empty case: a lead whose only
pain is solved or stale is held back under either policy.

The default is the conservative reading because it is what his sentence says.
**Do not switch the stage on with the default until the coverage figure
(STEPS.yaml P7.2) is known.** That measurement is not made here.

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

* Nothing writes pain evidence and nothing detects a fix, so on production
  data today every lead is `no_evidence`.
* A wrong date in the store is trusted. The module checks shape, not truth.
* `fresh_unsolved` for a `hiring_signal` with `still_open: None` means nobody
  said it closed, not that it is open.
* A repeated `observed_at` (same instant re-recorded) is one row by the
  store's unique constraint, so a pain re-seen later needs a new observation
  to stay fresh; whether writers will do that is theirs to decide.
* One call reads at most `MAX_ROWS` evidence rows.
* PostgreSQL was not run (offline suite is SQLite, R-G6); the queries are two
  plain `IN` selects.
* The test file is not sealed. If the stage ever refuses a lead in a way the
  founders class as a safety guard, sealing it is a gate PR (R-G5, R-G1).

## WIRING — what a later change must add

None of this is done here.

| What | Where | Default |
|---|---|---|
| Flag `pain_freshness_enabled` — **registered 2026-12-13** | `app/services/system_settings.py` (DEFAULTS); default pinned by `tests/test_run_pipeline_v2_flags.py` | **False** |
| The no-evidence policy, if the owner wants it switchable | same place, a string setting | the owner's answer |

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
  The step passes `POLICY_ADVANCE` explicitly. The module's own default
  (`hold_back`) is unchanged.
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
