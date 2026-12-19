# The Fixer — ten repairs, each verified by something that did not make it

Package `fixer/`. It reads a finding the Doctor published and decides what,
if anything, may be done about it.

## Not ten general-purpose agents

A general-purpose agent with write access to a production outbound system
is how 644 people get the wrong email. The repeated lesson of this whole
session is that a plausible-looking change can be wrong in a way nobody
notices for days — a tool that moved a send queue took a read-scoped token;
a merge left a file that did not parse; a brief that forbade a claim was
broken by the very next render.

So: **ten registered fixes**, a closed set. A finding with no entry is
reported as it stands, never guessed at.

| Disposition | Count | Meaning |
|---|---|---|
| `auto` | 2 | arithmetic from a stated rule, or a hold that invents nothing |
| `needs_authorization` | 3 | correct, and it stops outreach, so a person records a decision |
| `escalate_only` | 5 | needs a fact no machine holds |

That distribution **is** the finding. Five of ten cannot be automated at
all: a person's real name, which cadence is canonical, what a budget should
be, and the two that would mean writing prospect-facing copy.

Each fix states *why* it has its disposition, in its own source, and a test
requires that sentence to be a real one.

## The verifier is the design

"The agent says it fixed it" is not evidence. A fix is confirmed only when
the **original check** is re-run against a **fresh read** and the finding's
fingerprint is absent. `_reverify` calls `domain.run`; a test asserts it
never reads anything the fixer reported.

Three outcomes, one success:

| Verdict | What happens |
|---|---|
| the finding is gone | `fixed` |
| the finding is still there | `not_fixed`, and the change is **reversed** |
| the check could not run | `unverifiable`, and the change is **left in place** |

That last row is deliberate and was sabotaged to prove it: reversing on a
failed read can undo something that did work. An unverifiable change is a
report for a person, not a second guess.

A half-applied plan is undone. If step 2 fails, step 1 is reversed and the
outcome names the failure — a half-applied plan is worse than an unapplied
one.

## Nothing writes by default

`NoHands` is the default and raises on every call, so a Fixer with no hands
attached can plan, escalate and report, and change nothing.

Writes are enumerated, and the **refusals carry reasons**, because a list
without reasons is a list somebody edits:

- `approve_message`, `bulk_approve_messages`, `resume_campaign` — **a Fixer
  must never send.**
- `update_step_brief` — writing a brief is writing the prospect's email, and
  a brief rule is advisory anyway.
- `reschedule_messages` — rewrites `scheduled_at` on every pending message,
  and has no reversal.
- `update_icp` — replaces the ICP; reading it destroys the thing audited.
- `delete_smtp_account` — erases the password irreversibly.
- `rescore_leads` — one model call per lead; spend is the owner's decision.

A write nobody has reasoned about is refused. **A fix with any irreversible
step is refused outright**, whatever it looks like.

## The worked example

The owner's own: a spam phrase in a queued body.

1. The Doctor's `copy` domain finds `spam_phrase_in_queued_body`. Its word
   lists are a **copy** of Vectorae's `_SPAM_BLOCK` / `_SPAM_WARN`, because
   this service is deployed separately and cannot import from `app/` — and
   a test asserts the two stay identical, so the copy cannot drift into
   reporting a phrase the product allows.
2. The Fixer **pauses the sequence**. It does not rewrite the body: the
   hold leaves the mail queued, which is what makes it reversible, and
   writing copy is refused at the hands rather than merely avoided.
3. The verifier re-reads and confirms the message is no longer pending. If
   it still is, the pause is undone.

The same phrase in a **brief** is a different finding with a different
disposition: `escalate_only`. A re-render on the same brief repeats the
phrase, and rewriting the brief is writing copy.

A *warned* phrase alone never holds a message — the send path refuses only
blocked phrases, and holding for a warning would be stricter than the
product itself.

## Found while building it

A fix whose plan could not be **built** raised, so a fix called without the
context it needs crashed the Fixer mid-sweep and left every other finding
unattempted. A plan that cannot be built is now an outcome, not an
exception.

## Authorizations: per finding, single use, expiring

A grant names the **fix and the exact finding**, is spent when used, and
dies on its own within `MAX_GRANT_SECONDS` (8 hours — hours, not days).

The shape matters more than the storage, and the requirement changed during
the build (R-G2, M-62). The first version granted per *fix type*, which is a
standing permission: authorize pausing one overlapping cadence and you have
authorized pausing every cadence the Doctor ever reports. This product
already shipped one standing permission by accident —
`set_auto_run_schedule` silently creates a 30-day send pre-authorization as
an undocumented side effect, so one call turns a quiet account into a month
of unattended mail. A blanket per-fix grant is that mistake in miniature.

One **live** grant per (fix, finding) is enforced by a partial unique index,
so a double-click cannot buy two attempts. A grant is spent **before** the
change: if the apply then crashes, the person re-grants rather than the
Fixer getting a free second attempt on a grant nobody renewed. A grant
nobody is named on is refused.

## The loop

`fixer/loop.py` walks one trusted sweep's published findings. Four things a
loop like this gets wrong, each pinned:

- **It acts on an untrusted sweep.** If the Doctor could not stand behind
  its own findings, the loop does nothing and says why.
- **It re-attempts for ever**, so one unfixable defect becomes an infinite
  spend. Every attempt is recorded in `auditor_fix_attempts`, and a finding
  attempted before is skipped until a person calls `clear_attempts`.
- **It forgets across a restart.** The record is in the database, so a
  restart does not re-attempt everything.
- **It makes unbounded writes.** `MAX_WRITES_PER_PASS` is 10 — small, because
  a Fixer that can make a hundred changes in one pass is a Fixer whose first
  bad decision is made a hundred times.

### The hole the cap test found

The cap was checked **between** findings — so one finding whose plan held 30
steps made 60 writes inside a budget of 5. A single finding could make
unbounded changes. The plan is now bounded too, and a plan larger than the
remaining budget is **refused whole, not truncated**: applying half a repair
leaves a state nobody designed.

## A plan is built from a fresh read

A plan reads the **current** state through its domain's own view, never the
finding's snapshot. Two defects forced this, both found by running the CLI
end to end rather than by reading the code:

1. **`lower_cap_to_warmup_ramp` could never once have run.** It read
   `ctx["warmup_daily_cap"]` and `ctx["mailboxes"]`, which nothing supplied
   — `loop.run` passes one context to every fix, and a finding carries
   measurements and evidence but never rows (`auditor/record.py` restricts
   what a check may write). Every attempt returned `REFUSED` with a
   `KeyError`. One of the two fixes permitted to act by itself was dead.
2. **A snapshot plan acts on stale state.** Between the sweep and the
   repair a person may have put it right by hand; the plan would rewrite
   their value and the undo would restore the one they deliberately
   changed.

The **ramp and the predicate both come from the check** —
`sending.mailboxes_above_ramp` and `sending.WARMUP_DAILY_CAP`, bound by
name in `fixer/catalogue.py`, not copied. A second literal would drift and
the fix would "succeed" while leaving the finding open for ever. That
binding is asserted by reading the catalogue's **source** through
`tokenize`: the first version of the test asserted
`cat.WARMUP_RAMP is sending.WARMUP_DAILY_CAP`, which **cannot fail** —
CPython interns small integers, so a hard-coded `20` is the same object.
Sabotage caught it; review did not.

## "Nothing to change" is not a repair

A fresh read means a plan can legitimately come back **empty**. That is now
its own outcome, `NOTHING_TO_DO`, and never `FIXED`.

Found by running the loop with **no hands attached** against a world that
was already correct: the plan found nothing to change, wrote nothing — so
`NoHands` never raised — and the verification then passed because the
defect really was gone. The Fixer reported `FIXED`. It had done nothing at
all. That is the exact shape this package exists to catch: a success report
with no action behind it. Left alone, the Fixer would take credit for
repairs a person made by hand, and the record could not tell them apart.

The same defect burned authorizations. A single-use grant was spent
**before** planning, so a finding somebody had already fixed consumed the
grant and changed nothing — and the person had to grant again for an action
that was never needed. The grant is now checked before planning and
**spent after the plan is known non-empty, still before the first write**:
the original reason for spending early stands and is kept — a crash during
the *apply* must not hand the Fixer a free second attempt.

## The live hands

`ConnectorHands` holds **no credential**. `caller` is a function the
operator supplies that performs one connector write; the class only decides
*which* writes may be attempted, and still obeys `PERMITTED_WRITES`. A
missing caller **raises** — no caller means no credential means no write,
and a silent success there would be the worst failure in the package.

## Open

- **No caller is wired.** `ConnectorHands` needs a write-scoped token from
  the owner, which R-S2 forbids an agent creating.
- **The two `auto` fixes have never run against anything real.** One of
  them could not have run at all until this change, and the other has
  still never reached a live write.
- **A plan's fresh read and its write are not one transaction.** A mailbox
  can change between the two, and the verifier is what catches it — not a
  lock. Production is Neon's pooled endpoint, where a session-level
  advisory lock is unsafe (M-99), and this service holds no database
  connection at all.
- **No scheduler.** Nothing calls the loop on a timer.
- **No UI for granting.** `grant()` is a method; no screen calls it.
