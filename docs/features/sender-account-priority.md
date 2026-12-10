# Sender account priority: custom SMTP first, Gmail only without one

**Send path** `app/workers/outreach_tasks.py` (`_account_for_strategy`) · **Pick**
`app/services/custom_smtp_service.py` · **Channel** `app/services/smtp_channel.py` ·
**Tests** `tests/test_sender_account_priority.py` · **Decision** founder, 2026-11-24 (M-70)

> **Extended 2026-12-10.** A third sender sits between the two: the order is now
> **custom SMTP → Microsoft 365 → Gmail**. SMTP's position and its defer-never-fall-through
> rule are unchanged; Microsoft is skipped (not failed) without `Mail.Send` consent, at its
> daily cap, or outside the client's sending-domain pool. See
> `docs/features/microsoft365-send.md`.

## Why

A user with one Gmail row and about thirty connected custom-domain SMTP mailboxes
could send nothing. The old rule returned the Gmail account whenever a row existed;
that row's refresh token was dead, and there is no Gmail disconnect route, so the
mailboxes meant for cold outreach were never chosen.

## The rule (email sends)

1. **At least one active custom SMTP mailbox** -> send from the one with the fewest
   sends today that is under its cap and inside the campaign's client
   sending-domain pool. Gmail is not consulted.
2. **Mailboxes exist but none can send now** (all at cap, or none in the client's
   pool) -> the message is **deferred** to tomorrow's send window (`deferred_cap`).
   It stays `scheduled`: not failed, not dropped, and **no fallback to Gmail**. The
   reason is on `messages.error` (prefix `sending deferred: `) until it sends.
3. **No active SMTP mailbox** -> the user's Gmail account, as before.
4. **Neither** -> the message is **deferred** (`deferred_no_sender`), see
   "No sender at all" below. `_account_for_strategy` still raises for its other
   callers: `send_holds.NoSenderAccount`, a `RuntimeError` subclass with the
   same "no sending account ..." text.

## No sender at all (added 2026-12-03)

Rule 4 used to end in a bare `RuntimeError`. Only `SenderPoolUnavailable` was caught,
so the send task rolled back, retried three times and gave up; the message stayed
`scheduled` with `messages.error` NULL and the next sweep did the same, for ever,
with nothing anywhere saying why.

Now the send path catches `NoSenderAccount` and defers, by the same rule as case 2 --
never failed, never dropped:

| | |
|---|---|
| Result | `deferred_no_sender` (returned, not raised: no Celery retry) |
| Status | stays `scheduled`; nothing is rendered and no model is called |
| `messages.error` | prefix `no sending account: ` (`send_holds.NO_SENDER_PREFIX`) plus the remedy |
| `scheduled_at` | now + 1 hour (`outreach_tasks.NO_SENDER_RETRY`) |
| Cleared | when a later attempt finds a sender |

One hour rather than "tomorrow's window": the remedy is a person connecting a
mailbox, and the queue should resume soon after. An account whose SMTP mailboxes are
all switched off and that has no Gmail is in this case too (an inactive mailbox is
not a sender).

**The daily-cap deferral says why.** A message moved to the next day's window
because the mailbox's allowance was used up (`deferred_cap`) carried no reason. It now
carries `daily sending limit: ...` (`send_holds.DAILY_CAP_PREFIX`), cleared with the
other sender deferrals. *When* it moves is unchanged.

Tests: `tests/test_no_sender_deferral.py`.

## "Why isn't this sending?" follows the same order (added 2026-12-03)

`send_diagnostics.channel_readiness(..., "email")` read `GmailAccount` only, so an
account sending through SMTP mailboxes was told "Gmail is not connected" and Autopilot
(which launches a channel on the same function) waited for a Gmail it did not need.
It now reads the sender in the order above:

| Account has | Email readiness |
|---|---|
| an active SMTP mailbox (Gmail in any state) | ready |
| no active SMTP mailbox, Gmail connected | ready, or `gmail_token_invalid` |
| only switched-off SMTP mailboxes, no Gmail | `smtp_mailboxes_inactive` (blocking) |
| nothing | `gmail_not_connected` (blocking; the code is kept, the words now name both fixes) |

Gmail's health pause and daily allowance are reported only when Gmail is the sender.
Tests: `tests/test_send_diagnostics.py` (`TestEmailReadinessFollowsTheSendPath`).

## What had to change for the rule to be safe

- **Per-mailbox count.** `sends_today` counted rows *created* today; a step-1 row is
  created at enrolment, so every mailbox read 0, the warm-up cap was never enforced
  and every message left from the oldest mailbox. It now counts rows tagged
  `smtp:<id>` with `sent_at` since UTC midnight, plus rows currently `sending`.
- **Client pool.** Only mailboxes passing `client_workspaces.domain_allowed` are
  candidates, so the pick cannot reach the terminal `blocked_client_domain`.
- **Unsubscribe header (R-L2).** `SmtpChannel` used the default email policy, which
  RFC 2047 encoded the long `List-Unsubscribe` URI and broke one-click
  unsubscribe. It now uses `OUTBOUND_POLICY` (`app/core/mime_policy.py`).
- **Body type.** A body containing `<` was sent as HTML; it is now always plain text.

## When an SMTP send fails (review of the first commit, R1-R3)

| What happened | Message | Mailbox |
|---|---|---|
| Login rejected, or the stored password cannot be decrypted | stays `scheduled`; the next dispatch uses another mailbox | set `is_active = false` (WARNING log, mailbox id only); re-enable with `PATCH /smtp-accounts/{id}` |
| Connect, STARTTLS or login fails any other way | stays `scheduled` (transient) | unchanged |
| The server answers the send with a refusal (4xx or 5xx reply) | stays `scheduled` (transient), as before | unchanged |
| Recipient refused | `failed`, as before | unchanged |
| Timeout or disconnect **inside** the send itself | `failed` with `outcome_unknown`: the server may have accepted it, so it is **never resent automatically** (same as Gmail's `OutcomeUnknown`) | unchanged |
| QUIT fails after the server accepted the message | `sent` | unchanged |

**A failing mailbox does not block the queue (R4).** A send that fails back to
`scheduled` from an SMTP mailbox is marked `smtp send failed: ...` on `messages.error`.
The pick ranks mailboxes by (open failures, sends today): one with such a message
still waiting sorts after every healthy one, so a mailbox that is down (wrong port,
host unreachable) delays one message instead of being picked for every message, every
round. It is not excluded -- if all are failing, one is still tried and nothing is
failed. The mark is cleared when a mailbox next claims the message, which is also when
the failing mailbox becomes eligible to be tried again.

A non-ASCII body is sent quoted-printable, so nothing 8-bit is written to a server
that was not asked for 8BITMIME.

**If failures deactivate every mailbox, rule 3 applies: the user has no active SMTP
mailbox, so the next send uses Gmail.** That is the documented rule, not a special
case, but it means a pool retired by bad credentials silently hands sending back to
Gmail (or, when there is none, to the rule-4 deferral).

## Why one PR (R-C2)

The priority flip is not safe to ship alone: without the per-mailbox count every
message leaves from one mailbox, without the mail policy fix the unsubscribe header
is unusable (R-L2), and without the failure handling one mailbox with a stale
password fails a lead's message each round. Each part is small; none is useful, or
safe in production, without the others.

## Limits (known, not fixed here)

- **No reply, bounce or unsubscribe-by-reply detection for SMTP mailboxes**: there
  is no IMAP poller, and `poll_replies` iterates Gmail accounts only.
- **`pick_account` is the only cap for SMTP.** `sequence_engine.allowance_left` and
  `mailbox_health.gate` are keyed on the bare id while SMTP rows are tagged
  `smtp:<id>`, so the compliance daily cap and health pausing never apply.
- **Concurrency.** Safe at worker concurrency 1 (production). Above it two tasks can
  pick the same mailbox before either commits its claim, overshooting a cap by at
  most (workers - 1). No message is sent twice.
- The sealed `tests/test_unsubscribe_headers_raw.py` has no `SmtpChannel` case;
  adding one is a gate PR (R-G5).
- **The panel does not report an SMTP pool at its cap.** That is a per-message
  deferral whose reason is on the row (`sending deferred: ...`), not a readiness
  reason; `send_diagnostics` reports account-level sender problems only.
- **Only the no-sender deferral is on the Needs-approval tab.** `pending_items` lists it as
  a `held_message` item of kind `no_sender`, one per strategy with a count
  (`docs/features/needs-approval-tab.md`). The daily-limit deferral and a pool at its cap
  are not listed there: they clear with no one doing anything. None of the three is on
  the "On hold" badge (`send_holds.hold_of` does not read `SENDER_DEFERRAL_PREFIXES`); the reason is on
  `messages.error` and, for no sender at all, in the diagnostics panel too.
