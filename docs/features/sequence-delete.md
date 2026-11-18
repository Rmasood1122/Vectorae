# Deleting a sequence, and making `Sequence.status` mean something

**Service** `app/services/sequence_admin.py` · **Gate** `app/services/sequence_engine.py`
(`STOPPED_SEQUENCE_STATUSES`) · **Route** `DELETE /sequences/{sequence_id}` ·
**Tool** `delete_sequence` (MCP, `leadpilot:write`) · **UI**
`frontend/src/components/campaigns/DeleteSequenceDialog.tsx` ·
**Gaps** GAP-LV-06, GAP-LV-08 · **Rules** CONN-SERVICES (M-5), CONN-AUDIT, R-C4

## Why both halves are one change

GAP-LV-06: one strategy ended up with **three `active` email sequences all named
"Outreach"**, every one of them enrolling the same lead — proven by three step-1
messages at an identical `2026-11-16T18:14:00Z`.

The obvious response is "pause two of them". That does nothing, which is
GAP-LV-08: `Sequence.status` gated **nothing**. Measured, not assumed —
`rg 'sequence.status' app/workers/outreach_tasks.py app/services/sequence_engine.py`
returned no hits at all, and `enroll_leads` never looked at it. The only
non-bookkeeping reader anywhere was `app/services/send_time.py`, which picks
send-time *placement*. Worse, `app/services/autopilot.py` **writes** `ACTIVE`
after enrolling, so the field was an output of enrolling, not a gate on it.

The second response is "delete two of them". That was impossible: no DELETE
route, no connector tool, no script. The only lever was `pause_campaign`, which
stops the whole strategy — a blackout, not a control.

So: make the status real, and make removal possible.

## Half 1 — the status gate (GAP-LV-08)

```python
STOPPED_SEQUENCE_STATUSES = frozenset({SequenceStatus.PAUSED, SequenceStatus.COMPLETED})
```

- `enroll_leads` raises `SequenceStopped` (a `ValueError`) before any other work.
- The send path returns `sequence_<status>` from the hard-gate block in
  `app/workers/outreach_tasks.py`, beside `campaign_paused`.

**The trap, and why DRAFT is not in that set.** "Refuse any non-`ACTIVE`
sequence" is the obvious rule and it is wrong. Autopilot creates a **DRAFT**
sequence, enrolls into it, and *only then* marks it `ACTIVE`. Refusing `DRAFT`
would break every Autopilot launch. `DRAFT` and `PENDING_APPROVAL` are
pre-launch, not stopped. `tests/test_sequence_status_gate.py` asserts both
halves, plus that every `SequenceStatus` is classified one way or the other, so
a new status has to be placed deliberately.

**Pausing stays reversible.** The send gate returns without touching the
message, exactly as `campaign_paused` does, rather than cancelling it. Resuming
a sequence must let its queued mail go, not discover it was destroyed.

## Half 2 — deletion, and its two guards

### The cascade is explicit, not the database's

All four child tables declare `ForeignKey("sequences.id", ondelete="CASCADE")`,
but **that rule does not run for `db.delete(sequence)`**: SQLAlchemy sees the
ORM relationships first and tries to `NULL` the children's `sequence_id`, which
those `NOT NULL` columns refuse. Found by `tests/test_sequence_delete.py` on its
first run — `NOT NULL constraint failed: messages.sequence_id`. Adding
`passive_deletes=True` to the relationships would hand the job back to the
database but changes the model for every other caller, so `_CHILD_TABLES` is
deleted explicitly instead: scoped to this operation, and visible in the code
rather than resting on a rule the ORM bypasses.

### Guard 1: a sequence that has sent is refused

`messages` rows are the record of what was mailed, to whom and when — what an
unsubscribe complaint or a CAN-SPAM question is answered from. Losing them to a
tidy-up is not a trade worth offering, so the caller is told to pause instead
(409 `sequence_has_sent_mail`, `ToolError` on the connector).

The test is **`sent_at`, not `status`**: a message that was sent and later
bounced is still mail that left the building.

### Guard 2: Autopilot cannot be left holding a dead id

Autopilot stores a sequence id per channel in `AutopilotLaunch.sequences_json`
and reads it back with `db.get(Sequence, ...)` **without a None check**, so
deleting a sequence it tracks would crash that strategy's next sweep. The id is
cleared from every launch row first; Autopilot then builds a fresh sequence for
that channel.

## Telling duplicates apart

`list_sequences` had **no `order_by`**, so its order was arbitrary and "keep the
newest" was not answerable from the API. It now orders `created_at DESC` and
returns `created_at` on every row.

## Security and audit

- **Tenant isolation (R-C4):** both surfaces resolve the sequence, then its
  strategy, against the caller before any mutation; another tenant's id is a
  404 that changes nothing.
- **Scope:** `leadpilot:write`. Annotated `destructive`, **not** idempotent —
  a second call on a deleted id is a 404, not a no-op.
- **Audit (CONN-AUDIT):** `mcp.delete_sequence` with outcome `deleted` or
  `refused`, carrying what went with it.

## Deliberately not included

- **No bulk delete.** One at a time; the blast radius of a loop over a
  mis-filtered list is not worth the convenience.
- **No undo.** The guard against regret is the confirmation dialog and the
  sent-mail refusal, not a recycle bin — which would need its own retention and
  erasure story.
- **No change to `PENDING_APPROVAL` semantics.** Whether an approval-pending
  sequence should enroll is a product question (R-C1); today's behaviour is
  preserved exactly.
