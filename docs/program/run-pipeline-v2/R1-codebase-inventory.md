# R1 — Codebase inventory for "Run Pipeline v2" (P1–P14)

Research only. No code was changed. Every claim below carries a `path:line` the
author opened in this session. Where a claim could not be established from the
code, it says **UNVERIFIED** and what would settle it.

Read first (binding): `CLAUDE.md`, `MEMORY.md`, `STATUS.md`, `.claude/rules/00-safety.md`,
`.claude/rules/10-gate.md`, `.claude/rules/20-change.md`, `.claude/rules/30-compliance.md`.

Today's Run Pipeline is `app/services/pipeline_run.py:623` (run) — **four steps**:
sourcing, standing enrolment, an Autopilot nudge, dispatch of due messages. The
14-phase workflow is a much larger thing: of P1–P14, **three phases are
essentially fully built** (P6 half, P9, P11), **five are partly built**, and
**six are 0%**.

---

## 1. Phase-by-phase inventory

| Phase | What exists today | Exact path:line evidence (anchored) | Reusable as-is / needs extension / does not exist | What specifically is missing |
|---|---|---|---|---|
| **P1** click Run Pipeline → prompt to select a strategy | Two different Run Pipeline buttons, **neither of which prompts for a strategy**. The Pipeline page's button loops over **every** strategy of the workspace, one `POST /strategies/{id}/run-outbound` each, no retry. The Campaigns page's `RunPipelineModal` is opened from a sequence card, so the strategy is already fixed by the card; the modal only offers "Verified leads first" and a lead-source select. Backend route and service exist and are rate-limited and ownership-checked. A per-strategy **daily clock** also exists (hourly beat tick resolving each strategy's own local time). | `frontend/src/app/(app)/pipeline/page.tsx:194` (useRunPipeline) and `:360` ("Run Pipeline"); the loop over every strategy at `frontend/src/app/(app)/pipeline/page.tsx:220`–`:250`; `frontend/src/components/campaigns/RunPipelineModal.tsx:42` (CardTitle "Run pipeline now"), `:24` (`strategyId` is a prop, not chosen); `frontend/src/components/campaigns/SequenceCard.tsx:154`; `app/api/strategies.py:740` (run_outbound), `:772` (enforce_rate_limit); `app/services/pipeline_run.py:623` (run); `app/workers/celery_app.py:652` ("scheduled-pipeline-run"); `app/workers/pipeline_schedule_tasks.py:30` (scheduled_pipeline_sweep) | **Needs extension** (small). The service, route, rate limit and refusal checks are all reusable as-is. | A strategy **picker** in front of the click. Today the Pipeline page silently fans out to all strategies (and `listStrategies()` is itself a paginated call — see M-97), and the Campaigns path has no picker because the strategy is implied. |
| **P2** kickoff email to Owner AND Manager (what/when/who/next steps + promise of weekly updates) | **Nothing sends a kickoff email for a run.** The parts exist separately: (a) an internal transactional gateway, `email_sender.send_email(*, to, subject, html, text)`; (b) a precedent for a *weekly* internal email — Pilot Mode mails the account owner's login address a scorecard in weeks 1–4, claimed against a UNIQUE `(pilot_id, week)` row before it sends; (c) a precedent for a *daily* internal email with a configured recipient list — the call sheet; (d) the "Manager" concept exists as a workspace **role**, and `workspaces.approvers` already resolves owner+manager user_ids; (e) in-app/push notification of managers exists for sequence-launch approval. `pipeline_run.run` writes **one log line** and returns a `summary` string; it mails nobody. | `app/services/email_sender.py:328` (send_email); `app/services/pilot_mode.py:622` (send_due_scorecard), `:568` (send_email import), `:36` (module docstring: "Vectorae's own transactional gateway … to the account owner's login address"); `app/services/call_sheet.py:1000` (send_daily), `:139` (recipients), `:1085` (deliver(to=target…)); `app/config.py:625` (`call_sheet_recipients: str = ""`); `app/services/rbac.py:26` (ROLES includes "manager"), `:27` (RANK); `app/db/models.py:4068` (WorkspaceMember), `:4083` (role column); `app/services/workspaces.py:174` (approvers → owner+manager user_ids); `app/api/sequences.py:819` (loop over `workspaces.approvers`) + `:820` (`notification_tasks.enqueue_event`); `app/services/pipeline_run.py:745` (the run's only `logger.info`) | **Needs extension** for the mechanism; **does not exist** for the content and the recipient resolution. | The whole email: no template, no "who does what / what happens next / your next steps" content anywhere, no run-scoped weekly follow-up, and **no code anywhere resolves an email address for the Manager role** — `workspaces.approvers` returns `user_id`s only, and `notifications.py` is Firebase **push**, not mail (`app/services/notifications.py:221` valid_tokens_for_users). The one existing multi-recipient mail list is a deployment-wide config string, not role-derived. |
| **P3** source 3x the lead target | A per-run size and a per-strategy **monthly** lead target with daily pacing exist. Run Pipeline asks for `lead_target.per_run(db)` leads. **No 3x multiplier anywhere.** | `app/services/pipeline_run.py:416` (`requested = lead_target.per_run(db)`); `app/services/lead_target.py:105` (per_run), `:14`–`:21` (the pacing rule), `:136` (set_target), `:275` (paced_size); `app/services/system_settings.py:608` (`lead_target_max_leads_per_run` default **50**, ceiling `leads_max_per_run`); `app/config.py:109` (`leads_max_per_run: int = 200`); `app/workers/lead_tasks.py:1528` (`AUTO_DISCOVERY_LEADS_PER_RUN = 500`) | **Needs extension** (trivial arithmetic, non-trivial cost/compliance consequences). | The 3x factor itself, and a decision about which number it multiplies (per-run size, monthly target, or the gap to the target). Note three different "how many leads" numbers already disagree: 50 (paced per-run), 200 (`leads_max_per_run` ceiling), 500 (daily auto-discovery). |
| **P4** for every lead, check job posts | **Does not exist.** No job-board integration of any kind: zero matches for Indeed / Greenhouse / Lever / ZipRecruiter / Workable / job_board across `app/`. The only adjacent thing is Signal Radar's `hiring` signal type, which is **Apollo six-month headcount growth re-shaped from data already stored** — not a job posting, and dated "when Apollo reported it to us" because it carries no date of its own. Sourcing is dataset-only since #399, so the Apollo organisation record is not being refreshed either. | `grep -rni "indeed|greenhouse|lever\.co|ziprecruiter|workable|job_board|jobs_search" app/` → only `app/services/fpta_scoring.py:652` ("workable", an unrelated score band word); `app/services/signal_radar.py:49` (HIRING), `:4`–`:10` ("Nothing here fetches"), `:264` (_from_apollo), `:280` (hiring dated at `lead.created_at`); STATUS.md GAP-LV-24 (sourcing is dataset-only) | **Does not exist** | Everything: a job-post source, a per-lead fetch, storage, and the decision of which board(s) and under which terms (R-L3 bars LinkedIn; R-L7 forces `safe_fetch` for any user-supplied URL; R-C3 bars a new dependency without approval). |
| **P5** find the website; detect a website problem; detect whether it is solved or unsolved | **Half of the first third.** `lead_website` reads a lead's own site (robots-respecting, ≤3 pages) and stores title/description/text excerpt/social links/tel links/JSON-LD LocalBusiness on `leads.enrichment_json["website"]`, with a status vocabulary for every failure mode. It runs on an **hourly beat entry that is OFF by default** and is **not** a stage of the lead chain, so a Run Pipeline click does not read any website. **Nothing detects a "problem"** and nothing records solved/unsolved: the record has `status`/`reason` about *our fetch*, not about the site's quality. A deterministic 11-rule on-page SEO scorer does exist, but it scores **our own generated marketing pages**, takes raw HTML, and is not applied to prospects. | `app/services/lead_website.py:460` (_read), `:574` (read), `:57` (`KEY = "website"`), `:68`–`:74` (OK + REASONS), `:566` (_store), `:695` (prompt_context); `app/workers/website_tasks.py:56` (read_websites_impl), `:60` (`website_reader_enabled is not True` → returns), `:1`–`:9` (docstring: one hourly beat entry, off by default); `app/workers/celery_app.py:626` ("lead-website-reader"); `app/services/website_builder.py:487` (score_page_seo) | **Needs extension** (reader reusable; detection absent) | Problem **detection** (what counts as a problem: no site, no mobile/SSL/schema, slow, stale copy — undefined), a solved/unsolved verdict, storage for both, and wiring the reader into the run instead of an off-by-default hourly sweep. `score_page_seo` cannot be reused unchanged because `lead_website` stores a *text excerpt*, not the HTML (`app/services/lead_website.py:61` `TEXT_EXCERPT_CHARS = 3000`). |
| **P6** open every website that exists; for leads with no website, search for a domain | **The domain search exists and is wired in; the "open every website" half is the P5 gap.** `domain_lookup.resolve_domains` looks a domain up **by business name** through the verifier's `find_domain` (Hunter domain search), one lead at a time immediately before that lead's email search, with a geography gate and a name-match gate; it also harvests a job title from the same paid call. It only touches dataset leads that are ENRICHED with no email and no domain. | `app/services/domain_lookup.py:431` (resolve_domains), `:450` (`find_domain = getattr(verifier, "find_domain", None)`), `:69` (names_match), `:177` (geography_allows), `:217` (geography_basis); `app/workers/lead_tasks.py:497` (_resolve_domain), `:506` (`domain_lookup.resolve_domains(..., only=[lead])`) | **Reusable as-is** for the domain search; **needs extension** for "open every website" (= P5's reader, off by default and not in the chain). | The fetch-every-site half, and the fact that `resolve_domains` is scoped to `Lead.source == "dataset"` with `Lead.email.is_(None)` — a lead that already has an email never gets a domain looked up (`app/services/domain_lookup.py:455`). |
| **P7** pain freshness: live vs 3–5 years old and already fixed; proceed only with fresh+unsolved | **Does not exist for website/product pain.** What exists is freshness of **signals**, not of pain: Signal Radar gives each signal a TTL (90/60/60/45/30 days), halving freshness every TTL/2 and 0 at expiry, used only to rank and only as a "why now" line — it never gates a lead. `fpta_scoring.problem_signals` matches pain WORDS in stored text with no date at all, and `timing_signals` has its own 90/548-day windows. Nothing anywhere decides whether a detected problem has since been fixed. | `app/services/signal_radar.py:56` (TTL_DAYS), `:163` (freshness), `:11`–`:17` ("Age is reported next to confidence, never blended into it"), `:27` ("NEVER BLOCKS A SEND"); `app/services/fpta_scoring.py:248` (problem_signals), `:76` (`_PAIN_WORDS`), `:281` (timing_signals), `:73` (`RECENT_DAYS = 90`), `:74` (`FUNDING_DAYS = 548`) | **Does not exist** | A pain record with an observed-at date, a re-check that can mark it fixed, and a **gate** that refuses a lead whose pain is stale or solved. P7 is a gate; every freshness concept in the repo today is explicitly *not* a gate. |
| **P8** deep enrichment: social profiles and activity, all stored with a backup | **~5%: URLs only, never fetched.** `lead_website` collects up to 10 social profile URLs from the lead's own site for a fixed host list, with an explicit "nothing here is ever requested" contract and LinkedIn narrowed to company/showcase/school paths (R-L3). No module fetches any social profile or any activity. There is **no backup mechanism** of any kind (`grep "def backup|backup_"` over `app/services` and `app/workers` → no matches); enrichment lives in `leads.enrichment_json` and is overwritten per stage. | `app/services/lead_website.py:65` (SOCIAL_HOSTS), `:258` (_social_url, "Text only: nothing here is ever requested"), `:285` (_social_links), `:77` (`_MAX_LINKS = 10`), `:100` (`_LINKEDIN_KEPT`); `app/workers/lead_tasks.py:379` (`lead.enrichment_json = {**stored, ...}` — whole-key rewrite per stage); M-7 / R-L3 (LinkedIn automation and scraping removed) | **Does not exist** | Profile fetching, activity reading, a schema for it, and a backup/versioned store. **R-L3 forbids the single most valuable source** (LinkedIn) and `tests/test_linkedin_guard.py` is sealed, so even naming a removed provider in a comment breaks the gate (M-34). |
| **P9** rule-based scoring gate scores every lead | **Fully built, twice.** (a) `lead_scoring` — a 5-factor weighted heuristic (seniority .25, industry .25, verification .20, company signals, booking rate), run as a **pre-verification gate** in the qualify stage that DROPS leads below `min_qualification_score` before a Hunter credit is spent. (b) `fpta_scoring` — Fit/Problem/Timing/Access, weights .30/.30/.20/.20, with an explicit `evidence: bool` per dimension and named no-evidence floors. (c) A separate **send gate**: `lead_status.gate_automatic_verification` holds an automatic VERIFIED at FLAGGED when the lead has no named role, applied by every automatic promoter. | `app/services/lead_scoring.py:43` (WEIGHTS), `:111` (seniority), `:218` (heuristic_score), `:314` (score_batch); `app/workers/lead_tasks.py:410` (qualify_leads_impl), `:434`–`:444` (DROP below threshold); `app/services/fpta_scoring.py:55` (WEIGHTS), `:204` (fit_signals), `:356` (baselines), `:183` (has_evidence); `app/services/lead_status.py:125` (gate_automatic_verification); `app/services/sequence_engine.py:91` (`ENROLLABLE_STATUSES = frozenset({LeadStatus.VERIFIED})`) | **Reusable as-is** | Nothing structural. Two known defects stay: unknown title scores **0.4** vs a known junior title's **0.3**, so missing data outranks known-bad data (M-53), and `fit_signals` never reads location. Changing either re-ranks every lead → product decision (R-C1). |
| **P10** an AI verifies the gate's work; where mis-scored, an AI adjudicates AI-vs-Gate and fixes it | **Half.** Both scorers already run a model pass **beside** the heuristic and store **both** numbers plus a `used` field, and the model is **clamped to ±15 (FPTA) / ±20 (lead_scoring)** around the heuristic baseline. But there is **no adjudication**: when the model and the heuristic disagree, the clamped model value simply wins (`_resolve` returns `"model"`); nothing detects a mis-score, nothing arbitrates, nothing re-runs. A multi-model consensus + anonymised judge engine does exist — but it is for the **strategy research document**, not leads. The adversarial pre-send reviewer likewise runs a model pass that **contributes warnings only**, deliberately: "every block must be reproducible". | `app/services/fpta_scoring.py:430` (dimension_record — "BOTH scores, and which one was used"), `:462` (_resolve), `:58` (`MAX_ADJUSTMENT = 15`), `:412` (_model_pass); `app/services/lead_scoring.py:41` (`MAX_ADJUSTMENT = 20`), `:231` (_model_scores); `app/services/consensus.py:1`–`:26` (synthesis steps only; anonymised "Strategist A/B" judge); `app/verification/consensus.py:167` (run_consensus_verification); `app/services/adversarial_review.py:17`–`:21` ("Only DETERMINISTIC rules can block") | **Needs extension** | The adjudication step itself: a disagreement detector, an arbiter call, a stored verdict, and a rule for who wins. The repo's own standing convention cuts against "AI fixes the gate" — `adversarial_review.py:17` and `MEMORY.md` M-86 both say a model's judgment is advisory and a deterministic rule is what decides. |
| **P11** an AI sets a per-lead scheduled send time; each lead sends at that time | **Built, but the AI is per-STRATEGY, not per-lead.** One model call per strategy refines the send-time **windows** (`ensure_plan`, stored on `strategies.send_time_plan_json`, never re-bought, falls back to priors on any failure). Per-lead placement is then **deterministic**: every quarter hour inside the permitted window in the **lead's own timezone**, earliest candidate within 90% of the best score, plus a per-lead 0–29 min spread. Each message carries its own `scheduled_at` and the dispatch sends it then. A separate, shorter first-touch horizon exists (default 6h vs the general 72h). | `app/services/send_time.py:461` (ensure_plan), `:476` (`get_client().complete_json`), `:844` (place), `:25`–`:32` (placement rule), `:77` (`FIRST_TOUCH_HORIZON_SETTING`), `:68` (`HORIZON_SETTING`), `:34` ("NOTHING HERE SENDS"); `app/services/send_time.py:874` (override_hold) | **Reusable as-is** if "an AI sets it" is satisfied by AI-chosen windows; **needs extension** if a per-lead model call is literally required. | A per-lead model call, and the reason not to make one: it would be one model call per lead per step against a daily spend cap of **$8.30–$53** (M-49). Also, the message does **not** necessarily send at its time — the stagger, the review queue and the daily approval all sit after placement (see §2). |
| **P12** health: ≥22,500 mails/week healthy, below unhealthy → report to Owner and Manager with root cause, blast radius, recoverability, next-week fix, cost to fix | **A health score exists; it is not about volume, and nothing reports it to anybody by mail.** `pipeline_health` is a 0–100 blend of reply rate (.35), completion (.25), lead freshness (.20) and open conversations (.20), recomputed six-hourly and cached on the strategy, with four bands and a canned one-line message. The **Doctor** produces per-finding reports with a code, plain words and sometimes a fix, across leads/sending/limits/system; `doctor_pipeline_health` adds six read-only findings; both are exposed via REST and two connector tools. **No weekly send-volume metric exists** (`grep per_week|weekly|22500` → nothing about send volume), and **none of the five report fields exists** (`grep blast_radius|root_cause|cost_to_fix` → zero matches; only `lead_recovery`'s unrelated "recoverable" classification). The Doctor "never sends". | `app/services/pipeline_health.py:54` (WEIGHTS), `:73` (BANDS), `:24`–`:27` (the columns are a cache); `app/workers/celery_app.py:492` (six-hourly health sweep); `app/services/doctor.py:628` (examine_account), `:848` (sweep), `:1`–`:40` (what it looks at); `app/services/doctor_pipeline_health.py:284` (account_findings), `:1`–`:5` ("No mutation, no MCP tool, no UI"); `app/workers/celery_app.py:496` ("never sends"); `app/mcp/tools/health_check.py:1`–`:12` (two tools); `app/services/lead_recovery.py:135` (classify) | **Needs extension** (score + Doctor reusable as inputs) | The volume metric itself, the 22,500/week threshold, all five report fields, and the mail. **And the threshold may be unreachable** — see §2. |
| **P13** sweep Inbox, Spam, Junk AND Sent for every mail related to the strategy; extract details; draft a human-sounding reply; AI-score it; send if it passes | **Most of it exists except the folder coverage and the "AI scores it".** Reading: one beat task polls all three mailbox kinds. Microsoft 365 reads **four** folders — inbox, **junkemail**, archive, deleteditems — with header-first triage before any body is downloaded, and deliberately **does not** read `sentitems`/`drafts`/`notes`/`conversationhistory`. Custom SMTP reads **INBOX only**, read-only. Gmail queries **`in:inbox -from:me`** — no spam, no sent. Drafting: Reply Copilot writes one grounded, claim-verified draft per eligible reply, checks it deterministically (no foreign links, no placeholders, no banned words, no clock time we did not offer) and queues it for a person; auto-send exists but only for an email reply that is a meeting-time request with a booking link, no claim flags, and a finished routing stop. The feature flag defaults **False** and that default is pinned by a **sealed** test. | `app/workers/outreach_tasks.py:2524` (poll_replies), `:2544` (GmailAccount loop), `:2549` (smtp_inbox.pollable), `:2555` (ms365_inbox.pollable), `:2082` (poll_account_replies_impl); `app/services/ms365_inbox.py:79` (FOLDERS), `:83` (FOLDERS_NOT_READ), `:31` (header-first triage); `app/services/smtp_inbox.py:68` (`MAILBOX = "INBOX"`), `:135` (SELECT INBOX read-only); `app/integrations/gmail.py:401` (`query = "in:inbox -from:me"`); `app/services/reply_copilot.py:824` (draft_for_reply), `:684` (draft_problems), `:975` (auto_send_decision), `:1152` (approve), `:14`–`:22` (one model call, claim-verified); `app/services/system_settings.py:391` (`reply_copilot_enabled` default False); M-81 / GAP-OUT-04 (that default is pinned by the sealed `tests/test_reply_copilot.py:155`) | **Needs extension** | (a) **Spam/Junk** for Gmail and SMTP, and **Sent** for all three — Sent is explicitly excluded by name in `ms365_inbox.py:83`, and is the harder ask because our own sends already live in `messages`. (b) An **AI score** of the draft: today's check is deterministic plus the claim engine; nothing scores the draft with a model. (c) "Related to the strategy" — inbound is matched to a **lead** (and by DSN recipient for bounces), never to a strategy; a notice naming nobody's lead is dropped unstored. (d) Turning the flag on is a **gate PR** (R-G1), not config. |
| **P14** strict DAILY audit by ≥7 agents, each checking everything in detail, one detailed plain-language report to the **Manager only** | **0%.** There is no multi-agent audit anywhere in `app/`. The nearest things: the **Doctor**, a single deterministic engine that runs once per 30-minute burst, writes findings in plain words and **never mails**; the **tamper-evident activity audit trail**, which chains hashes of send/reply events and verifies the chain but produces no report and holds "ids, step, variant and classification only"; the **seven repo-development subagents** under `.claude/agents/`, which are Claude Code roles for building this codebase, not a runtime feature. No daily report email to anyone exists; the only daily internal mail is the call sheet, to a deployment-wide address list. | `app/services/doctor.py:848` (sweep) + `app/workers/celery_app.py:496` ("never sends"); `app/services/audit_trail.py:1`–`:22` (what is recorded, what the payload excludes); `ls .claude/agents/` → docs-keeper, help-center-fact-checker, implementer, perf-reviewer, planner, reviewer, security-reviewer (7 files, repo-development roles); `app/services/call_sheet.py:1000` (send_daily) + `app/config.py:625` (`call_sheet_recipients`) | **Does not exist** | Everything: an orchestration layer that runs N audit agents in-product, a definition of "everything in detail" per agent, a report format, a daily schedule, and **Manager-only delivery** (which needs the same missing role→address resolution as P2). Also a cost model: 7 model agents a day per account against an $8.30–$53/day cap (M-49). |

---

## 2. Load-bearing constraints found

These are in the existing code and make specific phases hard, expensive or
currently impossible. Each is a fact read in this session, not an inference.

**Volume (P12 — the 22,500/week bar may be unreachable as built)**
1. 22,500/week is **3,214 mails/day**. Per-mailbox daily caps are: Gmail **100**
   (`app/config.py:144`), Microsoft 365 **100** (`app/config.py:150`), and custom
   SMTP `min(warmup_limit, account.daily_limit)` where warmup is 5/10/15/20 by
   account age and only unlocks at 29 days (`app/services/custom_smtp_service.py:243`,
   `:265`, `:329`). So the bar needs roughly **32+ fully-warmed mailboxes**, and a
   brand-new mailbox contributes 5/day for its first week.
2. **First touches are staggered per account**: one message every
   `send_stagger_seconds` (default 60) inside a window of
   `beat_sweep_minutes*60 - 60` (default 30 min) → **~30 first touches per account
   per sweep**, 48 sweeps/day ≈ **1,440 openers/day/account**
   (`app/workers/outreach_tasks.py:3187` first_touches_per_sweep, `:179`
   _stagger_window_seconds; `app/config.py:167`, `:178`). Follow-ups are unaffected.
3. **Enrolment is capped per sweep**: `outreach_segment_max_recipients` default **50**
   and `outreach_max_contacts_per_company` default **3**
   (`app/services/system_settings.py:324`, `:327`; `app/services/outreach_segment.py:42`,
   `:122`). Negative values cannot be stored, so `-1` is not an "unlimited" sentinel
   (M-82); `0` means no cap.
4. **The review queue is a real brake, on by default**: `send_review_enabled`,
   `send_review_vip_titles`, `send_review_prior_objection`, `send_review_stalled_deal`,
   `send_review_tone` all default **True** (`app/services/system_settings.py:173`–`:182`).
   STATUS.md records 354 messages held across two workspaces because the account's ICP
   *is* owners and founders, so every real contacted-lead title trips `vip_title()`.
5. **Lead supply caps**: paced per-run default **50** (`app/services/system_settings.py:608`),
   deployment ceiling `leads_max_per_run = 200` (`app/config.py:109`), daily auto-discovery
   `AUTO_DISCOVERY_LEADS_PER_RUN = 500` (`app/workers/lead_tasks.py:1528`), plus the plan's
   `strategy_lead_room` and the spend guard. P3's "3x" multiplies into all of these.

**Gates between "scheduled" and "sent" (P11's "each lead sends at that time" is not guaranteed)**
6. Only `LeadStatus.VERIFIED` is enrollable (`app/services/sequence_engine.py:91`), and
   `gate_automatic_verification` holds a title-less lead at FLAGGED
   (`app/services/lead_status.py:125`). STATUS.md records that none of the 24 open-data
   sources carries a job title, which is why `ASSUMED_OWNER_TITLE` was introduced.
7. After `send_time.place` chooses the instant, the message still passes the stagger,
   `override_hold` (`app/services/send_time.py:874`), the daily send approval, the review
   queue, the mailbox caps and all five copy guards (`app/services/generated_copy_guard.py:209`
   check, `:247` check_attachment, `:386` check_research, `:521` check_signoff, `:697`
   check_placeholder) — four of which **hold** the message and move `scheduled_at`.

**Sealed / gate-PR blockers**
8. `reply_copilot_enabled` default False is pinned by a **sealed** test, so P13's auto-send
   half is a gate PR (R-G1), not configuration (`app/services/system_settings.py:391`; M-81;
   STATUS.md GAP-OUT-04, still half-open).
9. `website_reader_enabled` is off by default and the reader is an **hourly beat sweep, not a
   pipeline stage** (`app/workers/website_tasks.py:60`; `app/workers/celery_app.py:626`), so P5/P6
   need it moved into the run — which changes a paid, network-touching path.
10. Any new legal/safety guard test must be sealed in the commit that adds it (R-G5), which makes
    that commit a gate change (R-G1). GAP-GATE-06 already enumerates a dozen unsealed guard test
    files waiting on exactly this.
11. `build_compliant_email` cannot take a new argument: the sealed
    `tests/test_deliverability_autopilot.py` replaces it with a 3-arg stand-in (M-106). Any new
    per-run input to the footer must travel by context variable.

**Role and recipient model (P2, P12, P14)**
12. The Manager role **exists** (`app/services/rbac.py:26`; `app/db/models.py:4068`) and
    `workspaces.approvers` already returns owner+manager ids
    (`app/services/workspaces.py:174`), but it has exactly **one** caller, for push
    notification of a sequence-launch approval (`app/api/sequences.py:819`). Nothing resolves a
    manager's **email address**, and `notifications.py` is Firebase push, not mail
    (`app/services/notifications.py:221`). "Mail the Owner and the Manager" is new code.
13. A workspace has exactly one owner, enforced by a unique FK
    (`app/db/models.py:3894`), but **any number of managers** — P2/P12/P14 need a rule for
    which manager(s) get the mail.

**Data-model gaps**
14. There is no column or JSON key for: a website problem, a solved/unsolved verdict, pain
    observed-at, social activity, or an enrichment backup. Enrichment is a single
    `leads.enrichment_json` blob rewritten per stage
    (`app/workers/lead_tasks.py:379`), so a new key must be merged, not assigned (the M-52
    shape; `app/services/lead_website.py:566` `_store` does it correctly).
15. `compliance_audit_log.decision` is `String(30)` and SQLite does not enforce it — any new
    decision name over 30 chars passes the whole offline suite and fails on PostgreSQL (M-100).
16. `Message.step_no` has no foreign key and `outreach_tasks._step_of` re-reads the live step by
    number (STATUS.md GAP-UI-06) — relevant if P11/P13 ever renumber or insert steps.

**Compliance rules that bound the design**
17. R-L3 + the sealed `tests/test_linkedin_guard.py` forbid automated LinkedIn anything — the
    obvious P4 (job posts) and P8 (social activity) source. Naming a removed provider even in a
    comment breaks the gate (M-34).
18. R-L7 forces every user-supplied URL through `app/services/safe_fetch.py`; `lead_website`
    already does, and respects robots.txt per host
    (`app/services/lead_website.py:421` _robots, `:477` robots_disallowed).
19. R-L5 forces untrusted text through `prompt_safety` before a model sees it — already honoured
    by `lead_website.prompt_context` (`app/services/lead_website.py:702`) and
    `signal_radar`. Any new P4/P5/P7/P8 text must do the same.
20. R-C1: every problem found while building a phase is **reported, not fixed**; R-C2 caps a PR at
    800 changed lines. A 14-phase workflow cannot be one PR.

**Cost**
21. `max_ai_spend_usd_per_day` is 8.3 (free/leads_only), 9 (starter), 18 (growth), 53 (scale), set
    so cap x 30 ≤ the tier price (M-49). P4 (per-lead job check), P7 (per-lead freshness judgment),
    P10 (adjudication), P13 (draft scoring) and P14 (7 daily agents) are all **per-lead or
    per-day model calls** stacking against that cap. One full Flow-2 strategy already costs ~$8.29.

---

## 3. Phases that are 0% built

- **P4** — check job posts. No job-board source exists anywhere in `app/`.
- **P7** — pain freshness (live vs 3–5 years old and already fixed) as a **gate**. Every
  freshness concept in the repo is explicitly a ranking input that never blocks.
- **P8** — social profiles and activity with a backup. Only URL *collection* from the
  lead's own site exists, with a contract that nothing is ever requested; no backup
  mechanism exists at all.
- **P14** — a daily multi-agent audit reporting to the Manager. No multi-agent runtime,
  no daily report, no Manager-only delivery.

Near-zero, listed separately because a usable piece exists:

- **P2** — kickoff email to Owner and Manager. The transactional gateway, a weekly-email
  precedent (Pilot Mode) and the Manager role all exist; the email, its content, its
  weekly follow-up and **manager address resolution** do not.
- **P12** — the volume health bar. A health score and a findings engine exist; the
  weekly-volume metric, the 22,500 threshold, all five report fields and the mail do not.
- **P5** — website problem detection and solved/unsolved. The reader exists (off by
  default, not in the run); the detection and the verdict do not.

---

## 4. UNVERIFIED items

- Whether 22,500 mails/week is reachable on this deployment's **actual** mailbox count.
  Would be settled by a read-only count of active `custom_smtp_accounts`, `gmail_accounts`
  and Microsoft 365 mailboxes with their `daily_limit` and `created_at` — **R-S2 blocks an
  agent from the production database**; the connector's `list_smtp_accounts` tool would do it.
- Whether `tests/test_reply_copilot.py:155` and `tests/test_bounce_shield.py` are currently in
  `evals/compliance_testset.yaml`. Taken from `MEMORY.md` M-81 and `STATUS.md` GAP-OUT-04, not
  re-read here (reading is safe; `cat evals/compliance_testset.yaml` would settle it).
- Whether `website_reader_enabled` is on for any live deployment. Default is off
  (`app/workers/website_tasks.py:60`); the live value lives in `system_settings` rows
  (R-S2 blocks the read; `/admin/settings` would show it).
- Whether `claim_verification` makes a model call (it is cited as the second half of P13's
  draft check). Its header was read via `app/services/reply_copilot.py:14`–`:16` only; the
  module itself was not opened.
