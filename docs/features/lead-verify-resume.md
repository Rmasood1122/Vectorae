# Lead verification: survive errors, finish long batches, resume

**Code** `app/workers/lead_tasks.py` (`verify_emails_impl`, `verify_emails`),
`app/services/lead_batch_resume.py`, `app/api/leads.py` ·
**Route** `POST /strategies/{strategy_id}/leads/verify/resume` ·
**Tests** `tests/test_lead_verify_resume.py`

## Problem

A lead batch ends with verify → finalize, and finalize is the only automatic
lead-scoring call. Three things ended the chain before finalize:

1. One verifier error (Hunter 202/222 "not ready", a quota or auth error)
   raised out of the stage; it retried three times and the chain stopped.
2. A large import could not be verified inside one task's time limit.
3. A batch stopped by the monthly spend cap had no way to run again.

The leads then sat at `email_found`: not verified, so not enrollable.

## Behaviour now (both verify paths)

These rules hold whether `waterfall_enrichment_enabled` is on or off. Until
2026-11-29 they held on the legacy path only: the F01 path had its own loop
with none of them, which stopped mattering as a footnote when GAP-OUT-04 / #332
made the waterfall the default. With it on, a lead normally carries the verdict
the find stage stored and no call is made here; a lead with **no** stored
verdict (an import, a resume, a flag switched mid-batch) is asked about in this
stage, and that call now gets the same treatment. A stored verdict does not
reset the errors-in-a-row count: it says nothing about the provider.
`verify_emails_impl` is one loop for both
(`tests/test_lead_verify_resume.py`, the `OnTheDefaultPath` classes).

- **Pending answer** (202/222): that lead stays `email_found`, the rest go on.
- **Provider error**: the lead stays `email_found`. After 3 errors in a row
  the stage stops asking, writes the reason to `lead_batches.error`, and the
  chain continues to finalize, so the leads are scored.
- **Long batches**: a run reads up to 500 leads and uses at most 60% of the
  task soft time limit, then hands the rest to a fresh task that keeps the
  chain. Each lead is committed as it is verified; none is verified twice.
- **Resume**: the route re-queues verify → finalize for every batch of the
  caller's own strategy that still holds `email_found` leads. A batch whose
  leads changed within the last 12 minutes is treated as running and skipped.
  Returns `{"resumed": [...], "skipped_running": [...], "leads_to_verify": n}`;
  409 `nothing_to_resume` when nothing waits. It shares the lead-sourcing rate
  limit. Limits still apply: a cap that is still used up stops it again.

## Not covered

- No button in the web app yet; the route is API only.
- A batch that failed before verify (sourcing, enrichment) is not resumed.
- The Integrations "Test" button fix (`app/api/ui_support.py`: the Apollo and
  Hunter class names were wrong, so it always answered `healthy: false`).
