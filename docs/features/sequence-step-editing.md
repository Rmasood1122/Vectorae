# Editing a sequence step: partial, and allowed on a live cadence

**Route** `PATCH /sequences/{sequence_id}/steps/{step_no}` · **Body**
`StepPatch` · **Rule** `STRUCTURAL_STEP_FIELDS` ·
**Connector** `update_step_brief` (content only) · **Tests**
`tests/test_sequence_step_editing.py` · **Errors**
`sequence_already_launched` · **Rules** R-C4, R-C7, R-G2

## What shipped in #301, and the three things wrong with it

`69421f8` added 118 lines of a new write endpoint with **no tests at all**, no
`ERRORS.md` entry and no spec. The missing error-code row turned `master` red
within a minute of the merge (fixed in #305). The three behavioural defects
were only found by writing the tests that should have come with it.

### 1. It was a PUT wearing PATCH's name

The body was `StepIn` — the **creation** model, so every field carries a
default — and the handler assigned every field unconditionally:

```python
step.template = body.template
step.variant = body.variant          # default "A"
step.delay_days = body.delay_days    # default 3
...
step.followup_enabled = body.followup_enabled        # default True
step.followup_delay_hours = body.followup_delay_hours  # default 72
```

So a caller who sent only `template` silently reset four other fields.
Measured against `69421f8` on the `email_sequence` fixture:

```
BEFORE: delay_days=0 followup_enabled=False followup_delay_hours=200
PATCH  {"step_no": 1, "template": "A new brief entirely."}  -> 200
AFTER:  delay_days=3 followup_enabled=True  followup_delay_hours=72
```

`followup_enabled` and `followup_delay_hours` have their **own** endpoint
(`POST /sequences/{id}/steps/{step_no}/followup-settings`), so this clobbered
settings from a route that never mentions them. And `delay_days 0 -> 3` on a
step 1 delays the opening email of every future enrolment by three days.

`StepPatch` now makes every field optional with no defaults, and the handler
assigns only `model_dump(exclude_unset=True)`. Absent means "leave alone";
an explicit `null` still clears a nullable field, and the two are
distinguishable, which is the whole reason for a separate model.

### 2. It refused every non-draft sequence, and the escape hatch does not exist

The guard was "DRAFT and PENDING_APPROVAL only", and the message said *"Delete
it and create a new one instead."* But `sequence_admin.delete_sequence`
**refuses any sequence that has sent mail** (`SequenceHasSentMail`, guarding
the send record of real recipients). So a cadence that had sent one message
could be **neither edited nor deleted** — frozen with whatever copy it had.

That dead end was hit for real on 2026-11-25: a live step-1 brief was
producing email that claimed an attached audit the send path cannot carry
(`send_email(*, to, subject, html, text)` has no attachment parameter), and
the endpoint meant to fix briefs refused the only sequence that needed fixing.

### 3. It wrote a column that does not exist

`step.variable_mapping = body.variable_mapping` — but the ORM attribute is
`variable_mapping_json`. SQLAlchemy accepts an assignment to an undeclared
attribute silently, so the value was set on the Python instance and **never
persisted**. The creation path had it right
(`variable_mapping_json=s.variable_mapping`). `STEP_FIELD_COLUMNS` now maps
the one API field whose name differs from its column.

## The rule now: content at any status, shape only before launch

```python
STRUCTURAL_STEP_FIELDS = frozenset({
    "channel", "whatsapp_kind", "whatsapp_template_id", "linkedin_action",
})
```

**Content** — `template`, `variant`, `delay_days`, `followup_enabled`,
`followup_delay_hours`, `variable_mapping` — is editable at **every** status.
That is safe because a message's body is rendered at **send** time
(`outreach_tasks._render_email_outbound`, which commits the rendered content
immediately before sending), so an edit reaches every message not yet sent and
nothing already delivered. Repairing a cadence in flight is not a loophole; it
is the only way to repair one at all, given that deletion is barred once mail
has gone.

**Shape** stays locked once the sequence leaves `DRAFT` / `PENDING_APPROVAL`,
and that refusal is `sequence_already_launched`. A queued message was
scheduled against this step's channel, so switching the channel underneath it
would render an email step as WhatsApp. The refusal **names the locked field
and says what is still editable**, so it cannot be read as "nothing can be
changed" — which is how the old blanket message read.

### Why not simply allow everything

Then `sequence_already_launched` would be unreachable, and an error code that
can never fire is a false statement in `ERRORS.md`. The content/shape split
keeps the code accurate *and* removes the dead end. The alternative considered
and rejected was keeping #301's blanket refusal and instead relaxing
`delete_sequence` — rejected because that guard protects the send record of
people who have already been mailed.

## The connector needs no change, and that is the point

`app/mcp/tools/sequence_ops.py::update_step_brief` writes `step.template` and
nothing else — pure content — so under the new rule it is correctly allowed at
any status. Before this change the two writers of the same column disagreed:
the endpoint refused an `ACTIVE` sequence while the connector edited one
without complaint. `TestTheConnectorAgrees` asserts by source inspection that
the connector still writes no structural field, so the day someone adds one
the test demands the launch lock come with it.

## Validation sees the merged step

A partial patch has to be judged against the step **as it will be**, not
against the request body alone. `_final(field)` returns the provided value or
falls back to the row, so:

* a brief-only patch on a LinkedIn step keeps its existing
  `linkedin_action` (the old code read `body.linkedin_action`, found `None`,
  and reset a real `"message"` action to `"auto"`);
* the WhatsApp checks see the effective kind, template id and mapping.

## What this does not do

* It does not re-run the pre-send adversarial review after an edit.
  `ensure_review` recomputes on content hash at launch, so an edited live
  sequence keeps its existing review row until something else triggers one.
  Worth a follow-up; out of scope here (R-C1).
* It does not reconcile `body.step_no` with the path's `step_no` — the path
  wins and the body field is ignored. `StepPatch` simply drops the field.
* `StepOut` inherits `variable_mapping` from `StepIn`, so `GET /sequences/{id}`
  reports it as `null` whatever is stored, because the ORM attribute is
  `variable_mapping_json`. Pre-existing, read-side, and reported not fixed.
