# STATUS.md — Vectorae production readiness

 claude/dreamy-cray-zy6oyg
**Last updated: 2026-11-21.** **`master` IS RED — GAP-OPS-03 (P0):** three Python files on
master do not parse and `alembic heads` reports three heads, so the next deploy's migration step
fails. PR #287 was merged 32 s before its gate finished red. Fixed on
`claude/dreamy-cray-zy6oyg`, not yet merged.
Previously, by the lead-pipeline repair branch (`claude/dreamy-cray-zy6oyg`, PR #287, merged). The system could mail **nothing at all** from its only
live lead source: **GAP-LV-16 (new, the blocker)** — `#282`'s named-role send gate and the
shared dataset contradicted each other, so every dataset lead held at `FLAGGED` for ever while
`scripts/tdlr_to_vectorae.py` was generating the very title the gate wanted and the dataset
layer discarded it. Fixed end to end (migration `0115_business_record_title`) **without
relaxing the gate**. **GAP-LV-03** ("Hi Llc") and **GAP-LV-04** (a `.co.uk` domain for a Dallas
contractor, and why `country` was null) are closed; **GAP-LV-01/02** are half closed — every
silent failure now names itself (seven distinct drop reasons, an ERROR when the domain provider
fails, an `evidence` flag separating a measured score from a floor) while the provider fault and
what an unscoreable lead *should* score stay founder decisions. **No score was changed and the
send gate was not weakened.** Round 2, by founder request: dropped leads are **recoverable**
without re-sourcing (`recover_leads`, dry run by default; a lead dropped by a *decision* is never
touched), scoring records **both ways** (heuristic and model side by side), rescoring is reachable
from the connector (`rescore_leads`), and geography follows **the lead, then the Strategy, then
nothing** — where *nothing* allows, by founder decision, so the basis used is written to each row
and the residual exposure is **GAP-LV-17**. Two operational consequences: TDLR-converter datasets
need a **re-import** for geography, and the geography gate finds **fewer** domains by design.
**Also 2026-11-21**, from the lead-scoring/named-role batch (#280, #281, #282) and a
read-only Render audit merged into this branch: **PRODUCTION IS DOWN — GAP-OPS-02.** All three
Render services are `plan: free` and `suspended` with `suspenders: ["billing"]`, and
`GET https://api.calendarharvest.com/health` returns **503**. Render pools **750 free instance
hours per workspace per month** and three always-on services burn ~72 h/day, so they exhaust it
in ~10–11 days. Nothing sources, scores, verifies or sends until two services move off free, and
**GAP-LV-12's parked batch cannot be resumed** — the resume is an HTTP POST to the suspended API
whose chain needs the suspended worker. The same batch filed **GAP-GATE-01..04** (the release
tooling produces false failures, and a green `quick_gate` does not imply `eval-gate` passes),
**GAP-ORG-01** (the named co-founder has no repository access, so MERGE-B and CONTRIBUTING §5
rest on a false premise) and **GAP-QA-03**.
Previous rollup: 2026-11-18, the cost-based pricing PR (DECISIONS PRICE-COST / PRICE-PPM):
every plan price re-derived from the measured cost of serving one account — **Leads Only $259,
Starter $279, Growth $549, Scale $1,599**, and **pay per meeting re-opened at $109** — replacing
the 2026-11-10 numbers, which had no cost model and were wrong by up to three orders of magnitude
(Scale was **$547,520/month**). Every `max_ai_spend_usd_per_day` is now bound by
`cap × 30 ≤ price`. Closed GAP-PRICE-01; filed GAP-PRICE-02..04 (free-tier monthly hole, no
per-account data quota, and a per-meeting price resting on an unmeasured conversion rate).
**Earlier rollups condensed** (200-line budget; each register row is the source of truth):
2026-11-18 worker memory + connector lead status; 2026-11-17 the LeadValets audit
(GAP-LV-01..07); 2026-11-15 route/job usage evidence, GAP-EVAL-01 (#258), docs-freshen (#257).
Owner: co-founders.
**Verdict: in production, NOT production-ready, and `master` is green — but the green is narrower than
it reads.** MASTER-RED (eval-gate failures at `f49ea04`) was resolved by PRs #252–#256; local repro on
`b50ccb7` confirms `tests/test_ai_evals.py` (1182 passed) and `tests/test_connector_skill.py`
(6 passed) are both green. **GAP-EVAL-01** (filed 2026-11-15) qualifies it: 66 of the 1,128 AI eval
cases grade `verification_mode="legacy"`, which production does not run, so the AI gate's pass result
does not cover the shipped verification path. That includes T30 pass 4, the legal and compliance
check this file calls the ship-blocker.
P0 legal/brand gaps are closed or contained; open
items are founder-side (legal address, Google verification, privacy text) and engineering
debt that makes failures silent (fail-open rate limits, uncoded errors, no live AI eval). Worker hosting
is no longer one of them: GAP-LV-07 was fixed at $0 by config, not by a plan upgrade.

**Last updated: 2026-11-21** by the lead-pipeline repair branch
(`claude/dreamy-cray-zy6oyg`, five commits): the system could mail **nothing at all** from its
only live lead source, and five faults along one chain are fixed or made visible.
**GAP-LV-16 (new, the blocker):** `#282`'s named-role send gate and the shared dataset
contradicted each other — the dataset path could not carry a title, so every dataset lead held at
`FLAGGED` for ever while `scripts/tdlr_to_vectorae.py` was generating the very title the gate
wanted and the dataset layer discarded it. Fixed end to end (migration
`0115_business_record_title`) **without relaxing the gate**. **GAP-LV-03** (`'Hi Llc'`,
`'Hi Mccarthy'`) and **GAP-LV-04** (a `.co.uk` domain for a Dallas contractor, and the reason
`country` was null) are closed. **GAP-LV-01** and **GAP-LV-02** are half closed: every silent
failure now names itself — seven distinct drop reasons, an ERROR when the domain provider fails,
and an `evidence` flag separating a measured score from a floor — while the provider fault, the
re-run of 451 dropped leads, and what an unscoreable lead *should* score stay founder decisions.
**No score was changed and the send gate was not weakened.** Two operational consequences to note:
datasets imported through the TDLR converter need a **re-import** for geography (the state is not
recoverable from `raw_json`), and the geography gate deliberately finds **fewer** domains.
**Verdict: in production, NOT production-ready, and `master` is RED** (see the last paragraph).
Open items are founder-side (legal address, Google verification, privacy text) plus engineering
debt that makes failures silent (fail-open rate limits, uncoded errors, no live AI eval); the P0
legal/brand gaps are closed or contained.

**PRODUCTION IS DOWN: GAP-OPS-02 (P0).** All three Render services are `plan: free` and
`suspended` with `suspenders: ["billing"]`; `GET https://api.calendarharvest.com/health` → **503**.
Render pools **750 free instance hours per workspace per month** and suspends every free web
service when they run out; three always-on services exhaust that in ~10-11 days. `render.yaml` asks
for `plan: starter` on the API and the worker (#285) — the fix lands on the next Blueprint sync.
Until then nothing sources, scores, verifies or sends, and GAP-LV-12's parked batch cannot be
resumed. Row in §1, billing decision in §5.

**GAP-EVAL-01 narrows what the AI gate proves**: 66 of the 1,128 AI eval cases grade
`verification_mode="legacy"`, which production does not run — T30 pass 4, the legal and compliance
check this file calls the ship-blocker, among them. A green `eval-gate` does not cover the shipped
verification path.

Previous rollups, newest first; the detail lives in the register, `MEMORY.md` and `DECISIONS.md`.
**2026-11-21**, lead-scoring/named-role batch (#280-#282): a scoring failure is distinguishable
from "nothing to score"; an automatic `VERIFIED` now requires a **named role**. Filed
GAP-GATE-01..04 (the release tooling produces false failures, and a green `quick_gate` does not
imply `eval-gate` passes), GAP-ORG-01 (the named co-founder has no repository access, so MERGE-B
and CONTRIBUTING §5 rest on a false premise), GAP-QA-03 and GAP-UI-01.
**2026-11-18**, cost-based pricing (PRICE-COST / PRICE-PPM, M-48/M-49): Leads Only $259, Starter
$279, Growth $549, Scale $1,599, $109 per booked meeting, replacing numbers wrong by up to three
orders of magnitude; every sold tier's daily AI cap bound by `cap × 30 ≤ price`.
**2026-11-18**, worker memory (M-37/M-38): GAP-LV-07 fixed at **$0** by config, 227-235 MiB flat.
**2026-11-17** LeadValets pipeline audit (GAP-LV-01..07); **2026-11-15** route/job usage evidence
(GAP-RT-01..10) and the GAP-EVAL-01 PR (#258). Owner: co-founders.

**`master` is RED (2026-11-21).** #287 merged a half-removed merge conflict — three stray
branch-name lines in this file and two phantom rows in `gap_register.csv` — which fails
`tests/test_agent_config.py` on both `status` and `budgets`. Repaired on the branch that found it.
 master

Sources of truth (this file is a rollup; when they disagree, they win and this file is corrected):
`evals/vectorae/gap_register.csv` (GAP-*), `docs/FINDINGS_REGISTER.md` (F-*), `docs/program/DECISIONS.md`,
`docs/program/status.json` (phases). Update this file in the same PR that moves any item (doc-sync skill).
ETA is blank until a founder sets one; agents do not invent dates.

## 1. Gap register (every row of `gap_register.csv`)

"Verified" = what the item's own check showed on 2026-11-13. Where it disagrees with the register, the
register needs updating (reported, not changed by this PR).

| ID | Sev | Register status | Verified 2026-11-13 | Owner | ETA |
|---|---|---|---|---|---|
| GAP-LI-01 | P0 | closed-pending-merge | **Merged**: the third-party LinkedIn provider and post-reader modules are gone from `app/integrations/`; guard tests sealed (`tests/test_linkedin_guard.py`). Register's check names a deleted test file | founders | |
| GAP-LI-02 | P0 | closed-pending-merge | **Merged**: only the "Removed on 2 November 2026" note mentions RapidAPI (help article 43) | founders | |
| GAP-LI-03 | P0 | closed-pending-merge | Moot after LI-01 (no Unipile session exists to end); register's test file never created | founders | |
| GAP-SEAL-01 | P0 | closed-pending-merge | **Merged**: LinkedIn guard files in `evals/compliance_testset.yaml` | founders | |
| GAP-CL-01 | P0 | closed-pending-merge | Fix commit `2810b8e` on master; pricing copy not re-checked live | founders | |
| GAP-CL-02 | P0 | closed-pending-merge | Fix commit `2810b8e` on master; `playbook_access: true` remains in `frontend/src/content/plans-snapshot.json` — confirm the copy, not the flag, was the issue | founders | |
| GAP-BR-01 | P1 | closed-pending-deploy | Redirects present in `frontend/vercel.json`; live check needs deploy | founders | |
| GAP-BR-02 | P1 | closed-pending-deploy | needs deploy + `brand_leaks.py --fail-on-a` | founders | |
| GAP-BR-03 | P1 | open | **Open**: `frontend/src/content/product-facts.json:12-14` sameAs → old-name profiles | founders | |
| GAP-A11Y-01 | P2 | closed-pending-merge | **Merged**: no `maximumScale`/`userScalable` in `frontend/src/app/layout.tsx` | founders | |
| GAP-SEO-01 | P2 | closed-pending-merge | Fix commit `2810b8e` on master; live crawl not re-run | founders | |
| GAP-SEO-02 | P3 | closed-pending-merge | Fix commit `2810b8e` on master; live robots.txt not re-fetched | founders | |
| GAP-EXT-01 | P1 | open | **Open, founder-side**: Gmail restricted scopes need Google verification (console) | Rehan / Ahmad | |
| GAP-OPS-01 | P1 | open | **Open, founder-side, legal**: CAN-SPAM postal address for production unknown | Rehan / Ahmad | |
| GAP-LI-04 | P1 | open | **Open**: `docs/PRIVACY_POLICY.md:57` and `frontend/src/app/privacy/page.tsx:168-169` still name Unipile and RapidAPI as subprocessors (needs lawyer review, LEGAL-101) | founders + lawyer | |
| GAP-LI-05 | P2 | open | Open: legacy `linkedin_accounts` table and Unipile lead columns kept; offboard script exists | founders | |
| GAP-LI-06 | P2 | closed-pending-merge | **Merged**: LinkedIn `SENT` written by `linkedin_tasks.complete()` (`app/workers/outreach_tasks.py:1043`) | founders | |
| GAP-EVAL-01 | P1 | open | **Open, stop-gate** (filed 2026-11-15, scope measured 2026-11-15): `tests/conftest.py:863` forces `verification_mode="legacy"`; production defaults to `"single"` (`app/config.py:453`). Replaying all 1,128 cases under both settings gives 1128 vs 1062 passing — **66 cases, exactly T30 (34/35) and T31 (32/32)**, T30 pass 4 among them. `research_mode` is not part of it (T01 identical in all three modes). Also blocks every live run | Rehan / Ahmad | |
| GAP-RT-01 | P2 | open | **Parked as dormant+documented by founder decision 2026-11-15.** 12 connect-only routes; both tasks confirmed orphaned (no dispatcher outside their own module). Privacy text is asserted by the sealed `tests/test_privacy_docs_truth.py`, so removal or wiring needs a gate PR (R-G1) | Rehan / Ahmad | |
| GAP-RT-02 | P3 | closed-pending-merge | **Deprecated in this PR**: handler raised 501 unconditionally, so no caller ever succeeded. `deprecated=True`; removal on or after 2026-12-15 (M-12) | founders | |
| GAP-RT-03 | P2 | open | **Open**: beat entry runs every 12h while the post source was removed 2026-11-02; output read only by two zero-client routes. Needs two read-only production SQL counts (R-S2 blocks an agent) | Rehan / Ahmad | |
| GAP-RT-04 | P3 | open | Open: kept "for existing callers" (Zapier / Make) per the module docstring; whether any remain is exactly what static analysis cannot see | Rehan / Ahmad | |
| GAP-RT-05 | P2 | open | **Open, enabling gap**: no access logging by route template, so GAP-RT-03/04/06/07/09 are all undecidable. Log the template only — four candidate paths carry recipient tokens (R-S5) | Rehan / Ahmad | |
| GAP-RT-06 | P2 | open | Open: ~35 operations with no shipped client caller; several are protected by sealed guard tests, so none is a removal candidate without a gate PR (R-G1) | founders | |
| GAP-RT-07 | P2 | open | **Open, keep-not-kill**: `/admin/webhook-deliveries` verified cross-tenant with a status filter, NOT a duplicate of the owner-filtered user route. Includes two money paths | founders | |
| GAP-RT-08 | P2 | open | Open: dormant behind two flags and self-declared UNVERIFIED against a real Postmaster account; will run untested code the first time a flag is flipped | Rehan / Ahmad | |
| GAP-RT-09 | P2 | open | **Open**: default-on daily sourcing of 1,000 leads per active strategy, no on/off flag. Spend is capped by `spend_guard.batch_scope`, so this is controllability, not uncapped spend. **Exception:** accounts listed in `LIMIT_EXEMPT_EMAILS` (proposed, `docs/features/limit-exempt-accounts.md`) are not capped | Rehan / Ahmad | |
| GAP-RT-10 | P3 | open | Open: `os.getenv` against the settings standard plus process-local dedup that resets when the worker sleeps (M-23). Deliberately NOT fixed here: a bool settings field changes `OWNER_ALERT_OVERRIDE=0` behaviour (R-C1) | founders | |
| GAP-RT-11 | P3 | open | **Open, guard shipped**: `scripts/agent/check_doc_citations.py` + `tests/test_doc_citations.py` guard the 10 live agent-facing docs (92 citations, 0 failures) and fire on a replay of the real #260 drift. Still blind to a citation that drifts onto a different real code line without an anchor; `docs/` outside those 10 files is untriaged | founders | |
| GAP-LV-01 | P1 | open | **Half fixed 2026-11-21 (this branch), half founder-side.** Was: 451 of 542 leads (83%) dropped `no_email_found` with no way to tell a provider fault from a clean negative -- three different events wrote that one string and one of them made no provider call at all, while `resolve_domains`' counts (including its `errors` tally) were discarded by the caller. **Fixed here:** `no_domain`, `no_person_name`, `domain_lookup_error`, `domain_rejected`, `geography_unknown`, `geography_mismatch` and `no_email_found` are distinct on the lead; the counts are returned; the stage logs ERROR when the domain provider failed and WARNING when no lead in the batch got an email. **Still open:** the provider fault itself and re-running the lookup for the 451 dropped leads, both needing the founder-side key/quota check **Round 2 (same branch):** the leads are now **recoverable without re-sourcing** — `lead_recovery` + `GET/POST /strategies/{id}/leads/recovery` + the `recover_leads` connector tool return failure-dropped leads to `enriched` and re-run the chain, dry run by default. A lead dropped by a **decision** (suppression, exclusion, a data-subject objection, a duplicate) or with an unrecognised reason is never touched. Still founder-side: the provider key/quota, and pressing the button | Rehan / Ahmad | |
| GAP-LV-02 | P1 | open | **Half fixed 2026-11-21 (this branch).** Was: coverage 1 of 542 (0.2%), the one scored lead at 38/weak with problem 25 and timing 30 -- the no-evidence floors, 0.50 of the rubric weight -- and nothing recording which numbers were measurements. **Fixed here:** every dimension carries `evidence: bool`, a floor's reason says it is a floor, and a run that is mostly floors logs a WARNING. **No score was changed** -- what an unscoreable lead should score is a product decision. Measured and pinned on the way: `lead_scoring.seniority` gives an **unknown** title 0.4 and a known junior one 0.3, so a lead with no title outranks one known to be junior, and Fit reaches **66, not 50**. **Still open:** the minimum viable signal set, and that `fit_signals` never reads location at all **Round 2 (same branch):** scoring records **both ways** — each dimension keeps the heuristic and the model side by side with `used`, where a model row used to overwrite the heuristic's reason outright. Rescoring is reachable from the connector as `rescore_leads`; the bulk route already existed (`only_unscored=false` rescores everything) | Rehan / Ahmad | |
| GAP-LV-03 | P1 | closed-pending-merge | **Fixed 2026-11-21 (this branch).** `person_name` treated any comma as `LAST, FIRST`, so `TEXADIA HOME TECHNOLOGIES, LLC` became `Llc Texadia Home Technologies` -- and the `lead.first_name` merge token is `full_name.split(' ')[0]` (there is no first_name column), so `Mccarthy Building Companies Inc.` greeted **"Hi Mccarthy"**. Parsing moved to `app/services/person_names.py:88` (person_name): the legal form is **kept in place** rather than swapped or stripped -- stripping it left `Solar2sk` with no evidence of being a company, which then greeted "Hi Solar2sk" -- and `greeting_name` returns `""` for a company, which degrades to a model brief, so it fails closed and never renders "Hi ," | founders | |
| GAP-LV-04 | P1 | closed-pending-merge | **Fixed 2026-11-21 (this branch).** `names_match` compares names and nothing compared places, so `jandmelectrical.co.uk` was accepted for a Dallas contractor. `geography_allows` now runs after the name match: another country's suffix is refused, and a lead with **no country on file is refused rather than assumed local**; ccTLDs sold as generic (.io .ai .co .me) and new gTLDs (.plumbing) stay allowed. The reason `country` was null is also fixed -- `scripts/tdlr_to_vectorae.py` stripped the state out of the city field and emitted no state column, so `country="US"` could never be inferred; it now emits `city_state_zip`. **Records imported earlier need a RE-IMPORT**: the state is not recoverable from `raw_json` **Amended by founder decision 2026-11-21** ("work according to Strategy", trust it fully): the order of authority is the lead, then the strategy's declared locations, then nothing — and *nothing now allows* where it refused. A US-only strategy still refuses a `.co.uk` for a lead with no country of its own. The basis used is written to the row so `basis: none` is auditable. Residual exposure filed as **GAP-LV-17** | founders + lawyer | |
| GAP-LV-05 | P2 | open | **Open, filed 2026-11-17**: company-news enrichment keyed on `lead.company` alone returned PyPI package listings (`gges 0.0.12`, "Geography and Environmental Science") as a prospect's news. Feeds Timing scoring and personalization. **Not** an injection breach — `prompt_safety.block` wraps it (`app/services/fpta_scoring.py:419 (prompt_safety)`), so R-L5 holds; this is precision only | founders | |
| GAP-LV-06 | P1 | open | **Open, filed 2026-11-17, stop-gate for sending**: three `active` email sequences on one strategy, all named "Outreach", enroll the same lead — proven by three step-1 messages at an identical `2026-11-16T18:14:00+00:00` (all cancelled). Send approval is pre-authorized to **2026-12-12** across all four channels, so no human approval intervenes. Contradicts the strategy's own 2-per-area contact cap | Rehan / Ahmad | |
| GAP-LV-07 | P1 | closed-pending-verification | **Fixed at zero cost 2026-11-18.** Was: 508.0 MiB of 512.0 MiB (99.2%) and **11 `server_failed` events** with `oomKilled.memoryLimit: 512Mi` in 20 h, while CPU sat at 0.027 of a 0.15 limit — every beat job dying partway. Now: beat runs in the API container (M-37), `worker_max_memory_per_child=120_000` recycles a bloated child instead of the container dying, and `CELERY_CONCURRENCY=1`. Render API read 2026-11-18: memory **flat at 227-235 MiB (44-46%)**, **zero** `server_failed` events since the 06:08Z deploy. The intermediate state (beat moved + child cap, concurrency 2) oscillated 225-392 MiB and still took ~1 kill per 2h10m — the **variance** was the killer, and the second fork was the variance. **Starter ($7) would have changed nothing**: same 512 MiB. Open until `/health` reads `celery: ok` and 24 h pass clean | Rehan / Ahmad | |
| GAP-LV-08 | P2 | closed-pending-merge | **Fixed 2026-11-18, founder chose option (a).** `Sequence.status` gated nothing — `rg 'sequence.status'` over the dispatch and the engine returned **no hits**, and `enroll_leads` never read it. Now `STOPPED_SEQUENCE_STATUSES = {paused, completed}`: `enroll_leads` raises `SequenceStopped` first, and the send path returns `sequence_<status>` beside `campaign_paused`. `draft` is deliberately NOT stopped — Autopilot enrols into a DRAFT sequence and only then marks it ACTIVE. Pausing stays reversible (the gate leaves the message queued). **Scope correction:** this makes the GATE real, not the control — nothing writes a stopped status, so it is unreachable today (**GAP-LV-15**). Do not read it as "pausing a sequence now works" | founders | |
| GAP-LV-09 | P1 | open | **Filed 2026-11-18**: `cancel_pre_auth` succeeded and `get_pre_auth` reads `active: false`, yet the next day `get_send_approval_state` read **approved on all four channels** from a `decided_at` of 2026-11-12 valid to 2026-12-12. `decline_send` covers today only, so the daily gate reverted to the long-dated record. Nothing sent — but only because no lead reached `verified`, not because the stop held | Rehan / Ahmad | |
| GAP-LV-10 | P3 | open | **Filed 2026-11-18, gate PR (R-G1)**: `safe_merge.py:194-200` requires **every** run per required check to be `success`. A draft PR's `skipped` runs stay on the head SHA, so a PR marked ready with no later commit can never merge — it refuses with five "concluded skipped" problems that read like CI failures. Hit on #270. Fix: take the latest run per name, still refusing on `failure`/`cancelled`/`timed_out`. Deliberately not fixed by the PR that found it | founders | |
| GAP-LV-11 | P3 | open | **Filed 2026-11-18**: `LeadStatus.PROPOSAL_SENT` has **no entry** in `ALLOWED_TRANSITIONS`, and the lookup is `.get(current, set())`, so a lead there cannot be moved anywhere — not `dropped`, not `closed_won` — by the kanban, the CRM grid or `set_lead_status`. Found by `tests/test_lead_status_service.py` on its first run; that test pins the gap in both directions. Which moves it may make is a product rule, so reported not invented (R-C1) | founders | |
| GAP-LV-12 | P1 | open | **Filed and half-fixed 2026-11-18 — this is why no lead had been sourced since 2026-11-11.** `auto_discover_leads_impl` skipped a strategy whenever a batch had `stage != FINALIZED`, but `FAILED` is terminal and **no automatic path resets a batch stage** (the user-triggered `lead_batch_resume.resume_strategy` does, but only for batches still holding `email_found` leads — not one that died during `SOURCING`), so one dead batch ended that strategy's sourcing for good: production returned `{'started': 0, 'skipped': 2}` every day. Autopilot is dead-ended the same way by `row.batch_id`, assigned once (`app/services/autopilot.py:941`) and never cleared — `advance` returned `blocked` on every sweep from 2026-11-17 20:32Z. **Fixed here**: the daily job excludes both terminal stages in SQL. Deliberately **not** sharing `autopilot._batch_done` — the #271 review showed that would double-source and pay providers twice. **Not fixed (R-C1)**: Autopilot still sources one batch per strategy, ever | Rehan / Ahmad | |
| GAP-LV-13 | P2 | closed-pending-merge | **Shipped to production, then fixed.** The advisory reviewer raised it on #270 at 06:48Z; the PR was merged unread at 07:24Z, so it went live in `0e71733`. Confirmed by execution: `categorize('mcp_set_lead_status')` → `other`, **not** in `AUTHORISED`, while the identical kanban move stores `lead_removed`. The tool's default reason always overrode `status_stop_reason()`, so the connector path could never produce a recognised category — every deliberate drop was reported as an **unauthorised drop**, and model free text (possible lead PII) was written to `sequence_enrollments.stop_reason`. Fixed by storing `status_stop_reason(target) + '_mcp'` and keeping the caller's reason in the audit row only. The review's second Major was also real: the tool had no test of its own — 7 added | founders | |
| GAP-PRICE-01 | P1 | closed-pending-merge | **Fixed 2026-11-18 (this PR).** Was: every price set with no cost model — Scale at **$547,520/month** — and pay per meeting closed to new accounts. Now cost-based: Leads Only $259, Starter $279, Growth $549, Scale $1,599, **$109 per booked meeting**, pay per meeting re-opened. Vendor rates re-verified from the vendors' own pages 2026-11-18; derivation in `docs/features/cost-based-pricing.md`; DECISIONS PRICE-COST / PRICE-PPM | founders | |
| GAP-PRICE-02 | P2 | open | **Filed 2026-11-18**: only a DAILY model-spend cap exists, so a free account can still run up **$249/month** (8.3 × 30) against $0 revenue. The cap cannot be cut further — one full Flow-2 strategy costs ~$8.29, the thing a free account is offered. Needs a monthly or lifetime free-tier budget, or a card before any model call; both are product decisions (R-C1). Sign-up is open by default (M-1), so this is reachable without a sale | Rehan / Ahmad | |
| GAP-PRICE-03 | P2 | open | **Filed 2026-11-18**: the new cap rule bounds AI spend per account but **lead data — the largest cost line in every tier** ($567 of Scale's ~$1,040) — is bounded per *strategy*, not per account per month. A heavy account can obey every cap and still exceed its cost to serve. Needs a per-account monthly lead/credit quota | Rehan / Ahmad | |
| GAP-PRICE-04 | P2 | open | **Filed 2026-11-18**: the $109 per-meeting price assumes **4 meetings per 1,000 leads**, taken from published benchmarks that disagree — **no meeting has ever been booked through this system** (the one strategy is `paused_manual`, 542 leads, zero outcomes). At 2 per 1,000 the delivery cost roughly doubles and the net falls under the PKR 20,000 target. Re-derive from the F08 ledger once real meetings exist; fixing GAP-LV-01 lowers it | Rehan / Ahmad | |
| GAP-LV-14 | P2 | closed-pending-merge | **Filed and fixed 2026-11-18.** Nothing in the product could delete a sequence — no DELETE route (`app/api/sequences.py` had 5 POST / 3 GET), no connector tool, no script — so a duplicate cadence could only be contained by pausing the whole campaign. Also: `list_sequences` had **no `order_by`**, so "keep the newest" was unanswerable. Now `sequence_admin.delete_sequence` + `DELETE /sequences/{id}` + the `delete_sequence` tool + a confirming UI dialog; `list_sequences` orders newest-first with `created_at`. Two guards: a sequence that has **sent** is refused (`sent_at`, not status), and the id is cleared from `AutopilotLaunch.sequences_json` so the next sweep cannot resolve a dead id and crash | founders | |
| GAP-LV-15 | P3 | open | **Filed 2026-11-18, found by grepping for a writer instead of assuming one.** A sequence **cannot be paused by anyone**: nothing in `app/`, `scripts/` or `frontend/src` assigns `SequenceStatus.PAUSED` or `COMPLETED`. The only statuses any code sets are `ACTIVE`, `PENDING_APPROVAL` and `DRAFT`. Production agrees — three `active` + two `draft` sequences, no paused row. So GAP-LV-08's gate is honoured but unreachable, and its PR overstated what it delivered. Note `EnrollmentStatus.PAUSED` **is** written (`app/services/sequence_engine.py:491`) and is a different enum (per-enrollment out-of-office), easy to mistake for this | Rehan / Ahmad | |
| GAP-LV-16 | P1 | closed-pending-merge | **Filed and fixed 2026-11-21 (this branch); this is why the pipeline could mail nothing at all.** `#282` made a non-empty `Lead.title` a precondition of an automatic `VERIFIED`, and `ENROLLABLE_STATUSES` is exactly `{VERIFIED}` -- while the dataset path was structurally incapable of carrying a title: `scripts/tdlr_to_vectorae.py` **writes** `title="Owner"`, `COLUMN_ALIASES` had no `title` field, `business_records` had no `title` column, and `record_to_raw` hard-coded `title=None`. So the evidence the gate asked for was generated upstream and discarded two layers later, every dataset lead held at `FLAGGED` for ever, and the only way out was a manual per-lead kanban move. Fixed end to end (migration `0115_business_record_title`); the gate is **not** relaxed, and a row that genuinely has no title still holds at `FLAGGED`. `scripts/backfill_business_record_title.py` recovers a title from `raw_json` for rows imported earlier (dry run by default) and does **not** touch the `leads` table | founders | |
| GAP-OPS-03 | **P0** | closed-pending-merge | **master is RED and ships three Python files that do not parse.** Conflict resolution stripped the `<<<<<<<` markers but LEFT the branch-name labels — **16 stray lines across 5 files** — so `py_compile` on master's `scripts/activate_with_keys.py` raises `IndentationError` (it also holds *three* `TARGET_REVISION` assignments), the register has 3 malformed rows and this file was 223 lines. Separately `alembic heads` reports **three** heads (#283, #287, #288 each added a `0115`), and the API entrypoint runs `alembic upgrade` on boot, so the next deploy's migration step fails. Fixed on this branch: all 16 stray lines removed, and the chain **linearised** (a merge revision was built first and CI proved it cannot work here — `verify.yml` runs `alembic downgrade -1`, an "Ambiguous walk" from a merge point), which needed an **R-C5 exception on an explicit founder decision**; **prevention is open and is a gate change** | founders | |
| GAP-LV-17 | P2 | open | **Filed 2026-11-21, the cost of the geography decision.** A lead with no geography on file **and** a strategy that declares no locations can now be given a domain and become mailable with no country established anywhere, so no GDPR/CASL basis can be shown for it after the fact. The chosen option's own description said it is the weakest compliance position. Two cheap mitigations, neither taken: re-import the dataset so rows carry a real state (moves those leads to `basis: lead`), or require a strategy to declare locations before its campaign may send (turns `basis: none` into a setup error instead of a send). `basis: none` is queryable on the row | founders + lawyer | |

| GAP-OPS-02 | **P0** | open | **Filed 2026-11-21. PRODUCTION IS DOWN.** All three Render services `plan: free` and `suspended`, `suspenders: ["billing"]` — plus `user` on `leadpilot-workers` (API read 2026-11-21); `/health` → **503**. Free instance hours are **750 per workspace per month, pooled**, and Render suspends every free web service when they run out; three always-on services exhaust that in ~10–11 days. Fix: move `leadpilot-api` **and** `leadpilot-worker` off free — both, because the API container also runs beat (M-37) and upgrading only one leaves the other drawing ~744 h from a 750 h pool. Starter (0.5 CPU / 512 MB) is sized on measured use (227–235 MiB of 512, CPU 0.027 of 0.15 — GAP-LV-07); Standard is headroom, not a fix (M-38), and is the upgrade **if** `oomKilled` returns. `leadpilot-workers` is a duplicate not in `render.yaml` (M-35) — never pay for it. **Trap:** `render.yaml` hardcodes `plan: free` (lines 40, 159) and both services are Blueprint-managed, so a sync can revert a dashboard upgrade and bring the outage back — a follow-up `render.yaml` PR (§5 deploy path) must set `plan: starter` too | Rehan | |
| GAP-GATE-01 | P3 | open | Filed 2026-11-21: `quick_gate` diffs against a **stale** `origin/master`, so it reports another branch's merged work as yours. Hit on #280 — failed with "frontend changed, node_modules missing" for #274's already-merged frontend work; a `git fetch` fixed it and the same tree passed 8/8. A false failure that looks like the author's fault trains people to ignore the gate (M-36) | founders | |
| GAP-GATE-02 | P3 | open | Filed 2026-11-21: **every** gate PR gets a false R-G1 Blocker. `.claude/commands/pr-review.sh:48` reads the branch with `git rev-parse --abbrev-ref HEAD`; Actions checks PRs out as a detached merge commit, so it returns the literal `HEAD` and the `claude/gate-` exemption at line 81 can never match in CI. Passes locally, fails in CI, always. Fix: prefer `$GITHUB_HEAD_REF`. `.claude/commands/` is not sealed | founders | |
| GAP-GATE-03 | P2 | open | Filed 2026-11-21: `evals/baseline.json` is **~677 tests stale** (baseline 8,589 vs candidate 9,286), so `offline_test_count` passes trivially and `suite_runtime_s` compares a larger suite against an older smaller one — it WARNed on #280 for that reason alone. Needs its own gate PR with two green runs (R-G7 forbids absorbing a regression) | Rehan / Ahmad | |
| GAP-GATE-04 | P2 | open | Filed 2026-11-21, **cost a CI cycle on #282**: a green `quick_gate` does **not** imply `eval-gate` passes, and no agent-facing doc says so. `quick_gate` ran the 2,755-test diff-affected subset and passed 8/8; `eval-gate` then BLOCKED on `full_suite_pass_rate` 0.999892 vs 1.0 — one failure in 9,286 (`test_doc_citations.py`), unreachable by any local check made. Fix: one line in `CONTRIBUTING.ai.md` §4 and the CLAUDE.md commands block | founders | |
| GAP-ORG-01 | P2 | open | Filed 2026-11-21: **`Ahmad317-Engineer` is not a collaborator on this repository.** GitHub refused a review request on #281 ("Reviews may only be requested from collaborators"); `list_repository_collaborators(all)` returns `Rmasood1122` alone. So DECISIONS FOUNDERS, M-2/MERGE-B ("co-founder review follows the merge"), CONTRIBUTING §5 (named human reviewer **approving**) and DECISIONS AUTHOR all rest on an identity with no access. #281 and #282 recorded **Rehan Masood** as the §5 reviewer instead. Founder decision: grant access, or supersede all four records | Rehan / Ahmad | |
| GAP-QA-03 | P3 | open | Filed 2026-11-21: `tests/integration/test_compliance.py:143` interpolates an undefined `campaigns` in an assertion's **failure message** (ruff F821). It runs only when the assertion fails, so a real bounce-rate compliance regression would die with `NameError` instead of reporting itself. `quick_gate`'s ruff set does not scan `tests/integration/` | founders | |
 claude/dreamy-cray-zy6oyg

| GAP-UI-01 | P2 | closed-pending-merge | **Filed and fixed 2026-11-21.** Neither recovery route could be reached by anyone: `grep -rn 'verify/resume' frontend/src` found **no caller**, `frontend/src/lib/api/fpta.ts:14` defined a rescore client function **no `.tsx` ever called**, and `app/mcp/` had no tool for either. That is why 21 leads sat unscored for ten days while the scorer itself was healthy (`tests/test_fpta_scoring.py` 54 passed) — nothing was broken, the controls did not exist, the same shape as GAP-LV-15 (a gate nothing can reach). Fixed both halves: the `resume_lead_verification` and `rescore_leads_fpta` connector tools, and a `LeadRecoveryCard` on the strategy page with both buttons, the count waiting at `email_found`, an explicit "both cost money" line and the server's own 409 `nothing_to_resume` text on refusal | founders | |
 master

## 2. Findings still open (`docs/FINDINGS_REGISTER.md`, status table 2026-10-25)

| ID | Status | What is needed |
|---|---|---|
| F-AI-04 | OPEN | Default model id `claude-sonnet-4-6` not verified live; health probe cannot see a wrong model name. Needs the live key. |
| F-DB-04 | IN PROGRESS (step 1 of 3) | Drop `playbook_scores.score` via expand/contract; steps 2–3 after each deploy. |
| F-QA-02 | OPEN | 121 `TODO: verify` markers in `app/`, `frontend/src`, `sdk`; no live vendor contract confirmed. |
| GAP-007 | OPEN (CLAUDE.md) | `calendarharvest.com` SPF/DKIM verification in Resend unconfirmed. |
| D2 | **ADDRESSED at $0 2026-11-18** | The live fault was OOM, not sleep (M-38). Config-only fix held: 227-235 MiB flat, no OOM kills. BASELINE §6's paid-worker recommendation was corrected — Starter is the same 512 MB. A paid plan is now headroom, not a fix. |

## 3. New findings from the 2026-11-13 discovery (reported, not fixed; evidence in the named file)

| ID | Sev (proposed) | Finding | Evidence |
|---|---|---|---|
| AI-EVAL-PATH | **P1 → GAP-EVAL-01** | Promoted to the gap register: the AI gate grades `verification_mode="legacy"`, not production's `"single"`. Measured by replaying all 1,128 cases under both settings: **66 cases** (T30 34/35, T31 32/32) prove nothing about shipped behaviour, T30's legal pass among them. T01 and `research_mode` were suspected on 2026-11-15 and cleared by the same measurement | `tests/conftest.py:863`; `app/config.py:453`; `evals/ai/sandbox.py` |
| AD-3 / D2 | **Medium (was High)** | The silent-stop risk is real but its measured cause was OOM, not spin-down (M-38), and that is fixed at $0. What remains is that nothing **alarms** when the worker is degraded: `/health` reports it and no one watches | ARCHITECTURE §9, BASELINE §6 |
| ERR-D5 | Medium | Rate limits fail open when Redis errors | `app/core/rate_limiting.py:166` |
| AD-2 | Medium | `/docs`, `/openapi.json` public in production; full admin route map disclosed | `app/main.py:189-191` |
| AI-LIVE | High (for an AI product) | No live AI eval baseline: all 34 touchpoints' recorded outputs are synthetic; model quality unmeasured | `evals/ai/baseline.json` `live: {}`; `tests/ai-golden-cases/MANIFEST.md` |
| AI-LIVE-BLOCKED | High | AI-LIVE cannot be started at all until GAP-EVAL-01 is fixed: `live_eval.replay_mismatches` refuses on 66 send-affecting cases before any spend. A live run now persists every case-run for labelling (`a2801b4`) | `evals/ai/live_eval.py`; `docs/program/ai/eval-baseline.md` §4 |
| ERR-D1..D4 | Medium | Error envelope has three shapes; most `HTTPException` raises are free text (live count: see `ERRORS.md` §1); validation handler unregistered | `ERRORS.md` §1 |
| API-TYPES | Medium | 489 of 618 OpenAPI operations return untyped `dict`; no security scheme declared | `API_CONTRACTS.md` §1 |
| A11Y-LINT | Medium | 28 jsx-a11y findings across `frontend/src` (14 unlabeled form controls) | `.claude/skills/accessibility-check/SKILL.md` |
| BUILD-NET | Low | Frontend build fetches Google Fonts at build time; offline/hermetic builds fail | `frontend/src/app/layout.tsx:13` |
| BENCH-URL | Low | `scripts/benchmark.py` defaults to a nonexistent `/api/v1` prefix | `.claude/skills/perf-profiler/SKILL.md` §1 |
| AUTHOR | Low (process) | DECISIONS AUTHOR not followed: 27 of the last 40 commits authored `Claude <noreply@anthropic.com>` | `CONTRIBUTING.ai.md` §3 |
| ROUTE-USAGE | **P2/P3 -> GAP-RT-01..10** | Static usage sweep of all 628 operations and 87 Celery tasks: 524 client-referenced, 91 tests-only, 13 docs-only, 0 unreferenced; 2 orphan tasks. Only 1 operation was safe to act on offline (GAP-RT-02). Filed as GAP-RT-01..10 | `docs/api/ROUTES.generated.md`; `app/workers/celery_app.py`; `evals/vectorae/gap_register.csv` |
| ARTIFACTS | Low | `dump.rdb`, `celerybeat-schedule.*` tracked in git | `git ls-files` |

## 4. Done (evidence on master)

- Release gate live in CI with seen-it-fire fixtures and sabotage check (`.github/workflows/eval-gate.yml`).
- Merge policy MERGE-B enforced by `scripts/gate/safe_merge.sh`, hooks, `post-merge-alarm`.
- Security findings F-SEC-01..06 fixed (FINDINGS_REGISTER status table).
- LinkedIn automation and scraping removed; L0/L3 rebuilt and guard-tested (GAP-LI-01).
- Offline AI eval harness: 34 touchpoints, 1,128 cases, safety slices gated (`tests/test_ai_evals.py`).
- Agent-native repo config: rules, skills, commands, agents, generated API inventory and golden index,
  consistency test (this PR).
- MASTER-RED resolved: T03 prompt-rule failures and connector-skill tool-reference failure fixed by PRs #252–#256; gate is green on `b50ccb7`.

## 5. Blocked (waiting on a person, not on code)

| Item | Waiting on | Unblocks |
|---|---|---|
| **GAP-OPS-02 Render billing (P0, production down)** | **Rehan (billing decision; investor in another timezone as of 2026-11-21)** | **Everything.** No API, no worker, no beat. Resuming GAP-LV-12's parked batch, scoring the 21 `email_found` leads, any send, and the MCP connector all need the stack back. ~$14/mo moves `leadpilot-api` + `leadpilot-worker` to Starter |
| GAP-OPS-01 postal address | founders (legal entity / address) | CAN-SPAM compliance of every send |
| GAP-EXT-01 Google verification | founders (Google Cloud console) | Gmail sending beyond test users |
| GAP-LI-04 privacy text | founders + lawyer | accurate subprocessor list |
| AI-LIVE first live baseline | founders (spend approval within VIC-SPEND) | any claim about AI quality |
| F-AI-04 model id | live key | correct model in production |
| GAP-RT-05 access logging | founders (hosting-side logging config) | retiring any unused route with evidence (GAP-RT-03/04/06/07/09) |
| ~~GAP-LV-06 canonical sequence~~ | **Resolved 2026-11-18**: founder chose to delete all three duplicates and let Autopilot rebuild one. Needs #274 merged + deployed for `delete_sequence` | — |
| GAP-LV-15 per-sequence pause | founders (is a pause wanted now that delete exists, or should the field stop being shown as a control?) | a per-sequence stop short of deleting it or blacking out the strategy |
| GAP-LV-01 provider fault | founders (domain-lookup provider key, quota, rate limit) | re-running the lookup for the 451 dropped leads instead of re-sourcing them |
| GAP-LV-12 Autopilot re-sourcing | founders (should Autopilot re-source after its batch finishes, and how often?) | Autopilot sourcing more than one batch per strategy. The daily job is fixed and unblocked |
| Lead deletion | founders (no connector tool deletes a lead; web app or a DB-side script only) | bulk removal of a lead pool, which an agent cannot perform under R-S2/R-S8 |

## 6. Release checklist (every production deploy)

- [ ] PR merged via `scripts/gate/safe_merge.sh`; all `scripts/gate/required_checks.txt` jobs green on the merge commit
- [ ] `post-merge-alarm` has no open `master-broken` issue
- [ ] Migrations reviewed with `.claude/skills/migration-helper/SKILL.md`; destructive steps split
- [ ] Render: confirm `leadpilot-api` then `leadpilot-worker` redeployed themselves (auto-deploy is ON, `trigger: new_commit`, ~2 min — M-35); deploy by hand only if they did not; Vercel: production deploy
- [ ] **First non-root deploy only**: if `celerybeat_data` volume exists from a root-based run, remove it first so Docker re-initialises it owned by appuser: `docker volume rm <project>_celerybeat_data` (project prefix = compose project name, default = directory name)
- [ ] API log shows `[api-entrypoint] migrations complete`
- [ ] `GET /health` → `status: ok`, `celery: ok` (worker awake, heartbeat < 120 s)
- [ ] Smoke: log in, open a strategy, load leads, open the inbox
- [ ] Compliance spot check: unsubscribe link works end to end on a test address
- [ ] Rollback path known for this release (CONTRIBUTING.ai.md §6)
- [ ] STATUS.md and the gap register updated for anything this release closed
