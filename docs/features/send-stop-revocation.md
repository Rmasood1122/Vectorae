# Revoking a send approval so the stop survives the day boundary

**Service** `app/services/send_approval_pre_auth.py` (`revoke_standing_approvals`,
`cancel`, `latest_decision`, `run_scheduled_approvals`) · **Call sites**
`app/api/send_approval.py` (`delete_pre_authorize`), `app/mcp/tools/pre_auth.py`
(`cancel_pre_auth`), `app/services/daily_send_approval.py` (`decline`),
`app/workers/approval_tasks.py` (`run_pre_auth_approvals`) · **Tests**
`tests/test_send_approval_pre_auth.py`
(`TestCancelRevokesTheApprovalsItMinted`, `TestADeclineSurvivesTheNextBeatRun`) ·
**Gap** GAP-LV-09 · **Rules** R-L1, R-L6, R-G1, R-G2

## The hole

`cancel()` deleted the `SendApprovalPreAuth` row and nothing else. But the
07:30 UTC beat (`run_scheduled_approvals`) had already been MINTING
`DailySendApproval` rows through `daily_send_approval.approve()`, and under
monthly approval mode (`monthly_send_approval_mode`) `approve()` sets
`valid_until = now + 30 days`. `effective_decision` returns the most recently
DECIDED row whose stored `valid_until` is still ahead — so the long-dated
APPROVED row stayed the decision in force after the pre-auth was deleted.

Observed in production: `cancel_pre_auth` returned success, `get_pre_auth`
read `active: false`, and the next day `get_send_approval_state` still read
**approved on all four channels** from a `decided_at` of 2026-11-12 valid to
2026-12-12.

`decline` did not rescue it either. A decline is valid until the end of
**today**, so it wins today on `decided_at DESC`, expires at local midnight,
and the morning after, the old long-dated approval is once again the most
recent row still in force. That is the heart of it: **the stop has to survive
a day boundary.**

Replayed against the code before this change (one test, two assertions):

```
dsa.effective_decision(... day 1, after cancel ...)  -> APPROVED row, not None
outreach_tasks.send_message_impl(..., now=day 2)     -> "sent"
```

A message the owner had revoked approval for was **sent**, through the real
gate, a day later.

## What changed

1. **`revoke_standing_approvals(db, user_id, *, reason, now)`** cuts every
   still-in-force APPROVED `DailySendApproval` row for that account back to
   `now`. It only ever moves the stored instant BACKWARDS, and never derives
   it from a timezone, so `effective_decision`'s documented property — "never
   re-derived from the current timezone, so a timezone change cannot stretch a
   decision" — is untouched. `status` and `decided_at` are left alone: what
   the owner decided stays on record, and the revocation is its own
   `compliance_audit_log` row (`decision = "send_approval_revoked"`, with the
   reason, the instant, the count and the local dates affected).
2. **`cancel()` revokes before it deletes**, and revokes even when no pre-auth
   row is left — a pre-auth can expire on its own while a 30-day approval it
   minted is still in force. It stays idempotent and still returns whether a
   pre-auth existed. It now takes an optional `now` so a caller (and a test)
   can pin the revocation instant.
3. **`decline()` revokes first too** (one call, `reason =
   "declined_by_owner"`). Without it a decline on a later day is overruled by
   an earlier long-dated approval the morning after. This is the only line
   added to `daily_send_approval.py`; the gate's selection logic is unchanged
   and the three sealed suites that pin its semantics pass untouched.
4. **The beat does not overrule a decline.** `run_scheduled_approvals` skips
   an account whose latest decision since it pre-authorized is a DECLINE, and
   counts it in a new `declined` key of its result dict. Otherwise a decline at
   18:00 was silently re-approved at 07:30 the next morning and nothing told
   the owner.

## The rules, exactly

- After `cancel`, **nothing is approved on any later day** until a person
  approves again (or pre-authorizes again). Proven across two day boundaries.
- A **decline suspends the pre-auth**: the row survives but the beat leaves it
  alone. The owner's own later approval is a newer decision than the decline,
  so the beat resumes after it. A *new* pre-auth also resumes it — the anchor
  is the pre-auth's `created_at`, which `create_or_replace` now writes from the
  caller's clock rather than leaving to the database default (M-69), so a
  decline made BEFORE the authorization does not block it.
- A `SendApprovalPreAuth` row with no `created_at` at all fails closed: every
  decline counts.
- Nothing here lets a send proceed: no send path, no gate and no error class
  changed (R-L1, R-L6). Revoking only ever REMOVES an approval, and the send
  path then defers the message exactly as it does on an unapproved day —
  still `SCHEDULED`, never failed, never dropped.

## Known limitation (reported, not fixed)

On the day of a revocation, today's `DailySendApproval` row still reads
`approved` (with `valid_until` cut back), and `notify_if_needed` only notifies
while the row is `PENDING`. So the owner is not re-notified that today's
sending is waiting again until the next local day's row is created. Nothing
sends meanwhile — this is a notification gap, not a send gap.

## The second mouth: an unrelated act must not re-arm sending

Revoking is only half a stop. The other half is that nothing re-authorizes
sending behind the owner's back, and one thing did.

`set_auto_run_schedule` — the connector tool that puts a strategy's pipeline on
a daily clock — called `send_approval_pre_auth.create_or_replace(days=30)` as a
silent side effect, swallowing `PreAuthError`. Two consequences, neither in the
tool's description nor in the summary it returned, and neither shared by the
REST route `PUT /strategies/{id}/auto-run`, which never did it (M-93's shape):

1. A **cancelled pre-authorization came back** from an act that asked only for
   a clock, so `cancel()`'s revocation was reversed by scheduling a run.
2. `create_or_replace` **deletes the old row and inserts a new one**, so the
   fresh `created_at` moved the anchor `_declined_since_authorizing` measures
   declines from. An earlier DECLINE stopped counting and the next morning's
   beat approved again — the exact failure this document exists to close,
   reached by a different door.

Proven by execution before the fix, in
`tests/mcp/test_auto_run_schedule_tools.py::TestSchedulingDoesNotAuthoriseSending`:
with the pre-auth feature gate ON (as it is on this deployment), a cancel
followed by one `set_auto_run_schedule` call left an active pre-auth again.
While the gate is OFF the side effect was invisible, because `create_or_replace`
raised and the `except PreAuthError: pass` discarded it — so the defect could
only ever be seen on a deployment where pre-authorization is actually in use.

The tool now takes **no send authority of its own**. It reads whether one is in
force and reports it as `send_pre_authorized`, and its summary says in words
that the schedule grants no authority to send, so an unattended schedule cannot
look armed when it is not. Authorizing a send stays a decision a person makes,
through `create_pre_auth`/`POST /send-approval/pre-authorize` or `approve_send`.

A **deliberate** new pre-authorization still resumes a suspended one, as above:
that is the owner's own act, and it is the one case where clearing the decline
anchor is intended.

