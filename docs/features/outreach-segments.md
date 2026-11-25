# Small, tight segments, and a cap on contacts per employer

**Service** `app/services/outreach_segment.py` · **Call site**
`app/services/autopilot.py` (`advance`, immediately before `assign`) ·
**Settings** `outreach_segment_max_recipients` (50),
`outreach_max_contacts_per_company` (3) · **Tests**
`tests/test_outreach_segment.py` · **Rules** R-C1, R-C9

## The behaviour that was there

`autopilot.advance` built the eligible pool, filtered out the unreachable, and
handed **the whole thing** to `assign()`, which handed it to
`sequence_engine.enroll_leads`. There was no cap of any kind, at either level:

* a strategy that sourced a thousand verified leads launched a
  thousand-recipient first touch in one sweep, every message from one domain;
* and if the lead source happened to hold eleven people at one employer, all
  eleven were mailed.

Neither is visible from the code that caused it — the pool is just a list — and
neither had a setting an operator could reach.

## What changed

One pure module decides who goes out **now**. `advance` calls it in one place:

```python
segment = outreach_segment.select_for(db, leads)
...
groups = assign(db, segment, ready)
```

`leads` deliberately stays whole above that line, because the per-channel
readiness diagnostics ask about the *pool* ("has any lead opted in to
WhatsApp?"); answering those from a paced segment would make a channel report
itself unconfigured.

### It never drops a lead

This is the property worth checking first, because getting it wrong would be a
worse bug than the one being fixed. A held-back lead is **not** marked
unreachable and **not** recorded anywhere as handled. `autopilot.pool()`
already excludes leads that have an enrollment, so the leads this sweep passed
over are exactly the pool the next sweep sees. 120 eligible leads at the
default cap reach everyone in three sweeps, which
`test_every_lead_is_reached_within_a_predictable_number_of_sweeps` asserts by
running the loop.

So the cap **paces** a launch. It does not shrink one.

### Two caps, applied in that order

1. **Per employer** (`outreach_max_contacts_per_company`, default 3). Two
   leads share an employer when `guardrails.normalize_company` gives them the
   same value, so `Acme Fire Ltd`, `ACME FIRE` and `Acme Fire, Ltd.` are one
   company. A lead with **no** company on file is its own group: treating
   every blank as one employer would cap all of them together and starve the
   segment of exactly the dataset leads that have no company name.
2. **Per sweep** (`outreach_segment_max_recipients`, default 50).

### Ranking decides who, arrival order decides who first

Within a company, and then across the segment, leads are ranked
`fpta_overall`, then `ai_booking_likelihood`, then the order the caller gave
(which `pool()` sets to `created_at, id`). An unscored lead sorts **last**
rather than as zero — the rule those columns already document — so a lead
sourced before scoring existed is not buried by a lead that scored 1.

The **output** is then emitted in the caller's order, not the ranked order.
Ranking answers "who is in the segment"; arrival order answers "who is reached
first". Sorting the output by score would let one high-scoring company's
contacts sit at the front of every segment, and the oldest leads would never
move.

Inherited limitation, stated rather than papered over: M-53 —
`lead_scoring.seniority` gives an **unknown** title 0.4 and a known junior one
0.3, so a high Fit on a titleless lead is not evidence of seniority. The
ranking inherits that and does not try to correct it here (R-C1).

## Why 50 and 3

The defaults are the contract (`system_settings`' own words), so they are
pinned by a test. They are set where they are because the failure they prevent
is the *default* one — no cap at all — not because either number is optimal:

* **50.** Reply rate falls as list size rises; a near-identical message sent to
  everyone cannot be specific to anyone. A large simultaneous first touch from
  a young domain is also what mailbox providers score as bulk.
* **3.** Reaching two or three deliberately chosen people at an employer is the
  multi-contact play. Mailing eleven is read as a vendor blast by the first
  colleague who forwards it, and burns that account for the other ten.

Both are operator-settable in `/admin/settings` with no deploy.

## 0 means no cap, and -1 could not have

`UNCAPPED = 0`, not `-1`, for a reason found by executing it rather than
reading it: `system_settings._coerce` **refuses a negative integer** for an int
setting, so `-1` could never have been stored through the admin UI or the API
and would have been a sentinel only the source code could see.
`test_the_sentinel_is_a_value_the_settings_table_accepts` pins that, asserting
the `SettingTypeError`. 0 is also what every other numeric setting in that file
already means by "off".

Nothing is lost: "enrol nobody" is not this module's job. The per-strategy stop
is `Strategy.campaign_state` (M-39), and the per-lead stop is a status move to
`dropped`.

## A junk row must not widen a send

`_limit` falls back to the **default**, never to "unlimited", for a value the
table should never have held — a boolean (bool is a subclass of int in Python,
so `True` would otherwise read as a cap of 1 and `False` as *no cap*), a
negative, or a string. Each case is executed in `TestBadConfiguration`, which
writes the bad row through the ORM because `set()` itself refuses all three.

## What this does not do

* It does not pick **which** people at a company to contact by role — it ranks
  by the scores already on the lead. Choosing "one champion, one economic
  buyer" needs role data the dataset path largely does not carry (M-55,
  GAP-LV-03).
* It does not stagger sends **within** a segment. Send-time placement is
  `app/services/send_time.py` and is unchanged.
* It does not record the held-back count on `AutopilotLaunch`. That would need
  a new column and a migration (R-C5) for a number the `autopilot: strategy=…
  segment={…}` log line already answers; `outreach_segment.explain()` returns
  it for a UI that wants it later.
