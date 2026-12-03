# Campaign duration: "run for N days, then stop"

**Routes** `POST /strategies/{id}/sequences` (`campaign_duration_days`), `POST /sequences/{id}/enroll` (same field) · **Service** `sequence_admin.end_expired_campaigns` · **Worker** `app/workers/sequence_tasks.py` (`end_expired_campaigns`, hourly beat) · **Migration** `0118_sequence_campaign_duration` · **Frontend** `CreateSequenceModal.tsx`, `EnrollLeadsModal.tsx` (duration input), `SequencesPanel` ("Runs until" badge) · **Tests** `tests/test_sequences_campaign_duration.py` · **Rules** R-C4, R-C5, R-C6, R-L1

## The gap this relies on, and does not re-open

`GAP-LV-15` (MEMORY M-47) found that `Sequence.status` is a real gate — `STOPPED_SEQUENCE_STATUSES = {PAUSED, COMPLETED}` already makes `sequence_engine.enroll_leads` raise `SequenceStopped` and makes `outreach_tasks.send_message_impl` leave a queued message unsent (`sequence_<status>`) — but **nothing writes a stopped status**. The gate is honoured and unreachable.

This feature gives it its **first automatic writer**, scoped narrowly: a sequence can be given an end date, and an hourly sweep marks it `COMPLETED` once that date passes. It is explicitly a **one-way automatic stop**, not the manual pause/resume control GAP-LV-15's own open question asks about — that question is still open and this does not answer it.

## What shipped

- `Sequence.campaign_ends_at: datetime | None` (migration `0118_sequence_campaign_duration`, additive, nullable, NULL = no limit — same convention as `Strategy.budget_micros`).
- `SequenceCreate.campaign_duration_days` (1–365) sets it at creation time. `EnrollRequest.campaign_duration_days` sets it on first enroll **only if it is not already set** — a later enroll can never extend or shorten a deadline already on the row. Both routes reject launching a sequence whose `campaign_ends_at` is already in the past (409, in `_launch_checks`), so nothing can activate something the next sweep would immediately retire.
- `sequence_admin.end_expired_campaigns(db, now=None)`: selects every `ACTIVE` sequence with `campaign_ends_at <= now`, sets `status = COMPLETED`, and notifies the strategy's owner (`notifications.owner_of_strategy`, the same R-C4-safe lookup CLAUDE.md names after two historical cross-tenant incidents) — `campaign_ended`, deep-linking to the sequences tab.
- `app.workers.sequence_tasks.end_expired_campaigns`, beat-scheduled hourly at `:20` (`app/workers/celery_app.py`).

## Why `COMPLETED`, not `PAUSED`

`COMPLETED` is final — the deadline has passed and nothing resumes it, which matches "the campaign should automatically stop." Two other call sites (`app/api/email_network.py`, `app/services/doctor_pipeline_health.py`) already test `!= SequenceStatus.COMPLETED` to mean "still live"; using `PAUSED` instead would need auditing both for the same meaning. `PAUSED` stays reserved for a future manual, resumable pause (GAP-LV-15), which this feature does not build.

## Why on `Sequence`, not `Strategy.campaign_state`

A strategy can run several sequences on different channels. Stopping `Strategy.campaign_state` (the lever `pause_campaign` uses) would halt every sequence under that strategy for one sequence's expiry — too wide. The deadline lives on the `Sequence` row whose own duration it is.

## What this does not do

- No new send-path code (R-L1): the dispatcher's existing `sequence_is_stopped` check is what actually stops sends; this sweep only sets the status that check already reads.
- Does not resume a sequence once it completes, and does not give a sequence a manual pause control.
- Does not affect `Strategy.campaign_state` or any other sequence under the same strategy.
