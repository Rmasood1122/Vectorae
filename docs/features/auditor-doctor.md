# The Doctor — an external, read-only audit service

Package `auditor/`. A **separate service** from Vectorae, to be deployed on
its own hostname (`doctor.<domain>`), reading Vectorae and writing nothing
to it.

## Why it is not called `doctor`

Vectorae **already ships** `app/services/doctor.py` (871 lines),
`doctor_fixes.py`, `POST /doctor/fix`, a beat entry `doctor-sweep`, a CLI,
`/doctor` and `/admin/doctor`, and a setting `doctor_autofix_enabled` whose
default is **on**. That one **writes** — it restarts research pipelines and
marks stuck pipelines failed. It is read-only where it reports and already
exposed as the read-only connector tool `get_pipeline_health_report`, with
26 finding codes.

Two things called Doctor, one of which writes, is how a future reader wires
a suggestion into an action by accident. So this package is `auditor`, it
imports nothing from `doctor_fixes`, and it reuses neither `doctor_actions`
nor the `/doctor` routes nor `doctor_*` settings — asserted by a test.

## What shipped in this change

| Module | What it is |
|---|---|
| `auditor/record.py` | the finding record, and the one place a severity is decided |
| `auditor/sweep.py` | identity across sweeps, self-resolution, the publish cap |
| `auditor/readonly.py` | the enumerated allowlist and denylist |
| `auditor/statement.py` | statement completion and verification |
| `auditor/supervisors.py` | the three supervisors |

135 tests, every one red before its module existed.

## A check may not promote its own finding

An `Observation` is what a check produces: what it saw, and what a person
could do. The fields that decide whether anyone ever sees it — `severity`,
`status`, `fingerprint`, the timestamps — belong to the sweep. A check
author, or a model writing a check, must not be able to promote its own
finding. `app/services/doctor.py` accepts a `severity` argument and then
recomputes it from a frozen set; this keeps the recomputation and drops the
argument.

`severity` is a published table over three measured values:
`money_at_risk_cents`, `recipients_affected`, `legal_exposure`. The third is
**declared per check at authorship** from a closed list, never inferred per
finding — the one input a model may not touch. Unmeasurable money is `None`,
which is **not zero**: it may leave the label to the other two inputs and
never lift it, and a test proves that for every combination.

## Identity, and why nobody types a finding id

```
fingerprint = sha256(check_id · scope · scope_id · subject_key)
```

Deliberately excluded: the measured values. A mailbox with no display name
yesterday and still none today is the same finding with a new `last_seen`.

M-84 is why this is derived and not typed: two branches both claimed the
next `MEMORY.md` id, git merged them cleanly "because nothing asserts id
uniqueness", and `master` carried M-70, M-71 and M-72 **twice** — with two
entries saying "review of M-70's change" resolving to two different facts.
The same failure is live in the gap register now, which carries two
unrelated `GAP-OUT-25` rows. In production a partial unique index
arbitrates, the shape `uq_messages_live_first_touch` uses (GAP-OUT-21).

## A crashed check closes NOTHING

This is the property the service's trustworthiness rests on. Each sweep
records, per check, whether it `ran`, `errored` or was `skipped`. A
fingerprint that stops being emitted resolves itself after
`RESOLVE_AFTER_SWEEPS` (2, so one flaky read does not close a real defect)
— **but only if its check reported that it ran**. Without that record, a
check that crashes silently resolves every finding it owns and the auditor
reports a clean bill of health for a broken product.

Sabotaged: deleting the guard turns `test_a_crashed_check_closes_NOTHING`
red and nothing else.

## Four barriers, not one

M-89: `reschedule_messages`, a tool that moves a send queue, was callable
with a **read-scoped** token, because the write-tool union in
`app/mcp/server.py` is hand-written per module and that module was missing
from it. GAP-OUT-16 found a second module missing from the same union. In
this repository a property resting on one mechanism is one PR from being
untrue.

1. a credential the **server** refuses writes to — the only barrier that
   does not depend on this code;
2. `auditor/readonly.py`: 23 allowed names, 38 denied with a reason each,
   and **a name on neither list is refused** — a tool added to Vectorae
   tomorrow is unknown to this file, and unknown must not mean allowed;
3. no executable suggestion — a fix is `str`, never an id dispatched;
4. a `tokenize` scan of every module for a write verb, read as **code** so a
   comment that names what it forbids does not trip it (M-86).

The second sabotage found a real gap: the first version of the allowlist
test used `run_outbound`, which is on the *denylist*, so deleting the
allowlist branch entirely left all 74 tests green. Caught by sabotage, not
by review.

### Three traps that look harmless

- **`test_smtp_account`** sends nothing and must never be called: it opens a
  live SMTP connection and **authenticates**. Repeated failed logins are
  what retires a mailbox (M-71) and what providers count toward abuse.
- **`set_auto_run_schedule`** besides arming a daily unattended run,
  silently creates a **30-day send pre-authorization** as a side effect its
  own description does not mention, swallowing the failure. One call turns a
  quiet account into a month of unattended mail.
- **`update_icp`** is the only connector route to a strategy's ICP criteria,
  and it **replaces** them — reading the ICP through it destroys the thing
  being audited.

And `list_workplaces` is annotated read-only while
`workspaces.memberships → personal_workspace` **creates and commits** a
Workspace row on first use. Allowed, because the workspace tools need its
id, but declared in `WRITES_ON_FIRST_USE` and refusable with `strict=True`.

`recover_leads` and `apply_pipeline_health_fix` default to `dry_run=True`
and are denied anyway: a read-only service must not rest on an argument
default.

## Statement completion

"200 mails sent with no reply" is not a finding — it is missing a window, a
scope and a comparison, and both numbers are unverified. The engine fills
six slots, re-derives every number with a derivation sharing no source with
the first, and returns `insufficient_evidence` rather than a finding when
they disagree or the window holds no mail. A refusal names the rule and both
numbers.

**"Mails sent" is transmitted mail** — `sent`, `bounced` and
`rejected_downstream`. A bounced message *was* transmitted; counting `sent`
alone undercounts the owner's number by exactly the bounces, which is the
first place a naive implementation gets it wrong.

### The distinction the whole thing is for

Zero replies supports exactly one of two statements:

- **"nobody replied"** — assertable only when every mailbox that carried the
  window's sends was being **read** for replies across it;
- **"we cannot see replies"** — the honest answer otherwise, and on an
  account whose mailboxes are custom SMTP, mail sent before reply reading
  existed produces an empty inbox trace **by construction**.

A mixed pool is `partial` and the statement carries how many sends left a
mailbox nothing was reading. Even `observed` carries a permanent floor,
stated rather than inferred: a reply answered from the owner's own phone, or
to a mailbox never read, leaves no row anywhere.

`count(inbound_replies) > count(REPLIED outcomes)` is **normal**, not a
disagreement: `_route_inbound` stores an inbound row for every message and
then returns before writing a `REPLIED` outcome for an auto-responder, an
out-of-office, an unsubscribe or a bounce.

`spam_placement` and `delivery` are reported as **unmeasured**, never as
causes. GAP-OUT-22 is why: 102 messages read `sent` with `0 failed` while
Exchange had refused every one.

## Noise control

`REPORT_CAP` is 7 discretionary findings per sweep. Everything is
**recorded**; the cap governs only what costs attention. Anything with
declared legal exposure, and anything `critical`, is published regardless —
a sweep that says "4 legal findings and nothing else today" is a better
report than "7 of 130". Ranking is total and stable: two sweeps over
identical state publish an identical list, and a finding capped out for
weeks climbs on `first_seen`.

`first_seen` is the **sweep number**, not a per-insert counter. The first
version used a counter and the ranking was unstable, because arbitrary
within-sweep insertion order leaked into the published order.

## The three supervisors

1. **liveness** — an agent that did not run has *not* found nothing. A
   silent or crashed agent blocks the **whole** sweep, not only its own
   findings.
2. **evidence** — every claim rests on something observed. A claim whose
   only support is a doc is **rejected**: a doc is a rollup of what somebody
   believed when they wrote it, and this repository's own docs carry
   sections it marks as known-stale. A doc may corroborate and may never be
   the only support. Evidence carrying anything shaped like a recipient
   address is rejected (R-S5).
3. **the gate** — pass, or send named work back to be redone.

## The blind boundary between agents

The owner's requirement is that the agents "cannot see other's work and have
only access for those which is related to their work". That is enforced,
not documented: each domain declares `READS`, and `collect.view_for` gives
it a view that refuses every other tool, at build time and again on each
call. Declaring a tool does not widen the read-only boundary -- every
declared name goes through `readonly.guard` too. Each view keeps its own
call log, so one agent cannot see what another asked.

Two reading rules that are cheap to get wrong:

* **a failed read raises.** An absent answer must never read as "nothing is
  wrong"; it is recorded as errored, and an errored check closes nothing.
* **a page is not a list.** `collect.whole` refuses a page that reports
  `has_more`, or whose `total` disagrees with its items. M-97: the Pipeline
  page called its list endpoint with no params, got the default 50, treated
  it as the whole thing, and three screens then reported the same account's
  counts differently with nothing signalling that any was incomplete.

## A check that ran and found nothing must count as having run

`CHECKS` on each domain is the set of ids it *can* emit. The runner uses
that, not the ids it *did* emit. The first version of the runner used the
emitted ids, so a fixed defect never resolved -- the sweep could not tell
"this check ran and found nothing" from "this check did not run". A domain
that emits an id absent from `CHECKS` fails the sweep, naming it, rather
than publishing a finding that could never close.

## The seven agents

| Domain | Reads | Checks |
|---|---|---|
| `sending` | mailboxes, messages, approval | 7 |
| `leads` | leads, strategies | 3 |
| `cadence` | sequences, strategies | 4 |
| `copy` | sequences, review queue | 3 |
| `limits` | strategies | 3 |
| `platform` | the in-product health report | 3 |
| `identity` | workspaces | 2 |

25 checks. A contract test holds all seven to the same rules — each
declares `DOMAIN`, `READS` and `CHECKS`; every declared read is allowlisted;
every `check_id` in its source is declared (read via `tokenize`, so a
comment naming an id does not count); a read that does not answer raises;
and each is refused every tool outside its own boundary. One test over
seven beats seven near-identical suites: what it catches is the *eighth*
domain, which a later session will add.

`platform` deliberately does almost nothing of its own. Vectorae's existing
health report is read-only, composed server-side, and carries 26 finding
codes; re-deriving any of it would give the owner two Doctors disagreeing
about the same strategy. So it **forwards** those findings and adds the one
thing the report cannot say about itself — that `checks_failed` is
non-empty, and the rest must therefore not be read as complete.

`copy` cannot read the mailbox pool at all, so it structurally cannot claim
a signature contradicts a mailbox. That join is `sending`'s. It does report
that a brief **commands** a sign-off, and says in the same breath that a
brief rule is advisory and is not the fix.

## A check that knows its reach must report it

The first full seven-agent sweep rendered **5 of 6 findings as
`record_only`** — not because they were minor, but because checks that knew
how many people a defect reached left `recipients_affected` at its default
of 0 and so graded themselves down. A wall of `record_only` is the failure
mode the publish cap exists to prevent, inverted. Fixed, and pinned: a
draft sequence that has sent reports its 142 enrolments; overlapping
cadences report the people in more than one; a brief or a warm-up cap
reports `ALL_FUTURE`, which ranks above any finite count.

## Domain 1 of 7: sending

`auditor/domains/sending.py` -- what left, from which mailbox, under whose
approval. Blind to leads, cadence, copy, spend, jobs and identity. Seven
checks: `no_active_mailbox`, `mailbox_display_name_missing`,
`mailbox_cap_above_warmup`, `sender_pool_at_cap`, `messages_stuck_sending`,
`send_approval_diverged`, `queued_on_unapproved_channel`.

Its fixtures are this account's measured shape (nine mailboxes, eight
active, every display name null or empty, both strategies paused) with
synthetic addresses (R-S5).

Two things found while writing it:

* **`is None` is not "has no name".** Two of the nine display names are
  `null` and the rest are `""`. A check testing only `is None` reports 2 of
  9 and reads as minor. Sabotaged -- and the sabotage initially passed,
  because the test asserted `"3" in statement`, which matched the "of 3".
  That is GAP-OUT-24's shape: an assertion that cannot fail. Anchored to
  `startswith("3 of 3 active")` and re-sabotaged red.
* **Read the field, never the sentence.** `get_send_approval_state`'s own
  summary line reads `queued_counts`, a key the service never returns -- it
  writes `queued` -- so the summary always prints `Queued: {}`. A model
  reading only the summary sees nothing queued while mail sits waiting.

## Not done, and what it needs from a person

- **No production read.** R-S2 forbids an agent connecting to the production
  database. The service needs a read-only Neon role and a read-scoped
  connector token, both created by the owner.
- **No deployment.** `doctor.<domain>` is a Render service and a DNS record;
  R-S2 forbids an agent creating either.
- **No live collector.** `FixtureCollector` is offline-only, so no sweep
  has ever run against real data. The connector and database collectors
  need the credentials below.
- **No scheduler and no 24/7.** A sweep runs when something calls
  `run.sweep`. Nothing calls it yet.
- ~~No persistence.~~ **Done**: `auditor/persist.py`, its own three tables
  and its own `MetaData`, never joining Vectorae's migration chain. The
  duplicate is refused by a partial unique index over the open statuses, and
  a test **drops the index** and asserts the refusal stops working, so the
  guarantee cannot quietly become application code in a database's clothes.
  The whole behavioural suite that proves the in-memory store is re-run
  against the database one, so the two cannot drift — sabotaging the
  crashed-check guard in `persist.py` turns the shared suite's `[sql]` arm
  red. The store also refuses to persist anything shaped like a recipient
  address (R-S5), which is a second place that would otherwise be easy to
  get wrong.
- **No model reasoning.** Every check is deterministic. That is what fits
  the budget, and it is also why the statement engine can be trusted; but
  nothing here reads a situation it was not told to look for.
- **The budget shapes the design, not the other way round.** At $20/month,
  continuous model reasoning by seven agents is roughly 14x the cap on the
  cheapest model. What fits: deterministic collectors at $0 with a model
  called only when a fact changes.
- **Three families it structurally cannot see**: a correct backend with no
  caller (the largest defect family in this repository — it needs a caller
  graph over code, not data); the repository and its release gate; and
  everything outside the database — published text, hosting state,
  provider-side account state, and legal judgement.

## Running it

```bash
python3 -m auditor --demo sweep        # one sweep against a synthetic world
python3 -m auditor --demo fix          # and what a Fixer would do about it
python3 -m auditor --db sqlite:///doctor.db sweep   # persisted
```

`--demo` uses `auditor/demo.py`: every address synthetic (R-S5), but the
**shape** of this deployment on 2026-12-18 -- nine mailboxes, eight active,
every display name null or empty. A demo of a clean account proves the
sweep runs and teaches nothing, so `tests/test_auditor_cli.py` asserts the
demo world still holds defects, and that the display-name defect is among
them.

**No flag can attach hands.** The CLI constructs `NoHands` and nothing
else, asserted by reading its source: an operator who wants the Fixer to
act wires `ConnectorHands` in their own code. A `--write` flag is how an
unattended run acquires hands by accident.

A sweep can also be driven from code:

```python
from auditor import collect, run
from auditor.domains import ALL

report = run.sweep(collect.FixtureCollector(world), domains=list(ALL),
                   now="2026-12-19T12:00:00+00:00")
print(run.render(report))
```

`ConnectorCollector` is the live reader and takes a `caller` the operator
supplies; **with no caller it raises** rather than returning an empty
answer, because an empty answer reads as "nothing is wrong".

## Found in its own code, by running it

- **`auditor/statement.py` had zero callers.** The statement engine — the
  part that answers "200 mails sent and no replies" by completing and
  verifying the claim — was written, tested, and reached by nothing. The
  exact "working mechanism with no control in front of it" family this
  service exists to find, in the service itself. Now wired into `sending`
  as `reply_silence_cannot_be_explained`.
- **`FixtureCollector(world)` silently dropped the world.** `Collector`
  declares `calls` first, so a dataclass-generated `__init__` bound the
  first positional argument to the call log and left `data` empty; every
  read then failed as "no fixture for ...", which reads like a missing
  fixture, not a mis-built collector. The same shape had already bitten
  `SqlStore`. Both now have one explicit `__init__`.
- **`fixer/hands.py` carried a dead write table.** `REVERSIBLE_WRITES` had
  no consumers. Removed, with a test asserting every entry in
  `PERMITTED_WRITES` is reachable from some fix's plan -- a permitted write
  no fix can make is a widened surface with no purpose.
