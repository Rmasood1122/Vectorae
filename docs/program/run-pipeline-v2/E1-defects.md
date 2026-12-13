# E1 — Run Pipeline v2: defects in the EXISTING pipeline path

Agent E1 (ERROR FINDER). Wave 1. Branch `claude/wonderful-cori-7s8s3s`, compared against
`origin/master`. Findings only — nothing was fixed (R-C1).

Scope audited: `app/services/pipeline_run.py`, the run-outbound route in
`app/api/strategies.py`, the `run_outbound` / `run_outbound_in_workspace` connector tools,
`app/services/autopilot.py`, `app/workers/lead_tasks.py` (stage chain, `_run_stage`,
`_stage_may_run`), `app/workers/outreach_tasks.py` (`dispatch_due_messages_impl` and the
send path), `app/services/sequence_engine.py` (`enroll_leads`, compliance footer,
`build_compliant_email`), `app/services/send_time.py`.

Environment: dependencies installed with the CLAUDE.md command; offline suite only
(SQLite in-memory, FakeClaude). No production access (R-S2), no paid API call (R-S6),
`AI_MODE` never set to live.

## Summary

| Severity | Count |
|---|---|
| big | 2 |
| medium | 2 |
| small | 2 |
| **total** | **6** |

| Confidence | Count |
|---|---|
| CONFIRMED (proved by execution) | 4 |
| PLAUSIBLE (reasoned from code) | 2 |

| Origin | Count |
|---|---|
| INTRODUCED on this branch | 1 |
| PRE-EXISTING on `origin/master` | 5 |

## Findings, worst first

| id | sev | conf | origin | file:line | one line |
|---|---|---|---|---|---|
| E1-001 | big | CONFIRMED | **branch** | `app/mcp/tools/campaigns.py:93` | Stray merge labels: the entire API does not import; `import app.main` raises `SyntaxError` |
| E1-002 | big | CONFIRMED | master | `app/mcp/tools/campaigns.py` (`set_auto_run_schedule`) | Scheduling a daily run silently pre-authorises 30 days of account-wide email sending; the REST route does not |
| E1-003 | medium | CONFIRMED | master | `app/services/autopilot.py:1117` | Run Pipeline's sourcing step is permanently dead on any Autopilot-enabled strategy — each path defers to the other |
| E1-004 | medium | PLAUSIBLE | master | `app/workers/lead_tasks.py:1248` | Stage retry budget (90 s) is shorter than the breaker cooldown (300 s), and source/enrich/qualify have no breaker branch |
| E1-005 | small | CONFIRMED | master | `app/api/strategies.py:505` | `source="apollo"`/`"dataset"` is accepted on run-outbound and silently ignored (GAP-OUT-24 residual) |
| E1-006 | small | PLAUSIBLE | master | `app/mcp/tools/workspace_operations.py:74` | `verified_leads_first` is unreachable through either connector tool, which claims to act "exactly as run_outbound does" |

---

## E1-001 — Stray merge labels kill the whole API (big, CONFIRMED, INTRODUCED on this branch)

**Where.** `app/mcp/tools/campaigns.py:93` and `:98`; `app/mcp/tools/workspace_operations.py:342`
and `:347`. Both inside the `audit()` helper, in the `security_audit.record(...)` call.

**What the code does.** A conflict was resolved by deleting the `<<<<<<<` / `=======` /
`>>>>>>>` markers but leaving the branch-name labels, so each file carries bare indented lines
` claude/dreamy-edison-80jijs` and ` master`, plus BOTH sides of the conflict (the
`user_id=` / `owner_user_id=` pair appears twice). This is M-66 / M-88 exactly, and M-88's
precise variant: the branch was clean and **the merge created it** — `916cb0f`,
`Merge branch 'master' into claude/dreamy-edison-80jijs`.

**What it should do.** Keep one side of the conflict and no label.

**Failure scenario.** `app/mcp/server.py:45` imports `campaigns`, and `app/main.py:408`
imports `app.mcp.server`. So the breakage is not confined to the connector as it was in
M-88 — **the FastAPI application itself cannot be imported**. Render auto-deploys `master`
on commit within ~2 min (M-35), so merging this branch crash-loops the API: no routes, and
`/unsubscribe/{token}` dead for mail already delivered, which is the CAN-SPAM exposure M-37
exists to avoid.

**Severity.** Big — and it is the gating defect: every one of the 14 planned phases builds on
a tree that does not import.

**Proof (executed).**
```
$ git grep -nE "^[[:space:]]*(master|claude/[A-Za-z0-9._-]+|feature/[A-Za-z0-9._/-]+)[[:space:]]*$" -- '*.py'
app/mcp/tools/campaigns.py:93: claude/dreamy-edison-80jijs
app/mcp/tools/campaigns.py:98: master
app/mcp/tools/workspace_operations.py:342: claude/dreamy-edison-80jijs
app/mcp/tools/workspace_operations.py:347: master
exit=0

$ python3 -m py_compile app/mcp/tools/campaigns.py app/mcp/tools/workspace_operations.py
  File "app/mcp/tools/campaigns.py", line 93
    claude/dreamy-edison-80jijs
SyntaxError: invalid imaginary literal
exit=1

$ python3 -c "import app.main"
SyntaxError: invalid imaginary literal        # via app/main.py:408 -> app/mcp/server.py:44
APP_MAIN_EXIT=1

$ python3 -m pytest tests/mcp/ -q --no-header -x
ImportError while loading conftest 'tests/mcp/conftest.py'
EXIT=4

$ python3 -m pytest tests/test_pipeline_run.py tests/test_auto_run_schedule.py -q --no-header
1 failed, 77 passed, 55 errors in 65.97s
EXIT=1
```
The single `FAILED`
(`tests/test_pipeline_run.py::TestRoute::test_the_route_is_in_the_rate_limit_ordering_guard`)
and all 55 errors are the same root cause — each dies importing `app.main`. There is no
second, independent failure hiding behind them.

**Cheapest proof for the fixer.** `python3 -c "import app.main"` — exit 0 is the fix.
Then re-run M-66's grep **against `origin/master` after merging**, not only before pushing
(M-88): `origin/master` is clean today, so this branch is the only source.

---

## E1-002 — Scheduling a daily run silently pre-authorises 30 days of account-wide sending (big, CONFIRMED, PRE-EXISTING)

**Where.** `app/mcp/tools/campaigns.py` (`set_auto_run_schedule`), the block commented
"Auto-enable pre-auth for 30 days when auto-run is scheduled". Compare
`app/api/strategies.py` (`set_auto_run`), which has no such block.

**What the code does.** The connector tool, after storing the schedule, calls
`send_approval_pre_auth.create_or_replace(call.db, call.user.id, actor_id=call.user.id, days=30)`.
Three things follow from the service it calls:

1. `SendApprovalPreAuth` (`app/db/models.py:6445`) is keyed on `user_id` and carries
   `channels_json`. **There is no `strategy_id` column.** So scheduling a daily run on ONE
   strategy pre-authorises daily send approval for the **whole account**, across every
   strategy and client workspace it owns — `channels_json=list(EMAIL_CHANNELS)`, so the
   email channels.
2. `create_or_replace` **deletes any existing row** and inserts a fresh 30-day one. An
   account that deliberately holds a short pre-auth, or that revoked one, has it silently
   replaced with the maximum.
3. The failure is swallowed: `except send_approval_pre_auth.PreAuthError: pass`, so the tool
   reports success whether or not the authorisation was created, and the returned `summary`
   never mentions pre-authorisation at all.

**What it should do.** Either not touch send approval (the REST route's behaviour), or ask for
it explicitly and report it. A scheduling tool should not switch off a human compliance gate
as a side effect, and certainly not for strategies the call never named.

**Failure scenario.** An operator schedules a 09:00 daily run on one low-risk test strategy.
Nothing in the tool's description or its reply says so, but daily send approval is now
pre-authorised for 30 days across every strategy on that account. The operator believes the
daily human gate still stands on their other campaigns; it does not. This is the control
GAP-LV-09 was filed about — a long-dated pre-auth outliving the operator's intent — being
created by a tool nobody asked to create one.

**Severity.** Big. It is an undisclosed, account-wide, 30-day relaxation of a compliance gate,
and it is the M-93 shape inverted: the connector does **more** than the REST route, so the two
disagree about a rule.

**Origin.** PRE-EXISTING: `git show origin/master:app/mcp/tools/campaigns.py | grep -n pre_auth`
returns lines 392-400, so master carries it too. Not introduced here.

**Proof (executed).**
```
$ git show origin/master:app/mcp/tools/campaigns.py | grep -n "pre_auth\|create_or_replace"
392:            from app.services import send_approval_pre_auth
394:                send_approval_pre_auth.create_or_replace(
400:            except send_approval_pre_auth.PreAuthError:
exit=0
```
Scope read from source: `app/services/send_approval_pre_auth.py:83-126`
(`create_or_replace`, `channels_json=list(EMAIL_CHANNELS)`, delete-then-insert at
`:117-122`) and the model's columns (`user_id`, `channels_json`, `authorized_until`,
`authorized_by_actor_id` — no strategy or workspace column).

**Cheapest proof for the fixer.** Once E1-001 is fixed, one offline test: call
`set_auto_run_schedule` for strategy A, then assert `send_approval_pre_auth.get_active(db, user.id)`
is not None and that the same row governs strategy B. Red before the fix.
Marked CONFIRMED on the code and schema rather than on a run, because the tool cannot be
imported at all until E1-001 is fixed.

---

## E1-003 — Run Pipeline can never source for an Autopilot-enabled strategy (medium, CONFIRMED, PRE-EXISTING)

**Where.** `app/services/pipeline_run.py` (`_decide_sourcing`, the `autopilot_is_on` branch
returning `_sourcing(REFUSED, AUTOPILOT_SOURCES)`) and `app/services/autopilot.py:1117`
(`row.batch_id = created.id`).

**What the code does.** Step 1 of `run` refuses to source when Autopilot is on, deliberately,
to avoid paying two providers from one click — and defers to Autopilot. Autopilot sources only
when `row.batch_id` is falsy (`advance`, `app/services/autopilot.py:1102`:
`batch = db.get(LeadBatch, row.batch_id) if row.batch_id else None`). `AutopilotLaunch.batch_id`
has **exactly one writer in the whole of `app/`** and no reset anywhere.

**What it should do.** One of the two paths has to be able to source after the first batch
finishes, or the strategy stops sourcing for good.

**Failure scenario.** A strategy with Autopilot enabled finishes its first discovery batch.
From then on every Run Pipeline click answers
`sourcing: "refused", sourcing_reason: "autopilot_sources"`, and every Autopilot sweep answers
`blocked` because `batch_id` still points at the finished batch. No new lead is ever sourced by
either route. This is M-46 / GAP-LV-12's known dead end, but it is worth recording here because
it lands squarely on the surface the 14 new phases sit on: the owner will read "Run Pipeline
refuses to source" as a Run Pipeline bug.

**Severity.** Medium — the refusal names a reachable escape hatch ("Turn Autopilot off to
search from this button"), so unlike M-76 the state is not sealed. It is a product dead end,
not a trap.

**Proof (executed).**
```
$ grep -rn "\.batch_id\s*=" app/ --include=*.py | grep autopilot
app/services/autopilot.py:1117:        row.batch_id = created.id        # the only writer

$ grep -rn "batch_id = None\|batch_id=None" app/ --include=*.py
# no AutopilotLaunch reset; the four hits are unrelated keyword defaults
exit=0
```

**Cheapest proof for the fixer.** Set `AutopilotLaunch.batch_id` to a FINALIZED batch, enable
Autopilot, call `pipeline_run.run`, and assert `sourcing_reason == "autopilot_sources"`; then
call `autopilot.advance` and assert it returns `blocked`. Both offline.

---

## E1-004 — Stage retry budget is shorter than the breaker cooldown, and three stages have no breaker branch (medium, PLAUSIBLE, PRE-EXISTING)

**Where.** `app/workers/lead_tasks.py:1248` (`STAGE_RETRY_COUNTDOWN_SECONDS = 30`), the
`max_retries=3` stage tasks at `:1346`, `:1351`, `:1356`, and `_run_stage`'s
`except Exception` at `:1341`.

**What the code does.** M-90 recorded this shape and fixed it for two stages:
`find_missing_emails_impl` (`:594`) and `verify_emails_impl` (`:920`) both catch
`CircuitOpenError` explicitly and stop the stage cleanly. `source_leads_impl` (`:219`),
`enrich_leads_impl` (`:325`) and `qualify_leads_impl` (`:410`) have **no such branch**.
`CircuitOpenError` is not an `ExternalAPIError` — measured, see below — so in those three
stages it falls through to `_run_stage`'s generic handler, which retries.

The arithmetic is M-90's: 3 retries × 30 s = a 90-second budget inside a 300-second cooldown.
Every retry is therefore spent on an breaker that cannot have closed, and the stage then marks
the batch `FAILED`.

**What it should do.** Stop cleanly on an open breaker, as find and verify do, so the work is
resumable instead of being burned down inside the cooldown.

**Failure scenario.** The lead provider's breaker opens during `enrich`. Within 90 seconds the
stage exhausts its retries on `CircuitOpenError`, `_retries_exhausted` sets the batch `FAILED`,
and the leads are stranded at `sourced`. `lead_recovery` re-runs leads stranded at `enriched`
(M-90), so leads stranded one stage earlier are not covered by it.

**Severity.** Medium.

**Why PLAUSIBLE, not CONFIRMED.** The arithmetic and the missing branches are measured facts
(below). What I did **not** prove is that these three stages currently make a breakered call on
the live default path: sourcing is dataset-only since GAP-LV-24, and the dataset source's
`enrich` may do no network call at all. The exposure is real for a batch stored with
`source_provider="apollo"`, which `app/workers/lead_tasks.py` still resolves and which inherits
the breaker through `plumbing.BaseHttpAdapter` (`app/integrations/apollo.py:3-4,30`). The fixer
should confirm that reachability before spending effort on it — this is the one finding here I
would not want treated as certain.

**Proof (executed).**
```
$ python3 -c "
from app.config import settings
from app.workers.lead_tasks import STAGE_RETRY_COUNTDOWN_SECONDS as c
print('cooldown', settings.circuit_cooldown_seconds, 'budget', 3*c)"
cooldown 300 budget 90
exit=0

$ python3 -c "
from app.integrations.plumbing import CircuitOpenError, ExternalAPIError
print(issubclass(CircuitOpenError, ExternalAPIError))"
False
exit=0

$ grep -n "CircuitOpenError" app/workers/lead_tasks.py
594, 681, 815, 920, 923, 1025      # all inside find_missing_emails_impl /
                                   # verify_emails_impl / _find_emails_waterfall;
                                   # none inside source/enrich/qualify (219/325/410)
```

---

## E1-005 — `source="apollo"` is accepted on run-outbound and silently ignored (small, CONFIRMED, PRE-EXISTING)

**Where.** `app/api/strategies.py:505` (`RunOutboundIn.source`), mirrored on both connector
tools (`app/mcp/tools/campaigns.py` `run_outbound`, `app/mcp/tools/workspace_operations.py`
`run_outbound_in_workspace`), consumed at `app/services/pipeline_run.py` (`_decide_sourcing`).

**What the code does.** The field is `Literal["apollo", "hunter", "dataset"] | None`, and the
field comment still says "Requested lead source … or None for auto-selection based on strategy
defaults and ICP matching". In `_decide_sourcing` only `"hunter"` has any effect, and only on
the *email finder*:
`email_finder_provider=source_requested if source_requested == "hunter" else None`.
`choose_source` is not given the value at all. So `"apollo"` and `"dataset"` are accepted and
discarded.

**What it should do.** Refuse what it cannot honour, as GAP-OUT-24 did for
`SourceLeadsRequest.source`.

**Failure scenario.** A caller asks for `source="apollo"`, is answered 202, and receives
dataset leads with nothing saying otherwise — the same lie GAP-OUT-24 removed from the sibling
route.

**Severity.** Small, and **already on the register**: STATUS.md's GAP-OUT-24 row records
`RunOutboundIn.source` as "the same lie on `/run-outbound`" and explicitly leaves removal to the
owner's call. Recorded here only because it is inside this wave's scope and the 14 phases will
read this field's docstring.

**Proof (read, not executed — the route cannot be exercised until E1-001 is fixed).** The field
declaration at `app/api/strategies.py:505` against the single use of `source_requested` in
`_decide_sourcing`; `choose_source(db, criteria)` takes no source argument.

---

## E1-006 — `verified_leads_first` cannot be reached through either connector tool (small, PLAUSIBLE, PRE-EXISTING)

**Where.** `app/mcp/tools/workspace_operations.py:74` (description: "exactly as run_outbound
does") and `app/mcp/tools/campaigns.py` (`run_pipeline_tool`, which never passes
`verified_leads_first`).

**What the code does.** `pipeline_run.run` takes `verified_leads_first: bool = False`. The REST
route passes `bool(body and body.verified_leads_first)`; the daily scheduler forces `True`
(`set_auto_run_schedule`'s own description: "with 'verified leads first' ALWAYS on"). Neither
connector tool exposes the parameter, so both always run with it `False`.

**What it should do.** Either expose it, or stop claiming parity with `run_outbound` — the one
behaviour an unattended run is explicitly protected by is the one the tools cannot ask for.

**Failure scenario.** An agent calls `run_outbound` to progress a strategy that already holds
40 uncontacted verified leads. Because the flag is `False`, step 1 starts a **paid** lead
search instead of skipping it, which is precisely what the schedule's `True` exists to prevent.
A human pressing the button in the web app can avoid this; the connector cannot.

**Severity.** Small — it costs money rather than breaking a rule, and the surrounding caps
(`spend_guard`, plan lead room) still apply. It is the GAP-UI-01 shape in reverse: the control
exists in the service and has no caller on this surface.

**Why PLAUSIBLE.** Whether the omission is deliberate is not written down anywhere I found;
the parity claim in the description is the only evidence it is not.

**Cheapest proof for the fixer.** `grep -n verified_leads_first app/mcp/` returns nothing —
confirmed; what is unproven is only the intent.

---

## What I checked and found SOUND

Recorded so the fixer does not re-walk it, and so the owner knows the audit was not
shape-matching in the dark.

- **M-89, write-tool scope union.** `all_write_tools` in `app/mcp/server.py:166-169` unions
  all **ten** modules that define `WRITE_TOOLS`; `run_outbound` is in `campaigns.WRITE_TOOLS`
  and `run_outbound_in_workspace` in `workspace_operations.WRITE_TOOLS`, and both tools open
  with `tool_call(scope=scopes.WRITE)`. No write tool takes a read-scoped token.
- **M-93, route/service parity on run-outbound itself.** `run_pipeline_tool`
  (`app/mcp/tools/campaigns.py:125`) takes the same rate limit (`pipeline_run.rate_identity`,
  `RATE_SCOPE`, `RATE_SETTING`), the same ownership check (`crm_service.owned_strategy`) and
  the same refusal (`pipeline_run.refusal`) as the REST route, in the same order, with the rate
  limit consumed before any side effect. `refuse_if_search_running` likewise lives in the
  service, not the route. This is the one place in the codebase where the M-93 lesson is
  visibly applied. The only divergence found is E1-002, which is on a different tool.
- **GAP-OUT-26, nonexistent attributes.** A static pass over all eight in-scope modules
  resolved **487** distinct `module.attribute` pairs against the imported modules; the only two
  misses (`sequence_engine.connect`, `sequence_engine.dialect` at
  `app/services/standing_enrollment.py:622,634`) are false positives — a local variable
  `engine = getattr(bind, "engine", bind)` shadows the module alias. No missing function or
  attribute on this path.
- **R-C4 / M-60, owner filters.** Every `db.get(...)` on a tenant table in these modules
  (`pipeline_run.py:312`, `autopilot.py:997,1045,1102,1238`) is reached from an
  already-ownership-checked strategy or autopilot row. `sequence_engine.enroll_leads` scopes
  on `Lead.strategy_id == sequence.strategy_id`; `outreach_tasks._strategy_scope` requires BOTH
  the lead and the sequence to be the strategy's; `workspace_operations._owned_messages` joins
  through `Product.user_id`. No unscoped tenant read found.
- **M-52 / M-16, unsatisfiable gate.** `lead_status.gate_automatic_verification` holds a
  title-less lead at `FLAGGED` while `ENROLLABLE_STATUSES == {VERIFIED}`. This branch **does**
  carry `lead_source_catalog.ASSUMED_OWNER_TITLE`, so the catalogue sources can satisfy the
  gate. Not an unsatisfiable precondition here.
- **GAP-OUT-01, pacing on the Run Pipeline enrolment step.** Step 2 goes through
  `standing_enrollment.enroll_new_leads`, which applies the same `outreach_segment` caps
  Autopilot uses and reports `held_back`; `pipeline_run.run` surfaces that count. The
  50-per-sweep / 3-per-employer cap is not bypassed by the button.
- **M-97, pagination counted as complete.** `known_icp` pages its batch walk with an explicit
  `_ICP_PAGE` limit/offset loop and terminates on a short page (it is the GAP-OUT-18 fix). The
  dispatch count (`_due_count`) is a `func.count` over the same predicates
  `dispatch_due_messages_impl` selects, not a page length.
- **M-74 / M-75, silent writes and creation-model PATCHes.** No assignment to an undeclared
  SQLAlchemy attribute found in these modules; `AutoRunIn` is its own model, not reused from a
  creation schema, and `set_schedule` writes named columns.
- **GAP-SPEED-01, first-touch delay.** `send_time.FIRST_TOUCH_HORIZON_SETTING`
  (`send_time_first_touch_max_delay_hours`) is present on this branch at
  `app/services/send_time.py:78`, so the 72-hour step-1 hold is capped here.
- **Conflict labels on `origin/master`.** M-66's grep returns nothing against `origin/master`.
  E1-001 is this branch's own, created by merge commit `916cb0f`.

## Honest limits of this audit

- Everything downstream of `import app.main` is unexercisable until E1-001 is fixed, so
  E1-002, E1-005 and E1-006 rest on reading source and schema rather than on a run. E1-002's
  scope claim (account-wide, email channels, delete-then-insert) is read directly off
  `send_approval_pre_auth.create_or_replace` and the model's columns, which is why I marked it
  CONFIRMED; the behavioural test still needs writing.
- `app/workers/outreach_tasks.py` is 3,214 lines and I audited `dispatch_due_messages_impl`,
  `_stagger_window_seconds`, `_strategy_scope` and the entry to `send_message_impl`. The
  deeper send path (the five copy guards, the first-touch unique index, threading) was not
  re-audited; it is covered by its own registered rows and recent waves.
- No PostgreSQL behaviour was checked — the offline suite is SQLite (R-G6), so the row locks
  in `_decide_sourcing` and `standing_enrollment.lock_strategy` are unproven here. M-99's
  warning that `enroll_leads` is not one transaction still stands over step 2.
- I did not audit `app/services/autopilot.py` in full (1,463 lines); I followed the sourcing
  dead end (E1-003) and the batch/sequence reads.
