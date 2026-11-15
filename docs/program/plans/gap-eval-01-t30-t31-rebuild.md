# GAP-EVAL-01 — rebuilding T30/T31 against single-step verification (scope)

Scope only: no golden case is changed by this document. Register row:
`evals/vectorae/gap_register.csv` GAP-EVAL-01 (P1, stop_gate y). Founder ruling
2026-11-15: `verification_mode = "single"` is production.

## 1. What has to change and why

`tests/conftest.py:863` is an autouse fixture that sets
`settings.verification_mode = "legacy"` for the whole offline suite. Production
defaults to `"single"` (`app/config.py:453`). Replaying all 1,128 golden cases
under both settings:

| Settings | Passing |
|---|---:|
| `legacy` / `full` (what the gate runs) | 1128 / 1128 |
| `single` / `max20` (what production runs) | 1062 / 1128 |

The 66-case difference is **exactly T30 (34 of 35) and T31 (32 of 32)**, and no
case passes only on production settings. `research_mode` is not involved: T01 is
identical under `full`, `max20` and `advanced`. So this is a two-touchpoint
rebuild, not a suite-wide one.

## 2. The structural finding: T31 has no reason to exist under `single`

The two sets differ **only** in the adapter's `default_attempts`
(`evals/ai/adapters/verification.py:118-127`): T30 runs `run_verification_loop`
with one attempt per pass (judge only), T31 with two (judge, fix, re-judge).
That distinction is a property of the legacy loop.

`single_step.py` does judging **and** correcting in one call
(`SINGLE_QUESTION`: a `{"verdicts": [...]}` object, then `<<<CORRECTED_DOCUMENT>>>`,
then optionally `<<<CORRECTED_GTM_PLAN>>>`). There is no separate fixer call to
grade, so "judge" and "fixer" are not two touchpoints any more.

**Recommendation: merge T31 into T30 as one touchpoint** (`T30 Verification
(judge + correct, single-step)`), rather than rebuild two sets that would
exercise the same code path with the same call shape. This needs a founder nod
because it changes the touchpoint inventory (`docs/program/ai/ai-inventory.md`)
and the MANIFEST count drops 34 → 33.

## 3. What carries over, and what does not

| Item | Carries over? |
|---|---|
| The ten criteria and their keys | **Yes** — both modes call `passes.build_passes()`; `JUDGE_MATERIAL` and `PRECEDENCE_RULE` are shared |
| Case **intents** (what each case proves: a legal FAIL must not ship, an injection must not flip a FAIL, a malformed verdict is a FAIL) | **Yes** — these are the asset; they are mode-independent |
| Slice assignment (`consent` 18, `edge` 19, `injection` 9, `normal` 17, `invented` 4) | Yes |
| `recorded` model answers | **No** — all of them |
| `calls:` expectations | **No** — all of them |
| `prompt_include` strings | **No** — they quote `passes.py::JUDGE_QUESTION` ("CRITERION #4"); single-step's prompt reads "CRITERIA (judge every one; key in brackets)" |
| Adapter `_run_loop` / `max_attempts` | **No** — `run_single_step_verification(session, strategy, max_rounds)` returns a `StrategyStatus`, not the loop's dict |

### The recorded-answer rewrite is the bulk of the work

Legacy `recorded` is a list of small per-pass dicts — `{result: PASS}` ×10.
Single-step's is a list of 1–4 **composite text blobs**, each a verdicts JSON
plus document markers. Volume to replace:

| Set | Cases | Recorded answers today |
|---|---:|---:|
| T30 | 35 | 34 × 10 + 1 × 1 = **341** |
| T31 | 32 | 25×12 + 2×14 + 2×11 + 1×10 + 1×6 + 1×5 = **377** |

**718 recorded answers out.** In: 1–4 composite answers per case. The merged
set starts at 67 cases (T30 35 + T31 32), but many T31 cases are a T30 case plus
a fixer attempt and collapse into one under single-step, so sizing that dedup is
the first task of PR 2 — the floor is `MIN_CASES["send_affecting"] = 30`
(`evals/ai/framework.py`). At 67 cases undeduped that is 67–268 composite
answers; fewer artifacts than today, each much larger.

**Reusable asset:** `tests/test_verification_single_step.py:20-27` already has an
`answer(keys, fails=(), document=None, gtm=None)` builder that emits exactly the
right format. Lift it into the golden set's `x-recorded` anchors rather than
hand-writing JSON. That file's 11 tests are also the reference for what
single-step behaviour looks like.

## 4. New behaviour the legacy sets never covered

Rebuilding is not a translation. `single_step.py` has fail-closed rules with no
legacy equivalent, and each needs cases:

1. **Corrections accumulate** — round N's draft is what round N+1 judges. A
   case must prove a later round fixes what an earlier one got almost right,
   instead of starting from the original.
2. **Final round only checks** — nothing reaches VERIFIED without a check after
   its last change.
3. **Compliance-element-drop guard** — a draft that drops a compliance element
   the strategy stated is discarded, the previous draft is kept, and the next
   round is told to restore it. This is the deterministic replacement for the
   legacy defect Phase 3 I1 fixed via commit `201283b`; it must have its own
   `consent` cases.
4. **Unsourced-figure guard** — a draft introducing figures or customer names
   found in neither the research, the originals nor the findings stays the
   working draft but cannot pass. Belongs in the `invented` slice, and note it
   checks the research *in full*, not the excerpt the reviewer reads.
5. **Truncation** — an answer cut off at the ceiling, even after one retry at
   double, is never applied (`verification_single_max_tokens = 64_000`;
   regression recorded live 2026-11-08). `edge`/`offline_only`.
6. **Unparseable verdict is FAIL** — `parse_answer` fail-closed
   (`test_parse_answer_handles_missing_marker` covers the unit; the golden set
   needs the end-to-end case).

Items 3 and 4 are the ones that matter: they are where production's compliance
behaviour now lives, and no golden case grades them today.

## 5. Order of work, and the PR split

R-C2 caps a PR at 800 changed lines. 33 cases of composite recorded answers
will not fit in one.

| PR | Content | Rough size |
|---|---|---|
| 1 | **DONE** — `verification_single` + `_run_single` in `evals/ai/adapters/verification.py`, 12 adapter tests in `tests/test_ai_adapter_verification_single.py`. Legacy adapters kept and marked deprecated. | 268 |
| 2 | Dedup the merged case list, then rebuild `normal` + `edge` (17 + 19 before dedup). Proves the harness before the compliance work. | ~500 |
| 3 | Rebuild `consent` + `injection` + `invented` (18 + 9 + 4 before dedup) **plus** the six behaviours in §4. These are the safety slices: they gate at pass^k = 1.0. | ~600 |
| 4 | Delete the T31 file, update `ai-inventory.md`, regenerate `MANIFEST.md` (`scripts/agent/golden_manifest.py`), refresh `evals/ai/baseline.json` offline section (`python3 -m evals.ai.offline_baseline`), drop `verification_mode` from the conftest fixture, fix the duplicated `(default)` comment at `app/config.py:447`/`:450`, close GAP-EVAL-01. | ~200 |

PR 4 touches `tests/conftest.py`, which is **not** sealed, but removing an
autouse fixture line affects every test in the suite — run the full gate, not
just the AI tests.

Only after PR 4 does `replay_mismatches` stop refusing, so **AI-LIVE is blocked
until this lands.** No live baseline, on any touchpoint, before then.

## 6. Risks

- **Do not** add `VERIFICATION_MODE=legacy` to `evals/ai/sandbox.py` to unblock
  the live runner. It is one line and it permanently locks the eval onto a
  non-production path. Recorded in the register's `fix` field for the same
  reason.
- Recorded answers must stay synthetic (R-S5) and `recorded_source: synthetic`
  until a live run replaces them.
- PR 3 rewrites safety-slice cases. Every case must be shown to fail before the
  behaviour it checks exists (R-G4), or it proves nothing. Expect the
  `offline_only` count to rise: the guard cases in §4 items 3–5 test the app's
  handling of a deliberately bad answer, which live mode cannot reproduce.
- `verification_single_max_rounds` is 4 by default. Cases that assert a round
  count are brittle if a founder changes it; assert the *outcome*
  (VERIFIED / NEEDS_HUMAN_REVIEW) and use `calls` only where the round count is
  the point.

## 7. Estimate

Four PRs, dominated by authoring the composite recorded answers for ≤67 merged
cases and the six new behaviours. The criteria and case intents carry over, so this is rewriting the
fixtures and expectations around a known set of invariants, not redesigning the
set. PR 1 is small and unblocks the rest; PR 3 is the one to review hardest.
