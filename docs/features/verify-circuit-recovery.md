# Verify stage: an open circuit breaker must not strand the batch

**Code** `app/workers/lead_tasks.py` (`_verifier_stopped`, `verify_emails_impl`,
`_verify_emails_waterfall`) ·
**Tests** `tests/test_verify_circuit_recovery.py` ·
**Related** `docs/features/lead-verify-resume.md` (the graceful path this extends),
GAP-LV-01 (the provider fault), GAP-LV-12 (the sourcing dead-end it caused)

## Problem

Hunter answered HTTP 429 on every `GET /email-verifier`. After
`circuit_failure_threshold` failures `plumbing.CircuitBreaker` opened for 300 s
and `check()` raised `CircuitOpenError` before any request was made.

`plumbing.CircuitOpenError` subclasses plain `Exception`, **not**
`ExternalAPIError`, so the stage's graceful provider-failure branch could not
see it. The exception left the stage, `_run_stage` wrote `batch.error`, and
`task.retry(countdown=30)` ran three times — into a breaker that stays open
for 300 s, so no retry could ever succeed. The task then died, and
`start_lead_chain` carries no `link_error`, so `finalize_lead_batch` never ran.

The batch was left at stage `VERIFYING` for ever. That is the expensive part:
`auto_discover_leads_impl` skips any strategy holding a batch outside
`_TERMINAL_STAGES` (`FINALIZED`, `FAILED`), so **one provider outage ended that
strategy's daily sourcing permanently** — no new leads, and no error surfaced
in the UI.

The same hole existed for a plain `ExternalAPIError` on the **waterfall** path.
`docs/features/lead-verify-resume.md` says the graceful handling was added to
the legacy loop only, and gate commit `7f26995` (2026-11-29) turned
`waterfall_enrichment_enabled` on by default, which made the unguarded loop the
live one.

## Behaviour now

Both verify loops classify a failed verifier call the same way:

| Condition | Lead | Batch | Stage result |
|---|---|---|---|
| `DataSubjectOptedOut` (451) | dropped, suppressed | — | continues |
| `VerificationPending` (202/222) | stays `email_found` | — | continues; counted `pending` |
| `ExternalAPIError` (429, 401, 5xx) | stays `email_found` | after 3 in a row: `error` written | returns `stopped: verifier_errors` |
| `CircuitOpenError` | stays `email_found` | `error` written at once | returns `stopped: verifier_circuit_open` |
| anything else | — | `_run_stage` records and retries | unchanged |

- An open breaker stops the stage on the **first** occurrence, not after three.
  The breaker is a provider-wide pause, so every further call fails instantly
  for the cooldown; there is nothing to learn from asking again, and the
  stage's own 3 × 30 s retries cannot outlast a 300 s cooldown.
- The stage **returns counts**, so the chain continues to
  `finalize_lead_batch`: the batch reaches `FINALIZED`, the kept leads are
  scored, and the daily sourcing job is no longer dead-ended.
- `batch.error` carries the provider's own words (`... circuit open — retry in
  ~300s`) because `doctor.classify_error` matches on that text: the owner's
  report then shows the `provider_paused` cause and its advice ("resumes by
  itself after a short cool-down") instead of "an unexpected error".
- Recovery is the existing one: `POST /strategies/{id}/leads/verify/resume`
  re-runs verify → finalize for a batch that still holds `email_found` leads,
  under today's verifier provider.

## What is deliberately NOT changed

- **The verification gate.** A lead with no verdict stays `email_found`;
  `ENROLLABLE_STATUSES` is exactly `{VERIFIED}`, so nothing unverified can be
  mailed (R-G2). The fix is about the batch finalizing, not about who is
  mailable.
- **`_run_stage`'s retry.** It is unreachable for this condition now, because
  the verify stage returns instead of raising. Other stages
  (`find_missing_emails`, `source_leads`) still retry three times into an open
  breaker and then strand their batch the same way; that is a separate fix.
- **The waterfall's missing time-share / chunk handover.** The legacy loop
  hands a long batch to a fresh task (`StageIncomplete`); the waterfall loop
  does not, so a large batch can still be killed at the task time limit.
  Reported, not fixed here.
