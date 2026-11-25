# The research-claim guard

`generated_copy_guard.check_research` refuses to send an email that tells a
prospect we already ran, pulled or hold a search, audit or screenshot **of
them**. Nothing in `app/` produces one, so the claim is false.

GAP-OUT-07. Shipped 2026-11-25, the same day the claim was sent.

## Why a guard and not a better brief

The brief already forbade it, in these words:

> NEVER say we have already run, pulled, searched or checked this prospect's
> area, or that we hold a screenshot of it. We have not.

The next render broke it. Message `a67c52f1` **sent at 15:04:26Z** saying:

> I searched that moment for your service area on Google, Maps and an AI
> assistant, and kept the screenshots.

A sibling render on the **same brief, same step** obeyed the rule ("I haven't
pulled yours yet"). Same instruction, opposite behaviour, minutes apart. That
is the whole argument: a prohibition in a prompt is advisory. Replayed against
`origin/master`, that body returns `attachment_claims == []` and
`found_markers == []` — it would have been sent again.

The brief was also improved in the same window, from a bare prohibition to a
**required positive sentence** ("the email MUST say we have not run theirs
yet"), because models follow affirmative requirements far more reliably than
negations. That raises the pass rate; it does not make it 1. This guard is the
part that does not depend on the model agreeing.

## What makes the claim false

Nothing in `app/` produces, stores or sends a prospect-facing visibility audit.
The only occurrence of `screenshot` in `app/` is the guard's own comment, and
`ComplianceAuditLog`, `ActivityAuditEvent` and `SecurityAuditEvent` are
internal event logs. The audit is built **after** the prospect replies.

## How this differs from the attachment guard — read before relaxing it

| | attachment claim | research claim |
|---|---|---|
| Why false | **Structurally**: `send_email(*, to, subject, html, text)` has no parameter that could carry a file | **By product**: the audit is built after the reply, not before |
| Can a decision make it true? | No, not ever | **Yes** — build a pre-send audit step and the claim becomes honest |
| Guarded premise | none needed | `test_nothing_in_app_produces_a_visibility_audit` |

That last row is the point. If a pre-send audit producer is ever written, this
guard becomes **wrong**. The premise test fails the moment an identifier
containing `screenshot`, `visibility_audit` or `serp_` appears anywhere in
`app/`, so the next person is told rather than left to discover it. It reads
**code** only — comments and string literals are skipped, because this module
and the send-path call site both have to name the thing they forbid (proven:
the first version of the test false-positived on its own call-site comment).

## The precision problem

Harder than the attachment one. Claiming to have done research is **not** the
harm — personalization is what this product sells, and "I saw you serve
Dallas" is both true and the thing customers pay for. The harm is narrower:
**claiming to possess a deliverable about this prospect when the email's only
ask is for them to reply and request it.** They reply, and there is nothing.

So every pattern requires a **completed, first-person** act, and all but the
"is ready" forms require an **artifact noun behind a determiner**:

- Present and future tense stay sendable: *"I run a disclosed test"*, *"I'll
  build the audit"*, *"I'm running this with contractors"*.
- `_DONE` admits only positive auxiliaries (`have`, `had`, `already`, `just`).
  `haven't`, `won't` and `didn't` are single tokens that cannot match
  `have\s+`, so a denial never reaches the verb — which is why *"I haven't
  pulled yours yet"* needs no special case.
- The determiner requirement is what keeps *"customers report that nobody
  answers"* sendable: `report` there is a verb with no determiner.
- `audit` is the dangerous noun. These leads are HVAC, plumbing and electrical
  contractors who **sell** energy and safety audits, so *"you offer energy
  audits"* must stay sendable. It does: the bare noun never matches.
- `_DENIED_BEFORE` is shared with the attachment check rather than written
  twice; the question it answers ("is this occurrence being denied?") is
  identical in both.

Nineteen negative controls cover future tense, present-general, denials, the
prospect's own audits and ordinary data-backed personalization. The honest GGES
render — produced by the same brief that produced the sent claim — is asserted
clean end to end, because a check that blocks a brief's own correct output is
unshippable.

## Disposition: HELD, not failed

Identical to the attachment claim, for the same reason. The claim comes from
the brief, and one brief edit makes the next render clean, so failing the
message would discard a lead one edit rescues.

The hold sets `status` back to `SCHEDULED` and pushes `scheduled_at` out 24
hours. The status reset is not cosmetic: `send_message_impl` sets `SENDING`
before rendering, so a hold that moved only `scheduled_at` would strand the row
in `SENDING` and it would never be dispatched again — worse than failing it.
That exact bug shipped in the first draft of the attachment guard and was
caught by its own wiring test; the same test exists here
(`test_it_is_held_and_retryable_not_failed`).

A day rather than the next sweep: the same brief over the same data renders the
same claim, so retrying sooner only spends model budget before anyone has had
the chance to edit the brief.

The row carries `copy_claims_research: ` plus the matched phrase and the
remedy, and `held_copy_claims_research` is written to the audit trail.

## A corpus correction shipped with this

`LEGITIMATE[2]` in `tests/test_generated_copy_guard.py` carried the id
`post-fix-audit-on-reply` while its body says *"I ran that search for your
service area ... and kept a screenshot of each one."* It is now
`post-fix-attachment-still-claims-research` and is a **positive** control for
this check. This is the second time this corpus has mislabelled a claiming body
as legitimate: GAP-OUT-06 found two sent attachment claims in it, kept with a
comment calling the claim "a DIFFERENT defect". A negative-control corpus is
evidence, and a mislabelled entry in it is how the next guard gets talked out
of firing.

## What is still not guarded

`check_research` catches a claim to hold a **deliverable**. It does not catch a
weaker implication such as *"before anyone talks about that slot, they should
see this audit"*, which implies an audit exists without asserting we have it.
Matching that would require reading intent, and the false-positive cost on
legitimate future-tense copy is not worth it. Reported, not fixed.

## Verification

```bash
python3 -m pytest tests/test_generated_copy_guard.py -q
```
