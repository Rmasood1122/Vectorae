# Run Pipeline v2 — DOCUMENTATION CONTRACT

Owner: agent DOC. Created 2026-12-13 on branch `claude/wonderful-cori-7s8s3s`.

This file states, per phase, **which documents a step must update and what it must say**. It is a
contract, not a record: it binds every PR in the programme. The live record of documentation this
programme makes stale is `docs/program/run-pipeline-v2/DOC-DRIFT.md`.

Nothing here authorises a doc edit ahead of its code. R-C6 ties a feature's spec to its code in the
**same PR**; R-C7 ties the route inventory and a new error code to the same PR. A doc edit landed
early is drift this programme created, and goes in DOC-DRIFT.md.

---

## 0. Preconditions — the state of the doc checks before this programme adds anything

Measured on this branch, 2026-12-13. Commands and exit codes:

| command | exit | result |
|---|---|---|
| `python3 scripts/agent/check_doc_citations.py` | **1** | 1 unresolved citation (pre-existing, not ours) |
| `python3 scripts/agent/check_agent_config.py` | **1** | crashes — `SyntaxError` parsing `app/mcp/tools/campaigns.py` |
| `python3 scripts/agent/check_doc_sync.py` | 0 | PASSED (diff-scoped; this branch touches none of its triggers) |

**Two of the three are already red, and one of them is red because `master` ships Python that does
not parse.** Detail in DOC-DRIFT.md rows D-1 and D-2. A programme PR that runs these checks will
inherit both failures; record that inheritance in the PR body or the programme will be blamed for
breakage it did not cause.

### Rules that bite hardest in this programme, with their evidence

- **R-C6** — spec in `docs/features/<name>.md` ships with the code (`.claude/rules/20-change.md`).
- **R-C7** — `python3 scripts/agent/api_inventory.py` after a route change; a new error code in
  `ERRORS.md` in the same PR (`.claude/rules/20-change.md`).
- **R-G1** — sealed files, `.claude/rules/10-gate.md`. DOC may not edit `.github/workflows/*`,
  `.githooks/*`, `.claude/hooks/*`, `.claude/settings.json`, `evals/registry.yaml`,
  `evals/compliance_testset.yaml`, `evals/baseline.json`, `scripts/gate/required_checks.txt`, or any
  test file named in `evals/compliance_testset.yaml`.
- **M-33** — `path:line` citations in the agent-facing docs are machine-checked by
  `scripts/agent/check_doc_citations.py`; the checker **cannot** tell that a citation landed on a
  different real line. Anything that must keep resolving uses the anchored form
  `` `path:line` (symbol) `` and the checker verifies the symbol within 6 lines.
- **M-77** — a line number carried into an actively edited file drifts within days (three times in
  two days on `app/api/sequences.py` alone). **Programme rule: cite file-plus-symbol with NO line
  number** for anything in a file this programme will keep editing. The citation checker accepts it;
  `check_agent_config.py` finds an error code by scanning `app/` anyway.
- **M-59** — a new MCP tool touches five places, two of them documentation: **both** copies of the
  skill reference, `.claude/skills/leadpilot-outbound/references/tools.md` and
  `plugins/leadpilot/skills/leadpilot-outbound/references/tools.md`, which
  `tests/test_connector_skill.py` compares with `filecmp` and cross-checks against the server's tool
  list in both directions.
- **check_agent_config.py `status` check** compares STATUS.md's gap rows **byte for byte** against
  `evals/vectorae/gap_register.csv`. GAP-OPS-02's row in STATUS.md says so in its own text. A
  careless STATUS.md edit turns the whole suite red. **Edit the CSV first, then copy the cell.**
- **M-54** — `check_agent_config.py` (`app_error_codes`) reads **any** dict literal
  `{"error": "<snake_case>"}` anywhere in `app/` as an API error code and demands an `ERRORS.md`
  row. A non-API mapping that uses `"error"` as a key trips it; the fix is a named constant for the
  key, NOT an `ERRORS.md` entry.
- **M-64 / `tests/test_docs_migration_claims.py`** — a doc that names a migration revision which
  does not exist fails the suite. Point at the source (`alembic heads`, `evals/baseline.json`),
  never a hard-coded count or head.

---

## 1. The documents this contract governs

| document | what it is for | who may edit it |
|---|---|---|
| `docs/features/<name>.md` | one spec per feature, R-C6 | the phase's build agent, in the code PR |
| `ERRORS.md` | every API error code, its shape and triage | the phase's build agent, same PR (R-C7) |
| `API_CONTRACTS.md` §8 | **generated** route inventory | `scripts/agent/api_inventory.py` only — never by hand |
| `docs/api/ROUTES.generated.md` | **generated** per-route auth | the same generator |
| `ARCHITECTURE.md` | components, data flow, trust boundaries, failure modes | build agent, same PR |
| `GLOSSARY.md` | one meaning per term | build agent, same PR as the term's first code use |
| `STATUS.md` | readiness rollup, gap table | the PR that moves a register row |
| `evals/vectorae/gap_register.csv` | source of truth for GAP-* | the PR that moves a row — **before** STATUS.md |
| `MEMORY.md` | durable facts | **blocked, see §3** |
| both `tools.md` copies | connector skill reference | build agent, same PR, byte-identical |
| `DOC-DRIFT.md` | this programme's staleness log | DOC |
| `.clauderules` | line-for-line mirror of `.claude/rules/*.md` | DOC, only if a rule changes |

---

## 2. Per-phase documentation requirements

"Spec" below is the `docs/features/<name>.md` file R-C6 requires. Names are proposals; the build
agent may rename, but one phase = one spec file, named in its PR.

### P1 — strategy selection prompt

- **Spec** `docs/features/run-pipeline-strategy-selection.md`: what the prompt asks, what happens
  when the owner answers nothing, and which strategies are offered (every active one, or a filtered
  set — state the filter and its owner-scope, R-C4).
- **ARCHITECTURE.md** §: only if a new component mediates the prompt. A prompt rendered by an
  existing route is not a new component.
- **API_CONTRACTS.md §8** via the generator if any route is added or re-secured.
- **ERRORS.md**: a refusal code for "no strategy selected" / "strategy not yours" (the latter must
  be the same 404 a missing strategy gets, R-C4).
- **GLOSSARY.md**: nothing new if it reuses `Strategy` as already defined (GLOSSARY.md "Strategy" =
  one AI research run plus the outreach campaign that follows). If this phase means something
  narrower, that is a second meaning and the term must be split, not overloaded.

### P2 — owner + manager kickoff mail

- **Spec** `docs/features/run-pipeline-kickoff-mail.md`: recipients, trigger, what the mail says,
  and **explicitly** that it is internal mail to the account's own people, not outreach — so R-L1,
  R-L2 and the compliance footer do not apply and the spec must say why.
- **GLOSSARY.md**: **"Manager" — blocking term collision, see §4.**
- **ARCHITECTURE.md** §9 if a new beat entry or task is added. Note M-37: beat runs in the **API**
  container and exactly one container may run it; `tests/test_worker_topology.py` guards it.
- **ERRORS.md**: only if a route can refuse.
- **STATUS.md**: nothing until a register row moves.
- Precedent to cite, not re-derive: `docs/features/daily-call-sheet.md` and `onboarding-email.md`
  are the two existing internal-mail specs. **M-110** applies — a run that mails and then records
  what it mailed must write the record **before** the send, in its own commit.

### P3 — 3x lead sourcing

- **Spec** `docs/features/run-pipeline-3x-sourcing.md`: what "3x" multiplies (the plan's per-run
  lead count? the strategy's? a constant?), and the cost consequence stated in money, since lead
  data is the largest cost line in every tier (GAP-PRICE-03).
- **ARCHITECTURE.md**: data flow, because this changes how many rows enter the pipeline per run.
- **GLOSSARY.md**: `fresh lead` if P3 is where freshness is first decided (see §4).
- **STATUS.md + register**: GAP-RT-09 (default-on daily sourcing, no on/off flag) and GAP-LV-23
  (second paid search beside a running one) are both touched by a 3x multiplier. If this phase
  changes either, move the register row first and copy the cell byte-for-byte.
- **ERRORS.md**: reuse `lead_search_in_flight` and `DATASET_NO_MATCH`; a 3x request that can
  partially fail needs its own code and row.
- Do **not** re-document the source catalogue; `docs/features/open-data-lead-sources.md` owns it.

### P4 — job posts

- **Spec** `docs/features/run-pipeline-job-posts.md`: the source of the posts, R-L7 (`safe_fetch`)
  for any user-supplied or discovered URL, and R-L5 (`prompt_safety` / `app/mcp/untrusted.py`) for
  any fetched text that reaches a model. Name both rules in the spec.
- **ARCHITECTURE.md**: new external dependency → trust boundary and failure mode. A new provider
  needs a circuit-breaker note; **M-90** applies — a Celery retry budget shorter than
  `circuit_cooldown_seconds` (300 s) is not a retry.
- **GLOSSARY.md**: `job post` (0 occurrences today) — define as a signal, and say whether it is
  evidence for Timing in F-P-T-A or a separate field.
- **ERRORS.md**: a provider-rejection code, distinct from a clean negative. **M-52 / GAP-LV-01** is
  the precedent: one string for three different causes is what made 83% of leads undiagnosable.
- **R-C3**: a new dependency needs the user's approval in this session and a license in the PR.

### P5 — website problem detection

- **Spec** `docs/features/run-pipeline-website-problems.md`: the list of problems detected, how each
  is measured, and — the hard part — what the **copy** may say about it. **M-86** is binding: a
  prohibition in a step brief is advisory and was broken by the very next render. If a detected
  problem reaches a copy prompt, the spec must name the deterministic guard behind it, or say that
  there is none and that the claim is therefore unguarded.
- **GLOSSARY.md**: `website problem` (0 occurrences) — see §4.
- **ARCHITECTURE.md**: new component + failure mode (a site that does not answer).
- **ERRORS.md**: refusal codes for an unfetchable site.
- **R-L7** named in the spec; every fetch through `app/services/safe_fetch.py`.
- **Copy-guard interaction, mandatory:** `generated_copy_guard` already holds a body that claims we
  ran an audit (`check_research`, GAP-OUT-07) and `tests/test_generated_copy_guard.py` pins
  `test_nothing_in_app_produces_a_visibility_audit` — a test that scans `app/` for an identifier
  containing `screenshot`/`visibility_audit`/`serp_`. **P5 may make that premise false.** If it
  does, `check_research` becomes wrong and the spec must say so; the test file is named in
  GAP-GATE-06's open enumeration and changing a sealed guard needs a gate PR (R-G1, R-G5).

### P6 — website open and domain discovery

- **Spec** `docs/features/run-pipeline-domain-discovery.md`.
- **ARCHITECTURE.md**: data flow — this sits beside the existing domain lookup.
- **GLOSSARY.md**: nothing new if it reuses the existing domain-geography vocabulary. **M-57** is
  binding and must be cited, not restated: geography authority is the lead, then the Strategy's ICP
  locations, then nothing — **and nothing ALLOWS**; the basis used is written to
  `enrichment_json["domain_lookup"]["geography"]`. GAP-LV-17 is the open compliance exposure that
  creates; a spec that widens domain discovery must say whether it widens GAP-LV-17 too.
- **ERRORS.md**: the distinct drop reasons already exist (`no_domain`, `domain_lookup_error`,
  `domain_rejected`, `geography_unknown`, `geography_mismatch`) — reuse them, do not add a synonym.
- **M-54** applies to any new `{"error": ...}` dict in `app/`.

### P7 — pain freshness

- **Spec** `docs/features/run-pipeline-pain-freshness.md`: the clock it measures against, the
  window, and what a stale pain does to the lead (dropped? held? scored lower?).
- **GLOSSARY.md**: `pain freshness` **and** `fresh lead` (0 occurrences each) — see §4. These two are
  the highest-risk terms in the programme: they will be used in copy, in scoring and in the audit
  mail, and if they mean different things in those three places the product lies to the prospect.
- **ARCHITECTURE.md**: failure mode — what happens when freshness cannot be established at all.
  **M-53** is the precedent to avoid: missing data must not outrank known-bad data.
- **ERRORS.md**: a drop reason if a stale pain drops a lead.

### P8 — social deep enrichment with backup

- **Spec** `docs/features/run-pipeline-social-enrichment.md`: the primary source, the backup, and the
  rule that chooses between them.
- **R-L3 is a hard stop and must be named in the spec**: no automated LinkedIn actions, held member
  sessions or scraping; LinkedIn is L0 assisted tasks and L3 consent import only (M-7, GAP-LI-01).
  **M-34**: the sealed `tests/test_linkedin_guard.py` scans every scanned file for third-party
  LinkedIn provider names — naming a removed provider **in a doc, a comment or an allowlist** breaks
  the gate. Key any exemption on the GAP id, never the module path. This is the single most likely
  way a P8 *document* turns the gate red.
- **GLOSSARY.md**: `deep enrichment` and `backup source` if the terms are kept.
- **GAP-LI-04 / `docs/PRIVACY_POLICY.md`**: a new enrichment subprocessor must appear in the
  subprocessor list. **DOC may not edit the privacy policy or `frontend/src/app/privacy/` — they are
  legal pages, and `tests/test_privacy_docs_truth.py` is sealed.** File it as a founder + lawyer
  item against GAP-LI-04, which already records that the list names neither Apollo nor Hunter.
- **ARCHITECTURE.md**: trust boundary per new provider.

### P9 — rule-based scoring gate

- **Spec** `docs/features/run-pipeline-scoring-gate.md`: every weight, every threshold, and the
  evidence each rests on. **The weights and the bar must be stated as unproven if they are**
  (GAP-CALL-01's open item is exactly this: "the weights and the bar of 77 are unproven").
- **GLOSSARY.md**: `scoring gate`, and `healthy strategy` if the gate reads it (see §4).
- **ARCHITECTURE.md**: this is a gate on the send path in effect, so it needs a failure-mode entry.
- **M-52 is binding**: a send gate's precondition must be satisfiable by the lead source, or it is
  an outage. The spec must state, per rule, what supplies the evidence the rule demands. The
  programme's live example: `ASSUMED_OWNER_TITLE` exists only because **none** of the 24 open-data
  sources carries a job title and `gate_automatic_verification` held every title-less lead at
  FLAGGED (STATUS.md, 2026-12-12).
- **ERRORS.md**: a refusal code if the gate answers a route.
- **R-G5**: a new legal or safety guard test file must be sealed in the commit that adds it, which
  makes that commit a gate change (R-G1). GAP-GATE-06 is the open enumeration of guard tests that
  were **not** sealed; a new one joins that row or needs a gate PR. Say which, in the PR.

### P10 — AI verification of the gate

- **Spec** `docs/features/run-pipeline-gate-verification.md`.
- **`tests/ai-golden-cases/MANIFEST.md`** — mandatory. Any AI prompt or model call updates the
  golden-case manifest (CLAUDE.md "Where to change what"). Golden cases live in `evals/ai/golden/`,
  and `evals/registry.yaml` is **sealed** (R-G1): adding a touchpoint to the registry is a gate PR.
- **GAP-EVAL-01 must be cited in the spec**: the AI gate grades `verification_mode="legacy"`
  (`tests/conftest.py:863`) while production defaults to `"single"` (`app/config.py:481`); 66 of
  1,131 cases prove nothing about shipped behaviour. **A new AI gate inherits that: its golden cases
  may grade a mode production does not run.** The spec must say whether its cases are affected.
- **M-83**: a golden case whose point is "the reviewer catches X" must supply an answer that is
  otherwise valid, or a fallback silently becomes the thing under test.
- **ARCHITECTURE.md**: failure mode — what the gate does when the model is unavailable. Fail closed
  or fail open is a compliance decision and must be stated, not left implicit.

### P11 — AI per-lead send time

- **Spec** `docs/features/run-pipeline-send-time.md`.
- **R-L1 is a hard stop**: no send path that bypasses the channel adapter's checks. A send-time
  change must add or remove **no** gate; the spec says so in those words, as
  `docs/features/time-to-first-meeting.md` already does.
- **M-102 must be cited**: a test calling `dispatch_due_messages_impl` with two or more first-touch
  messages and no pinned `now` fails by the wall clock at minutes :02, :03, :32 and :33. Pin `now`
  (M-69). Any spec that documents send-time behaviour with a worked example must pin the clock in
  the example too, or the example is wrong twice an hour.
- **GLOSSARY.md**: `send time` (0 occurrences) — and it must be distinguished from the existing
  `Account timezone` and `lead timezone` rows, which GLOSSARY.md already keeps apart.
- **ARCHITECTURE.md** §9 if the beat schedule changes.
- Existing constraints to cite, not re-derive: `send_time_first_touch_max_delay_hours` (default 6)
  caps a first touch, and `send_time_max_delay_hours` (72) is the general horizon — the 72 h applied
  to step 1 was the first real latency GAP-SPEED-01 found.

### P12 — the 22,500/week health rule

- **Spec** `docs/features/run-pipeline-weekly-health-rule.md`: where 22,500 comes from, per what
  (account? strategy? mailbox? deployment?), and what happens at the limit — **deferred, held, or
  dropped**. M-70's precedent: a pool that cannot send now **defers**, never drops.
- **GLOSSARY.md**: `healthy strategy` (0 occurrences) — see §4. This term will appear in the audit
  mail, in the UI and in a gate; one meaning.
- **ARCHITECTURE.md**: failure mode, and the **counter's scope**, which is where this kind of rule
  breaks. GAP-OUT-13 is the live precedent: the first-touch stagger was one counter per sweep for
  the **whole deployment**, so one account's backlog held back another's; it is now per account
  owner and still has no deployment-wide ceiling.
- **M-82**: a negative integer cannot be stored through `/admin/settings` (`system_settings._coerce`
  refuses it), so **-1 is not available as an "unlimited" sentinel**; 0 is what every numeric setting
  in that file already means by "off". A spec that documents `-1 = unlimited` documents something
  the system cannot store.
- **M-64**: do not hard-code 22,500 in a second document. Name the constant and its file.
- **ERRORS.md**: a refusal or deferral code.

### P13 — inbox / spam / junk / sent sweep with auto-drafted replies

- **Spec** `docs/features/run-pipeline-inbox-sweep.md`.
- **This phase has the heaviest privacy-doc coupling in the programme.** `docs/features/microsoft365-inbox.md`
  and the GAP-OUT-19 fix both record that **which folders are read, and when a body is downloaded,
  is a privacy control, not an optimisation** — `smtp_inbox` triages on headers alone and
  `ms365_inbox` uses `$select` for exactly that reason, citing privacy policy section 3. A sweep
  that adds `sentitems`, or that downloads a body earlier, **changes what the privacy policy claims**.
  DOC may not edit the policy. File it as founder + lawyer against GAP-LI-04 and say so in the PR.
- **ARCHITECTURE.md**: the folder list, both the read list and the deliberately-not-read list, with
  the note that both are asserted by tests.
- **GLOSSARY.md**: `sweep` (0 occurrences), `auto-drafted reply` (`draft`, 0 occurrences).
- **R-L5 named in the spec**: every inbound body is untrusted text and goes through
  `prompt_safety` / `app/mcp/untrusted.py` before it reaches a model. An auto-drafted reply is a
  model reading attacker-controlled mail; this is the programme's clearest R-L5 surface.
- **R-L2 / R-L6**: a reply is commercial mail. An auto-drafted reply that **sends** needs the
  unsubscribe and the one-click headers; if it only drafts, the spec says "drafts only, nothing
  sends" in those words.
- **Reply Copilot precedent, mandatory to cite:** `draft_problems` and `proposed_times()` already
  refuse a clock time we did not offer (GAP-OUT-03), and
  `tests/test_reply_copilot_strictness_guards.py` is **sealed**. An auto-drafted reply that routes
  around those guards is R-L1-shaped even though it is not a send path. Also **M-81**:
  `reply_copilot_enabled` defaults False and that default is pinned by the sealed
  `tests/test_reply_copilot.py:155` — **turning it on is a gate PR, not config** (GAP-OUT-04, still
  half open).
- **ERRORS.md**: codes for an unreadable mailbox; reuse `imap_last_error`'s vocabulary.
- **STATUS.md + register**: GAP-OUT-19 and GAP-OUT-22 are both `closed-pending-merge` on unmerged
  branches. A P13 sweep built on either inherits "not verified against a live tenant (R-S2)" and the
  spec must repeat that limitation rather than imply coverage.

### P14 — the 7-agent daily audit to the Manager

- **Spec** `docs/features/run-pipeline-daily-audit.md`: the seven agents, what each asserts, and
  **what the mail says when an agent could not run**. A report that omits a failed agent reads as a
  clean bill of health.
- **GLOSSARY.md**: `Manager` (blocking, §4), `audit` (1 occurrence today, in a different sense —
  check it), and `agent` if the programme's "agent" differs from `AGENTS.md`'s.
- **ARCHITECTURE.md** §9: new beat entry. M-37 again — one beat, in the API container.
- **M-110 is directly on point**: a probe file that prints and does not assert reports "passed" for a
  defect that is still there. A seven-agent audit that reports rather than asserts is that defect at
  scale. The spec must say, per agent, whether it asserts or merely prints.
- **M-108**: `caplog` alone does not prove nothing secret is logged — `get_logger` is structlog and
  its events do not reach `caplog` in the offline suite. An audit that reads logs must read both.
- **R-S5 / GAP-SEC-01**: the audit mail must not carry lead PII. Since `4442a1b` every log line has
  anything shaped like an email address replaced with `[email]`; **the audit mail is not a log line**
  and gets no such treatment for free. State what the mail carries.
- **STATUS.md**: P14 is the phase most likely to close or open register rows. Register CSV first.

---

## 3. MEMORY.md — measured, and the verdict

**Stated budget: 130 lines** (MEMORY.md's own header, "Pruning rule: when this file passes 130
lines"). **Measured: 150 lines** (`wc -l MEMORY.md`). The file is **20 lines, 15%, over budget.**

- 103 entries (`grep -cE '^- M-[0-9]+'`), 10 carrying a `[Supersedes …]` marker.
- **`docs/program/memory-archive.md` does not exist.** The destination the pruning rule names has
  never been created, so the `memory: prune` PR has never run — this is not a late prune, it is a
  first one.
- The header forbids adding an entry in the same PR as a code change, and forbids editing or
  deleting an old entry (append-only; supersede instead).
- STATUS.md records the consequence twice already: **M-111** (the open-data lead sources facts) is
  "in the PR body, not the file", and **GAP-SPEED-01**'s facts are "in the spec and this register
  row until the overdue `memory: prune` PR runs".

### Verdict: the `memory: prune` PR is a BLOCKER for this programme, and should run before the first programme PR merges.

Blunt reasoning:

1. The programme is 14 phases, every one of which generates exactly the kind of fact MEMORY.md
   exists to hold — a counter's scope, a gate's satisfiable precondition, a sentinel the settings
   layer cannot store. On the evidence of M-111 and GAP-SPEED-01, **those facts will not be written
   down.** Two have already been lost to this rule in two weeks.
2. A fact that lives only in a PR body is invisible to the next session. CLAUDE.md imports
   `@MEMORY.md` into every session; it imports no PR body and no register row. The whole point of
   the file is that the next agent reads it without being told to.
3. The prune is cheap and mechanical: 10 superseded entries plus any whose evidence path no longer
   exists, moved to a file that must be created, ids kept so citations resolve.
4. It cannot be done inside a programme PR. The header forbids it, and R-C2's 800-line limit is
   already a live problem on this repo (three branches are recorded as "far over R-C2's size limit").
5. It is **not** blocked on a person. Every other blocker in STATUS.md §5 waits on a founder or a
   lawyer. This one waits on nobody, which is the only reason it is still open.

**Recommendation, for the owner to accept or refuse:** one PR titled `memory: prune`, no code,
creating `docs/program/memory-archive.md` and moving the superseded entries, landed before phase P1.
Until it lands, every programme PR must put its durable facts in its spec **and** name them in the
PR body under a heading "facts owed to MEMORY.md", so the prune PR can sweep them in. DOC will log
each one in DOC-DRIFT.md as drift this programme created and did not fix.

---

## 4. New domain terms needing a GLOSSARY.md definition before coding starts

GLOSSARY.md's rule is **one meaning per term** and its own header says "Add a term in the same PR
that introduces it". Measured 2026-12-13 against the 82-line file: **all five of the owner's terms
have zero occurrences.**

| term | phase | occurrences in GLOSSARY.md | risk |
|---|---|---|---|
| **Manager** | P2, P14 | 0 as a defined term | **COLLISION — blocking.** `manager` is already a `WorkspaceRole` with a precise RBAC meaning: `app/services/rbac.py` (`ROLES`) defines `("owner", "manager", "sdr", "viewer")` and `RANK` puts it at 2, "everything an owner can do with the data, approves SDR launches, manages SDRs and viewers (not other managers)". The owner's "Manager" is a **human recipient of mail**. Two meanings, one word, in a file whose rule is one meaning per term. Resolve by naming before P2 is coded, not after. |
| **pain freshness** | P7 | 0 | Needs a clock, a window and a unit. Used in scoring, in copy and in the audit mail — three places that must agree. |
| **fresh lead** | P3, P7 | 0 | Overlaps `pain freshness` and must not be a synonym for it. State whether freshness is a property of the lead, of the pain, or of the sourcing run. |
| **website problem** | P5 | 0 | Becomes a claim in prospect-facing copy. Define the enumeration, or copy will invent one (M-86: a prohibition in a brief is advisory). |
| **healthy strategy** | P9, P12 | 0 | Collides conceptually with the existing `StrategyStatus` enum (`pending, researching, verifying, verified, needs_human_review, failed, budget_exhausted`, GLOSSARY.md "Strategy") and with mailbox health (`mailbox_health.gate`). Say which of the three it is, or it is a fourth. |

Secondary terms the phases introduce with 0 occurrences today, needing a row when first used:
`job post` (P4), `deep enrichment` / `backup source` (P8), `scoring gate` (P9), `send time` (P11 —
must be kept apart from the existing `Account timezone` and lead-timezone rows), `sweep` and
`auto-drafted reply` (P13). `audit` has 1 occurrence today, in a different sense — check it before
reusing the word in P14.

**Contract: no phase may be coded until its terms have a GLOSSARY.md row drafted in the PR.** The
row ships with the code (R-C6's shape), but the *wording* is agreed first, because a term that
reaches copy and a gate under two meanings is the M-86 failure in vocabulary form.

---

## 5. What a programme PR must contain, as a checklist

- [ ] `docs/features/<name>.md` for this phase, in this PR (R-C6)
- [ ] `python3 scripts/agent/api_inventory.py` run, output committed, if any route changed (R-C7)
- [ ] every new error code has an `ERRORS.md` row, anchored **file + code string, no line number** (M-77)
- [ ] every new `{"error": ...}` dict in `app/` is a real API code, or its key is a named constant (M-54)
- [ ] `ARCHITECTURE.md` updated for a new component, data-flow change, trust boundary or failure mode
- [ ] `GLOSSARY.md` row for every new term, one meaning, cross-checked for collision (§4)
- [ ] `evals/vectorae/gap_register.csv` updated **first**, then STATUS.md's cell copied byte-for-byte
- [ ] both `tools.md` copies updated and **byte-identical** for every new MCP tool (M-59)
- [ ] facts owed to MEMORY.md listed in the PR body under that heading (§3)
- [ ] `python3 scripts/agent/check_doc_citations.py`, `check_agent_config.py`, `check_doc_sync.py`
      run with exit codes recorded, and any inherited failure from §0 named as inherited
- [ ] no sealed file touched (R-G1); if one must be, it is a separate `claude/gate-` PR
- [ ] `git grep -nE "^[[:space:]]*(master|claude/[A-Za-z0-9._-]+|feature/[A-Za-z0-9._/-]+|fix/[A-Za-z0-9._/-]+)[[:space:]]*$"`
      run against the branch **and again against `origin/master` after merging** (M-66, M-88) —
      see DOC-DRIFT.md D-2 for why this is not theoretical this week
