# Step report template — Run Pipeline v2

The fixed shape of a step-completion report. One report per step, at
`docs/program/run-pipeline-v2/reports/<step-id>.md`. Scaffold it with
`python3 scripts/program/step_report.py --scaffold <step-id>`; fill every
`TODO:` marker; `--check <step-id>` refuses a step marked `verified` or
`shipped` in `STEPS.yaml` while any marker is still there.

## This tooling is NOT the product's weekly update

Read this before using `--weekly`. Two different things share the word "weekly":

- **Product requirement P2** promises the Owner and the Manager a **weekly
  update for every pipeline run**. That is a feature to be built **in the
  application** — scheduled, delivered to a customer, subject to the send path
  and its compliance rules. It is not built here and nothing in this directory
  ships it.
- **`step_report.py --weekly`** is a **build-programme digest**: what this fleet
  of agents shipped, what is blocked, what the owner must decide, and what the
  build has cost so far. It is read by the owner of the build, from this
  repository, and it sends nothing to anyone.

A step that claims to satisfy P2 must point at application code and a test, not
at this script.

## Rules for writing one

- Line 1 after the title states **DONE** or **NOT DONE**. No "largely", no
  "effectively", no "pending final verification". If a required part is
  missing, the step is NOT DONE.
- The owner's own words for the phase are copied **verbatim** from `STEPS.yaml`
  (`owner_requirement`), never paraphrased, so the owner can check we built what
  was asked.
- An evidence slot that cannot be filled keeps its `TODO:` marker and the reason
  goes in "Remaining failures / limitations". An absent slot is worse than an
  unfilled one.
- "WHAT I DID NOT DO" is mandatory and may not be empty. A report that lists
  only wins is how a half-built step gets signed off.

---

<!-- TEMPLATE BODY BEGINS -->

# <step-id> — <step title>

**STATUS: DONE | NOT DONE**

## Phase this step serves — the owner's own words (verbatim)

> TODO: owner_requirement, copied verbatim from STEPS.yaml

Phase: `<phase-id>` — <phase title>

## Evidence package

Quoted verbatim from `CLAUDE.md`, "Evidence package every task returns":

> 1. Changed files (path + purpose). 2. Commands executed verbatim with exit
> codes. 3. Test output (counts, failures, runtime). 4. `promote.py` result.
> 5. Pre-fix failing state of new tests (or why it can't be shown).
> 6. Remaining failures / limitations. 7. Out-of-scope discoveries — **reported,
> not fixed**. 8. Commit SHA + CI run URL.
> Missing items ⇒ the work is NOT VERIFIED.

### 1. Changed files (path + purpose)

TODO: every changed file, repo-relative path, one line of purpose each

### 2. Commands executed verbatim with exit codes

TODO: the exact command lines run, each with its exit code

### 3. Test output (counts, failures, runtime)

TODO: pass count, fail count, runtime in seconds, from the real run

### 4. `promote.py` result

TODO: PROMOTE or BLOCK from python3 evals/tools/promote.py, or why it was not run

### 5. Pre-fix failing state of new tests (or why it can't be shown)

TODO: the new tests failing before the fix, or the reason that cannot be shown

### 6. Remaining failures / limitations

TODO: what still fails or is unproven, including anything left as a TODO above

### 7. Out-of-scope discoveries — reported, not fixed

TODO: defects found on the way and deliberately not fixed (R-C1), or "none"

### 8. Commit SHA + CI run URL

TODO: commit SHA on the branch, and the CI run URL, or why neither exists yet

## What this changed for the owner

TODO: one plain sentence, no jargon, what is different for the person paying

## What the owner must decide or do next

TODO: the decision or action needed, or "nothing"

## Next step

TODO: the next step id and title, or "none — phase complete"

## WHAT I DID NOT DO

Mandatory. Scope deliberately left, with the reason for each.

TODO: what was in reach and not done, and why (rule id where one applies)

<!-- TEMPLATE BODY ENDS -->
