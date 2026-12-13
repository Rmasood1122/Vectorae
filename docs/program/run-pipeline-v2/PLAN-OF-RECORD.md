# Run Pipeline v2 — PLAN OF RECORD

**Status:** authoritative. **Owner:** founders (Rehan / Ahmad). **Transcribed:** 2026-12-13.
**Auditor:** agent PLAN (plan-adherence). **Checker:** `scripts/program/check_plan_adherence.py`.
**Drift log:** `docs/program/run-pipeline-v2/DRIFT-LOG.md`.

This file is the single source of truth for WHAT THE OWNER ASKED FOR. It is not a design, not a
plan of how to build it, and not a status board. Nothing may be added to it that the owner did not
say, and nothing the owner said may be dropped from it. The owner's own words are quoted verbatim
for every phase, because a paraphrase is the first step of drift (R-C1: solve only the stated
requirement; report discoveries, never fix them in passing).

## How to read an entry

Each phase carries four parts:

| Part | What it is |
|---|---|
| Verbatim owner requirement | The owner's own words, copied character for character from the request. Never edit, tidy, correct the spelling, or "clarify" this line. |
| Restatement | The auditor's plain-language reading, which is NOT authoritative — where it and the verbatim line disagree, the verbatim line wins. |
| Acceptance test | The observable fact that would prove this phase was built as asked. |
| Ambiguities | Places the owner's words admit more than one reading. Each is either `ESCALATE TO OWNER` (a product decision the owner must answer; an agent answering it is itself drift) or `RESOLVED IN REPO` (settled by existing code or a recorded decision, with the evidence named). |

## Global constraints (not phases, but binding on every phase)

- **G1 — One button.** Verbatim: `i want this workflow Behind Every Run Pipeline Button`. Every one
  of the 14 phases hangs off the existing Run Pipeline control, not a new surface, and not a
  separate script an operator must remember to run.
- **G2 — Order is as written.** The owner gave the phases in sequence with `then` between them. The
  order in this file is the owner's order. Re-ordering a phase is drift and must be logged.
- **G3 — No phase may weaken an existing legal gate.** R-L1, R-L2, R-L6 and the send-review queue
  stand whatever this plan says; where a phase appears to require bypassing one, that conflict is
  recorded as an `ESCALATE TO OWNER` ambiguity rather than resolved by an agent (R-C1, R-G2).
- **G4 — Scope is 14 phases.** Any 15th phase is invented scope. The owner's words were "not moving
  to a new Plan".

---

## Owner answers — 2026-12-13

The owner answered a numbered list of 17 questions on 2026-12-13. His own typed words are recorded
verbatim, in order, with what each changed and what it did not settle, in
`docs/program/run-pipeline-v2/OWNER-ANSWERS.md` — that file is the record. The machine-readable
half (which ambiguity the OWNER himself answered) is the `owner_answers` block of
`docs/program/run-pipeline-v2/STEPS.yaml`, which `scripts/program/check_plan_adherence.py` reads so
that an ambiguity the owner settled is told apart from one an agent answered for him.

Nothing in this section is an interpretation of a phase: the verbatim lines above are unchanged and
remain authoritative where this section and they disagree.

| # | The owner's words, verbatim | Settles |
|---|---|---|
| 1 | `3x OF TARGETED leads for example user ask for 90,000 leads per month so Vectorae find 270,000` | `P3-A1` — 3x is SOURCED then filtered down to the target |
| 2 | `on UI in Strategy tab it ask to provide Targeted leads per month and and ICP ceriteria` | `P3-A2` — the target is a per-month number entered on the Strategy tab, beside the ICP criteria. Bears on Phase 1 |
| 3 | `per Strategy I have contacted to Microsoft company they allow me to send 10,000 mails per month` | `P12-A1` — 22,500 is per STRATEGY. Also states a new fact: his Microsoft agreement allows 10,000 mails per month |
| 4 | `Both` | UNMAPPED — no question in this file is known to be the one he answered |
| 5 | `two tailored mails` | `P2-A2` — two mails, each tailored, not one mail to two recipients |
| 6 | `< 90 days is correct` | `P7-A1` — the freshness window is under 90 days |
| 7 | `no it never hold send because this reason` | `P12-A3` — the unhealthy report reports only and never holds a send. Narrows `P12-A2`, which stays open |
| 8 | `act and report also to Manager only if No Manager on Vectorae then report to Owner` | `P14-A3` and `P14-A4` — to the Manager, to the Owner only when there is no Manager, and the audit may act. Settles the no-Manager half of `P2-A1` |
| 9 | `yes` | UNMAPPED |
| 10 | `approve it if it is good` | Approves a REDUCED foundation phase: the run record and the evidence store only |
| 11 | `I don't have a lawyer yet so we will not work on it yet` | Every legal-gated step stays blocked ON HIS DECISION, not on an absent lawyer |
| 12 | `I have Render API on $7 and Render worker $7 already` | Hosting: api and worker are on Render Starter |
| 13 | `i will merge every PR manualy` | The owner merges every PR himself |
| 14 | `so Fix it` | UNMAPPED |
| 15 | `it is already set to $150 and $110 of this month is already wasted` | The GitHub Actions budget is $150 a month with about $40 left this month |
| 16 | `fix that` | UNMAPPED |
| 17 | `yes` | UNMAPPED |

**What the answers do NOT change.** Scope is still the owner's 14 phases (G4): the foundation phase
he approved in answer 10 is still a phase he did not ask for, and the adherence checker still reports
it as invented scope. Answer 11 does not unblock a legal item; it records who is holding it and why.
Five answers — 4, 9, 14, 16 and 17 — are recorded and NOT acted on, because the question each
answers is not known; guessing one into the plan would be exactly the drift this file exists to catch.

---

## Phase 1 — Ask to select a strategy

- **Phase ID:** `P1`
- **Verbatim owner requirement:** `when I click on Run Pipeline ask to select a strategy`

**Restatement.** Clicking Run Pipeline must not immediately run anything. It must first present a
chooser, and the run is scoped to the single strategy the operator picks.

**Acceptance test.** Clicking Run Pipeline with two or more strategies on the account renders a
selection step and issues no pipeline request until a strategy is chosen; the request that is then
issued names that strategy's id.

**Ambiguities.**

- `P1-A1` **ESCALATE TO OWNER** — With exactly one strategy on the account, does the chooser still
  appear (confirm-then-run) or is it skipped? `assumption_markers:` `skip the picker`, `auto-select the only strategy`
- `P1-A2` **ESCALATE TO OWNER** — May more than one strategy be selected in a single click, or is
  the run strictly one strategy? `assumption_markers:` `multi-select`, `select all strategies`
- `P1-A3` **ESCALATE TO OWNER** — Does this replace the existing per-strategy auto-run schedule
  (`docs/features/auto-run-schedule.md`, migration `0125`), or sit beside it? A scheduled run has no
  human to answer a picker. `assumption_markers:` `replaces auto-run`, `remove the auto-run schedule`
- `P1-A4` **RESOLVED IN REPO** — The route already exists and already takes a strategy:
  `POST /strategies/{strategy_id}/run-outbound` (`docs/features/run-pipeline.md`). No new route is
  implied by this phase.

---

## Phase 2 — Kickoff mail to owner and Manager

- **Phase ID:** `P2`
- **Verbatim owner requirement:** `then it sends mails to owner and Manager with full Details what happen when happen ho do what will happen next what Manager or Owner do next steps for Them and Tell That Vectorae send them weekly Update for This Run`

**Restatement.** Immediately after the run starts, Vectorae mails the owner and the Manager a full
account of the run: what happened, when it happened, who did what, what will happen next, and the
next steps each of them should take. The mail also states that Vectorae will send them a weekly
update for this run.

**Acceptance test.** Starting a run produces a stored mail record addressed to the owner and to the
Manager whose body contains: the event log so far with timestamps, the actor of each event, the
named next pipeline phase, an explicit next-steps section for the recipient, and the sentence
promising a weekly update for this run. A weekly update for the run is then actually scheduled, and
is observable as a scheduled task rather than only promised in prose (M-86: a promise in text is not
a mechanism).

**Ambiguities.**

- `P2-A1` **ESCALATE TO OWNER** — **Is "Manager" an existing role or a new one?** The product has
  `owner`, `manager`, `sdr` and `viewer` in workspace membership (`app/services/rbac.py`,
  `app/services/workspaces.py`), and `list_workplaces` read 2026-12-13 shows a real `role=manager`
  member — but whether the owner means that role, a named human, or a new "Manager" concept with its
  own address book is unanswered. If no member holds the role, who gets the mail?
  `assumption_markers:` `workspace manager role`, `role == "manager"`, `manager email setting`
- `P2-A2` **ESCALATE TO OWNER** — **One mail to two recipients, or two tailored mails?** The owner
  asks for "next steps for Them", and the owner's next steps and the Manager's next steps are
  plainly different; the owner also says "to Manager only" in Phase 14, which proves the two
  recipients are distinguished elsewhere. `assumption_markers:` `single email to both`, `cc the manager`, `one mail, two recipients`
- `P2-A3` **ESCALATE TO OWNER** — "what happen when happen ho do what" — is `ho do` "who does",
  "how to do", or "who did"? The reading changes whether the mail needs a per-event ACTOR column.
  `assumption_markers:` `how to do`, `interpreted as "who does"`
- `P2-A4` **ESCALATE TO OWNER** — At kickoff, "what happen" has barely happened yet. Is this ONE
  mail at kickoff describing the plan, or a kickoff mail plus a completion mail describing what
  actually happened? `assumption_markers:` `completion email`, `end-of-run summary mail`
- `P2-A5` **ESCALATE TO OWNER** — Is the weekly update per RUN (the owner's words: "weekly Update
  for This Run"), so ten runs mean ten weekly mails, or one weekly digest per strategy?
  `assumption_markers:` `one weekly digest`, `weekly update per strategy`
- `P2-A6` **ESCALATE TO OWNER** — Do these internal mails count against send caps, the daily send
  approval, and the review queue? They are internal, not commercial, so R-L2's unsubscribe does not
  apply — but nothing in the code currently distinguishes the two classes of mail on the send path.
  `assumption_markers:` `exempt from send approval`, `bypasses the review queue`
- `P2-A7` **RESOLVED IN REPO** — An internal-mail precedent exists and is the pattern to follow:
  the daily call sheet (`docs/features/daily-call-sheet.md`, `app/services/call_sheet.py`). Its
  M-110 lesson applies — record what was mailed BEFORE mailing it, in its own commit.

---

## Phase 3 — Find 3x the lead target

- **Phase ID:** `P3`
- **Verbatim owner requirement:** `then Vectorae Start Finding Leads it find 3x leads of leads target`

**Restatement.** Sourcing runs for three times the strategy's lead target, so that the filtering in
Phases 4 to 10 can discard the majority and still leave a full target's worth of leads.

**Acceptance test.** A strategy with a target of N causes a sourcing batch sized 3N (or a batch that
continues until 3N records are obtained), and the figure 3N is observable in the batch record rather
than inferred.

**Ambiguities.**

- `P3-A1` **ESCALATE TO OWNER** — **Does "3x leads of leads target" mean source 3x and KEEP 1x
  after filtering, or DELIVER 3x?** This is the single most consequential unanswered question in the
  plan: it sets provider spend, run duration, and whether a run that yields fewer than 3x passing
  leads has failed. `assumption_markers:` `source 3x and keep 1x`, `deliver 3x leads`, `3x then filter down to target`
- `P3-A2` **ESCALATE TO OWNER** — **What IS the "leads target"?** There is no `lead_target` column
  on a strategy. Candidates: `AUTO_DISCOVERY_LEADS_PER_RUN`, the `max_leads` request field, a plan
  quota, or a new per-strategy field. `assumption_markers:` `lead_target column`, `max_leads * 3`, `AUTO_DISCOVERY_LEADS_PER_RUN * 3`
- `P3-A3` **ESCALATE TO OWNER** — If the source cannot yield 3x (the dataset path returns what it
  has), does the run stop, proceed with what it found, or alarm? `assumption_markers:` `proceed with fewer`, `fail the run`
- `P3-A4` **ESCALATE TO OWNER** — 3x sourcing is 3x provider spend. Does `spend_guard` cap stay as
  it is, so a 3x run is simply refused at the cap? Who approves the raised spend? (GAP-PRICE-03.)
  `assumption_markers:` `raise the spend cap`, `spend cap unchanged`
- `P3-A5` **RESOLVED IN REPO** — Sourcing is dataset-only today (`lead_source_provider` default
  `dataset`, GAP-LV-24), so "3x" is 3x of dataset rows, and the Apollo path is dormant. Any plan
  that assumes an Apollo search is building against a dead path.

---

## Phase 4 — Check job posts for every lead

- **Phase ID:** `P4`
- **Verbatim owner requirement:** `then it check Job Posts for every Lead`

**Restatement.** For each sourced lead, Vectorae looks up that company's job postings as a signal.

**Acceptance test.** Every lead in the batch carries a job-post lookup result — including an explicit
"none found" result, distinguishable from "never looked" (GAP-LV-01's lesson: one string for three
different outcomes is what made the last pipeline failure undiagnosable).

**Ambiguities.**

- `P4-A1` **ESCALATE TO OWNER** — **Which job-post source, and who pays for it?** No job-posting
  provider is integrated today. A new paid API needs owner approval (R-C3), and LinkedIn as a source
  is forbidden outright (R-L3, M-7, M-42). `assumption_markers:` `job board API`, `LinkedIn jobs`, `Indeed`, `ZipRecruiter`
- `P4-A2` **ESCALATE TO OWNER** — What is a job post FOR here? A hiring signal for scoring, evidence
  of the website problem, or copy material? The answer decides where the result is stored and which
  later phase reads it. `assumption_markers:` `job post feeds scoring`, `job post in the email copy`
- `P4-A3` **ESCALATE TO OWNER** — "for every Lead" against 3x leads is 3x lookups. At what cost per
  lookup does this stop being worth running before the cheap filters? `assumption_markers:` `only for leads that passed`, `sampled subset`
- `P4-A4` **ESCALATE TO OWNER** — Does a lead with NO job posts get dropped, or merely scored lower?
  The owner does not say. `assumption_markers:` `drop leads with no job posts`

---

## Phase 5 — Detect the website problem and whether it is solved

- **Phase ID:** `P5`
- **Verbatim owner requirement:** `find website Problem Detecting Problem solved or not solved status Detecting`

**Restatement.** For each lead, detect a problem with their website, and separately detect whether
that problem is currently solved or still unsolved, recording the status.

**Acceptance test.** Each lead carries a detected problem and a solved / not-solved status for it,
both stored as separate fields with the evidence each rests on.

**Ambiguities.**

- `P5-A1` **ESCALATE TO OWNER** — **What counts as a "website Problem"?** No rubric exists. Slow
  load, no mobile layout, no booking form, expired TLS, dead pages, no SEO — the list is a product
  decision and sets what the email claims. `assumption_markers:` `problem taxonomy`, `Lighthouse score`, `PageSpeed`
- `P5-A2` **ESCALATE TO OWNER** — Who decides "solved or not solved" — a deterministic check, or a
  model? A model asserting a problem is unsolved is exactly the class of claim that
  `generated_copy_guard.check_research` was built to refuse (M-86, GAP-OUT-07: a claim that is only
  PRODUCT-false becomes true the day a real audit exists). `assumption_markers:` `AI judges solved`, `deterministic solved check`
- `P5-A3` **ESCALATE TO OWNER** — This phase appears BEFORE Phase 6 ("open every Website"), so the
  owner's order asks for problem detection before the site is opened. Is Phase 5 therefore a
  desk-research step over data already held, with Phase 6 the verification pass, or is the order to
  be corrected? Re-ordering without an answer violates G2. `assumption_markers:` `reordered`, `merged with phase 6`
- `P5-A4` **RESOLVED IN REPO** — Any site fetch must go through `app/services/safe_fetch.py`
  (R-L7) and any fetched page text through `prompt_safety` before a model sees it (R-L5).

---

## Phase 6 — Open every website; find a domain for those without one

- **Phase ID:** `P6`
- **Verbatim owner requirement:** `Then open every Website of those who have leads and search domain for those who don't have websites`

**Restatement.** Fetch the actual website of every lead that has one, and for leads with no website
on record, run a domain lookup to find one.

**Acceptance test.** Every lead with a website URL has a recorded fetch result, and every lead
without one has a recorded domain-lookup attempt with a distinct outcome reason.

**Ambiguities.**

- `P6-A1` **ESCALATE TO OWNER** — "those who have leads" is likely "those who have websites". If it
  genuinely means something else, the phase changes entirely. `assumption_markers:` `read as "those who have websites"`
- `P6-A2` **ESCALATE TO OWNER** — A lead for which no domain can be found at all: dropped, or
  carried forward without a site (and therefore with no detectable website problem)?
  `assumption_markers:` `drop leads with no domain`
- `P6-A3` **ESCALATE TO OWNER** — How many pages of each site? "open every Website" could be the
  home page or a crawl; a crawl across 3x leads is a different cost and a different run duration.
  `assumption_markers:` `crawl the site`, `home page only`
- `P6-A4` **RESOLVED IN REPO** — Domain lookup already exists, with its geography authority rules
  and its audited `basis` field (M-57, `docs/features/domain-geography.md`); this phase reuses it and
  must not re-decide the geography rule (GAP-LV-17 is already open on it).

---

## Phase 7 — Is the pain real-time, or three to five years old and fixed

- **Phase ID:** `P7`
- **Verbatim owner requirement:** `then it check The Problem The Problems It get the Pain it found is that real time or not because many time AI find Pain in leads but those are 3 -5 years old and already fixed Vectorae do no this Vectorae move forward with those leads who have Pain not solved yet and have fresh leads`

**Restatement.** Before trusting any pain the system found, check that it is current. The owner's
stated failure mode is a model reporting a pain that is three to five years old and long since
fixed. Only leads whose pain is still unsolved, and which are themselves fresh, go forward.

**Acceptance test.** Each lead's pain carries an observation timestamp and a freshness verdict, and
a lead whose pain evidence predates the freshness window is excluded from the next phase — provably,
by a test that feeds a stale-dated pain and sees the lead dropped.

**Ambiguities.**

- `P7-A1` **ESCALATE TO OWNER** — **What is the freshness window?** The owner names "3 -5 years" as
  the bad case, which does not say whether 11 months is fresh. A number is needed.
  `assumption_markers:` `freshness window`, `90 days`, `6 months`, `12 months`
- `P7-A2` **ESCALATE TO OWNER** — "have fresh leads" — is that the LEAD's freshness (record age) or
  the PAIN's freshness, which the same sentence already covers? If the lead's, what makes a lead
  record stale, given the open-data sources are licence registries of varying age?
  `assumption_markers:` `lead record age`, `record freshness threshold`
- `P7-A3` **ESCALATE TO OWNER** — What is the EVIDENCE of freshness? A live re-check of the site
  proves a problem is present now; a model's opinion about its age does not. Is a live re-check
  required? `assumption_markers:` `AI estimates age`, `live recheck proves freshness`
- `P7-A4` **ESCALATE TO OWNER** — "Vectorae do no this" is most likely "Vectorae does not do this",
  i.e. an instruction never to use stale pain. Confirm, because the opposite reading inverts the
  phase. `assumption_markers:` `read as "does not do this"`

---

## Phase 8 — Deep enrichment: social profiles and activity, stored with backup

- **Phase ID:** `P8`
- **Verbatim owner requirement:** `Then Leads go to deep enrichment state in it Agent check Social Media Profiles and activity of all leads all these things will be stored with Backup`

**Restatement.** Surviving leads enter a deep-enrichment stage where an agent checks each lead's
social media profiles and their activity, and everything gathered is stored, with a backup.

**Acceptance test.** Each surviving lead carries social-profile and activity records with their
source and retrieval time, and a backup of that data exists and is provably restorable.

**Ambiguities.**

- `P8-A1` **ESCALATE TO OWNER** — **Which social networks?** LinkedIn is the obvious one and is
  categorically forbidden: no automation, no scraping, no held session (R-L3, M-7, M-42, the sealed
  `tests/test_linkedin_guard.py`). If the owner means LinkedIn, this phase cannot be built as
  described and the owner must choose other networks or a consented import.
  `assumption_markers:` `LinkedIn profile`, `linkedin activity`, `scrape profiles`
- `P8-A2` **ESCALATE TO OWNER** — **What does "with Backup" mean?** A second table, an export to
  object storage, the existing database backup, or a per-run snapshot? And what is the retention,
  given this is third-party personal data under GDPR? `assumption_markers:` `backup table`, `S3 export`, `snapshot per run`
- `P8-A3` **ESCALATE TO OWNER** — Storing social activity about identified people widens what the
  product holds about data subjects. The privacy policy is sealed and an agent may not edit it
  (STATUS.md section 5); does this phase proceed before a lawyer reviews the policy text?
  `assumption_markers:` `privacy policy updated`, `no policy change needed`
- `P8-A4` **ESCALATE TO OWNER** — "Agent" — a model-backed agent, or just a pipeline stage? The
  word "Agent" appears for this phase, for the gate-verifier in Phase 10, and for the seven auditors
  in Phase 14; whether they are the same kind of thing is unstated. `assumption_markers:` `LLM agent`, `pipeline stage, not a model`

---

## Phase 9 — Rule-based scoring gate

- **Phase ID:** `P9`
- **Verbatim owner requirement:** `then these loads go to scoring gate where a rule based gate score every lead`

**Restatement.** Every enriched lead passes through a gate that scores it by deterministic rules —
the owner says "rule based", not model-based.

**Acceptance test.** Every lead leaving this phase carries a score produced by rules that are
readable in code, reproducible for the same input, and recorded with the inputs they used.

**Ambiguities.**

- `P9-A1` **ESCALATE TO OWNER** — Is this the EXISTING F-P-T-A scorer (`lead_scoring`,
  `fpta_scoring`), or a new gate? If existing, note it already mixes a model side with the heuristic
  side (GAP-LV-02 round 2), which is not "rule based". `assumption_markers:` `reuse FPTA`, `new scoring gate`
- `P9-A2` **ESCALATE TO OWNER** — What is the PASS BAR, and does a lead below it get dropped or
  merely deferred? The owner says "score every lead" and later "all leads which passed", so a bar
  exists but its value is unstated. `assumption_markers:` `pass threshold`, `score >= 70`
- `P9-A3` **ESCALATE TO OWNER** — Do the new Phase 4 to 8 signals (job posts, website problem, pain
  freshness, social activity) enter the score, and with what weight? Re-weighting re-ranks every
  existing lead, which M-53 records as a product decision. `assumption_markers:` `new weights`, `job post weight`
- `P9-A4` **RESOLVED IN REPO** — `lead_scoring.seniority` gives an unknown title 0.4 and a known
  junior title 0.3, so missing data outranks known-bad data (M-53), and every open-data lead now
  carries an asserted `"Owner"` title scoring 1.0 (STATUS.md). Any new bar set against today's score
  distribution inherits both distortions.

---

## Phase 10 — AI verifies the gate, and arbitrates AI versus gate

- **Phase ID:** `P10`
- **Verbatim owner requirement:** `then all leads go to AI That verify Gates work if any leads get any Problem an AI Agent Fix those verify which is right? AI or Gate`

**Restatement.** After the rule-based gate, an AI pass checks that the gate worked. Where a lead has
a problem, an AI agent fixes it, and an adjudication decides which is right — the AI or the gate.

**Acceptance test.** Every lead carries both the gate's verdict and the AI's verdict side by side,
plus a recorded adjudication naming which prevailed and why; a disagreement is visible after the
fact rather than silently overwritten.

**Ambiguities.**

- `P10-A1` **ESCALATE TO OWNER** — **Who wins a tie?** "verify which is right? AI or Gate" is the
  owner asking the question, not answering it. If the AI may overrule a deterministic gate, the gate
  is advisory, and M-86 is explicit that a model instruction is advisory while a deterministic check
  is not. `assumption_markers:` `AI overrules the gate`, `gate wins`, `AI is advisory`
- `P10-A2` **ESCALATE TO OWNER** — What does "an AI Agent Fix those" FIX — the lead's data, the
  lead's score, or the gate's rules? Each is a different system. A model rewriting lead data is a
  data-integrity decision. `assumption_markers:` `AI edits lead data`, `AI adjusts the score`, `AI rewrites the rules`
- `P10-A3` **ESCALATE TO OWNER** — Is a human ever in this loop, or is the adjudication fully
  automatic? `assumption_markers:` `fully automatic`, `human review of disagreements`
- `P10-A4` **ESCALATE TO OWNER** — Cost and gate exposure: an AI pass over 3x leads every run is
  model spend bounded by `max_ai_spend_usd_per_day`, whose cap x 30 must stay at or under the tier
  price (M-49). Does this phase fit in the existing cap or need the price raised?
  `assumption_markers:` `raise the AI spend cap`
- `P10-A5` **RESOLVED IN REPO** — Whatever this phase decides, it is graded by an eval gate that
  currently runs `verification_mode="legacy"` while production runs `"single"` (GAP-EVAL-01, a
  stop-gate), so a new AI verification step cannot be proven by the existing gate.

---

## Phase 11 — AI sets a send time per lead, and the lead is sent then

- **Phase ID:** `P11`
- **Verbatim owner requirement:** `then all leads which passed go to next phase then a AI set a scheduled time for every lead then every lead sent on that time`

**Restatement.** Leads that passed move on; an AI picks a scheduled send time for each one
individually, and each lead's mail goes out at its own time.

**Acceptance test.** Each passing lead carries an AI-chosen send timestamp with the reason for it,
and the dispatcher sends that lead's mail at that time (within the stated tolerance), not at a
generic slot.

**Ambiguities.**

- `P11-A1` **ESCALATE TO OWNER** — Does the AI-chosen time OVERRIDE the existing send-time service,
  the per-account first-touch stagger, the send window, the lead timezone resolver and the
  review-queue hold — or is it only a hint those still constrain? Every one of those exists and
  moves send times today (`app/services/send_time.py`, `docs/features/send-stagger.md`).
  `assumption_markers:` `AI time overrides the send window`, `ignores the stagger`
- `P11-A2` **ESCALATE TO OWNER** — "every lead sent on that time" reads as sending with no human
  approval. The product has a send-review queue and a daily send approval, and 354 messages are
  currently held in it (STATUS.md). Does this phase bypass them? That is a legal-posture decision
  (R-L1, G3). `assumption_markers:` `no human approval`, `auto-approve sends`, `bypass review queue`
- `P11-A3` **ESCALATE TO OWNER** — What does the AI optimise the time FOR, and against what evidence?
  This system has zero attributed outcomes and zero meetings booked ever (GAP-SPEED-01, measured
  2026-12-12), so there is no reply-rate signal to learn from. `assumption_markers:` `engagement optimisation`, `trained on reply data`

---

## Phase 12 — 22500 mails a week is healthy; below it, an Ultra Advanced AI diagnosis

- **Phase ID:** `P12`
- **Verbatim owner requirement:** `if 22500 mails weekly is sending then Strategy is healthy and if mails are going less than 22500 a week then Strategy is un healthy it send a report to owner and Manager before sending mail very Ultra Advanced AI check why this happen is this affect more or less can this recover how to fix it for next week in how much is required to Fix`

**Restatement.** A strategy sending 22,500 mails a week is healthy; below that it is unhealthy. When
it is unhealthy a report goes to the owner and the Manager, and before sending mail a very advanced
AI check answers: why did this happen, is the effect larger or smaller, can it recover, how to fix
it for next week, and how much is required to fix it.

**Acceptance test.** A strategy's weekly sent count is computed and compared against 22,500; below
it, a health report reaches the owner and the Manager containing all five answers (cause, magnitude,
recoverability, the fix for next week, and the cost of that fix), and the report provably precedes
the next send.

**Ambiguities.**

- `P12-A1` **ESCALATE TO OWNER** — **Is 22,500 per STRATEGY or per ACCOUNT?** Per strategy, several
  strategies multiply it. At 22,500 a week a single strategy needs about 3,215 mails a day — far
  above any mailbox cap in the product (`MICROSOFT365_DAILY_CAP`, the SMTP per-mailbox caps), so the
  number implies a mailbox pool that does not exist. `assumption_markers:` `per strategy`, `per account`, `22500 across all strategies`
- `P12-A2` **ESCALATE TO OWNER** — **Is 22,500 a target or a gate?** "healthy" could be a label on a
  dashboard, or a condition that must hold before sending. Taken as a gate, a brand-new strategy is
  unhealthy by definition on day one. `assumption_markers:` `blocks sending`, `dashboard label only`
- `P12-A3` **ESCALATE TO OWNER** — **Does "before sending mail" mean the unhealthy report HOLDS the
  send until a human reads it?** Read that way, this phase is a send gate, which collides with
  Phase 11's "every lead sent on that time". `assumption_markers:` `holds the send`, `report does not block`
- `P12-A4` **ESCALATE TO OWNER** — What is "very Ultra Advanced AI"? A specific model, a larger
  effort level, or a multi-pass review? It carries a cost per run under M-49's cap.
  `assumption_markers:` `opus`, `highest effort`, `multi-model review`
- `P12-A5` **ESCALATE TO OWNER** — "is this affect more or less" — is the effect growing or
  shrinking, or is it a severity rating? The report's shape depends on which.
  `assumption_markers:` `trend direction`, `severity score`
- `P12-A6` **ESCALATE TO OWNER** — "in how much is required to Fix" — money, time, or mailboxes?
  `assumption_markers:` `cost in dollars`, `time to fix`, `mailboxes required`
- `P12-A7` **ESCALATE TO OWNER** — Does deliverability bound this at all? 22,500 cold mails a week
  from one sending domain is a reputation question before it is an engineering one, and the product
  has no warm-up ramp (GAP-OUT-22's residual). `assumption_markers:` `warm-up ramp`, `domain reputation accounted`

---

## Phase 13 — Read every folder, draft a human-sounding reply, score it, send it

- **Phase ID:** `P13`
- **Verbatim owner requirement:** `Vectorae check every Folder included Inbox Spam Junk and Sent folder and detect every mail related to that Strategy Get Details Then Draft reply looks Human written with no AI an AI check that score if reply passed it send reply`

**Restatement.** Vectorae reads every mailbox folder — inbox, spam, junk and sent — finds every mail
related to that strategy, takes the details, drafts a reply that reads as human-written with no
trace of AI, has an AI score that draft, and if the draft passes, sends the reply.

**Acceptance test.** A poll covers all four named folders, attributes each related mail to the
strategy, produces a draft reply with a recorded score, and a draft below the bar is not sent while
one above it is — each half proven by a test.

**Ambiguities.**

- `P13-A1` **ESCALATE TO OWNER** — **"if reply passed it send reply" — auto-send with no human?**
  This directly contradicts the product's existing send-review queue and the daily send approval, and
  a reply to a real prospect written and approved entirely by models is the highest-risk send in the
  system. An agent must not decide this (R-C1, G3). `assumption_markers:` `auto-send replies`, `no human approval for replies`, `skip review queue`
- `P13-A2` **ESCALATE TO OWNER** — **What is the pass bar for the reply score, and who sets it?**
  `assumption_markers:` `reply score threshold`, `score >= 8`
- `P13-A3` **ESCALATE TO OWNER** — "looks Human written with no AI" is a request to defeat AI
  detection. Is any disclosure owed? The compliance posture already requires AI disclosure on calls
  (R-L1); whether an AI-written email reply owes the same is a legal question.
  `assumption_markers:` `no disclosure needed`, `AI disclosure added`
- `P13-A4` **ESCALATE TO OWNER** — Reading SPAM and JUNK means opening mail that is not necessarily
  about our sends. The existing Microsoft 365 reader deliberately triages on HEADERS FIRST and
  downloads a body only when a lead or a notice claims it, because that is the privacy control
  (GAP-OUT-22, `docs/features/microsoft365-inbox.md`). Does this phase keep that restraint, or does
  "detect every mail" widen what is read? `assumption_markers:` `download every body`, `header-first triage kept`
- `P13-A5` **ESCALATE TO OWNER** — Which mailbox providers? Custom SMTP reading exists
  (GAP-OUT-19, IMAP read-only), Microsoft 365 reading exists but is unmerged and needs a third
  reconnect (GAP-OUT-22), Gmail reading exists. A "Junk" folder is not named the same on all three.
  `assumption_markers:` `all providers`, `Gmail only`
- `P13-A6` **RESOLVED IN REPO** — Every inbound mail must go through `prompt_safety` before a model
  sees it (R-L5); a prospect's reply is untrusted text and this phase feeds it straight to a drafter.

---

## Phase 14 — A strict daily audit by at least seven agents, to the Manager only

- **Phase ID:** `P14`
- **Verbatim owner requirement:** `a Very Strict Daily audit must run on every Strategy by minimum 7 Agents every Agent check every single thing in very detail and make very detailed easy to understand report and send to Manager only`

**Restatement.** Every day, every strategy is audited strictly by no fewer than seven agents. Each
agent checks everything in detail, and the result is one very detailed but easy-to-understand report,
sent to the Manager and to nobody else.

**Acceptance test.** A daily scheduled job runs per strategy, records at least seven distinct agent
runs with their individual findings, produces one consolidated report, and mails it to the Manager
only — provably not to the owner.

**Ambiguities.**

- `P14-A1` **ESCALATE TO OWNER** — **Seven agents checking WHAT, each?** "every single thing" is not
  a scope. Seven agents with no division of labour is seven copies of one audit.
  `assumption_markers:` `seven audit domains`, `agent roles defined`
- `P14-A2` **ESCALATE TO OWNER** — Daily, per strategy, times seven model agents is a standing cost
  that recurs whether or not anything changed. Does it fit `max_ai_spend_usd_per_day`, whose cap x
  30 must stay at or under the tier price (M-49)? `assumption_markers:` `fits existing cap`, `raise the cap`
- `P14-A3` **ESCALATE TO OWNER** — "send to Manager only" — is the owner deliberately excluded from
  this report, given the owner receives Phases 2 and 12? Confirm, because excluding the account
  owner from an audit of their own account is unusual. `assumption_markers:` `owner excluded`, `owner also receives`
- `P14-A4` **ESCALATE TO OWNER** — Does the audit have any POWER — may it pause a strategy or hold
  sends — or is it purely a report? `assumption_markers:` `audit can pause`, `report only`
- `P14-A5` **ESCALATE TO OWNER** — "minimum 7" — may the count grow, and who decides when?
  `assumption_markers:` `exactly 7`, `configurable agent count`
- `P14-A6` **RESOLVED IN REPO** — A daily beat entry is the mechanism, and exactly one container may
  run beat (M-37); the audit must be a beat entry in `app/workers/celery_app.py`, not a second
  scheduler.
