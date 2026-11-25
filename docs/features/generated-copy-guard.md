# Generated copy must be an email

**Status:** shipped 2026-11-24. **Rule:** R-L1 (send-path check), R-G2 (guard test).

## The incident

On 2026-11-23 the first real outbound batch — 16 emails, the first this product
has ever rendered for live prospects — produced one message whose body was the
generator's own refusal, addressed to the operator:

```
Subject: HOLD - do not send: <lead> / <company>

Pre-send gate failed. This email can't go out as briefed.

Missing inputs:
1. No ledger row or written boundary for the service area...
2. No audit screenshot or rival names, so the brief's requirement to name
   the rivals that appear in the results can't be met.
...
I won't invent competitors or a slot status. Supply a fresh audit...
```

The model was right to refuse: the step brief required competitor names, a
ledger slot status and an audit date under five days old, none of which exist in
the lead data. **The pipeline was wrong.** It stored the refusal as
`messages.body` and queued it for delivery.

It never reached the prospect, but not because anything stopped it. Every
message in that batch was held by an unrelated trigger — `vip_title`, because
the recipients are owners — and a human read the queue. A lead without an
executive title would have been emailed an internal engineering note whose
subject line says "do not send".

## What now happens

`app/services/generated_copy_guard.py` checks the final rendered subject and
body for wording that belongs to an operator note and not to outbound copy. A
hit raises `GeneratedCopyNotAnEmail`; `outreach_tasks` marks the message
`FAILED` with the matched markers in `message.error`, writes a
`blocked_copy_not_an_email` audit row, and does **not** retry — re-rendering the
same brief over the same data yields the same refusal.

### Placed before the review queue, on purpose

The check runs immediately after render and **before** `send_review.gate`. A
refusal is a defect, not a judgement call, so it must never become a row a
reviewer can approve with one click. The batch-1 message did reach the queue,
and was held only by luck.

### Fails closed

`guardrails.send_copy_block` returns `[]` when its feature flag is off or the
product row is missing — correct for a user-configured phrase list, wrong for a
safety check. This guard has no flag and no early return. There is no
configuration in which sending a refusal is right.

## False positives are the real risk

A guard that blocks a legitimate email is worse than no guard. Every marker is a
phrase outbound sales copy does not use (`do not send`, `missing inputs`,
`pre-send gate`, `as briefed`, `the brief's requirement`, `i won't invent`,
`enrichment is empty`, …), and each carries its justification inline.

`tests/test_generated_copy_guard.py` replays the real refusal **and** the four
shapes this sequence genuinely sends — including the current wording, which
still discusses "the audit", screenshots, and offering to send it on reply — and
asserts none of them trips. Ordinary English near a marker is covered too:
*"I'll keep this brief"* and *"I don't invent case studies"* both pass.

**Adding a marker requires a negative-control test proving it does not fire on
genuine copy.**

## The wiring is tested, not just the detector

Testing `check()` in isolation would leave the placement unprotected: someone
could delete the call, move it below `send_review.gate`, or break the
`isinstance` branch in the handler, and a detector-only suite would stay green
while a refusal was queued for review or retried as `SCHEDULED`.

`TestTheSendPathRefusesIt` drives the real `send_message_impl` with refusal copy
and asserts the return is `blocked_copy_not_an_email`, the message is `FAILED`
with the markers on the row, the audit row is written, the provider was never
called, and **no review-queue row exists**. A fourth case sends ordinary copy
through the same path and asserts it is untouched.

That last assertion needs care. The review queue is flag-gated and the trigger
needs an executive title, so without both the message simply sends, no review
row is written either way, and the test passes with the guard removed —
asserting nothing. It therefore enables the flag and gives the lead the
`vip_title` that held the real refusal. Removing the guard call then fails all
three, reproducing the incident.

## The upstream cause, also fixed

`_PLAN_SYSTEM` in `app/services/autopilot.py` is the instruction Autopilot gives
the model when it writes step briefs. It forbade inventing facts but said
nothing about promising things the channel cannot deliver. So a brief derived
from the strategy's playbook told the writer to reference an **attached** audit —
and `email_sender.send_email(*, to, subject, html, text)` has no attachment
parameter at all. 14 of the 16 messages made that false claim; 1 degraded
honestly; 1 refused.

`_PLAN_SYSTEM` now forbids a brief from requiring an attachment or any fact that
may be absent from a given lead, and requires it to tell the writer to omit the
claim and send the shorter honest message rather than stop.

## What this does NOT fix

- **Existing briefs.** This changes what Autopilot writes next. Briefs already
  in `sequence_steps.template` are unchanged; sequence `e9740ea9` was corrected
  by hand through the `update_step_brief` connector tool on 2026-11-24.
- **Reading a brief back.** `update_step_brief` is write-only — it returns
  `previous_length`, never the text, and no route or tool reads one. The live
  instruction that writes every outbound email cannot be inspected in the
  product. Reported, not fixed here.
- **Attachments.** The channel still cannot send a file. Copy now offers the
  material on reply instead.
