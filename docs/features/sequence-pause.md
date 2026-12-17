# Manual per-sequence pause (GAP-LV-15)

Stop ONE sequence sending and enrolling, reversibly, without touching the
strategy's other sequences or its campaign state.

## Why this exists

`STOPPED_SEQUENCE_STATUSES` has gated `PAUSED` since GAP-LV-08, but nothing
in `app/`, `scripts/` or `frontend/src` ever **wrote** it: the gate was
honoured and unreachable. `sequence_admin.end_expired_campaigns`
(`docs/features/sequence-campaign-duration.md`) gave it one automatic writer,
and that writes `COMPLETED` and is deliberately one-way.

So a single cadence could not be stopped at all. The choices were:

| | what it does | why it is not a per-sequence stop |
|---|---|---|
| `pause_campaign` | sets `Strategy.campaign_state` | stops the **whole strategy's** sending, every sequence |
| `delete_sequence` | removes it and its queued mail | **refused** once anything has been sent, and irreversible when it is not |

Measured live on 2026-12-15: one strategy had four sequences enrolling the
same 142 leads, **all four had already sent** (69 + 42 + 29 + 11 = 151), so
every `delete_sequence` was refused — and each refusal said *"Pause it
instead"*, of a control that did not exist. That is the M-76 shape: a refusal
naming an escape hatch that is not reachable in the same state.

Three of those four sequences showed `status: draft`. **A `draft` sequence
sends.** `draft` is outside `STOPPED_SEQUENCE_STATUSES` on purpose — Autopilot
creates a DRAFT sequence, enrols into it, and only then marks it ACTIVE
(`app/services/autopilot.py`) — so pausing a draft is meaningful, not a no-op.

## What it does

`app/services/sequence_admin.py`:

- `pause_sequence(db, sequence)` → writes `SequenceStatus.PAUSED` and records
  the prior status in `paused_from_status`. Returns `held`: how many messages
  the pause is holding back.
- `resume_sequence(db, sequence)` → puts the recorded status back and clears
  the column. Returns `released`, re-read at resume time.

`PAUSABLE_STATUSES` is `{DRAFT, PENDING_APPROVAL, ACTIVE}`. `COMPLETED` is
absent on purpose: it is final, and `app/api/email_network.py` and
`app/services/doctor_pipeline_health.py` both read `!= COMPLETED` to mean
"still live", so making it resumable would need auditing both.

**No send-path code is added or changed (R-L1).** The dispatcher already
returns `sequence_paused` and already leaves the message **queued** rather
than cancelling it — its own comment says pausing is meant to be reversible.
This change supplies the writer that gate has been waiting for, nothing else.

## Why `paused_from_status` and not "resume always goes to ACTIVE"

This is the defect the feature could have shipped.

`PENDING_APPROVAL` means an SDR asked to launch and a manager has **not**
approved yet. Resuming such a sequence to `ACTIVE` would hand anyone who can
pause a route straight around the approval gate — pause, resume, launched. A
`DRAFT` sequence resumed to `ACTIVE` would likewise skip
`sequence_launch.launch_checks`.

So the prior status is stored (migration `0139_sequence_pause`,
`sequences.paused_from_status`, `String(32)`, NULL = not paused) and put back
verbatim. Pinned by
`tests/test_sequence_pause.py::TestResume::test_a_pending_approval_sequence_does_not_come_back_active`.

With nothing usable on record — a hand-edited row, a downgrade/upgrade cycle —
`resume_sequence` **refuses** instead of guessing. There is no safe default:
`ACTIVE` starts sending and `DRAFT` sends too, so a guess here mails people.

## Nothing resurrects a paused sequence

The feature rests on no existing path flipping `PAUSED` back to `ACTIVE`. All
five writers of an existing sequence's `ACTIVE` status already guard on
`DRAFT`/`PENDING_APPROVAL`, so none of them needed changing:

| | |
|---|---|
| `app/services/autopilot.py` | `if total and sequence.status in (DRAFT, PENDING_APPROVAL)` |
| `app/services/standing_enrollment.py` | `if new and sequence.status is DRAFT` |
| `app/api/sequences.py` (`_launch`) | `if enrolled and sequence.status in (DRAFT, PENDING_APPROVAL)` |
| `app/mcp/tools/sequence_ops.py` | refuses with 409 `cannot_activate` otherwise |
| `app/mcp/tools/workspace_operations.py` | refuses with 409 `cannot_activate` otherwise |

`TestNothingResurrectsAPausedSequence` fails if any of the five stops
checking. It matches an actual **comparison** of `.status` against a
pre-launch status, not the word `DRAFT` somewhere in the function: the first
version of that test searched for the substring and **passed** when the real
guard was replaced with `if False:`, because the function mentions `DRAFT`
elsewhere. Caught by sabotage, not by review.

## Surface

| | |
|---|---|
| `POST /sequences/{id}/pause` | 200, or 409 `sequence_pause_refused` |
| `POST /sequences/{id}/resume` | 200, or 409 `sequence_pause_refused` |
| `pause_sequence` | connector tool, write scope |
| `resume_sequence` | connector tool, write scope |

The status rule lives in the service, so the route and the tool cannot drift
(M-93), and both tools are in `sequence_ops.WRITE_TOOLS`, which
`app/mcp/server.py`'s hand-written `all_write_tools` union already names
(M-89).

One code covers both directions, not `cannot_pause` / `cannot_resume`:
ERRORS.md registers only the first backticked code per table row
(`scripts/agent/check_agent_config.py` (app_error_codes)), so two codes need
two rows, and ERRORS.md sits exactly on its 200-line budget with no prose
left to rewrap losslessly. Raising that budget to fit this change would be
loosening a check to make the change pass. The endpoint called and the tool
name already say which direction refused.

## Open, reported not fixed (R-C1)

- **No web UI.** The Campaigns page does not show a pause control or a paused
  badge; the pause is reachable from the API and the connector only. That is
  GAP-UI-01's shape — a working gate with no control in front of it — and the
  reason this ships without one is scope (R-C2), not a judgement that it is
  unneeded.
- **No audit row for the REST route.** The connector tools write one
  (`mcp.pause_sequence` / `mcp.resume_sequence`); the route does not, matching
  `approve`/`reject`, which do not either.
- **Pausing does not re-date held mail.** A sequence paused for a week and
  then resumed releases messages whose `scheduled_at` is in the past; the
  dispatcher's own out-of-window reslotting moves them into the next send
  window, so they are not sent at once, but nothing spreads them.
- **`tests/test_sequence_pause.py` is not sealed** (GAP-GATE-06). Sealing it
  means editing the sealed `evals/compliance_testset.yaml`, which a feature
  branch may not do (R-G1).
- **PostgreSQL is unproven offline** (R-G6): the suite is SQLite, which does
  not enforce `String(32)`, so a `paused_from_status` value longer than 32
  characters would pass here and fail on PostgreSQL. Every value written is a
  `SequenceStatus` value and the longest is `pending_approval` (16), so this
  is bounded by the enum rather than by the column (M-100's shape).
