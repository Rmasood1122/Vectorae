# Doctor

One place that finds the small things stopping Vectorae from working, says each
in plain words with the fix, and repairs the few that are safe to repair on its
own. Code: `app/services/doctor.py`. Tests: `tests/test_doctor.py`,
`frontend/src/tests/doctor.test.tsx`.

## Where it shows

| Surface | Who | What |
|---|---|---|
| `/doctor` page, `GET /doctor` | account owner and members | the account's findings + what the Doctor did |
| `POST /doctor/fix` | owner or manager | run the safe repairs now |
| `/admin/doctor` page, `GET /admin/doctor` | admins | deployment-wide findings (counts only) |
| `python -m app.cli.doctor [--email X] [--fix] [--sweep] [--json]` | ops | the same, in a terminal; exit 0/1/2 = healthy/warning/critical |
| Celery beat `doctor-sweep` | automatic | safe repairs on every account, once per sweep burst (every 30 min by default) |

## What it checks

**Leads & research**: research that stopped making progress (judged by the
newest research step or row change, not `updated_at` alone), failed, or needs
review; the latest lead search per strategy that failed, stalled, or found no
usable leads. The cause is classified into plain words (rate limit, paused
provider, out of credits, credentials, timeout); raw error text is never shown.

**Sending**: every blocking reason `send_diagnostics.diagnose` gives for a
running campaign (Gmail not connected or revoked, campaign paused, plan,
caps…), with account-level reasons reported once; messages that failed in the
last 24 hours, grouped by cause; messages stuck mid-send.

**Limits**: today's AI limit (reached / 80%+), the Spend Guard monthly cap,
research stopped at its budget, and vendors paused by the shared circuit
breaker (`cb:{provider}:open` in Redis).

**System (admins)**: background workers down (heartbeat), task failures in the
last 24 hours, Redis unreachable, config warnings, and stuck work counted
across all accounts.

## What it repairs on its own

Controlled by the system setting `doctor_autofix_enabled` (default on). The
stuck threshold is `doctor_stuck_pipeline_minutes` (default 90).

1. **Restart a research pipeline whose worker died**: no progress for the
   threshold and no recorded error. Re-enqueued exactly like
   `POST /strategies/{id}/resume`, after the same checks (daily AI limit,
   Spend Guard forecast); refused for a suspended account. At most once per
   strategy per week.
2. **Mark a stuck pipeline failed**: it has a recorded error (a restart would
   repeat it), or it was already restarted and is stuck again. The owner then
   sees "failed" with a Resume button instead of a spinner.

Every repair, applied or refused, is written to `doctor_actions` (migration
`0110_doctor_actions`) **before** it runs, and the owner's page lists it.

## What it never does

Send, resend, cancel, reschedule or approve a message; change a cap, plan,
consent or the suppression list; reset a circuit breaker early; touch a message
stuck mid-send (it may already have gone out); re-run a lead search (that spends
paid vendor credits). Those are diagnosed and left to a person.
