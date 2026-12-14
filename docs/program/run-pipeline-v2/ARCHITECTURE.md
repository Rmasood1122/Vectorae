# Run Pipeline v2 — architecture and design rationale

Companion to `STEPS.yaml` (the decomposition the tracker consumes). This file is the
reasoning: which seam each phase attaches to, what must be new, where the owner's
requirement cannot be built as worded, and what the architecture can sustain today
against what was asked for.

Every `path:line` below was opened in this session or is carried from
`docs/program/run-pipeline-v2/R1-codebase-inventory.md`, whose citations were spot-checked
here (`app/services/lead_website.py`, `app/workers/website_tasks.py:60`,
`app/services/signal_radar.py:25` (NEVER BLOCKS A SEND), `app/services/fpta_scoring.py:462` (_resolve),
`app/services/adversarial_review.py:17`, `app/services/domain_lookup.py:455`,
`frontend/src/app/(app)/pipeline/page.tsx:246`, `app/services/notifications.py:221`,
`app/config.py:144`, `:150`, `:167`, `:178`, `app/workers/outreach_tasks.py:3187`).

This document plans only. No feature code was written for it, and nothing here is built.

**P0 is a proposal, not a schedule.** The owner's plan is fourteen phases
(`PLAN-OF-RECORD.md` G4: any fifteenth phase is invented scope). P0 — the orchestrator
seam, the run record and the evidence store — is this architect's own addition, offered
because the owner's global constraint is *"i want this workflow Behind Every Run Pipeline
Button"* and the existing button cannot carry fourteen phases as it stands. It is
recorded in `STEPS.yaml` as `status: blocked`, `blocked_by: [OWNER-DECISION-P0]`, and it
is NOT scheduled as approved. Section 3a states exactly what breaks if it is not built
first, so the owner can decide rather than inherit the decision.

**Every `owner_requirement` in `STEPS.yaml` is the owner's verbatim text**, copied from
`PLAN-OF-RECORD.md`. The architect's reading of each phase sits in a separate
`restatement` field, marked non-authoritative. Where the two disagree, the owner's words
win. Five readings in an earlier draft of this file silently answered a question the
owner had left open — the age threshold in P7, the hold-or-notify clause in P12, what the
AI fixes in P10, the P5/P6 boundary, and sourced-versus-delivered in P3. Those readings
are withdrawn and each open question now sits in that phase's `blocked_by`.

---

## 1. The seam everything attaches to

Today's Run Pipeline is `app/services/pipeline_run.py` (`run`, line 623) and it is
**four steps**:

1. **sourcing** — start one discovery batch unless one is in flight or it is refused
   (`_source` → `lead_tasks.start_discovery_batch`);
2. **enrolment** — enrol verified, not-yet-enrolled leads into a standing sequence
   (`standing_enrollment.enroll_new_leads`);
3. **autopilot** — nudge it and report the true result (`autopilot_tasks.enqueue_advance`);
4. **dispatch** — hand this strategy's due messages to sending
   (`dispatch_due_messages_impl(..., strategy_id=...)`).

Three callers share it and must keep sharing it (M-93): the REST route
`POST /strategies/{id}/run-outbound` (`app/api/strategies.py:740`), the connector tool
`run_outbound` (`app/mcp/tools/campaigns.py:473`) and
`run_outbound_in_workspace`. All three go through `pipeline_run.run`, and the rate
limit, the ownership check and the refusal (`pipeline_run.refusal`) live in the service
or just above it, so a route and a tool cannot drift.

### Why the orchestrator is extracted first (P0.1)

`run` is already a 120-line function holding four inlined steps, their error handling,
their result keys and the English summary. Adding ten more phases to it produces one
function nobody can review and one PR nobody can land under R-C2's 800-line cap. So
P0.1 extracts the **existing four** behind one contract — `PipelineStep.run(ctx) ->
StepResult` — and a **declared** registry, changing no behaviour. The declared order is
the point: today the order is implicit in statement sequence, and the ordering
constraints are real (sourcing must release its strategy row lock before enrolment's
launch gate, or the daily job waits on it — the reason `_source` commits before
returning).

Three properties of today's `run` are load-bearing and the contract must preserve them:

- a step that raises is recorded **by name**, never by exception text, and the later
  steps still run (`_step`) — a batch that was started must not be hidden behind a 500;
- `ComplianceError` is **never** caught (R-L6);
- the run reads the clock **once** and hands the same instant to every step.

`StepResult` therefore carries `status`, a stable `reason` string, a person-facing
`message` and nothing else; the orchestrator owns the rollback, the error list and the
summary. Routers keep validating, authorising and delegating only (CONN-SERVICES).

### Boundaries of the new services

| New service | Owns | Does not own |
|---|---|---|
| `pipeline_stages/*` | step contract, registry, per-step error isolation | any business rule |
| `run_recipients` | resolving owner and manager **addresses** for a workspace | sending |
| `run_notice`, `run_weekly_digest` | what a run says, to whom, once | what a run did |
| `lead_evidence` | dated, sourced per-lead evidence rows, merged not assigned | judging the evidence |
| `website_problem` | what counts as a problem, and the solved/unsolved verdict | fetching (that is `lead_website`) |
| `pain_freshness` | how old the evidence is and whether it was resolved | whether that refuses a lead |
| `score_adjudication` | detecting heuristic-vs-model disagreement | deciding scores deterministically (that is `lead_scoring` / `fpta_scoring`) |
| `send_health`, `send_health_rca` | weekly volume, the capacity ceiling, the causes | sending |
| `audit_panel/*` | seven audit subjects and their collectors | mailing (that is `run_recipients` + `run_notice`) |
| `inbound_match` | what an inbound mail was matched by, recorded | routing (that is `route_inbound_impl`, unchanged — R-L1) |

Nothing above adds a send path or touches a send-time gate. P13's folder work hands
every message to the **existing** `route_inbound_impl`, exactly as `smtp_inbox` and
`ms365_inbox` already do, so no compliance code is in any diff (R-L1).

---

## 2. What the architecture can sustain today, against what was asked for

This section exists because three phases (P3, P11, P12) are specified in volumes, and
the volumes do not fit the machine. These are measured numbers, not estimates.

**The owner's bar: 22,500 emails a week = 3,214 a day.**

| Constraint | Measured value | Source |
|---|---|---|
| Gmail per-mailbox daily cap | 100 | `app/config.py:144` |
| Microsoft 365 per-mailbox daily cap | 100 | `app/config.py:150` |
| Custom SMTP warm-up | 5 → 10 → 15 → 20, unlocks at 29 days | `app/services/custom_smtp_service.py:243` |
| First touches per account per sweep | ~30 (60 s stagger inside a 30 min sweep less a minute) | `app/workers/outreach_tasks.py:3187`, `app/config.py:167`, `:178` |
| First touches per account per day | ~1,440 (48 sweeps) | derived from the two rows above |
| Enrolment per sweep | 50 recipients, 3 per company | `app/services/system_settings.py:324`, `:327` |
| Lead supply per run | paced 50; ceiling 200; daily auto-discovery 500 | `system_settings.py:608`, `app/config.py:109`, `lead_tasks.py:1528` |
| Review queue | `send_review_enabled` and `send_review_vip_titles` both default **True** | `app/services/system_settings.py:173`–`:182` |

Four consequences the decomposition is built around:

1. **3,214/day needs roughly 32 fully-warmed mailboxes**, and a brand-new mailbox
   contributes 5/day in its first week. Until the mailbox fleet is multiplied, P12's
   rule reports "unhealthy" every week and P12.5's root-cause analysis returns the same
   cause every week. That is why P12.2 exists: the report must distinguish *below the
   bar* from *cannot reach the bar with these mailboxes*, or it becomes a weekly alarm
   that tells nobody anything. Reporting a capacity fact as a fault is how an alarm gets
   ignored (M-36's lesson in a different costume).
2. **The first-touch stagger is per account**, so one account cannot exceed ~1,440
   openers a day however many mailboxes it holds. The bar needs more than one sending
   account, or a different stagger — a product decision, not a bug.
3. **3x leads do not become 3x sends.** P3 multiplies the lead supply; enrolment is
   capped at 50 recipients and 3 per company per sweep, and the review queue holds what
   gets through. STATUS.md records 354 messages already held across two workspaces
   because `send_review_vip_titles` defaults True and this account's ICP *is* owners and
   founders, so every real contacted-lead title trips `vip_title()`. Tripling sourcing
   while the brake is on buys more held leads, and pays providers for them.
4. **"Each lead sends at that time" (P11) is not true today and P11 does not make it
   true.** After `send_time.place` chooses the instant, the message still passes the
   stagger, `override_hold` (`app/services/send_time.py:874`), the daily send approval,
   the review queue, the mailbox caps and five copy guards
   (`generated_copy_guard` check / check_attachment / check_research / check_signoff /
   check_placeholder), **four of which hold the message and move `scheduled_at`**. P11.1
   writes that list down rather than letting the owner read "the AI sets the time" and
   believe the time is kept.

---

## 3a. What breaks if P0 is not built first

P0 is not a prerequisite in the sense that nothing else can start. P1, P6 and P9 are
sized to land without it, and they are the three that unblock sending soonest. What P0
buys is that the other eleven phases have somewhere to attach. Without it:

- **`pipeline_run.run` grows by accretion.** It is already a 120-line function with four
  inlined steps, their error handling, their result keys and the English summary. P2,
  P3, P4, P5, P6, P7, P8, P10, P11 each add a step. Adding them in place produces one
  function nobody can review and, past about the third, a PR nobody can land under
  R-C2's 800-line cap. The work still gets done; it gets done as a sequence of edits to
  one function, each of which touches every other phase's lines.
- **P2, P12 and P14 have no run to refer to.** All three report on *a run*: the kickoff
  mail says what happened in this run, the weekly digest continues *this run*, the audit
  reports daily. Without `pipeline_runs` (P0.2) there is no id to key any of them on, so
  each phase invents its own correlation — three different answers to the same question,
  which is the `GAP-OUT-15` shape (one boolean standing in for three distinct states).
- **P5, P7, P8 and P10 share one unsolved problem: dated, sourced per-lead evidence.**
  P5 detects a problem, P7 asks how old it is and whether it was fixed, P8 adds social
  activity, P10 adjudicates over the lot. Today the only store is
  `leads.enrichment_json`, and `app/workers/lead_tasks.py:379` rewrites that whole blob
  per stage (the M-52 shape), so two stages writing concurrently lose each other's keys.
  Without `lead_evidence` (P0.3) each of those four phases either adds its own column or
  writes into the same blob, and **P7 is not answerable at all** — nothing in the
  repository today records that a detected problem was later fixed, which is precisely
  what the owner's `Pain not solved yet` asks.
- **Erasure drifts.** `lead_evidence` is lead PII with a retention obligation. P0.3
  wires it into `account_erasure` in the same PR and keeps the two sealed erasure suites
  green. Four phases each adding their own store means four chances to miss that, and a
  miss is silent.

So the honest statement is: skipping P0 does not block the work, it converts a 1,490-line
foundation into roughly the same volume of line-by-line additions to one function plus
four incompatible evidence stores, and it leaves P7 unbuildable. That is the trade; the
owner makes it.

---

## 3. Per-phase: extend, build, or cannot be built as worded

### P1 — select a strategy. **A behaviour change, not an addition.**

The service, route, rate limit and refusal are reusable unchanged, and both connector
tools already take a required `strategy_id`, so they satisfy P1 by construction. The
work is entirely in front of the click, and it is a *removal*: the Pipeline page today
loops over **every** strategy (`frontend/src/app/(app)/pipeline/page.tsx:246`), one
`POST /strategies/{id}/run-outbound` each. Each of those calls can start paid sourcing.
So P1.1 reduces spend and surprise at once, and any existing assertion that pinned the
fan-out is inverted with the changed requirement named (M-62), never deleted (R-G2).
`listStrategies()` is itself paginated, so the picker pages to completion (M-97).

### P2 — email the Owner and the Manager. **The mechanism exists; the recipient does not.**

Reusable: the transactional gateway `email_sender.send_email` (`:328`), the
once-per-period claim pattern from Pilot Mode (`app/services/pilot_mode.py:622`), and
the Manager **role** (`app/services/rbac.py:26`).

Missing, and this is the finding that reshapes three phases: **nothing in the repo
resolves a manager's email address.** `workspaces.approvers`
(`app/services/workspaces.py:174`) returns `user_id`s, its one caller is a Firebase push
for sequence-launch approval (`app/api/sequences.py:819`), and `notifications.py` is
push, not mail (`app/services/notifications.py:221`). The only multi-recipient mail list
in the product is a deployment-wide config string (`call_sheet_recipients`), not
role-derived. So `run_recipients` (P2.1) is a **shared prerequisite**, modelled once and
depended on by P2, P12.3 and P14.4 rather than written three times.

**Escalate, do not decide:** a workspace has exactly one owner, enforced by a unique FK
(`app/db/models.py:3894`), but **any number of managers**. The owner's words say "the
Manager", singular. All of them, a nominated one, or a per-strategy choice are three
different products and an agent must not pick (R-C1). That is P2.2, blocked.

**The weekly promise is a correctness constraint, not a feature.** The notice must say
"Vectorae will send weekly updates for this run". If the sender does not exist, the
product has published a false claim (D1/D4). So P2.5 ships the weekly digest, and
`test_the_promise_sentence_has_a_sender` greps the template for the promise and fails
while the sender module is absent. One beat entry only (M-37).

### P3 — 3x the lead target. **Trivial arithmetic, non-trivial consequences.**

Three different "how many leads" numbers already disagree: paced per-run **50**
(`system_settings.py:608`), the deployment ceiling **200** (`app/config.py:109`), daily
auto-discovery **500** (`lead_tasks.py:1528`). Run Pipeline reads `lead_target.per_run`
(`pipeline_run.py:416`). Which of the three "3x" multiplies is the owner's call (P3.1),
and switching it on is a spend decision (P3.3, blocked), bounded by section 2 above. The
multiplier ships at default 1 so deploying it changes nothing; `0` means off, never
`-1`, because `system_settings._coerce` refuses a negative integer (M-82).

### P4 — job posts. **0% built, and the obvious source is forbidden.**

No job-board integration of any kind exists in `app/`. The nearest thing is Signal
Radar's `HIRING` signal (`app/services/signal_radar.py:49` (HIRING)), which is **Apollo
six-month headcount growth** re-shaped from data already stored and dated at
`lead.created_at` because it carries no date of its own — not a job posting, and not
even refreshed, since sourcing went dataset-only (GAP-LV-24). LinkedIn is refused
outright (R-L3), and naming a removed provider even in a comment breaks the sealed
`tests/test_linkedin_guard.py` (M-34). So P4.2 defines the contract and an offline fake
with **no provider named**, and P4.3 is blocked on the founder approving a dependency,
a licence and a per-call price (R-C3).

The stage shape is not negotiable: one lead settled completely before the next, with
`StageIncomplete` + `task.replace` handover. A stage that makes one pass over a whole
batch cannot be resumed and cannot finish — it killed `find_emails` on ~140 dataset
leads and paid for the same lookups on every retry (M-92, GAP-LV-19).

### P5 and P6 — websites. **The reader exists; the judgement does not.**

I initially planned a new `safe_fetch` wrapper. That was wrong: `app/services/lead_website.py`
already reads a lead's own site — robots-respecting (`:421` `_robots`), at most 3 pages,
through `safe_fetch` (R-L7) — and stores title, description, a 3,000-character text
excerpt, social links, tel links and JSON-LD on `leads.enrichment_json["website"]`
(`:57` `KEY`), with a fixed reason vocabulary for every failure mode (`:68`). It is
reusable as-is.

Two real gaps:

- **It is not in the run.** It is an hourly beat sweep that returns early while
  `website_reader_enabled` is not True (`app/workers/website_tasks.py:60`,
  `app/workers/celery_app.py:626`). So a Run Pipeline click reads no website at all.
  P6.1 moves it into the chain as a per-lead stage. This is a paid, network-touching
  path moving into a user-triggered click, which is why it is its own PR with a
  "Why one PR" paragraph and a per-batch budget (P6.2) landing beside it.
- **Nothing detects a problem.** The stored `status`/`reason` describe *our fetch*, not
  the site's quality. `score_page_seo` (`app/services/website_builder.py:487`) cannot be
  reused: it scores our own generated marketing pages and takes raw HTML, while
  `lead_website` stores a text excerpt (`:61`).

The domain-search half of P6 is already wired: `domain_lookup.resolve_domains`
(`:431`) looks a domain up by business name through the verifier's `find_domain`, with a
name-match gate (`:69`) and a geography gate (`:177`), one lead at a time immediately
before that lead's email search. But it selects only
`Lead.source == "dataset"` **with `Lead.email IS NULL`** (`:455`), so a lead that already
has an email never gets a domain — and therefore has no site to open. P6.3 widens that
scope and keeps M-57's recorded geography basis byte-identical, because each widened
lead is one more paid Hunter domain-search call (and Hunter bills per resolving domain
regardless of limit — a measured fact in this repository's memory notes).

**Blunt, on P5 and M-86.** Building a prospect-facing website audit makes the premise
behind `check_research` **product-false**. M-86 and GAP-OUT-07 record that an attachment
claim is *structurally* false (`send_email` cannot carry a file) while a research claim
is only *product*-false: "build a pre-send audit step and the claim becomes honest and
the guard becomes wrong." P5 is that step. The uncomfortable part is that
`tests/test_generated_copy_guard.py:683` pins the premise by scanning `app/` for
identifiers containing `screenshot` / `visibility_audit` / `serp_` — so a module named
`website_problem` passes the test **while making its reasoning stale**. A green test
here is not reassurance, and P5.2 records that in the spec rather than letting the next
reader infer safety from a passing suite. The guard keeps holding any claim no evidence
row supports; whether its wording is now too strict is reported, not changed (R-C1).

### P7 — pain freshness. **Internally inconsistent as worded, and it reverses a convention.**

The owner's words:

> "pain freshness: reject pain that is 3-5 years old and already fixed; proceed only
> with leads whose pain is fresh and unsolved"

These are two different gates and they cannot both be the rule.

- The first clause rejects a **conjunction**: old **and** fixed. A problem found four
  years ago and still unfixed passes it.
- The second clause admits only `fresh AND unsolved`, which rejects three cases: old and
  fixed, old and unsolved, **and fresh but fixed**.

The second is strictly stronger and makes the first redundant. If the second is meant,
the first sentence is noise; if the first is meant, the second overshoots. An agent
choosing between them is inventing a product rule, so P7.4 is blocked pending the
owner's answer. "3-5 years" is also a range, not a threshold: 3 or 5 is a different
population.

Second conflict, independent of the wording. **Every freshness concept in this
repository is explicitly a ranking input that never blocks.** Signal Radar states it in
its own header: freshness is "used only to rank", "age is reported next to confidence,
never blended into it", and `NEVER BLOCKS A SEND`
(`app/services/signal_radar.py:12` (FRESHNESS) to `app/services/signal_radar.py:25` (NEVER BLOCKS A SEND)). `fpta_scoring.problem_signals` (`app/services/fpta_scoring.py:248` (problem_signals))
matches pain **words** in stored text with no date at all. Making freshness a refusal
reverses a standing convention, and a refusal that stops a lead reaching a prospect is a
safety guard, whose test must be sealed in the commit that adds it (R-G5) — which makes
it a gate PR (R-G1), and GAP-GATE-06 already has a dozen unsealed guard files waiting on
exactly that decision.

Third, and the reason P7.2 exists before any gate: **nothing records that a detected
problem was later fixed**, and most leads carry no dated pain evidence at all. A gate
whose evidence the source cannot supply is not a strict gate, it is an outage —
GAP-LV-16 held every dataset lead at FLAGGED for ever because a send gate wanted a title
the dataset path could not carry. P7.1 and P7.3 therefore ship freshness as what the
architecture already supports (a ranking input, blocking nothing), and the refusal waits
for the owner.

### P8 — social profiles and activity, with a backup. **Mostly forbidden, partly undefined.**

About 5% exists, and it is the opposite of what P8 asks for: `lead_website` collects up
to 10 social profile URLs from the lead's own site for a fixed host list
(`:65` `SOCIAL_HOSTS`), with an explicit contract that they are **text only and nothing
is ever requested** (`:258`), and LinkedIn narrowed to company/showcase/school paths for
R-L3. P8 asks to break that contract.

- **LinkedIn activity cannot be automated at all** — R-L3, M-7, M-42, GAP-LI-01 option
  (a), enforced by the sealed `tests/test_linkedin_guard.py`. It is also the single most
  valuable source for this requirement, so P8 without it is a much smaller feature than
  the owner is picturing. Say so rather than build a thin version and call it done.
- Every other network needs a licensed provider: R-C3 (dependency), R-L7 (`safe_fetch`),
  R-L5 (`prompt_safety` before a model).
- **"Stored with a backup" is undefined and may be unlawful.** No backup mechanism of
  any kind exists in `app/`; Neon already backs the database up. A second copy of lead
  PII is a new processing purpose, a new erasure target (the erasure tests are sealed)
  and probably a new subprocessor line — GAP-LI-04's open shape. That is a founder and
  lawyer question (P8.2), not an engineering one.

### P9 — a rule-based gate scores every lead. **Already built, twice. Assertion and wiring.**

(a) `lead_scoring` — a five-factor weighted heuristic (`:43` `WEIGHTS`, `:218`
`heuristic_score`) run as a **pre-verification gate** in the qualify stage that DROPS
leads below `min_qualification_score` before a Hunter credit is spent
(`app/workers/lead_tasks.py:410`). (b) `fpta_scoring` — Fit/Problem/Timing/Access with
an explicit `evidence: bool` per dimension and named no-evidence floors (`:356`
`baselines`, `:183` `has_evidence`). (c) A separate send gate,
`lead_status.gate_automatic_verification` (`:125`), holding a title-less automatic
VERIFIED at FLAGGED.

So P9 adds the P4–P7 evidence as new evidence-flagged dimensions and **changes no weight
and no threshold**. Two known defects stay, reported not fixed (R-C1): an unknown title
scores **0.4** against a known junior title's **0.3**, so missing data outranks
known-bad data (M-53), and `fit_signals` never reads location. Changing either re-ranks
every lead.

### P10 — an AI verifies the gate and fixes mis-scores. **Reverses this codebase's standing convention.**

The owner's words:

> "an AI verifies the gate's work and adjudicates AI-vs-gate disagreements, fixing
> mis-scored leads"

Half of this is already built, and it is the half people assume is missing. **Both
scorers already run a model pass beside the heuristic and store both numbers plus a
`used` field**, with the model clamped to ±15 (`fpta_scoring.py:58`) and ±20
(`lead_scoring.py:41`) around the heuristic baseline. What is missing is adjudication:
on a disagreement the clamped model value simply wins — `_resolve`
(`fpta_scoring.py:462`) returns `"model"` whenever the model supplied a reason — and
nothing detects a mis-score, arbitrates, or re-runs. So P10 is **adjudication over the
existing dual record**, not dual scoring.

And then the conflict, stated plainly rather than reinterpreted.
`app/services/adversarial_review.py:17`–`:21`:

> "Only DETERMINISTIC rules can block. The model pass … contributes warnings only: a
> launch should never be stalled by a model's bad day, and every block must be
> reproducible."

M-86 records the same finding from the other direction: a prohibition in a prompt is
**advisory**, and was broken by the very next render on an identical brief. "An AI fixes
the gate's score" makes a model the decider over a deterministic rule, which is exactly
what this codebase decided against, twice, after it cost real mail. That is not a reason
to refuse the owner's requirement — it is the owner's product. It is a reason the owner,
not an agent, must reverse the convention. P10.2 ships the deterministic half (a
disagreement **detector** that decides nothing) and P10.3/P10.4 are blocked.

Cost is the second blocker: one arbiter call per disagreeing lead per run, against
`max_ai_spend_usd_per_day` of 8.3–53 by tier (M-49), while one full Flow-2 strategy
already costs about $8.29.

### P11 — an AI sets a per-lead send time. **Built, but the AI is per-strategy.**

One model call per strategy refines the send-time **windows** (`send_time.ensure_plan`,
`:461`, stored on `strategies.send_time_plan_json`, never re-bought, falling back to
priors on any failure). Per-lead placement inside those windows is then **deterministic**:
every quarter hour inside the permitted window in the lead's own timezone, earliest
candidate within 90% of the best score, plus a per-lead 0–29 minute spread. Each message
carries its own `scheduled_at`.

Whether that satisfies "an AI sets a per-lead scheduled send time" is the owner's call.
A literal per-lead model call is one call per lead per step against the same daily cap,
and it buys a choice the deterministic placer already makes well. If it is wanted, P11.3
builds it as a **proposal clamped by** the permitted window, the person's override
window (hard, `send_time.py:874`) and the first-touch horizon (default 6 h, GAP-SPEED-01)
— never as an authority over them. A model-chosen instant outside the permitted window
would be a compliance bypass (R-L1) and would turn the sealed
`tests/test_best_time_window_guard.py` red.

And the second half of the sentence — "each lead sends at that time" — is false today
for the reasons in section 2. P11.1 writes that down.

### P12 — the volume health rule. **The metric is new; the bar is probably unreachable.**

A health score exists but it is not about volume: `pipeline_health` (`:54`) blends reply
rate .35, completion .25, lead freshness .20 and open conversations .20, six-hourly,
cached on the strategy. The Doctor (`app/services/doctor.py:628`,
`doctor_pipeline_health.py:284`) produces per-finding reports in plain words and
**never mails** (`app/workers/celery_app.py:496`). No weekly send-volume metric exists,
and none of the owner's five report fields exists anywhere.

So: P12.1 is the metric (cheap, deterministic, owner-scoped, week boundary in the
account's zone not UTC — GAP-OUT-12 is still open on account timezones). P12.2 is the
capacity ceiling, computed from the account's live mailboxes, never a constant. P12.4 is
the deterministic half of the root cause — each cause citing the count it rests on, with
the review queue as a named cause because that is where this account's mail actually
sits. P12.5 (the narrative, the next-week fix, the cost to fix) is model work and is
blocked on spend; with no measurable cause it emits `insufficient_evidence` rather than a
story, which is the discipline GAP-SPEED-01 established when it found 0 attributed
outcomes and refused to manufacture a measurement.

### P13 — sweep every folder, draft, score, send. **Most of it exists; the folders and the score do not.**

Reading, today, by channel:

| Channel | Folders read | Source |
|---|---|---|
| Microsoft 365 | inbox, **junkemail**, archive, deleteditems — header-first triage before any body | `app/services/ms365_inbox.py:79`, `:31` |
| Custom SMTP | **INBOX only**, read-only | `app/services/smtp_inbox.py:68`, `:135` |
| Gmail | **`in:inbox -from:me`** — no spam, no sent | `app/integrations/gmail.py:401` |

So Spam/Junk is unread on two of three channels (P13.1, P13.2), and a reply that landed
in spam ends no sequence (R-L2's concern). Both steps keep the header-first triage,
because it is the privacy control and not an optimisation, and both hand every message
to the existing `route_inbound_impl` so no compliance code changes (R-L1).

**Escalate: Sent.** `ms365_inbox.py:83` excludes `sentitems` **by name**, with a stated
reason — those folders hold no inbound mail about our sends — and our own sends already
live in `messages`. Reading Sent widens what the product downloads, which the sealed
privacy policy describes and an agent may not edit. P13.3 is blocked until the owner says
what Sent is wanted **for**; if the answer is "to see what we sent", the answer is
`messages`, not IMAP.

**"Related to the strategy" has no query behind it.** Inbound is matched to a **lead**
(and by DSN recipient for a bounce), never to a strategy; a notice naming nobody's lead
is dropped unstored, deliberately. P13.4 records the match basis and reaches the strategy
through the lead, the same ownership path `crm_service.owned_strategy` uses (R-C4) — and
keeps "never guessed onto a lead", which is a correctness property, not caution.

**"An AI scores it" is new, and must stay advisory.** Reply Copilot already writes one
grounded, claim-verified draft and checks it **deterministically**: no foreign links, no
placeholders, no banned words, no clock time we did not offer
(`reply_copilot.py:684` `draft_problems`). P13.5 adds a model score that **orders and
explains** drafts for the person reviewing them; it never promotes a draft the
deterministic checks rejected. Same principle as P10, and here it costs nothing to
honour.

**Auto-send is a gate PR, not configuration.** `reply_copilot_enabled` defaults False and
that default is pinned by the sealed `tests/test_reply_copilot.py:155` (M-81). The fix is
the one #332 used for `waterfall_enrichment_enabled`: a `claude/gate-` PR flipping the
default and making the affected sealed tests set the flag explicitly rather than lean on
it — the prescribed fix, not a weakening (R-G2 intact). That is P13.6, and it is the open
half of GAP-OUT-04.

### P14 — a daily audit by seven agents, to the Manager only. **0% built, and two words of it conflict.**

Nothing resembling a multi-agent audit exists in `app/`. The nearest things are the
Doctor (one deterministic engine, writes plain words, never mails), the tamper-evident
`audit_trail` (chains hashes of send and reply events, holds "ids, step, variant and
classification only", produces no report), and the seven files under `.claude/agents/`,
which are **Claude Code roles for building this repository**, not a runtime feature. It
would be easy — and wrong — to point at those seven and declare P14 half-built.

Design: seven **audit subjects**, each with a deterministic collector reusing what the
Doctor already computes, then one plain-language report. "At least 7 agents" is read as
seven subjects rather than seven processes unless the owner says otherwise (P14.1 states
the reading so it can be corrected). The deterministic panel (P14.1–P14.5) is the part
that ships, and it is the part that cites counts; P14.6, seven model reviews a day
against a cap of $8.30–$53 a day, is blocked on spend.

Two conflicts to put in front of the owner:

1. **"To the Manager only"** contradicts P2 and P12, which both go to Owner **and**
   Manager. One of the three is wrong.
2. **A deployment with no workspace manager has no recipient.** Single-tenant per
   deployment is the standing decision (P0-D, M-1), and an account with no invited
   members has no manager at all. P14.4 therefore produces a report that **states it has
   no recipient** rather than mailing nobody silently — the GAP-UI-01 failure mode, where
   a working engine had no control in front of it and nobody noticed for ten days.

---

## 4. Deterministic versus model-based judgement

The split is not stylistic. This codebase's rule is that **a decision that stops or
changes what a prospect receives must be reproducible** (`adversarial_review.py:17`), and
that a model instruction is advisory (M-86). So:

| Phase | Deterministic | Model-based |
|---|---|---|
| P1 | the whole phase | — |
| P2 | recipients, sections, the once-per-run claim | — |
| P3 | the multiplier | — |
| P4 | fetch, dedupe, dating, storage | optional relevance reading |
| P5 | reachability, TLS, viewport, parked-page, staleness of copy | "is the problem solved" |
| P6 | fetch, domain search, name match, geography | — |
| P7 | age, resolution, coverage | a prose-only freshness reading, if ever armed |
| P9 | the whole gate | — |
| P10 | **disagreement detection** | the arbiter (blocked) |
| P11 | placement, clamping, the hard windows | the window plan (exists); a per-lead instant (blocked) |
| P12 | the count, the ceiling, the causes | the narrative, the fix, the cost (blocked) |
| P13 | folder triage, matching, `draft_problems` | the draft, and the score that orders drafts |
| P14 | all seven collectors | the reviewers (blocked) |

Every model-side cell is either optional, advisory, or blocked. No model decides whether
a prospect is contacted in any step of this plan.

---

## 5. Dependency graph

```
P0.1 orchestrator ──┬─> P0.2 run record ──> P2 (notice) ──> P12.3, P14.4
                    └─> P0.3 lead_evidence ─┬─> P5 (problem + verdict)
                                            ├─> P4 (job posts, blocked on a provider)
                                            └─> P7 (freshness) ──> P9.2
P0.5 merge-not-assign ──> every evidence writer

P1 (frontend only, no backend dependency)

P2.1 run_recipients ──┬─> P2.3/P2.4/P2.5
                      ├─> P12.3
                      └─> P14.4
P2.2 which manager (ESCALATE) gates all three

P6.1 reader into the run ──> P6.2 budget ──> P6.3 widened domain scope
P5.1 problem rules ──> P5.3 verdict ──> P5.4 evidence rows ──> P7.1

P9.1 coverage ──> P9.2 new dimensions ──> P10.2 detector ──> P10.3 arbiter (blocked)
P11.1 facts ──> P11.2 basis ──> P11.3 per-lead model slot (blocked)
P12.1 count ──> P12.2 ceiling ──> P12.4 causes ──> P12.5 narrative (blocked)
P13.1/P13.2 folders ──> P13.4 matching ──> P13.5 score ──> P13.6 auto-send (gate PR)
P14.1 subjects ──> P14.2/P14.3 collectors ──> P14.5 schedule ──> P14.4 report (blocked on P2.1)
```

### Order of work, by what unblocks sending soonest

Nothing in P3–P8 unblocks sending. Every one of those phases **adds a gate or a cost**,
and each added gate is a new way for a lead to be held — the GAP-LV-16 lesson. What
actually moves mail:

0. **P0.1–P0.3** — **owner decision first.** This is invented scope (section 3a). If the
   owner approves it, it comes before everything below, because without the seam nothing
   else lands under R-C2 and P7 is not answerable at all. If the owner declines it, the
   order below stands unchanged and each later phase carries its own store and its own
   edit to `pipeline_run.run`. It is listed as item 0 rather than item 1 because it is
   the only item here that is not the owner's request.
1. **P1** — stops the fan-out paying for sourcing on every strategy at once.
2. **P2.1 + P2.3 + P2.4 + P2.5** — people learn a run happened. (P2.2 escalation first.)
3. **P12.1 + P12.2** — you can see whether anything sends, and whether the bar is even
   reachable. This is the cheapest high-value step in the programme.
4. **P13.1 + P13.2 + P13.4** — a reply in spam currently ends no sequence. This is R-L2
   exposure, not a feature.
5. **P9.1 + P9.2**, then **P10.2** — the deterministic halves.
6. **P11.1 + P11.2** — explainable send times.
7. **P6.1–P6.3**, then **P5.1–P5.4** — the website work, newly costly per lead.
8. **P14.1–P14.3 + P14.5** — the deterministic panel.
9. **P7.1–P7.3** — freshness as ranking.
10. **P3.1 + P3.2** — the multiplier, inert at default 1.

Everything else is blocked, and listed as such in `STEPS.yaml` rather than scheduled.

---

## 6. Blocked, and on whom

| What | Blocked on | Steps |
|---|---|---|
| Which manager(s) receive run mail | **owner** (ESCALATE) | P2.2, and through it P12.3, P14.4 |
| 3x sourcing switched on | **founder spend** | P3.3 |
| A job-post provider, licence and price | **founder** (R-C3) | P4.3, P4.4 |
| Which of P7's two sentences is the gate | **owner** (ESCALATE) | P7.4 |
| Reversing "freshness never blocks a send" | **owner** (ESCALATE) | P7.4 |
| "Stored with a backup": meaning and lawfulness | **founder + lawyer** | P8.2, P8.3 |
| Automated social activity beyond URLs | **R-L3 forbids LinkedIn; R-C3 for the rest** | P8.3 |
| A model deciding a lead's score | **owner** (ESCALATE: reverses `adversarial_review.py:17`) | P10.3, P10.4 |
| Per-lead model send times | **owner + founder spend** | P11.3 |
| Weekly RCA narrative and cost-to-fix | **founder spend** | P12.5 |
| Reading the Sent folder | **lawyer** (sealed privacy policy) | P13.3 |
| Reply auto-send | **gate PR** (sealed default, R-G1) | P13.6 |
| Seven daily model audits | **founder spend** | P14.6 |
| Sealing `lead_evidence` into erasure correspondence | **gate PR** (R-G1/R-G5/R-G7) | P0.4, only if P0.3 fails |
| The whole P0 foundation phase | **owner** (it is invented scope — section 3a) | P0.1, P0.2, P0.3, P0.5 |
| `tests/mcp` and anything importing `app.main` | **master import repair** (stray merge labels on `origin/master`, M-66/M-88) | P1.4's acceptance only |

---

## 6a. Every acceptance command was executed, and three of them were wrong

`STEPS.yaml`'s acceptance criteria are commands, and a command nobody has run is a
guess. Each was executed on this branch on 2026-12-13 and its exit code recorded in the
step's `acceptance_exit` field, with a one-clause verdict: *correct red state* (the
command fails because the behaviour is absent, which is what a step must turn green —
R-G4, and item 5 of CLAUDE.md's evidence package) or *broken command* (the command fails
for a reason that has nothing to do with the step, so it gates nothing and the plan is
at fault).

Three classes of broken command were found and fixed, and each is a finding in its own
right.

**1. `vitest` exits 0 on a missing test file when another named file matches.** Measured:

```
npx vitest run src/tests/pipelineRunStrategyChoice.test.tsx src/tests/pipelineRunPanel.test.tsx
  -> EXIT 0, "Test Files 1 passed (1)"        # the first file does not exist
npx vitest run src/tests/strategyPicker.test.tsx
  -> EXIT 1, "No test files found"            # sole filter, so it fails loudly
```

So P1.1's and P1.3's criteria reported **PASS today with the new test absent** — a silent
green, which is worse than a loud failure because nothing prompts anyone to look. Both
are now prefixed with `test -f <new path> &&`. This is the same family as M-97 (a list
call with an unstated limit summed as if complete) and `GAP-UI-01` (a working engine with
no control in front of it): the tool answers a narrower question than the reader thinks.

**2. `check_doc_citations.py` is already red on an untouched tree.** Exit 1, one
unresolved citation: `evals/vectorae/gap_register.csv` cites `app/api/sequences.py:634
(ACTIVE)` and `ACTIVE` is not within six lines of it — the M-77 drift, on a file this
agent does not own. Three steps (P3.1, P4.1, P8.1, P10.1) used the bare command, so it
could never distinguish the step's work from a pre-existing failure. The checker takes no
path filter, so the criterion is now a baseline-count guard:

```
[ "$(python3 scripts/agent/check_doc_citations.py 2>&1 | grep -cE '^citation: ')" -eq 1 ]
```

which exits 0 at today's baseline and 1 the moment a new spec adds a bad citation. The
drifted register row itself is an out-of-scope discovery, reported and not fixed (R-C1).

**3. Two named test paths did not exist in any form.** An earlier draft named
`tests/test_research_claim_guard.py` (P5.2) and `tests/test_sequence_engine.py` (P11.2);
neither is in the repository, so both measured exit 4. They are replaced by the real
suites covering that code — `tests/test_generated_copy_guard.py` and
`tests/test_send_time.py` — and every other named path was checked against the filesystem
before being written down. Of 44 distinct test files named, **18 already exist** and are
used as green baselines that must stay green; **26 do not exist and are created by the
step that names them**, which each acceptance text now says explicitly.

**One command is blocked by something outside this plan entirely.** P1.4's
`python3 -m pytest tests/mcp/test_read_tools.py -q` measures exit 4 with
`SyntaxError: invalid imaginary literal` at `app/mcp/tools/campaigns.py:93` — a bare
indented ` claude/dreamy-edison-80jijs`, the stray merge-conflict branch label of M-66 and
M-88, present **on `origin/master`** and not only here. `app/mcp/tools/workspace_operations.py`
carries the same defect. Anything importing `app.main`, building the MCP server or running
`tests/mcp` fails on it. That is recorded as `BLOCKED-BY-P0` (the master import repair,
agent FIX's branch), not as evidence about P1.4, because attributing it to the step would
be a false reading of a real exit code.

A fourth, smaller one: `frontend/node_modules` is absent from a fresh checkout, so every
`npx vitest` measured exit 1 on a startup error (`Cannot find module 'vitest/config'`) —
the `GAP-GATE-01` shape, a false failure that looks like the author's fault. `npm ci`
(exit 0) is now a stated prerequisite of every frontend criterion.

---

## 7. Design review of this design

Applied to the plan before publishing it.

**Single responsibility.** The weakest point was my first draft of P5, which had one
`website_audit` module fetching, judging and storing. Fetching already belongs to
`lead_website`; judging is `website_problem`; storing is `lead_evidence`. Split.

**Open/closed.** The registry (P0.1) is the extension point: a phase adds a step object,
not a branch in `run`. The failure mode to guard is a step that is registered but absent
from a hand-written union — exactly how `messages.WRITE_TOOLS` went missing from
`all_write_tools` and gave a read-scoped token write access (M-89). Hence
`test_the_four_steps_are_registered_in_the_order_run_used_to_hard_code` reads the
registry's own source rather than recomputing it, since a recomputed list only
re-derives the bug.

**Liskov.** `StepResult` is one shape for every step; no step may signal "stop the run"
by raising something the orchestrator special-cases, except `ComplianceError`, which is
re-raised by contract (R-L6).

**Interface segregation.** `run_recipients` returns addresses and nothing else, so P12
and P14 do not take a dependency on P2's templates to reach their recipients.

**Dependency inversion.** P4's provider port with an offline fake exists so the contract
and its tests can land while the provider is unapproved — the one honest way to make
progress on a phase blocked by R-C3.

**Over-engineering checked.** I removed a `lead_score_adjudications` table from the
first draft: both scorers already persist the dual record, so a table would be a second
source of truth for the same fact. I also removed my invented `safe_fetch` wrapper once
I found `lead_website`. Two migrations remain (0133 run record, 0134 lead evidence) and
both earn their place: P12 and P14 need a run to reference, and P7's question ("is this
pain old, and was it fixed?") is unanswerable against a JSON blob that each stage
rewrites.

**Known weakness, stated rather than hidden.** P0.1 is a 430-line refactor of the one
function three callers share, and its only protection is that
`tests/test_pipeline_run.py` must pass unchanged. If that suite under-covers `run`, the
refactor can be green and wrong. Before P0.1 is written, its author should read that file
and say in the PR what it does not cover — and a green `quick_gate` is not evidence here,
because its selection can cap away the very files the diff touches (GAP-GATE-07).
