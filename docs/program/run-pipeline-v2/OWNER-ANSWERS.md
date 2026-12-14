# Owner answers — 2026-12-13

**Every quoted line in this file is the owner's own typed words, copied character for character,
spelling and grammar untouched.** He answered a numbered list of 17 questions on 2026-12-13. This
file is the record of those answers: what each one settles, what changed in
`docs/program/run-pipeline-v2/STEPS.yaml` because of it, and what it did not settle. Where this
file's commentary and the owner's words disagree, his words win.

The machine-readable half is the `owner_answers` block of `STEPS.yaml`, which
`scripts/program/check_plan_adherence.py` reads so an ambiguity the OWNER answered is told apart
from one an agent answered for him. Only an ambiguity his words settle outright is listed there; an
ambiguity his words merely narrow stays in its phase's `blocked_by`, narrowed, with the narrowing
written into the blocker.

Written by agent PLAN-UPDATE. No step was marked built, verified or shipped: nothing has been built.

---

## 1

> `3x OF TARGETED leads for example user ask for 90,000 leads per month so Vectorae find 270,000`

**Answers:** `P3-A1` — the most consequential open question in the plan. 3x is the number SOURCED,
then filtered down toward the target; it is not 3x delivered. A target of 90,000 leads a month means
sourcing 270,000 a month.

**Changed in STEPS.yaml:** `P3-A1` recorded in `owner_answers` as answered by the owner, and the
sourced-versus-delivered `ESCALATE` removed from P3's `blocked_by`.

**Does not settle:** `P3-A3` (what happens when the source cannot yield 3x) and `P3-A4` (who
approves the 3x provider spend) are untouched. The spend blocker on P3 stands, and the figure he
gave created a new blocker of its own — see answer 3.

## 2

> `on UI in Strategy tab it ask to provide Targeted leads per month and and ICP ceriteria`

**Answers:** `P3-A2` — what the "leads target" IS. It is a per-month number the owner types on the
Strategy tab, beside the ICP criteria. Not a plan quota, not `AUTO_DISCOVERY_LEADS_PER_RUN`, not the
`max_leads` request field. It also bears on Phase 1, whose subject is what the Run Pipeline surface
asks for.

**Changed in STEPS.yaml:** `P3-A2` recorded in `owner_answers`, and the "which of the three
disagreeing lead counts" `ESCALATE` removed from P3's `blocked_by`. No P1 step was rewritten: all
four P1 steps were already `not_started`, and designing the field's surface is the architect's work,
not this agent's (R-C1).

**Does not settle:** which field holds the number. A per-strategy monthly target column already
exists on `master` (migration `0127_strategy_lead_target`, `app/services/lead_target.py`, and a
`LeadTargetSettings` component in the web app), and an ICP criteria column already exists
(migration `0128_add_strategy_icp_criteria`, with no web-app reference found for it). So this may be
a surfacing task on existing columns rather than a new field — a measurement someone must make
before P1 or P3 plans a migration. Recorded in the `P3-A2` note in `owner_answers`.

## 3

> `per Strategy I have contacted to Microsoft company they allow me to send 10,000 mails per month`

**Answers:** `P12-A1` — 22,500 is PER STRATEGY, not per account.

**Also states a new fact, and a contradiction, which is NOT reconciled here.** His Microsoft
agreement allows **10,000 mails per month**. P12's rule is 22,500 a week, which is about 97,500 a
month — roughly ten times what his agreement allows. Both numbers are his. They are recorded
side by side and left to him; an agent reconciling them would be choosing a send volume on his
behalf.

**Changed in STEPS.yaml:** `P12-A1` recorded in `owner_answers`; the per-strategy-or-per-account
`ESCALATE` removed from P12's `blocked_by`; and a new `OWNER-NUMBERS` blocker added to **both** P3
and P12 naming the ten-fold gap and the sourcing figure from answer 1.

**Does not settle:** the capacity blocker on P12 (22,500 a week is about 3,214 a day against
per-mailbox caps of 100) stands, and is now sharper, not softer.

## 4

> `Both`

**RECORDED BUT UNMAPPED.** No question in the plan of record is known to be the one this answers, so
nothing in STEPS.yaml was changed for it. Candidate readings, none acted on:

- the most likely candidate offered when this answer was relayed: may an `sdr` enrol cross-workspace,
  AND must that enrolment still pass the launch gate — "yes to both";
- `P2-A3`, whether `ho do` is "who does" or "how to do" — "both" would be an odd answer to it;
- `P13-A5`, which mailbox providers are read — "both" fits only if the question was put as two.

**Does not settle:** anything. Ask him which question he was answering.

## 5

> `two tailored mails`

**Answers:** `P2-A2` — TWO mails, each tailored: one to the Owner, one to the Manager. Not one mail
to two recipients, not a cc.

**Changed in STEPS.yaml:** `P2-A2` recorded in `owner_answers`, and the one-mail-or-two `ESCALATE`
removed from P2's `blocked_by`.

**Does not settle:** P2 stays blocked on six other blockers, including what `Manager` is
(`P2-A1`, narrowed by answer 8 but still open on the identity half) and whether these internal mails
count against send caps and the review queue (`P2-A6`).

## 6

> `< 90 days is correct`

**Answers:** `P7-A1` — the freshness window is under 90 days. A pain signal older than 90 days is
not fresh.

**Changed in STEPS.yaml:** `P7-A1` recorded in `owner_answers`, and the "what age counts as stale,
and whether 3 or 5 is the line" `ESCALATE` removed from P7's `blocked_by`.

**Does not settle:** three P7 blockers stand — whether the rule is fresh-AND-unsolved or only the
conjunction he named, that every freshness concept in the repository is today a ranking input that
never blocks a send, and what happens to a lead whose pain age is unknown, which is most leads.
P7 also still waits on the evidence store and on P5.4.

## 7

> `no it never hold send because this reason`

**Answers:** `P12-A3` — the unhealthy-week report does NOT hold the send. It reports only.

**Changed in STEPS.yaml:** `P12-A3` recorded in `owner_answers`, and the send-hold `ESCALATE`
removed from P12's `blocked_by`. That escalation was the one that would have added a new send gate
and touched R-L1 and the sealed send-path tests; P12 therefore adds no send-path gate. No
send-path code is in scope for P12 as a result.

**Does not settle:** `P12-A2`, whether 22,500 is a target or a dashboard label, is narrowed by this
(it is not a gate on sending) but not closed, and stays open along with the exactly-22,500 boundary.

## 8

> `act and report also to Manager only if No Manager on Vectorae then report to Owner`

**Answers:** `P14-A3` and `P14-A4`. The daily audit reports to the Manager, and to the Owner only
when no Manager exists on Vectorae. And it MAY ACT, not only report.

**Changed in STEPS.yaml:** both recorded in `owner_answers`; the `to Manager only` contradiction
`ESCALATE` removed from P14's `blocked_by`; and `P2-A1`'s blocker on P2 narrowed in place — the half
asking who receives the mail when no member holds the role is answered and said so, while the half
asking what `Manager` IS stays open.

**Does not settle:** what the audit may act ON. "act" is unbounded, and no step here assumes any
power for it. Also unsettled: whether `Manager` means the workspace `manager` role, a named human
or a new concept, and which manager of several receives the mail. P14 stays blocked on those, on
the manager-address resolver, on spend, and on what each of the seven agents checks.

## 9

> `yes`

**RECORDED BUT UNMAPPED.** Candidates it might answer, none acted on: `P1-A1` (does the chooser
still appear with exactly one strategy), `P7-A4` (read `Vectorae do no this` as "does not do this"),
`P13-A1` (auto-send a passing reply with no human), `P14-A5` (may the agent count grow). These are
not interchangeable — `P13-A1` in particular is the highest-risk send in the system — so a bare
"yes" was not written into any of them.

**Does not settle:** anything.

## 10

> `approve it if it is good`

**Answers:** the foundation phase's own existence (`OWNER-DECISION-P0`), conditionally.

**Changed in STEPS.yaml:** P0 was REDUCED to the two steps that other phases cannot be built without
and approved at that size: the run record (P0.2, 280 estimated lines) and the evidence store (P0.3,
360), about 640 lines in total. Both are now `not_started` with an empty `blocked_by`; their
acceptance commands and measured acceptance exits are unchanged. Everything else that was in P0 moved
to a new phase `P0b`, blocked, with a blocker naming it as deferred, not-yet-justified scope: the
orchestrator seam (P0.1, 430 lines), the contingent erasure gate PR (P0.4) and the enrichment-merge
rule (P0.5, 140 lines). Step ids were kept so existing citations still resolve. P0's
`owner_requirement` and the "NOT AUTHORITATIVE" wording of its restatement are unchanged; one
sentence was appended to the restatement recording the approval and what was cut.

**Does not settle:** that this is scope he asked for. It is not one of his 14 phases, so it remains
invented scope under G4 and the adherence checker still reports both P0 and P0b as such — correctly,
because the checker compares against what he originally asked for, and an approval does not rewrite
that. Nor does it settle P0.5, which is the rule that stops one pipeline stage overwriting another
stage's evidence: it guards the store P0.3 builds, and it now sits in the deferred phase.

## 11

> `I don't have a lawyer yet so we will not work on it yet`

**Answers:** who is holding every legal-gated item, and why.

**Changed in STEPS.yaml:** the legal blockers on P8 and P13 now name HIS decision instead of an
absent lawyer's review — `OWNER-DECISION-LEGAL (2026-12-13)` quoting this answer — and name the
steps it holds: P8.1, P8.2, P8.3 and P13.3. Their status is unchanged: still blocked.

**Does not settle:** nothing becomes buildable. Two other legal items named when this answer was
relayed — the postal address (GAP-OPS-01, GAP-OPS-04) and the standing-sequence lawful-basis
wording — are not steps in this plan; they live in `STATUS.md` section 5, which this agent does not
own and did not edit. Someone with that file should carry the same wording across.

## 12

> `I have Render API on $7 and Render worker $7 already`

**Answers:** what the hosting is. The api and worker services are on Render's $7 Starter plan.

**Changed in STEPS.yaml:** recorded under `owner_constraints.hosting`. No step changed.

**Does not settle:** it is not more memory. Starter is the same 512 MiB limit as free (M-38), so
this is paid headroom rather than a fix for anything, and nothing in the plan may assume a larger
container.

## 13

> `i will merge every PR manualy`

**Answers:** who merges. The owner merges every PR himself.

**Changed in STEPS.yaml:** recorded under `owner_constraints.merges`. Every `acceptance` field in
the file was read for an assumption that an agent merges; none makes one, so no acceptance needed
correcting. MERGE-B and R-S4 are unchanged by this answer — they already say the same.

**Does not settle:** throughput. Every step's completion now waits on him, which is a scheduling fact
the plan does not model anywhere.

## 14

> `so Fix it`

**RECORDED BUT UNMAPPED.** It reads as an instruction to repair something named just before it in his
list, which is not recoverable from the answer alone. Candidates, none acted on: the master import
breakage already recorded against P1.4's measured acceptance exit; the Pipeline page's truncated lead
counts (M-97); the ten-fold mail-volume gap in answer 3. Nothing in STEPS.yaml was changed for it,
because "fix it" without a subject cannot be turned into a step without inventing the subject.

**Does not settle:** anything.

## 15

> `it is already set to $150 and $110 of this month is already wasted`

**Answers:** the GitHub Actions budget. It is $150 a month and about $40 of it remains this month.

**Changed in STEPS.yaml:** recorded under `owner_constraints.ci_budget` as a measured constraint on
how often anything may be pushed. One push to a non-draft PR starts both workflows, about 29 runner
minutes, and the merge runs both again (M-51); an exhausted budget stops CI for every PR in the
repository and looks exactly like a code failure (M-36).

**Does not settle:** how the remaining $40 is to be divided between the phases, or what happens to
the programme when it runs out mid-month.

## 16

> `fix that`

**RECORDED BUT UNMAPPED.** Same shape as answer 14 and no more recoverable: it points at something
named beside it in his list. Nothing in STEPS.yaml was changed for it.

**Does not settle:** anything.

## 17

> `yes`

**RECORDED BUT UNMAPPED.** A second bare "yes", to a different question from answer 9, and neither
question is known. Nothing in STEPS.yaml was changed for it.

**Does not settle:** anything.

---

## What the 17 answers did to the plan, in total

- Two steps became unblocked: P0.2 and P0.3, the reduced foundation the owner approved.
- Three steps moved to the deferred phase P0b and stay blocked: P0.1, P0.4 and P0.5.
- Seven escalated ambiguities are now recorded as answered by the owner himself: `P2-A2`, `P3-A1`,
  `P3-A2`, `P7-A1`, `P12-A1`, `P12-A3`, `P14-A3` and `P14-A4`.
- One blocker was narrowed rather than removed: `P2-A1`.
- One new blocker was added, to every step of P3 and of P12: `OWNER-NUMBERS`, naming the ten-fold gap
  between his Microsoft allowance and P12's rule, and the sourcing volume his 90,000 target implies.
- Four legal-gated steps now name his own decision as the reason they are held: P8.1, P8.2, P8.3,
  P13.3.
- Five answers are recorded and not acted on: 4, 9, 14, 16, 17.

No phase other than P0 became unblocked. Every other phase that was blocked still holds at least one
blocker the answers do not touch — provider or model spend, R-C3 for a dependency the owner has not
approved, R-G1 for a sealed file, a legal gate he has chosen not to work on, a build dependency on
work that does not exist yet, or an ambiguity he was not asked about.
