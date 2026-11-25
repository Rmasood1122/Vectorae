# Refusing copy that says a file is attached

**Service** `app/services/generated_copy_guard.py` (`check_attachment`,
`attachment_claims`, `GeneratedCopyClaimsAttachment`) · **Call site**
`app/workers/outreach_tasks.py` (`send_message_impl`, after
`generated_copy_guard.check`) · **Tests**
`tests/test_generated_copy_guard.py` · **Memory** M-78 · **Rules** R-L1, R-G2

## The hole

`app/services/email_sender.py`'s `send_email(*, to, subject, html, text)` has
no attachment parameter. Neither does any adapter beneath it — zero matches
for `attachment` across `email_sender.py`, `app/integrations/outreach_base.py`
and `app/integrations/gmail.py`. **There is no code path by which an outbound
email can carry a file.**

Nothing checked that the copy knew that. Zero matches for `attach` in
`generated_copy_guard.py`, `guardrails.py` or `adversarial_review.py` before
this change. #300's guard asks *"is this an email"*, and an email that lies
about an attachment **is** an email — so it passed.

Measured against `master` before this change, all three of 2026-11-25's held
bodies:

```
found_markers: []  | check() raises: NO — would have been SENT
found_markers: []  | check() raises: NO — would have been SENT
found_markers: []  | check() raises: NO — would have been SENT
```

Two emails making the same claim **were already sent** on 2026-11-24. They sit
in this module's own `LEGITIMATE` corpus, with a comment from #300's author
noting the claim was "a DIFFERENT defect -- untrue, but still an email". They
are now the positive controls for this check while remaining negative controls
for the other one.

Three more were rendered on 2026-11-25 and were about four hours from their
send window. A person reading them is what stopped it. That is not a control.

## The precision problem is the design problem

This product sells to **HVAC, plumbing and electrical contractors**. "An
attached garage" is ordinary copy for that audience — so is "attached
carport", "attached dwelling unit", "the panel is attached to the exterior
wall". A check that matched the word `attached` would block real mail, and a
false positive here silently stops a legitimate email.

So the check matches claim **constructions**, not the word, in the same style
as the existing `_MARKERS` (each entry carries the reason it is safe):

| | |
|---|---|
| `_ATTACHMENT_CLAIMS` | `is/are attached`, `attached is/are/you`, `the attached`, first-person `I/we (have/'ve/'m/'re) attached/attaching`, `see/find/open the attached`, `please find`, the noun `attachment(s)`, `enclosed/enclosing/enclosure` |
| `_ATTACHED_INNOCENT` | drops the architectural sense: `attached to`, and `attached` before garage, carport, dwelling, unit, home, house, building, structure, shed, deck, porch, room, suite, apartment, sunroom, workshop |
| `_ATTACHMENT_DENIED` | keeps an honest denial sendable: "no attachment — just reply and I'll send it over" is exactly the shape the fixed briefs produce |

Whitespace is collapsed first, so a claim wrapped across a line break is still
caught — the same reason `found_markers` does it.

## Held, not failed — and that distinction is the point

The two checks share a file and nothing else about their disposition:

| | `check` | `check_attachment` |
|---|---|---|
| defect | an operator note or refusal | an email that lies |
| remedy | fix the brief **or the data** | fix the brief |
| re-render helps? | no — same brief, same data, same refusal | **yes** |
| disposition | `FAILED`, never retried | **`SCHEDULED`, pushed out 24 h** |

Failing an attachment claim would discard a lead that one brief edit rescues —
and since #308, that edit is reachable (`PATCH /sequences/{id}/steps/{step_no}`
now accepts a live sequence). The hold pushes 24 hours rather than retrying on
the next sweep, because the same brief over the same data renders the same
claim and an immediate retry only spends model budget while nobody has had a
chance to edit anything.

**The hold must release the send claim.** `send_message_impl` sets `SENDING`
before rendering, so a handler that only moves `scheduled_at` strands the row
in `SENDING` and it is never dispatched again — worse than failing it. The
handler sets `status = SCHEDULED` explicitly, and
`test_it_is_held_and_retryable_not_failed` is what caught that: the first
version of this change left the message stranded.

The row says what to fix: `copy_claims_attachment: the copy says a file is
attached and this email cannot carry one (…). Edit the step brief so it offers
the file on reply instead.` The prefix distinguishes it from a transient send
failure, which M-72's `pick_account` ranking counts, and from
`daily_send_approval`'s hold.

## What this does not do

* It does not check the **brief**. `adversarial_review` BLOCKs a brief that
  demands an unverifiable claim about the prospect, but has no rule for one
  that demands an attachment; #304 added the prohibition to `_PLAN_SYSTEM` as
  prompt text only. A deterministic review rule would catch the class one
  layer earlier, at plan time rather than send time. Reported, not done here
  (R-C1).
* It does not cover LinkedIn or WhatsApp copy. Those adapters carry no file
  either, but the call site is the email render path, which is where the
  observed defect was.
* `tests/test_generated_copy_guard.py` is **not** in
  `evals/compliance_testset.yaml`, so this send-path guard's test is not
  sealed. Sealing it would edit that file, which is a gate change (R-G1), so
  it is flagged rather than done.
