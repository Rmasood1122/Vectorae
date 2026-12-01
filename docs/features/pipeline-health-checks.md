# Pipeline-health checks: six new read-only Doctor findings (PR1 of 4)

**Service** `app/services/doctor_pipeline_health.py` · **Wired from**
`app/services/doctor.py` (`examine_account`) · **Route** `GET /doctor`
(`app/api/doctor.py`, unchanged) · **Tests**
`tests/test_doctor_pipeline_health.py`

## Scope of this PR

**PR1 of 4.** It adds six new finding categories to the Doctor and nothing
else: **no mutation** (every check is a read; nothing writes, enqueues or
spends a provider credit), **no MCP tool**, **no UI change** — the new
findings render through the EXISTING `DoctorReportView.tsx` / `doctor.ts`
because they use the exact same `DoctorFinding` dict shape (see "Contract").
Every new finding's `fix` and `auto_fix` are `None` — report-only. A
`fix`/`auto_fix` for the checks that have a safe repair, the matching MCP
surface, and any UI beyond the existing findings list are later PRs.

## The six checks

All six compose EXISTING read-only services; none duplicates a query that
already has an owner (R-C9). The four strategy-scoped checks take the
caller's already-owner-filtered `doctor.owned_strategies(session, user_id)`
result; the two account-level checks take the caller's own `user_id` —
nothing here re-derives ownership from scratch (R-C4).

| Finding code | Category | Reads | Gap |
|---|---|---|---|
| `leads_recoverable` | leads | `lead_recovery.survey` | GAP-LV-01 |
| `leads_stranded` | leads | `lead_recovery.survey` | GAP-LV-18 |
| `batch_unverified_emails` | leads | `lead_batch_resume.resume_strategy`'s query shape, without calling it | GAP-LV-01's neighbour |
| `leads_unscored` | leads | `campaigns.rescore_leads`'s filter | GAP-UI-01's neighbour |
| `sequences_overlap` | sending | new: >1 non-`completed` sequence on a strategy enrolling the same lead(s) | GAP-LV-06 |
| `send_approval_diverged` | sending | composes `send_approval_pre_auth.get_active` + `daily_send_approval.effective_decision` | GAP-LV-09 |
| `smtp_pool_exhausted` | sending | composes `custom_smtp_service.list_accounts` / `.pick_account` | M-70/71/72 |

**1 & 2 — recoverable / stranded leads.** `lead_recovery.survey(db, strategy,
now=now)` already answers "how many dropped leads can a re-run genuinely
fix, and how many are stranded mid-chain with no email?" (GAP-LV-01,
GAP-LV-18). Called once per strategy, bounded to the 25 most recently updated
(same bound `doctor._sending_findings` uses for `send_diagnostics`). Nothing
is moved; pressing the button that does that is `POST
/strategies/{id}/leads/recovery` or `recover_leads`, out of scope here.

**3 — batches stuck with unverified `email_found` leads.**
`lead_batch_resume.resume_strategy` finds a strategy's batches still holding
`EMAIL_FOUND` leads and resumes the ones that are not visibly running. This
check reads the SAME shape — group `Lead` by `batch_id` where `status ==
EMAIL_FOUND`, skip a batch under the same `_active_window()` heartbeat rule
`lead_batch_resume`/`lead_recovery` already use (M-46: a fourth "still
running?" rule is not added here) — **without calling `resume_strategy`**.
The actual resume stays `POST /strategies/{id}/leads/verify/resume`.

**4 — leads with no F-P-T-A score.** Counts, per strategy, leads whose status
is in `fpta_scoring.SCORABLE`, are not an imported customer
(`local_business.CUSTOMER_SOURCE`), and have no score yet
(`fpta_scored_at is None`) — the exact set `campaigns.rescore_leads` scores.
Severity `info`: an unscored lead is an opportunity, not a broken pipeline.

**5 — overlapping sequences (GAP-LV-06).** GAP-LV-06 found three `active`
sequences on one strategy, all enrolling the same leads, sending duplicate
step-1 messages. The new read: per strategy, take every `Sequence` whose
`status != completed` (`draft`/`active`/`paused`/`pending_approval` are all
still "live" — Autopilot enrolls into a `draft` sequence before marking it
`active`, M-47 — so `completed` is the only terminal status here); if 2+
such sequences exist, count leads enrolled (`SequenceEnrollment`) in more
than one. A non-zero count is `sequences_overlap`.

**6 — send-approval diverged (GAP-LV-09).** `send_approval_pre_auth.cancel()`
now revokes a long-dated `DailySendApproval` on an EXPLICIT cancellation, but
a pre-auth that simply **expires** on its own triggers no revocation, so the
same divergence can still exist quietly. Composes
`send_approval_pre_auth.get_active(db, user_id, now)` and
`daily_send_approval.effective_decision(db, user_id, now)`: reports
`send_approval_diverged` when there is no active standing pre-auth but the
effective daily decision is still `approved` and valid more than
`DIVERGENCE_WINDOW` (2 days) past `now`. A normal same-day approval (valid
until local midnight) is well under that window and is never flagged. This
finding carries no `strategy_id` — both halves it compares are per-account.

**7 (listed as #6 in the plan) — SMTP mailbox pool exhausted.** M-70/71/72:
custom SMTP sends before Gmail, but one rejected login retires a mailbox for
good with nothing to re-enable it. Lists ALL of the account's
`CustomSmtpAccount` rows (active and deactivated); none configured ->
nothing reported (Gmail is the normal path). At least one exists but
`custom_smtp_service.pick_account(db, user_id, now=now)` returns `None` ->
`smtp_pool_exhausted`, with `detail` naming whether every mailbox is
deactivated/paused or every active one is at its daily cap right now.

## Contract: `GET /doctor`'s existing shape is unchanged

Every new finding is built through the SAME `doctor.finding(...)` helper
every existing finding uses, so it carries the same ten keys (`code`,
`category`, `severity`, `title`, `detail`, `fix`, `link`, `count`,
`strategy_id`, `auto_fix`) that `frontend/src/lib/api/doctor.ts`'s
`DoctorFinding` type and `DoctorReportView.tsx` already render. All six use
one of the four EXISTING categories (`leads` or `sending`) — no new category,
so `CATEGORY_LABELS` and `doctor.CATEGORIES` need no change. No top-level
report key was renamed or removed. `tests/test_doctor_pipeline_health.py
::TestContract` asserts both against a live `GET /doctor` response.

## Isolation (R-C4) and failure handling

Every check is proven, not assumed: each test fires the check on one
account's own rows and shows a second account with identical state neither
sees the first account's finding nor fails to see its own. A failing check
is logged and skipped so it never hides the others or the rest of the report
— `doctor_pipeline_health.account_findings` wraps each of the six calls
individually, the same posture `doctor._sending_findings` already uses.
