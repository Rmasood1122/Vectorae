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

## Open

- **No live hands.** Nothing implements `Hands` against the real connector;
  `RecordingHands` performs nothing.
- **No authorization store.** `Authorizations` is a frozenset passed in;
  nothing records or expires a grant.
- **No loop.** Nothing walks the published findings calling `repair`.
- **The two `auto` fixes have never run against anything real.**
