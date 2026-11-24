# A model's refusal is not an email (GAP-LV-18)

Owner: co-founders. Code: `app/services/message_personalization.py`,
`app/workers/outreach_tasks.py`. Tests:
`tests/test_personalization.py::TestRefusalIsNeverAnEmail`,
`tests/test_sequences.py::TestPersonalizationRefusal`.

## The defect

`render_message` asks the model for `{"subject", "body"}` and validated three
things: foreign links stripped, `body` non-empty, `body` under
`MAX_BODY_WORDS`. A step brief can demand a fact the lead data does not carry
-- an audit screenshot, a named competitor, a date, a ledger status. The model
then correctly declines, but `body` was its only channel, so the decline was
written there, passed all three checks, and was persisted by the
`session.commit()` that stores rendered content.

From that point it was an ordinary message row: it entered the human review
queue, rendered in the UI as copy, and was one approval away from a named
business. One such message was found in production on 2026-11-24, subject
`HOLD - do not send: <lead>`, body `Pre-send gate failed. This email can't go
out as briefed. Missing inputs: 1. No ledger row...`, sitting in
`awaiting_review` beside 15 real emails.

The model behaved correctly. The system had nowhere for it to say so.

## The rule

A message the model declined to write is **never** persisted as a body, and
**never** retried.

## How it holds

Two layers, because the first one does not bind today:

1. **The control -- a structured refusal channel.** `MESSAGE_SCHEMA` carries
   `deliverable: boolean` and `refusal_reason: string`, and rule (6) of the
   system prompt tells the model to decline that way, never in `body`, and
   never to invent the missing fact. `deliverable is False` raises
   `PersonalizationRefused(reason)` before `body` is treated as copy at all.
   `deliverable` is **not** a required property, in the schema or in the
   code. Requiring it in the schema breaks the harness invariant that a
   schema must accept every answer the app accepts
   (`tests/test_ai_evals.py::_assert_good_answers_fit_their_schema`, which
   caught exactly this); requiring it in the code would refuse every message
   the production model writes, because that model ignores the schema. An
   absent `deliverable` therefore means "the model did not use the channel",
   and falls through to layer 2.
2. **The backstop -- operator-facing markers in the prose.** On
   `claude-sonnet-4-6`, the production default, a schema is not enforced:
   `STRUCTURED_OUTPUT_MODELS` in `app/services/anthropic_client.py` does not
   list it, and that module's own comment says "a schema changes nothing and
   the caller's own parsing and guards stay the only contract". So a model
   that omits `deliverable` and writes the decline anyway is the LIVE case,
   not the edge case, and `_refusal_marker` is what actually holds until the
   default model changes. It matches phrases that belong to operator-facing
   meta-output and not to outreach addressed to a prospect (`pre-send gate`,
   `missing inputs`, `as briefed`, `won't invent`, `do not send`, ...).

`PersonalizationRefused` subclasses `ValueError`, so every existing
`except ValueError` on the render path keeps its behaviour.

## Why it is never retried

`send_message_impl` branches on `PersonalizationRefused` exactly where it
already branches on `ForbiddenPhraseBlocked`: `message.status = FAILED`,
the reason onto `message.error`, a `blocked_personalization_refused` audit
row, and the sentinel returned. Falling through instead would reach
`message.status = SCHEDULED  # transient: retry later` and the task's
`self.retry(countdown=60)` -- and the same brief against the same missing
data declines identically, so each retry buys another model call and nothing
else. Nothing is transmitted and no body is stored, because `render_message`
raises before the commit that persists rendered content.

## Deliberately not done

- **The false-positive side is accepted, in one direction only.** A marker
  that fires on real copy costs one unsent email, surfaced on the message for
  its owner. A marker that misses mails an internal log to a named business.
  The guard fails closed, and both directions are pinned by a test
  (`test_ordinary_copy_still_sends`).
- **`_refusal_marker` cannot read intent.** A decline phrased entirely in
  plausible sales language passes it. The `deliverable` field is the fix for
  that, and it becomes real when the default model supports structured
  output; this is why the field ships now rather than later.
- **Nothing re-writes a refused message.** Supplying the missing fact, or
  changing the brief, is the owner's action. Inventing the fact is what the
  model was right to refuse.
