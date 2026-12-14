# Run Pipeline v2 — DOC DRIFT LOG

Owner: agent DOC. Opened 2026-12-13 on branch `claude/wonderful-cori-7s8s3s`.

The live record of documentation this programme makes stale, plus the documentation that was
**already** stale when the programme opened. The contract that governs the fixes is
`docs/program/run-pipeline-v2/DOC-CONTRACT.md`.

Rules for this file:

- **One row per drifted document.** No invented rows. Every row names evidence that was executed or
  read, not inferred.
- A row opened as `fixed: no` stays open until the PR that fixes it is named in the `evidence`
  column. Do not close a row by deleting it.
- A row for drift **this programme created** must name the step id that created it.
- `step id` is `PRE` for drift that predates the programme.

Format: `date | step id | document | what went stale | fixed | evidence`

---

## 1. Open rows

### D-1 — `evals/vectorae/gap_register.csv` cites a line that moved

| field | value |
|---|---|
| date | 2026-12-13 |
| step id | PRE |
| document | `evals/vectorae/gap_register.csv` |
| what went stale | One citation reads `app/api/sequences.py:634 (ACTIVE)`. The symbol `ACTIVE` is not within 6 lines of line 634 — `sequence.status = SequenceStatus.ACTIVE` now sits at line 692, about 58 lines down. `scripts/agent/check_doc_citations.py` fails on it. |
| fixed | **no** |
| evidence | `python3 scripts/agent/check_doc_citations.py` → **exit 1**, "cites app/api/sequences.py:634 (ACTIVE) but 'ACTIVE' is not within 6 lines". Identical on `origin/master` (`git show origin/master:app/api/sequences.py \| sed -n '630,640p'` matches the working tree), so this is **not** caused by this branch. Exactly the M-77 pattern: a line number carried into an actively edited file. `grep -n ACTIVE app/api/sequences.py` → 692, 1395. One occurrence in the CSV. |
| owner | whoever owns `evals/vectorae/gap_register.csv` — DOC may not edit the register this wave |
| note | The fix is to drop the line number and cite `` `app/api/sequences.py` (ACTIVE) ``, which the checker accepts (M-33). This is the programme's first worked example of why DOC-CONTRACT §0 forbids line numbers in actively edited files. |

### D-2 — `master` ships two Python files that do not parse, and `check_agent_config.py` cannot run

| field | value |
|---|---|
| date | 2026-12-13 |
| step id | PRE |
| document | `scripts/agent/check_agent_config.py`'s whole output — and therefore every doc consistency guarantee it provides (`errors`, `paths`, `ignore`, `status`, `inventory`) |
| what went stale | Not a doc edit: **stray merge-conflict branch labels in `app/`**. `app/mcp/tools/campaigns.py` lines 93 and 98 are bare indented lines reading ` claude/dreamy-edison-80jijs` and ` master`; `app/mcp/tools/workspace_operations.py` lines 342 and 347 are the same. Both files raise `SyntaxError: invalid imaginary literal`. `check_agent_config.py` `ast.parse`s every file in `app/` to collect error codes, so it **crashes before reaching any check** — including the `status` check that compares STATUS.md's gap rows byte-for-byte against the register. **The repo currently has no working agent-config check at all.** |
| fixed | **no** |
| evidence | `python3 scripts/agent/check_agent_config.py` → **exit 1**, traceback ends `File "<unknown>", line 93 / claude/dreamy-edison-80jijs / SyntaxError: invalid imaginary literal`. `git grep -nE "^[[:space:]]*(master\|claude/[A-Za-z0-9._-]+)[[:space:]]*$"` returns the four lines. `python3 -c "import app.main"` fails with the same `SyntaxError` — `app/main.py:408` does a module-level `from app.mcp.server import routes`, and `app/mcp/server.py:45,58` imports both broken modules. Present on `origin/master`: `git grep` against `origin/master` returns the same four lines. |
| owner | **escalated — not DOC's file.** Reported to the programme, not fixed. |
| note | **This is M-66 / M-88 again, in a third variant.** M-88 recorded that the labels were created *at the merge* and the branch was clean; here the labels are already on the PR #442 branch tip (`git show 64f2af19^2:app/mcp/tools/campaigns.py` fails to parse), so it was **pushed broken and merged broken**. `origin/master` head is `68b81b61` (merge of #445, 2026-12-13 10:13Z) on top of `64f2af19` (merge of #442, `claude/dreamy-edison-80jijs`). Consequences, by the same reasoning M-88 records: the MCP connector cannot be built, and Render auto-deploy is **ON** for `leadpilot-api` with `autoDeployTrigger: commit` (M-35), so the API crash-loops on the next deploy. STATUS.md's claim that `#431 merged 2026-12-12 … gate green at 1.0, live on master` is now out of date, and STATUS.md still lists `claude/dreamy-edison-80jijs` as "NOT merged" in the GAP-OUT-25/26 rows. |

### D-3 — STATUS.md describes `claude/dreamy-edison-80jijs` as unmerged; it is merged

| field | value |
|---|---|
| date | 2026-12-13 |
| step id | PRE |
| document | `STATUS.md` (GAP-OUT-25, GAP-OUT-26, GAP-OPS-04 rows) |
| what went stale | Three rows say "branch `claude/dreamy-edison-80jijs`, not merged". The branch merged as PR #442. GAP-OUT-25 appears **twice** in the gap table with two different bodies (one for the Microsoft 365 reputation-bounce fix, one for the connector actor-attribution fix), which is a duplicate id. |
| fixed | **no** |
| evidence | `git log --oneline -3 origin/master` → `68b81b61 Merge pull request #445 …`, `64f2af19 Merge pull request #442 from Rmasood1122/claude/dreamy-edison-80jijs`. Duplicate id read directly from STATUS.md §1. |
| owner | whoever owns the register — register CSV first, then STATUS.md byte-for-byte (DOC-CONTRACT §0) |
| note | Duplicate GAP ids are the M-84 pattern one level up: two branches cut before the other merged, each claiming the next id, merging cleanly because the rows sit in different regions of the file. Nothing asserts GAP-id uniqueness, as nothing asserted M-id uniqueness. |

### D-4 — MEMORY.md is over budget and two changes' facts were never written

| field | value |
|---|---|
| date | 2026-12-13 |
| step id | PRE |
| document | `MEMORY.md`, and the missing `docs/program/memory-archive.md` |
| what went stale | MEMORY.md's own header sets a 130-line pruning budget. The file is **150 lines** — 20 over, 15%. `docs/program/memory-archive.md`, the destination the rule names, **does not exist**, so the `memory: prune` PR has never run. Two recent changes' durable facts were therefore never written to the file: **M-111** (open-data lead sources; STATUS.md says it "is in the PR body, not the file") and **GAP-SPEED-01**'s facts (STATUS.md: "in the spec and this register row until the overdue `memory: prune` PR runs"). |
| fixed | **no** |
| evidence | `wc -l MEMORY.md` → 150. `grep -cE '^- M-[0-9]+' MEMORY.md` → 103 entries; `grep -oE '\[Supersedes[^]]*\]' MEMORY.md \| wc -l` → 10. `ls docs/program/memory-archive.md` → "No such file or directory". MEMORY.md line 14 states the rule. STATUS.md states both lost-fact cases. |
| owner | founders / programme lead — needs a `memory: prune` PR with no code change |
| note | **DOC's verdict: this blocks the programme.** Reasoning in DOC-CONTRACT.md §3. Until it lands, every programme PR must list its durable facts in the PR body under "facts owed to MEMORY.md", and DOC opens a row here for each one. |

---

## 2. Watch list — documents this programme will make untrue fastest

Not drift yet. Opened as rows the moment the named phase lands.

| document | phase | why it goes first |
|---|---|---|
| `GLOSSARY.md` | P2, P7, P9, P12 | Five owner terms with **zero** occurrences today (`Manager`, `pain freshness`, `fresh lead`, `website problem`, `healthy strategy`), and `Manager` collides head-on with the `WorkspaceRole` `manager` defined in `app/services/rbac.py` (`ROLES`). One meaning per term is the file's rule; this programme breaks it on day one unless the terms are named first. |
| `tests/test_generated_copy_guard.py` premise | P5 | `test_nothing_in_app_produces_a_visibility_audit` scans `app/` for an identifier containing `screenshot`/`visibility_audit`/`serp_`. **Website problem detection may make that premise false**, which makes `check_research` wrong rather than protective (M-86's product-false vs structurally-false distinction). |
| `docs/PRIVACY_POLICY.md` + `frontend/src/app/privacy/` | P8, P13 | A new enrichment subprocessor, or a sweep that reads a new folder or downloads a body earlier, changes what the policy claims. **DOC may not edit either** — legal pages, and `tests/test_privacy_docs_truth.py` is sealed. Files against GAP-LI-04, which already names neither Apollo nor Hunter. |
| `ARCHITECTURE.md` §9 | P2, P13, P14 | Three phases add beat entries. M-37: beat runs in the **API** container and exactly one container may run it; `tests/test_worker_topology.py` follows the supervisor indirection. |
| both `tools.md` copies | any phase adding an MCP tool | `tests/test_connector_skill.py` `filecmp`s them and cross-checks the server's tool list **in both directions** (M-59). A one-copy edit is an instant red. |
| `STATUS.md` | P3, P9, P13, P14 | The `status` check compares its gap rows byte-for-byte against the register CSV — and that check **cannot run at all right now** (D-2), so a careless edit will go unnoticed until D-2 is fixed and then turn the suite red all at once. |
| `ERRORS.md` | P4, P5, P7, P12, P13 | Five phases add refusal or drop codes. Anchor on file + code string, **no line number** (M-77). |

---

## 3. Check-run history

| date | branch | `check_doc_citations` | `check_agent_config` | `check_doc_sync` |
|---|---|---|---|---|
| 2026-12-13 | `claude/wonderful-cori-7s8s3s` | **1** (D-1) | **1** (D-2, crash) | 0 (PASSED) |
