# The ICP is derived after verification, from the verified document

## The defect

The criteria that decide **who gets emailed** were derived from research no
fact-check had touched, before the fact-check was even enqueued. Three facts,
each read from the code:

1. Verification rewrites **only** `strategy.strategy_document`
   (`app/verification/consensus.py`, `strategy.strategy_document = revised`).
   It never corrects the `research_steps` rows the document was assembled
   from. Pinned by `test_verification_still_rewrites_only_the_document`.
2. `extract_icp_criteria` read those raw rows — phases 2 and 3 of the
   `STRATEGY` pipeline — i.e. the uncorrected text.
3. The call sat in the tail of `run_pipeline`, which set
   `status = VERIFYING` and enqueued `run_verification` only **afterwards**.

So an invented fact in the ICP research reached the provider query, the lead
list, and from there the copy prompts. This is the same root cause as the
three false claims in delivered mail (GAP-OUT-06, GAP-OUT-07): several
consumers read raw `ResearchStep` rows while only the document is corrected.

A second, smaller cost: a strategy that then **failed** verification had
already paid for two model calls and had its playbook bucket bound from text
about to be rejected.

## What changed

Two moves. No migration, no route, no new setting.

**When.** `app/workers/tasks.py` — the ICP extraction, `ensure_pattern_key`
and the send-time plan moved out of `run_pipeline` into
`_bind_icp_and_send_time`, called from `run_verification` after the loop and
**before** `autopilot_tasks.enqueue_advance` (which sources leads, and
sourcing needs the ICP).

**What text.** `app/services/icp_extraction.py` — `_research_text` returns
the text and which source it came from:

| Precedence | Source | When |
|---|---|---|
| 1 | `pattern_inputs_json["icp_override"]` | a person set it by hand (GAP-LV-25) |
| 2 | `strategy.strategy_document` | status is `VERIFIED` and the document is non-empty |
| 3 | raw phase 2/3 `research_steps` | everything else — unchanged |

The source used is logged and returned, so a run can be told apart
afterwards.

## Decisions worth keeping

**This narrows the input, on purpose, and that is a real trade.** The
document holds the eight phase **syntheses** (`engine._assemble`,
`step_no % 9 == 0`), so it carries fewer details than every phase 2/3 step.
The details it keeps have been through the factual pass. A corrected
conclusion beats an uncorrected detail when the output is a list of real
people to email. Written down because it is the kind of thing that gets
"tidied" back.

**`NEEDS_HUMAN_REVIEW` is not verified.** `consensus` leaves the document
unchanged and sets that status when the factual pass fails closed, so such a
document is exactly the text we do not trust. It falls back to the raw rows.
Asserted.

**Verified with an empty document falls back too**, rather than handing the
model an empty brief.

**An override still wins over everything.** Criteria a person set by hand are
used as set, with no model call — this change must not reach past them
(GAP-LV-25, `docs/features/icp-override.md`).

**A strategy that fails verification now gets neither the ICP nor the
send-time plan**, which is right: `ENROLLABLE_STATUSES` and lead sourcing
both require `VERIFIED`, so nothing downstream could use what would have been
bound. It also stops paying for two model calls on rejected text.

**Still best effort.** A failure in the binding must never fail an otherwise
clean verification, exactly as it never failed a clean pipeline. A refusal
(the owner's daily AI limit) only defers the bucket binding to lead sourcing,
which retries it.

## What this does NOT fix

- **The other six consumers.** `message_personalization` (email copy),
  `autopilot` (step briefs), `meeting_prep`, `reply_copilot`,
  `whatsapp_templates` and `strategy_read` still read raw `ResearchStep`
  rows. This is the cheap half of GAP-OUT's section D item 16; the costly
  half — verifying the research steps themselves, so every consumer reads
  corrected text — is a separate decision about cost per strategy and is
  deliberately not taken here (R-C1).
- **Anything already sourced.** No backfill: strategies whose ICP was derived
  before this still carry it, and `icp_criteria_json` on existing
  `lead_batches` is untouched.
- **Whether the document's narrower text yields *better* criteria** is
  unmeasured against live rows (R-S2) and unmeasurable offline while
  GAP-EVAL-01 stands.

## Tests

`tests/test_icp_after_verification.py` — 11 tests. **9 failed before the
change**, all 11 pass after:

```
python3 -m pytest tests/test_icp_after_verification.py -q
# before: 9 failed, 2 passed       after: 11 passed
python3 -m pytest tests/test_icp_criteria_service.py tests/test_icp_override.py \
  tests/test_icp_endpoints.py tests/test_pattern_key.py tests/test_pipeline_run.py \
  tests/test_pipeline_resume.py tests/test_verification.py \
  tests/test_verification_consensus.py tests/test_send_time.py \
  tests/test_autopilot_launch.py tests/test_playbook_scores.py -q
# 271 passed
```
