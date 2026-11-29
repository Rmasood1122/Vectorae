# Reschedule queued messages

`reschedule_messages` moves a strategy's queued, unsent mail to a new send time,
staggering the messages so the queue does not leave as one burst. It exists because
a cadence can be scheduled for the wrong day — Autopilot picks the slot, and until
now the only ways to change it were to delete the sequence (refused once anything
has sent) or to wait.

Shipped under GAP-OUT-08, which is also the record of how the first merge of it broke.

## Surface

Connector tool only (`app/mcp/tools/messages.py`). There is no REST route and no
web-app button; add one only when a user asks for it.

| Argument | Default | Meaning |
|---|---|---|
| `strategy_id` | required | the strategy whose queue moves |
| `new_scheduled_at` | now | ISO 8601; `Z` accepted. Unparseable is refused, not silently treated as now |
| `offset_seconds` | 300 | gap between consecutive messages |
| `sequence_id` | all | restrict the move to one cadence |

It is a **write** tool: `destructive_hint=True`, listed in `messages.WRITE_TOOLS`, and
that set is part of `all_write_tools` in `app/mcp/server.py`, which is what applies the
`leadpilot:write` scope challenge. A write tool missing from that union is callable with
a read-only token — that was the shipped state, and `test_the_scope_challenge_covers_this_module`
now asserts the union names this module.

## What it does and does not touch

Only rows with status `scheduled` and `sent_at IS NULL`. Mail already sent is never
rewritten: those rows are the record of what was mailed. Nothing is cancelled, nothing
is created, and no message body is re-rendered — bodies render at **send** time, so a
moved message is composed fresh when it goes out, under whatever guards are then in force
(`check_attachment`, `check_research`).

Messages are ordered `scheduled_at, id` before the stagger is applied, so the same call
twice produces the same arrangement and `first_scheduled_at` / `last_scheduled_at` in the
result describe the real spread.

## Reaching the strategy

A `Message` has `sequence_id` and `lead_id`. It has **no** `strategy_id` column. The
strategy is reached through the sequence:

```
select(Message)
  .join(Sequence, Sequence.id == Message.sequence_id)
  .where(Sequence.strategy_id == strategy_uuid, ...)
```

The first merged version filtered on `Message.strategy_id` directly, which does not
exist. Ownership is checked first and separately (`Strategy` joined to `Product` on
`Product.user_id == call.user.id`, R-C4), and another account's strategy reads as
not found and moves nothing — asserted in both directions, so rescheduling your own
strategy also cannot touch another tenant's queue.

## The thing to be careful about

**This causes sends.** Pulling a queue forward makes those messages due on the next
dispatch. `offset_seconds=0` is accepted and means "all at once", which is exactly the
thundering herd the 300-second default exists to avoid: 65 messages released together
from one sending domain is a deliverability event, and SPF/DKIM verification for the
production from-address is still unconfirmed (GAP-007). Prefer a stagger that spreads
the batch over the hours you actually want it sent in.

Moving a queue does not bypass any send-path check. Daily send approval, suppression,
consent, unsubscribe headers and the copy guards all still run at dispatch (R-L1), and
a strategy whose `campaign_state` is paused still sends nothing.

## Tests

`tests/mcp/test_reschedule_messages.py` — 12 cases: the stagger arithmetic, a zero
offset, sent mail left alone, both tenant-isolation directions, the `sequence_id`
filter, an empty queue, unparseable timestamps, the destructive annotation, and the
scope-challenge union.
