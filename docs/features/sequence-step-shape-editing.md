# Editing a sequence that already exists: its name, its link, and the shape of its steps

**Routes** `DELETE /sequences/{sequence_id}/steps/{step_no}` ·
`POST /sequences/{sequence_id}/steps/reorder` ·
`PATCH /sequences/{sequence_id}` (now `name`, `booking_url`) · **Bodies**
`StepsReorder`, `SequencePatch` · **Rule**
`sequence_admin.require_editable_shape` (`sent_count` + `pending_count`) ·
**Service** `sequence_admin.remove_step` / `reorder_steps` / `_renumber` ·
**Web** `components/campaigns/SequenceEditor.tsx`, `SequenceCard.tsx`,
`lib/api/outreach.ts` · **Connector** `remove_sequence_step`,
`reorder_sequence_steps` (both `leadpilot:write`) · **Tests**
`tests/test_sequence_shape_editing.py`,
`tests/mcp/test_sequence_shape_tools.py`,
`frontend/src/tests/sequenceEditor.test.tsx` (+ `sequenceCardEdit`,
`sequenceEditErrors`) · **Errors** `sequence_shape_locked`,
`sequence_step_required`, `sequence_step_order_invalid` · **Rules** R-C1,
R-C4, R-C6, R-C7, R-G2, R-G4, R-G6 · **Gaps** GAP-UI-06, GAP-OUT-14

## The problem, measured on `origin/master`

A sequence could not be edited from the app at all once it existed. Measured
against `origin/master`, not inferred:

- **The brief was invisible.** The Campaigns page rendered each step's channel,
  `delay_days`, `variant` and follow-up settings
  (`frontend/src/app/(app)/campaigns/page.tsx:359-375` on master) and never
  `s.template`. The only place in `frontend/src` that ever showed a brief was
  `CreateSequenceModal.tsx:293` — a step not yet saved. So the words that
  decide what a prospect receives could be written once and never read back.
- **No route removed or moved a step**: `app.api.sequences` held 14 operations
  — create, launch, append, `PATCH .../steps/{step_no}` (content), follow-up
  settings, delete the whole sequence. Nothing deleted one step, nothing
  renumbered.
- **No route corrected a sequence's own fields.** Master's `SequencePatch`
  carried exactly four, all standing-enrolment (`auto_enroll`,
  `auto_enroll_days`, the two confirmation fields); `name` and `booking_url`
  were accepted by `SequenceCreate` only.
- **That last one had already cost real mail** (GAP-OUT-14): a sequence created
  with a wrong booking link, or none, sends every email with no booking link —
  the renderer keeps only links matching it
  (`message_personalization.strip_foreign_links`) — and it could be neither
  corrected nor deleted once it had sent (`sequence_admin.delete_sequence`
  refuses a sequence with `sent_at`). M-76's shape: a refusal whose escape
  hatch is unreachable in the same state.
- **No client called the editing routes that did exist**: `git grep
  'updateStep\|appendSteps' origin/master -- frontend/src` returns nothing, so
  #301's step PATCH and GAP-OUT-10's append were reachable only through the
  connector or `curl` — GAP-UI-01 and GAP-UI-03's shape, a working gate with no
  control in front of it.

One thing the step PATCH *did* change: `StepPatch.template`
(`app/api/sequences.py:305-306`) now carries
`max_length=sequence_admin.STEP_BRIEF_MAX_CHARS` (4000), the cap the append path
already enforced. GAP-OUT-10 named "creation and the step PATCH still take an
unbounded brief" as its residual, and the editor built here is the first client
that can reach it — so the same-looking field would have accepted an unbounded
brief into a LIVE sequence while "add step" refused it past 4000. Both paths
write one column and now read one constant, and the web fields cap themselves at
the same number (one exported constant, below). That closes **half** of
GAP-OUT-10's residual: **creation is still uncapped** — `StepIn.template`, the
model `SequenceCreate` nests, is `Field(min_length=1)` with no `max_length`
(`app/api/sequences.py:111`) — see "What this does not do".

Otherwise unchanged: `PATCH /sequences/{id}/steps/{step_no}` (content at any
status, shape fields locked after launch — `docs/features/sequence-step-editing.md`),
`POST /sequences/{id}/steps` (`docs/features/sequence-append-steps.md`) and
`DELETE /sequences/{id}`.

## The rule: content at any status, SHAPE only while no mail is at stake

A step's words may be edited on a live cadence because the body is rendered at
SEND time, so an edit reaches every unsent message and nothing delivered. Its
NUMBER may not, and the reason is not tidiness:

- `Message.step_no` is a plain int with **no foreign key** to `sequence_steps`
  (`app/db/models.py` (Message)).
- `outreach_tasks._step_of` (`app/workers/outreach_tasks.py:1784`) re-reads the
  **live** `SequenceStep` by `(sequence_id, step_no)`, falling back to the
  message's own `template` snapshot only when no such row exists. So
  renumbering while a message is queued silently rewrites what that prospect
  receives: a message queued as step 3 renders from whatever step holds number
  3 afterwards. That is a wrong email to a real person.
- The no-reply sweep keys on `Message.step_no` too. With the step row gone,
  `app/workers/outreach_tasks.py:2810-2839` takes its auto-DM branch — a
  model-written follow-up (`personalization.build_followup_brief`) invented for
  a step number that no longer exists, `mode = "auto_dm"`.
- `uq_messages_live_first_touch` (`app/db/models.py`) arbitrates live first
  touches on `(lead_id, channel, step_no)` (GAP-OUT-21).

So both operations call `require_editable_shape` **first**, which refuses when
the sequence has ever sent (`sent_count`, keyed on `Message.sent_at`) or has
anything pending. "Pending" is counted with the send path's own
`send_holds.pending_clause()` — SCHEDULED, SENDING, AWAITING_REVIEW, or
guard-held — so this gate and the dispatcher cannot drift apart about the word.
**Appending and content edits stay allowed on a live cadence, deliberately**:
appending moves no existing step, and a content edit only rewrites words a
renderer reads fresh. The refusal sentence says both, because someone who
cannot reorder needs to know what they still can do.

**The gate is a CHECK, not a transaction boundary.** It is read first and
re-read once more after the renumbering is flushed and before the commit
(`sequence_admin._recheck_shape`): if either count has moved, the operation is
rolled back and refused with `sequence_shape_locked` rather than committing a
renumber decided under a state that no longer holds. That narrows the
check-then-act window to the commit itself; it does **not** close it, and no
lock is taken — see "What this does not do" for the residual and the reason.

## Removing a step, and reordering steps

`DELETE /sequences/{sequence_id}/steps/{step_no}` → 200 with
`removed_step_no`, `step_count`, `renumbered` (old → new), `delays` (see
below) and `enrollments_updated`. The row is deleted and the survivors renumbered to a
contiguous `1..n` in their existing order — contiguity is this repo's own
invariant: creation refuses a gap ("steps must be numbered 1..n with no gaps")
and `sequence_engine.schedule_next_step` walks the numbers in order. The last
remaining step cannot be removed (422 `sequence_step_required`); delete the
sequence instead. A step number the sequence does not hold answers 404 `"step
not found"`, exactly as `update_step` does, rather than as a shape error.

`POST /sequences/{sequence_id}/steps/reorder`, body `{"order": [...]}` — the
existing `step_no` values in their desired new order, which must be a true
**permutation**, every step named exactly once, or 422
`sequence_step_order_invalid` naming both the real step numbers and what was
sent (a partial order would leave the numbering ambiguous). `order[0]` becomes
step 1, and so on.

**Trap 1 — route order (M-58).** `/steps/reorder` is a LITERAL path and is
declared **above** the `/steps/{step_no}` routes. FastAPI matches in
declaration order, so declared after them "reorder" is parsed as a step number
and the call is refused with a 422 that reads like a validation bug in the new
route. A comment above the route says so, for the next `/steps/...` route.

**Trap 2 — the unique constraint is not deferrable.**
`UniqueConstraint("sequence_id", "step_no", name="sequence_step")`
(`app/db/models.py:1614`) is checked per statement, so a direct swap (3 → 2
while 2 is still 2) raises before the second row moves. `_renumber` moves every
affected row to `-1 * new_no`, flushes, then writes the final numbers and
flushes again. Negatives rather than `new_no + 1000` because
`SEQUENCE_STEP_CAP` (`app/core/plans.py:66`, 20) could be raised past an
offset, while nothing will ever make a step number negative — step numbers are
1-based everywhere here. An `IntegrityError` becomes the existing
`StepConflict` → 409 `sequence_step_conflict`. The sibling who built it
recorded that a single-pass `_renumber` answers that 409 **even on SQLite**,
the weaker of the two engines; no committed test pins it, so that is a build
note, not evidence.

## Enrollments: `planned_steps` is lowered, and that has a consequence (M-94)

Both operations make the one write `append_steps` makes: `planned_steps` := the
sequence's new length for every RUNNING enrollment (`_RUNNING` = ACTIVE,
PAUSED) with a non-NULL snapshot. A finished enrollment keeps its snapshot;
NULL stays NULL. A **removal lowers it**, and
`sequence_completion.completed_every_step` compares
`steps_sent >= planned_steps`, so an in-flight enrollment that has already
received the new total reads as **completed** after a removal. That is the
deliberate reading — "they received every step they are now enrolled into" —
recorded here rather than left to be discovered. `require_editable_shape` means
no mail is pending when this runs, but a running enrollment with nothing
pending does exist, so the write is required, not optional.

Both also re-run the existing deterministic blocking review
(`_blocking_findings`, no model call, gated on `sequence_review_enabled`) and
raise `StepReviewBlocked` after `db.rollback()`, as `append_steps` does. Each
passes **only the steps whose NUMBER actually changed** (`_changed_numbers`):
the renumbered survivors for `remove_step` — so removing the LAST step
re-reviews nothing — and the steps that moved for `reorder_steps`. The reason is
`adversarial_review.content_hash`, which hashes `step_no` alongside `template`,
so a step whose number moved has a changed hash and must be re-reviewed, while
one that did not move was already reviewed under the number it still has. The
first build passed every surviving number, and a pre-existing blocked brief on a
step nobody touched then refused the operation: measured on a sequence whose
step 1 brief said "results are guaranteed", `DELETE .../steps/3` answered 409
`sequence_step_review_blocked` **naming step 1** while `POST .../steps` answered
201 — the two sibling operations disagreeing with nothing saying why, against
`tests/test_sequence_append_steps.py::test_an_existing_steps_finding_does_not_freeze_the_cadence_again`,
which pins the opposite rule for append. The refusal's sentence also no longer
calls a renumbered step a "new" one (`StepReviewBlocked(..., what=...)`): it is
neither new nor edited. A
win-back sequence (`audience == "customers"`) is refused with `StepInvalid`,
the reason `append_steps` uses: creation applies a legal guard to owner-written
win-back copy, and reshaping it would half-apply that guard.

## A reorder's delays are REPORTED, not rewritten

`delay_days` travels **with its step**, and nothing in either operation touches
it. The default cadence is 0/3/4, so after `order=[3, 1, 2]` the stored shape is
measurably `[(1, 4), (2, 0), (3, 3)]`. Half of that is harmless: step 1's delay
is ignored at enrolment (`app/services/sequence_engine.py` —
`step.delay_days if step.step_no > 1 else 0`), so the old step 3's 4 days is
dropped. The other half is not: the old step 1's **0** now sits on step 2, which
IS honoured, so touch 2 is scheduled `base_time + 0 days` after touch 1 — **two
cold emails to the same prospect in the same send window**.

Renumbering the delays alongside the steps would silently rewrite the user's own
numbers, and which delay belongs to which position is a product rule nobody has
set, so **that decision is not taken here** (R-C1). The consequence is made
visible and auditable instead:

- both summaries carry `delays`, the resulting per-step numbers in step order
  (`[{"step_no": 1, "delay_days": 4}, ...]`), read back from the rows after the
  write — so the route, the connector tool and the UI can all show what the
  reorder produced rather than what was asked for;
- `_warn_about_a_zero_delay` logs a WARNING naming the sequence and the step
  numbers whenever a reorder or removal leaves `delay_days == 0` on any step
  above 1 (`sequence_reorder_zero_delay`).

Neither changes a single scheduled message: see "What this does not do".

## Name and booking link

`PATCH /sequences/{sequence_id}` now also takes `name` and `booking_url`, both
editable at **any** status, for the same reason a brief is: the link is applied
when the body is rendered at send time, so a correction reaches every message
not yet sent and nothing delivered (GAP-OUT-14). `booking_url` is validated by
the existing `booking_url_or_none`, the check creation uses. Sent explicitly as
`null` it **clears** the link; absent from the body it is **left alone** —
`model_dump(exclude_unset=True)` tells the two apart (M-75: a PATCH body built
from a creation model is a PUT). Every route here goes through
`_owned_sequence`, so another account's id answers 404 (R-C4).

**One request is all-or-nothing.** The two detail fields are only STAGED on the
ORM object; the route commits once, and only after every refusal the body can
earn has been raised. The first build of this route wrote and **committed** them
first and then fell through to the standing-enrolment branch, which can refuse:
measured, `{"name": "RENAMED", "auto_enroll": true}` with no confirmation
answered **422 `standing_confirmation_required` with `name` already `RENAMED`
on disk and `auto_enroll` still false** — the caller told the request failed and
half of it applied. Now the ordering is: validate the duration, `403` the actor
if the switch is going on, stage `name`/`booking_url`, then either this route's
single commit (nothing standing asked for) or
`standing_enrollment.set_auto_enroll`'s, which validates before it mutates and
commits once at the end — so the staged fields ride in that commit, and its
refusal is rolled back together with them.
`standing_enrollment.set_auto_enroll` was deliberately **not** changed (it is
the standing-enrolment audit writer and has other callers), so the fix is the
reordering, not one transaction imposed on it. **Residual:** the guarantee rests
on that function validating before its first mutation and on this route's
`except` calling `db.rollback()`; a future refusal added to it *after* a write
would reopen the hole, and nothing structural prevents that.

## The web screen

`SequenceCard.tsx` (extracted from the 568-line Campaigns page; behaviour
otherwise unchanged) gains one **Edit** button, `aria-label="Edit sequence
{name}"`, opening `SequenceEditor.tsx`: the sequence's name and booking link
with their own Save, then each step as a row showing its **brief** — the first
time an existing step's words are readable in this product — its delay, its
follow-up settings, Move up / Move down, Remove behind a confirm, and Add step
at the end. Each save is one PATCH for the one step that changed, never a
whole-sequence PUT, and the screen shows the **server's echo** rather than
local state, so a normalised or clamped value never sits there looking saved.
A refusal is shown twice — a toast and a persistent `role="alert"` line —
because a toast is gone in seconds and a refusal changed nothing; the fallback
sentences in `outreach.ts` are used only when the server sent none of its own.
Every field that carries a brief caps itself at the server's own number, from
the one exported `STEP_BRIEF_MAX_CHARS` in `outreach.ts` (4000, mirroring
`sequence_admin.STEP_BRIEF_MAX_CHARS`) — stopped while typing rather than by a
422 after Save, and one constant because two copies of a number drift the moment
the server's moves.

Five decisions worth keeping:

- **Nothing in `SequenceOut` carries the sent/pending counts**, so the client
  cannot know in advance whether a shape change is allowed. Remove and Move
  start enabled, and the FIRST `sequence_shape_locked` refusal disables them
  for the rest of the session with the server's own sentence beside them
  (`isShapeLocked`, `sequenceEditErrorMessage`). They are never hidden: a
  hidden control reads as a missing feature, which is what GAP-UI-01 and
  GAP-UI-03 were.
- **A control the CLIENT disables states the client's rule on screen too.**
  Remove on the last remaining step is disabled before any request is made, so
  the server can never send `sequence_step_required` itself — the screen prints
  the same sentence the server would have used (`SEQUENCE_EDIT_FALLBACK`,
  exported for exactly this) and the disabled button carries
  `aria-describedby` to it, wired the way the shape-lock reason already was.
  The first build disabled the button and said nothing, which reads as a broken
  button.
- **An unsaved content edit blocks Save new order**, one direction only: saving
  an order renumbers the steps, so an unsaved edit would land on a different
  step. Content saves stay available while the order is unsaved, because until
  then the server's numbers are still the true ones. The two refusals cannot
  contradict each other any more: a row is "changed" only on a value that
  parses, so a **cleared** delay field no longer counts as `delay_days: 0`
  (`Number("")` is 0 and `Number.isInteger(0)` is true, so an emptied field
  used to mark the row dirty — blocking Save new order with "save your step
  edits first" — while its own Save stayed disabled for an invalid delay, two
  sentences each telling the person to do what the other forbade). The same bug
  sat one field over, on follow-up hours, and went with it.
- **The in-render re-sync rebuilds only what the server actually changed.**
  Saving one step invalidates `["sequences"]`, so the parent refetches and hands
  down a changed sequence; rebuilding every row then discarded an unsaved
  rewrite of a DIFFERENT step with no toast and no warning. Now a row is rebuilt
  from the server only while the person has not touched it since it was built
  (`rowIsUntouched`, compared field for field against what the row was built
  from — not against `changedFields`, which is deliberately blind to a
  half-typed number, so a cleared delay counts as touched and is not refilled);
  a row they have edited and not saved is kept as typed. **Except when the step
  NUMBERS moved** — a removal or a reorder renumbers the form, so a row's edits
  no longer belong to the step its number names and the whole form re-syncs to
  the server's numbering, which is what the reset was for and is kept exactly.
  An append is not that: a new step always goes last, so the rows on screen
  still name the same steps and only the new ones are built (`resyncRows`).
- The sequence's own details are a **partial** PATCH, built from what is dirty
  (`name` and `booking_url` are sent only if changed), for the same reason the
  step PATCH is (M-75): sending both would let a rename silently revert a
  booking link corrected elsewhere, and `null` must stay the way to CLEAR a
  link rather than a side effect of not touching it.

## What this does not do

- **A step's `delay_days` is not re-applied to a message already queued.** It
  is read once, at scheduling time (`sequence_engine.py:531`); nothing
  recomputes an existing row's `scheduled_at` from it, and within the sequence
  engine the only rewriters of a pending `scheduled_at` are `pause_enrollment`
  and its resume (`sequence_engine.py:502`, `:978`). So a corrected delay
  governs the next step scheduled, not the one in the queue — and nothing on
  screen says so.
- **The no-reply auto-DM branch is avoided, not fixed.** The shape gate means
  no message can be queued against a step this feature deletes, but
  `app/workers/outreach_tasks.py:2810-2839` still invents a model-written
  follow-up for an absent step number for any other reason a row might go
  missing. Out of scope (R-C1), reported not fixed.
- **`findings`, `sent` and `pending` do not reach the web UI.**
  `normalizeError` (`frontend/src/lib/api/client.ts:215-237`) keeps only
  `detail.message` and `detail.error`; every other key of a structured refusal
  is dropped. So `sequence_step_review_blocked`'s per-step findings, and the
  `sent`/`pending` counts the API comment says let a caller name which of the
  two blocked it, are available to a non-web caller only — the screen reads the
  prose sentence, which does name the counts.
- **Follow-up settings now have two writers.** The card's inline toggle writes
  `followup_enabled` / `followup_delay_hours` through
  `POST /sequences/{id}/steps/{step_no}/followup-settings`; the editor writes
  the same two columns through `PATCH /sequences/{id}/steps/{step_no}`. Two
  routes, one pair of values, no coordination beyond the shared `["sequences"]`
  invalidation.
- **A reorder can put a zero delay on a follow-up, and nothing stops it.** The
  numbers above are reported and warned about, not corrected: after
  `order=[3, 1, 2]` on the default 0/3/4 cadence, step 2 carries `delay_days 0`
  and its touch is due in the same send window as touch 1. Choosing to renumber
  the delays alongside the steps — or to refuse a reorder that produces a zero —
  is a **product decision, and it is not taken here** (R-C1). Nor is a 0 on
  step 2 invalid today: creation accepts it, so refusing it only on a reorder
  would be a new rule applied in one place.
- **`delays` is a report, not a re-schedule.** It describes the rows as they now
  stand; no queued message's `scheduled_at` is recomputed from it (the bullet
  above says why), and the WARNING goes to the log, not to the caller.
- **`steps_sent > planned_steps` becomes reachable.** A removal lowers
  `planned_steps` for running enrollments, so an enrollment that had already
  received the old total now holds `steps_sent` above its snapshot, and
  `sequence_completion.outcome_of` reads `completed` for a row that was
  **stopped**. `require_editable_shape` means nothing was pending when the
  removal ran, but a running enrollment with nothing pending does exist.
  Reported, not fixed: which outcome such a row should report is the same
  product question as the lowering itself.
- **Both new routes charge the rate limit BEFORE the ownership lookup**, so
  probing another account's sequence id spends the prober's own `crm_write`
  budget and nothing else. Left alone deliberately: the existing append route
  does the same, and changing one of the three would make the pair inconsistent
  for no gain (the alternative — looking up first — lets an unauthenticated-ish
  prober enumerate ids for free).
- **An unsaved edit IS still discarded by a removal or a reorder.** The re-sync
  is narrowed to rows the server changed and never touches an edited row — but
  a removal or a reorder renumbers the form, and there the whole form is rebuilt
  from the server's numbering on purpose, unsaved rows included. That is
  deliberate (a kept row would carry its words to whatever step now holds its
  number, which is the renumbering defect the shape gate exists to prevent) and
  nothing on screen warns before it happens.
- **A sequence's steps are still uncapped at CREATION.** `StepPatch` and the
  append path both cap a brief at `STEP_BRIEF_MAX_CHARS`, and the web fields cap
  themselves at the same number — but `StepIn.template`
  (`app/api/sequences.py:111`), the model `SequenceCreate` nests, is
  `min_length=1` with no `max_length`, so `POST /sequences` still accepts a
  brief of any length. The connector's own `create_sequence` does cap it
  (`app/mcp/tools/sequence_ops.py` (SequenceStepCreate)), so the REST creation
  route is the one path left; GAP-OUT-10's residual is **half** closed, not
  closed. Out of scope here (R-C1): this feature edits sequences that already
  exist.
- **The all-or-nothing PATCH is a convention, not a transaction boundary.** It
  holds because `standing_enrollment.set_auto_enroll` validates before its
  first mutation and because this route's `except` calls `db.rollback()`; a
  refusal added to that function *after* a write would reopen the hole, and
  nothing structural prevents that. `set_auto_enroll` was deliberately not
  changed — it is the standing-enrolment audit writer and has other callers.
- **A reorder's `planned_steps` write cannot change anything**, because the
  length is unchanged; only a removal moves the number. The write is made on
  both paths anyway, so the two cannot drift.
- **The shape gate's window is NARROWED, not closed.** The counts are read at
  the top of each operation and re-read before the commit
  (`sequence_admin._recheck_shape`), so an interleaving becomes a refusal; but
  a transaction that commits its own pending row AFTER that second read is
  still not seen, and nothing serialises the two. The residual harm is
  **bounded, not excluded**: the only concurrent creator of a pending row on a
  sequence with nothing sent is `sequence_engine.enroll_leads`, which only
  ever schedules `steps[0]` — `step_no = 1` — and a step-1 row caught in the
  window renders from whatever is step 1 afterwards, which is what the user
  just asked for. A **second-order effect** is not closed either: such an
  enrollment is created carrying `planned_steps = len(old steps)` while
  `_bump_planned_steps` has already run, so its completion accounting is
  stale in the OPPOSITE direction to the removal's — the enrollment expects
  one step more than the sequence now has, where the removal's own documented
  effect is an enrollment that has already received the new total. No lock is
  taken: `enroll_leads` commits after every lead (M-99), so a row lock does
  not survive the span, and a session-level advisory lock is unsafe because
  production's `DATABASE_URL` is Neon's pooled endpoint (the same reason
  GAP-OUT-21 rejected `pg_try_advisory_xact_lock`). Holding a
  transaction-scoped advisory lock on a separate connection for the whole
  operation is the durable fix and is a larger change than this one.
- **The connector's `order` bound now matches the route's and nothing enforces
  that it keeps matching.** `reorder_sequence_steps` carried
  `Field(min_length=2)` while `StepsReorder.order` carries `min_length=1`
  deliberately, so a one-step sequence answered 200 through the route and a
  raw pydantic schema error through the tool — one input rule in only one of
  two callers, M-93's shape on an input bound. Both are `min_length=1` now,
  with a test on each side, but the two numbers are still two literals in two
  files; no check compares them. One bound does still differ and is left
  alone: `remove_sequence_step`'s `step_no` is `Field(ge=1,
  le=SEQUENCE_STEP_CAP)` while the route's path parameter is a plain `int`.
  That divergence is benign — no step number above the cap can exist, so the
  tool answers with a schema error exactly where the route answers 404 "step
  not found", and both change nothing.
- No migration (none needed), no send-path or compliance change (R-L1), no new
  dependency (R-C3).

## Evidence / Tests

Executed on this branch, 2026-12-12, and re-run verbatim after the second round
of fixes — five backend and four web — and again after the THIRD round (the
pre-commit re-check of the shape gate and the connector's `order` bound, both
above) (R-G4; exit 0 for both commands):

```
python3 -m pytest tests/test_sequence_shape_editing.py \
  tests/mcp/test_sequence_shape_tools.py tests/mcp/test_read_tools.py \
  tests/test_connector_skill.py -q            ->  114 passed in 35.64s
cd frontend && npx vitest run src/tests/sequenceEditor.test.tsx \
  src/tests/sequenceCardEdit.test.tsx src/tests/sequenceEditErrors.test.ts
                                              ->  3 files, 24 passed
```

Each second-round fix has a test that FAILED before it and passes after; 11 of
the backend file's cases were red on the first build. The third round is the
same: with the `_recheck_shape` calls commented out, the three cases of
`TestAnInterleavedSendBetweenTheCheckAndTheCommit` that assert a refusal fail
(the route one answering 200 with the step removed) while its negative control
passes; and with the tool's bound back at `min_length=2`,
`test_a_one_step_order_is_the_same_no_op_here_as_on_the_route` fails on
pydantic's `too_short`. **Two assertions that
PINNED defective behaviour were INVERTED, not deleted** (M-62, R-G2 — a test
diff in a feature change must name the requirement that moved), each with the
changed requirement written above it in
`frontend/src/tests/sequenceEditor.test.tsx`: "loses an unsaved edit to another
step…" became "keeps an unsaved edit to another step when one step is saved"
(changed requirement: the re-sync rebuilds only rows whose server-side step
changed, and never an edited one), and the last-step case's
`queryByText(/at least one step/i)` assertion of **silence** became
`getByText` plus the `aria-describedby` wiring (changed requirement: a control
disabled by a client-side rule must state that rule on screen, as the shape
lock already states the server's).

| File | What it proves |
|---|---|
| `tests/test_sequence_shape_editing.py` (885 lines) | the gate opens only with nothing sent and nothing queued — a SCHEDULED message, a **guard-held** one and a sent one each lock both routes with 409, and the refusal's `sent` and `pending` are right together; content edits, appends and the sequence's own details stay available after mail has sent; a middle removal leaves the survivors contiguous, a straight swap and a **full reversal** move the briefs and not only the numbers; the last step, a non-permutation, an unknown step number (404) and a win-back sequence are each refused; `planned_steps` is lowered for RUNNING enrollments only and a reorder leaves it exactly where it was; `name`/`booking_url` set, clear on an explicit `null`, are left alone when omitted, 422 on a bad URL, and a name sent beside the standing fields is still applied; both routes share the `crm_write` bucket; another account's id is 404 on all three (R-C4); and, from the second round, that a **refused** PATCH leaves the name unchanged while an accepted one still applies it, that a blocked brief on an UNTOUCHED step refuses neither operation while one on a step whose number MOVES refuses both, that the reported `delays` match the stored rows and that a zero left above step 1 logs a WARNING (with a negative control that logs nothing), that `{"order": [1]}` is a 200 no-op on a one-step sequence and an envelope 422 on a three-step one, and that the step PATCH refuses a brief past `STEP_BRIEF_MAX_CHARS` while allowing one exactly at it; and, from the third round, that a pending message appearing BETWEEN the first check and the commit refuses both operations and leaves the numbering untouched (service and route, the latter as 409 `sequence_shape_locked`), with a negative control proving the second read does not refuse an uncontended removal |
| `tests/mcp/test_sequence_shape_tools.py` (231 lines) | each tool's **success** path with its one audit row (M-91), the gate inherited from the service rather than re-implemented (M-93), a read-scoped token changing nothing, another account's sequence reading exactly like a missing one, both registered as write tools with destructive hints, a one-step `{"order": [1]}` answering as the route's 200 no-op does rather than as a raw schema error (with an empty list still refused), and `test_the_scope_challenge_covers_this_module` — the `all_write_tools` union in `app/mcp/server.py` is its own place and a tool missing from it takes a read-scoped token (M-89) |
| `frontend/src/tests/sequenceEditor.test.tsx` (567 lines) + `sequenceCardEdit.test.tsx` (119) + `sequenceEditErrors.test.ts` (82) — **24 cases** | the brief renders in an editable field; one save sends only the changed field, and the details PATCH sends only the name, or only the booking link, when only that changed (M-75); Remove asks to confirm and sends nothing on the first click; a reorder is arranged locally with no request and sent once; a `sequence_shape_locked` refusal shows the server's sentence and leaves Remove and Move **present** and disabled; the booking link clears with `null` and an invalid one is refused client-side with nothing sent; and, from the second round, that an unsaved edit to another step SURVIVES a save and an append while a removal still re-syncs the whole form to the server's numbering, that Remove on the last step prints its reason and points at it with `aria-describedby`, that a **cleared** delay is not read as a change, and that every brief field carries the server's own `maxLength` |

`tests/mcp/test_read_tools.py` and `tests/test_connector_skill.py`
are in the backend command because adding a connector tool touches five places and three
are guarded (M-59): the tool, its module's `WRITE_TOOLS`, the complete-inventory
assertion, and **both** copies of the skill reference
(`.claude/skills/leadpilot-outbound/references/tools.md` and the `plugins/leadpilot/`
copy, compared with `filecmp`).

`python3 scripts/agent/api_inventory.py` has been run for the two new routes
(`API_CONTRACTS.md` §8: 686 → 688 operations, `app.api.sequences` 14 → 16) and
all three error codes are in `ERRORS.md` §4 with their service anchors (R-C7).
`python3 scripts/agent/check_agent_config.py` → all 13 checks ok.

Not proven offline: PostgreSQL's per-statement enforcement of the
non-deferrable `sequence_step` constraint — the suite is SQLite, where the
constraint is checked at the same point but by a different engine (R-G6). The
single-pass sabotage is recorded in the test file's own comment at
`tests/test_sequence_shape_editing.py:263-265`.
