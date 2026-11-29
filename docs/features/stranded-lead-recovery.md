# Stranded leads, one bad lead, and a chain that ran out of retries

**Services** `app/services/lead_recovery.py` (`survey`, `recover`,
`_stranded`) · `app/workers/lead_tasks.py` (`_finder_failure`,
`_stop_finding`, `_retries_exhausted`, `_run_stage`) · **Tests**
`tests/test_stranded_lead_recovery.py`, `tests/mcp/test_lead_repair_tools.py`
· **Gap** GAP-LV-18 · **Memory** M-90 · builds on `docs/features/lead-recovery.md`

## The problem (worker log and code, 2026-11-23)

`lead_recovery` returned 451 dropped leads to `enriched` and dispatched their
chains. `leadpilot.leads.find_emails` then raised
`CircuitOpenError('[hunter] circuit open — retry in ~174s')`. The task retries
3 x 30 s; the breaker stays open 300 s. So the retries were spent in ~90 s
against a provider that could not have answered, and the chain died:

1. **424 leads sat at `enriched` with no email, for ever.** `survey()` and
   `recover()` selected `status == DROPPED` only, so the tool built to rescue
   leads could not see the ones it had itself moved.
2. **Their batches sat at `FINDING_EMAILS`** with only `batch.error` written.
   The daily `auto_discover` job skips a strategy that has any batch outside
   `FINALIZED`/`FAILED`, so that strategy's sourcing stopped for good — the
   GAP-LV-12 deadlock again, reached from a different stage.
3. On another strategy **one lead's Hunter 400** (`invalid_domain`, a
   disposable-mail provider) failed the whole stage. The answer is the same on
   every retry, so every retry failed every lead in the batch.

## Behaviour

**A. Stranded leads are recoverable.** A lead is *stranded* when it is
`enriched`, has no email, belongs to a batch, and that batch is **not
running** — the same rule recovery already used for dropped leads
(`_is_running`: a running stage with a heartbeat inside `_active_window()`).
`GET /strategies/{id}/leads/recovery` returns `stranded`; `POST` and the
`recover_leads` connector tool return it for the dry run and the real run.
Applying it resets the batch to `QUALIFYING`, clears its error and starts the
recovery chain, as for dropped leads. The leads themselves are not modified.

- A lead in a batch that is still running is not touched; the batch is listed
  in `skipped_running`.
- `reasons` does not filter stranded leads (they have no reason). `limit`
  caps the dropped leads moved; a batch holding *only* stranded leads is added
  while that budget is unused, and is then re-run whole — the stage processes
  every `enriched` lead in a batch and cannot take part of one.
- The reset writes the batch heartbeat explicitly: a stranded lead does not
  change status, so nothing else stops a second call starting a second chain.

**B. One lead does not kill the stage.** In both find paths (the legacy loop
and the waterfall), a provider error is sorted by whose fault it is:

| Error | Meaning | What happens |
|---|---|---|
| `ExternalAPIError` with a 4xx other than 429 | this lead's request was refused | that lead is dropped as `email_provider_rejected` (with `provider_status`); the stage goes on |
| `CircuitOpenError`, `RateLimitExceeded`, or status 429 | the provider is paused | the stage stops: `batch.error` says why, `counts["stopped"] = "finder_errors"`, this lead and the rest stay `enriched`, the chain continues |
| anything else (5xx, network, an unfinished 202) | unknown | raised, as before |

The stop mirrors the verify stage's own (`verifier_errors`); the leads it
leaves are stranded in the sense of A, so recoverable. `email_provider_rejected`
is in `lead_recovery.RECOVERABLE`: a failed request, not a person's decision.
HTTP 451 is unchanged — the adapter raises `DataSubjectOptedOut`, which
suppresses the person and is never recovered.

**C. An exhausted chain is terminal.** When `_run_stage` fails on the task's
last attempt (`request.retries >= max_retries`), it sets the batch to `FAILED`
and keeps `batch.error`. Every reader of `FAILED` was checked:
`auto_discover` may source again; `autopilot._batch_done` proceeds with the
leads it has (it already did after two hours with an error); Spend Guard's
"stopped" test also needs its own error prefix, so later stages are not
skipped as cap stops; `doctor` already reported `error or FAILED`;
`lead_batch_resume` and `lead_recovery` treat `FAILED` as not running, so
both can act at once instead of waiting out the heartbeat window.

## Deliberately not changed

- **No lead is recovered automatically**, and decision drops (suppression,
  exclusion, an objection, a duplicate, an unknown reason) stay dropped.
- **The verify stage** still lets `CircuitOpenError` escape (it catches
  `ExternalAPIError`, which that class is not). With C the batch now ends
  `FAILED` and stays resumable, but the stage is not fixed here.
- **`domain_lookup.resolve_domains`** still records an open breaker as a
  per-lead `domain_lookup_error`, so dataset leads with no domain are dropped
  (recoverably) during an outage rather than left `enriched`.
- **Retry timing** is unchanged; B makes it irrelevant for the find stage only.
- A 401/403 is a 4xx and is treated per lead until the breaker opens
  (`circuit_failure_threshold`); those drops are recoverable.
- **The 424 leads are not moved by this change.** After deploy, read the
  survey's `stranded`, then apply the recovery once the provider is taking
  requests again — otherwise the chain stops cleanly and strands them again.

## Addendum 2026-11-29: a large batch could not finish the find stage (GAP-LV-19)

Found by running the recovery above in production: seven of nine batches
finished, and the two largest (about 140 dataset leads each) hit
`SoftTimeLimitExceeded` in `leadpilot.leads.find_emails` on every attempt.

**Cause.** The stage looked up a company domain for every lead of the batch
before it searched for one email. On a large batch the lookups alone used
the 300 s limit (`pipeline_step_timeout_seconds`). A lookup that finds
nothing stores no domain, so each retry asked the provider about the same
leads again: no progress, and the same calls paid for three times.

**Behaviour now.**

- One lead at a time: its domain is looked up immediately before its own
  email search, so every lead a run touches is settled (found or dropped)
  and no provider call is repeated. `domain_lookup.resolve_domains` takes an
  optional `only=` for this; without it it behaves as before.
- A run reads at most `FIND_CHUNK` (200) leads and stops at `FIND_TIME_SHARE`
  (0.6) of the time limit, raising `StageIncomplete`. The task replaces
  itself with a fresh one and keeps the rest of the chain, exactly as the
  verify stage does. No cursor is needed: handled leads have left `enriched`.
- The first lead of a run is always processed, so a handover cannot loop
  without progress. A provider pause (`stopped`) does not hand over.
- The stage refreshes the batch heartbeat at every run, like verify.
- Both paths (waterfall, the default, and legacy) share the chunk, the clock
  and the handover.

**Not changed.** The enrich, qualify and finalize stages have no handover.
One provider call that itself outlasts the remaining 40% of the limit still
fails the run. Counts are reported per run, not summed across handovers.

Tests: `tests/test_find_emails_handover.py`.

