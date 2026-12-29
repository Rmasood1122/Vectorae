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

## PR2 of 4 + PR2b: finding-scoped fixes for all four fixable findings

**Service** `app/services/doctor_fixes.py` · **Route**
`POST /doctor/fix/{finding_code}` (`app/api/doctor.py`, manager or owner,
same gate as `POST /doctor/fix`) · **Tests** `tests/test_doctor_fixes.py`,
plus `tests/test_lead_verify_resume.py` for the `dry_run` addition below.

PR2 wired three of PR1's six findings to a fix by dispatching to the
EXISTING safe primitive each one's own `detail` already names — nothing
here reimplements a write. PR2b (this change) wired the fourth,
`smtp_pool_exhausted`, as a pointer rather than a mutation (below):

| Finding code | Fix | Dispatches to |
|---|---|---|
| `leads_recoverable` | recover the dropped leads a re-run can fix | `lead_recovery.recover` |
| `leads_stranded` | re-run the same chain (rides along with the above) | `lead_recovery.recover` |
| `batch_unverified_emails` | resume verification for the batch | `lead_batch_resume.resume_strategy` |
| `leads_unscored` | backfill F-P-T-A for the strategy's unscored leads | `fpta_scoring.rescore_strategy` |
| `smtp_pool_exhausted` | report deactivated/capped mailboxes + the reactivation route (never a write) | `custom_smtp_service.list_accounts/.sends_today/.warmup_limits` |

**`smtp_pool_exhausted` was split into PR2b (R-C2) — shipping it alongside
the other three pushed PR2's diff past the 800-line cap. PR2b closes it.**
It is a fixable finding, but the fix is a structured POINTER, never a
mutation: `_fix_smtp_pool` (`app/services/doctor_fixes.py`) names which of
the caller's own `CustomSmtpAccount` rows are deactivated and which active
ones are at today's warmup cap right now (`custom_smtp_service.list_accounts`
/ `.sends_today` / `.warmup_limits` — the same primitives PR1's
`_smtp_pool_findings` check already reads), plus the exact route to
reconnect one. There is no safe automatic repair to apply instead —
confirmed by reading `app/services/mailbox_health.py` (`resume()` scores
`GmailAccount` rows only; nothing in it enumerates `CustomSmtpAccount`, so
it cannot touch the mailboxes this finding is about) and
`app/services/custom_smtp_service.py` (no resume-shaped function exists at
all). The reactivation route, confirmed by reading the handler, is
**`PATCH /smtp-accounts/{id}` with body `{"is_active": true}`**
(`app/api/smtp_accounts.py`, `update_smtp_account`) — the route M-71 named
imprecisely; `_fix_smtp_pool`'s response carries both the route string and
the body literally, so a caller never has to look it up.

Because nothing is ever applied, `dry_run` makes no difference to this one
finding: `apply_fix` dispatches to `_fix_smtp_pool(db, user)` regardless of
`dry_run`'s value, and the response always carries `"applied": false` plus
a `"note"` saying why — the same way the two true REPORT_ONLY findings
(`sequences_overlap`, `send_approval_diverged`) are told apart from a
fixable one, except this finding still returns 200 with the report rather
than 422 `finding_has_no_fix`: there IS a (pointer) fix, it is just never a
write. `smtp_pool_exhausted` needs no `strategy_id` — it is scoped to the
caller's own `user_id`, like PR1's own check
(`tests/test_doctor_fixes.py::TestSmtpPoolExhausted`,
`::TestTenantIsolation::test_smtp_pool_report_never_lists_another_tenants_mailboxes`).

Out of scope, reported not built (R-C1): making `mailbox_health.resume()`
also cover `CustomSmtpAccount` — i.e. an actual automatic repair instead of
a pointer — is a separate, bigger decision (does a dead SMTP mailbox get
auto-reactivated the way a Gmail one does, and on what evidence?) left for
a future PR.

**Two findings get NO fix at all, by explicit product decision:**
`sequences_overlap` (GAP-LV-06) and `send_approval_diverged` (GAP-LV-09)
stay report-only. Neither has a safe existing primitive that resolves it —
deciding WHICH of several overlapping sequences to keep, or how a diverged
approval should be reconciled, is a judgment call no PR makes for the
operator. `POST /doctor/fix/{finding_code}` refuses both with 422
`finding_has_no_fix`, distinct from 404 `unknown_finding_code` for a code
that is not one of PR1's findings at all — a caller can always tell "this
finding exists but has no fix" apart from "this finding doesn't exist".

### Every fix path defaults to dry_run=true

Mirrors `lead_recovery.recover` and the `recover_leads`/`rescore_leads` MCP
tools: a preview that writes and spends nothing is always the default;
applying needs an explicit `dry_run=false`. Never one call that both
previews and applies.

`lead_batch_resume.resume_strategy` always applied before PR2; its own
default is now `dry_run: bool = True` too, so the two EXISTING callers that
must keep "actually resuming" — `POST /strategies/{id}/leads/verify/resume`
and the `resume_lead_verification` MCP tool — now pass `dry_run=False`
explicitly (`tests/test_lead_verify_resume.py::TestRouteResumeUnchanged`
proves neither changed). Under `dry_run=True` it reports the same dict
without moving a batch's stage, repointing its verifier, or starting a
chain (`TestResumeDryRun`, same file).

`leads_unscored`'s dry run counts the same eligibility
`fpta_scoring.rescore_strategy(only_unscored=True)` would act on (PR1's own
`_unscored_lead_findings` filter) as `would_score`, without calling
`score_leads` or importing a model client. Applying calls
`rescore_strategy` itself, the ONE place the REST route and
`rescore_leads_fpta` also call (CONN-SERVICES, M-5) — not a second copy of
the eligibility query. (Out-of-scope, reported not fixed per R-C1: the
*different* `rescore_leads` write tool in `app/mcp/tools/campaigns.py`
does NOT call `rescore_strategy` and re-implements that filter inline —
exactly the drift CONN-SERVICES exists to prevent.)

**Tenant isolation (R-C4).** `strategy_id`, when given, is
ownership-checked BEFORE the finding code is classified at all, so another
tenant's `strategy_id` always 404s whether the paired `finding_code` is
fixable, report-only, or unknown — a probe can never learn which finding
codes exist for a strategy it does not own
(`tests/test_doctor_fixes.py::TestTenantIsolation`).

**Rate limiting and metering live in the service, not the router**
(`app/services/doctor_fixes.py`, same posture as `doctor.py`'s own
`_resume`), so a later MCP tool (PR3) that calls `doctor_fixes.apply_fix`
directly inherits them rather than drifting from them.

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

## PR3 of 4: MCP connector exposure

**Module** `app/mcp/tools/health_check.py` · **Tools**
`get_pipeline_health_report` (read), `apply_pipeline_health_fix` (write,
`leadpilot:write`) · **Tests** `tests/mcp/test_health_check_tools.py`

Both tools are thin wrappers over the exact services PR1/PR2's REST routes
call (CONN-SERVICES, M-5) — nothing here re-implements a query or a write:

| Tool | Calls | Same as |
|---|---|---|
| `get_pipeline_health_report` | `doctor.examine_account(db, user_id)` | `GET /doctor` |
| `apply_pipeline_health_fix` | `doctor_fixes.apply_fix(db, user, finding_code, strategy_id=..., dry_run=..., limit=...)` | `POST /doctor/fix/{finding_code}` |

**Rate limiting and the daily AI cap are inherited, not re-implemented.**
`doctor_fixes.apply_fix` already rate-limits and meters its own non-dry-run
paths (PR2's module docstring says this is deliberate, for exactly this
PR), so `apply_pipeline_health_fix` does not call the `_metered_ai` helper
`campaigns.rescore_leads`/`recover_leads` need — those call services that
do not meter themselves. Calling `apply_fix` directly is what makes the
connector tool get the same guard without drifting from it.

**Error mapping mirrors the REST route exactly:** `NoFixForFinding` → 422
`finding_has_no_fix`; `UnknownFindingCode` → 404 `unknown_finding_code`;
`StrategyRequired` → 422 `strategy_id_required`; any other `HTTPException`
(ownership 404, rate limit or spend-cap 429) is relayed as the connector's
established refusal text. Tenant isolation is unchanged: `strategy_id`,
when given, is ownership-checked before the finding code is classified at
all (same as `tests/test_doctor_fixes.py::TestTenantIsolation`), so another
tenant's `strategy_id` paired with a report-only or unknown code 404s
exactly as a fixable one does — a probe learns nothing about which codes
exist for a strategy it does not own.

**`limit` is `max_leads` on the tool**, not `limit`: every MCP tool
property literally named `limit` must cap at 50 (`tests/mcp/test_read_tools
.py::test_list_tools_paging_params_are_capped_at_50`), because there it
means a page size. `apply_pipeline_health_fix` passes its own `max_leads`
(1–5000, default 1000) through to `apply_fix`'s `limit` keyword — the same
naming choice `campaigns.rescore_leads`/`recover_leads` already made.

**Every call is audited**, applied/previewed or refused, as
`mcp.apply_pipeline_health_fix` with `actor_channel: "mcp"`
(DECISIONS.md CONN-AUDIT) — on every branch, per M-91 (a write tool whose
tests exercise only its refusal paths can still crash or skip the audit on
success). `tests/mcp/test_health_check_tools.py::TestAudit` asserts the row
content for both a successful apply and a refusal, not only that `audit()`
did not raise.

**The M-59/M-89 checklist**, all five places: the tool and
`health_check.WRITE_TOOLS`; `tests/mcp/test_read_tools.py`'s `READ_TOOLS`/
`WRITE_TOOLS` sets (and `_valid_calls`, which must list every read tool
exactly once for the suspended-account test); both copies of
`references/tools.md` (`tests/test_connector_skill.py`'s `filecmp` and
tool-inventory cross-check); and `app/mcp/server.py`'s `build_server()` loop
plus the `all_write_tools` union, both grepped for `health_check` after
the edit and confirmed present in both places.

`get_pipeline_health_report` takes no arguments and is read-only
(`read_only_hint=True`); its data is identical to `GET /doctor`'s, minus
the `can_fix` field, which depends on `request.state.workspace_role` — a
REST-only concept with no equivalent on `ToolCall` (`app/mcp/context.py`)
today. No other write tool in this connector checks a manager-or-owner
workspace role either (`rg -n "rbac" app/mcp/tools/` finds nothing); every
one of them, including this one, acts as the token's resolved account
owner, consistent with the rest of the connector. Reported, not fixed here
(R-C1): there is currently no connector-level equivalent of the REST
route's `rbac.at_least(role, "manager")` gate for a shared workspace where
the signed-in member is a viewer or sdr.

## Isolation (R-C4) and failure handling

Every check is proven, not assumed: each test fires the check on one
account's own rows and shows a second account with identical state neither
sees the first account's finding nor fails to see its own. A failing check
is logged and skipped so it never hides the others or the rest of the report
— `doctor_pipeline_health.account_findings` wraps each of the six calls
individually, the same posture `doctor._sending_findings` already uses.

## PR4 of 4: web UI

**Components** `frontend/src/components/doctor/DoctorFixAction.tsx` (new),
`frontend/src/components/doctor/DoctorReportView.tsx` (extended) ·
**API module** `frontend/src/lib/api/doctor.ts` (extended) · **Tests**
`frontend/src/tests/doctor.test.tsx`

### Base and scope decision

Based on `claude/pipeline-health-pr3` (PR1+PR2+PR3), with PR2b
(`claude/pipeline-health-pr2b`, the `smtp_pool_exhausted` pointer fix)
merged in as well rather than left for a follow-up: the merge was a clean,
small (237-line) diff with no overlap beyond the shared doc section, and
doing it here means this PR covers all four of PR2/PR2b's fixable findings
instead of shipping three-of-four and a tiny trailing PR for the fourth.

### What already worked with no change (confirmed, not assumed)

`DoctorReportView.tsx`'s category grouping is generic: it groups
`report.findings` by `category` and renders whatever is in each group, so
PR1's six new findings (all `leads` or `sending`, both pre-existing
categories) needed **no change** to render under the right heading with
their title, detail and `fix`/`link` text. Pinned by
`doctor.test.tsx`'s "renders the new pipeline-health finding categories",
which passes against the PRE-PR4 component (confirmed by running the suite
with PR4's own files reverted before writing this section — see the PR's
evidence package).

### The per-finding fix action

Each finding whose `code` is one of `doctor_fixes.FIXABLE`
(`leads_recoverable`, `leads_stranded`, `batch_unverified_emails`,
`leads_unscored`, `smtp_pool_exhausted`) gets its own `DoctorFixAction`
rendered inside that one `<li>` — **never a page-level "fix all" button**
(that already exists, unchanged, for the ORIGINAL `auto_fix`-driven
findings via `POST /doctor/fix`). `doctor.ts`'s `fixKindFor(code)` mirrors
`doctor_fixes.py`'s sets exactly and returns `"mutating" | "pointer" |
null`; `null` (every other finding, including the two deliberately
report-only codes) renders no action at all.

**Mutating findings** (`leads_recoverable`, `leads_stranded`,
`batch_unverified_emails`, `leads_unscored`): one button, "Preview this
fix", calls `POST /doctor/fix/{code}` with `dry_run: true` and shows the
result's own counters (`recovered`, `resumed`, `would_score`, ...) rendered
generically (`summarize()` skips bookkeeping keys and prints the rest).
Only then does a SEPARATE "Apply this fix" button appear, which calls the
same route with `dry_run: false` — there is no single click that both
previews and applies. A successful apply invalidates the `["doctor"]`
query so the report refetches (a fixed finding may now be gone, or its
count changed).

**The pointer-only finding** (`smtp_pool_exhausted`): one button, "Check
mailbox pool", calls the same route (`dry_run` is accepted but ignored by
the server for this code) and renders the report inline — the deactivated
and at-cap mailbox lists — with no apply step, because there is nothing to
apply. The existing `fix`/`link` rendering already puts a "Fix this" link
to `/settings?tab=integrations` (the finding's own `link` field) next to
it, so the pointer to the real SMTP settings page was already there; this
PR adds the inline detail, not the link.

**Report-only findings** (`sequences_overlap`, `send_approval_diverged`):
no button, ever. A plain italic note — "No automatic fix for this — it
needs a decision." — is rendered instead, so the absence reads as a
product decision rather than an unfinished feature. `doctor.ts`'s
`REPORT_ONLY_FIX_CODES` lists exactly these two; it is used only to render
the note, never to decide whether to show a button (the button's own gate
is `fixKindFor(code) !== null`, an independent allowlist, so an
unrecognized future finding code gets neither a button nor the note rather
than being guessed at).

**Visibility gate.** The fix action (for both mutating and pointer kinds)
only renders when `report.can_fix` is true — the same manager-or-owner
flag the existing page-level "Fix what can be fixed" button already
checks, and the same role `POST /doctor/fix/{finding_code}` requires
server-side (`rbac.at_least(role, "manager")`); a viewer never sees a
button that would 403. The report-only note has no such gate — it is
informational, not an action.

### Error handling

`ApiError.detail` (set by `client.ts`'s `normalizeError` from
`detail.message`) is shown as-is in a `role="alert"` element inside the
fix action, exactly `GuardrailsCard.tsx`'s existing convention
(`errorText()`), never a raw error object — a 422 `finding_has_no_fix`, a
422 `strategy_id_required` or a 404 `unknown_finding_code`/not-your-strategy
all read as one plain sentence. No retry state is left half-applied: an
error leaves the action back at its "nothing previewed yet" state rather
than a stuck spinner.

### Tests

`doctor.test.tsx` adds: one test that the new finding categories render
(passes with PR4's own files reverted, proving item 1's generic-rendering
claim); one test that a mutating fix is two separate explicit
`runDoctorFix` calls (`dry_run: true` then `dry_run: false`), with the
preview's own counters shown before the apply button exists; one test for
the pointer-only finding's single check step with no apply button ever
appearing; one test that a report-only finding renders no button at all
in the SAME section as a fixable one (so the absence is a deliberate
contrast, not a coincidence); one test that `can_fix: false` hides every
fix action (and leaves the report-only note visible); and one test for a
refused fix call rendering its message as a plain alert, never
`[object Object]`.
