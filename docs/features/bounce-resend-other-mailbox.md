# Resending a rejected email from a different mailbox

GAP-OUT-29. Branch `claude/loving-edison-4jtq6p`. Not merged, not deployed.

## The distinction the whole feature rests on

Two things look alike in an inbox and are opposites:

| | What it means | What the system does | Resendable? |
|---|---|---|---|
| `BOUNCED` | the **recipient's** address was rejected (RFC 3463 5.1.x) | `record_bounce`: drops the lead, stops every enrollment, feeds the bounce-rate pause | **No** |
| `REJECTED_DOWNSTREAM` | **our** sender reputation or policy standing (class X.7.y, e.g. Microsoft `550 5.7.708`) | `record_policy_rejection`: lead, enrollment and bounce rate untouched — the recipient was never the problem | **Yes** |

The request was "resend a bounced mail from any other SMTP". Taken literally
that is the harmful half: re-sending a message to a dead address from a second
mailbox gets refused again and teaches the receiving provider that the new
mailbox also mails bad addresses. So resend is offered for a policy rejection
and **refused for a bounce**, with the refusal saying why.

This was buildable only because GAP-OUT-25 already separated the two. Before
that commit every NDR went to `record_bounce`, and there would have been
nothing to key a safe resend on.

## Why a column was needed

A reputation rejection arrives **after the send succeeded** — Graph answers
`/me/sendMail` with 202 and Exchange refuses downstream, so the NDR is read
back from the inbox later. Nothing is recorded against the mailbox:
`SmtpChannel._send_failure` never ran, so `pick_account`'s "open failures"
rank (M-72) sees a clean mailbox and would choose it again.

Hence `messages.avoid_sender_ref` (migration `0141_message_avoid_sender`),
nullable, NULL on every ordinary message, read only where the send path picks
a mailbox.

## What happens on resend

`bounce_resend.resend` sets `status = SCHEDULED`, `scheduled_at = now`, clears
`error`, `sent_at` and `sender_ref`, and stores the refused mailbox in
`avoid_sender_ref`. **It does not send.** The ordinary dispatch path carries
the message, so suppression, unsubscribe, the sending window, the first-touch
guard, the copy guards and daily send approval all still run (R-L1).

`_account_for_strategy` gained one keyword-only argument and drops that
mailbox from the client pool. That **narrows** the pool and removes no check.
When it empties the pool the message is **deferred** by the existing
`SenderPoolUnavailable` branch, exactly as a mailbox at its cap already is —
never failed, never dropped, never silently Gmail (M-70).

**The stored body is reused, not re-rendered.** A fresh render is a different
email, and the copy that went out is the copy a human approved — the same
reasoning that makes M-71 refuse to resend an `outcome_unknown` message. A
message with no stored body is refused rather than regenerated.

## Refusals

All `409`, code `message_not_resendable`, each saying which case it is: the
recipient's address was rejected; the mail was delivered; it has not been sent
yet; it is sending now; there is no other active mailbox. A message belonging
to another account is `404`, resolved by joining
`Message → Sequence → Strategy → Product.user_id` — `Message` has no
`strategy_id` column (M-88) and a bare `db.get` would be cross-tenant (M-60,
R-C4).

**No other mailbox is a refusal, not a retry.** Requeueing with nowhere else
to send from would pick the same mailbox and be refused again.

## Evidence

```
python3 -m pytest tests/test_bounce_resend.py -q
```
9 passed; every one red before the service existed.

Sabotage (adding `BOUNCED` to `RESENDABLE`) turns
`test_a_real_bounce_is_REFUSED` red — so the safety property is tested, not
assumed.

```
python3 -m pytest tests/test_bounce_resend.py tests/test_no_sender_deferral.py \
  tests/test_sender_account_priority.py tests/test_custom_smtp_accounts.py -q
```
76 passed. `tests/test_no_sender_deferral.py` pins `_account_for_strategy`'s
positional contract, which is why the new argument is keyword-only.

Migration `0141` run **up, down and up**: the column appears, is writable,
disappears on downgrade with the existing row intact, and reappears.

`scripts/activate_with_keys.py`'s `TARGET_REVISION` was advanced to the new
head, which `tests/test_custom_smtp_accounts.py` requires — the prescribed
update, not a loosened assertion (R-G2).

## Open

- **No web UI.** `GET`/`POST /messages/{id}/resend` exist and no `.tsx` calls
  them. Named open rather than half-built — and it is this branch's fourth
  instance of exactly that pattern, which is the point worth taking from it.
- **No connector tool.**
- **Microsoft 365 and Gmail are not avoidable.** `avoid_sender_ref` is matched
  against `smtp:<id>` only, so a reputation rejection on the Graph path
  requeues and may pick the same Microsoft mailbox again. That is the mailbox
  this deployment's rejections actually came from (GAP-OUT-22 saw 102 of
  them), so it is the first thing to extend — reported, not built, because the
  Graph picker is a different branch of `_account_for_strategy` and widening
  this change further is out of scope (R-C1).
- **Nothing resends automatically**, by design: a reputation problem usually
  needs a human to decide whether to send at all, and an automatic retry loop
  across mailboxes is how every mailbox gets burnt instead of one.
- **No warm-up interaction.** Moving traffic to a second mailbox ignores its
  age; GAP-OUT-28 removed the custom-SMTP ramp, so a brand-new mailbox can
  take the whole redirected volume.
- Not verified against a live provider (R-S2, R-G6); no message was resent.
- `tests/test_bounce_resend.py` is **not sealed** (GAP-GATE-06).
