# Spam gate

Requested by the founder 2026-12-24. Every email to a prospect is checked for spam
signals before it is sent. Tagged: find every reason, fix each one, check again. Still
tagged: it is not sent; a person gets it in the review queue with the reasons.

## What it is, and is not

It is a rule-based content check in our own code (`app/services/spam_rules.py`). Each
problem adds points; 5.0 or more is tagged. 5.0 is SpamAssassin's default threshold. **The
weights are ours**, set by judgment and not measured against any mailbox.

It is **not** Gmail's, Outlook's or Zoho's filter. We found no provider that offers a
verdict before sending, and each also weighs sender reputation and what recipients do.
"Clean" means "no wording problem we know of", never "will reach the inbox".

SPF/DKIM and the sender's standing are separate checks that already run before this one
(`sender_auth`, `deliverability_autopilot`). The gate removes no check (R-L1).

## Flow

| Step | Where | What |
|---|---|---|
| 1. Draft check | `spam_gate.clear_draft`, in `_render_email_outbound` | Score the model's draft |
| 2. Rule repairs | `spam_repair.mechanical` | Capitals, `!!!`, `$$$`, emoji, invisible characters, a false `Re:`. No model call |
| 3. Rewrite | `spam_repair.rewrite`, at most 2 rounds | The model fixes the remaining reasons. Refused if it adds a number, loses the booking link, is empty or passes 200 words. Kept only if the score did not rise. A model answer that is not an email counts as a failed round; an outage is retried later |
| 4. Claim check | existing `claim_verification` | Runs after the repair, so repaired words are checked too |
| 5. Final check | `spam_gate.check_final`, twice in `send_message_impl` | Before the review queue when nobody has reviewed it, and again on the exact words about to leave. Never rewrites: they may be a person's words |
| 6. Hold | `send_review.hold_for_spam` | Status `awaiting_review`, trigger `spam_gate`, every reason with its fix. Audit decision `held_spam_gate` |

- Applies to every email sent by `send_message_impl`: model-written, hand-written and
  answers to replies. Only model-written drafts are repaired automatically.
- The footer (postal line, unsubscribe) is left out of the score.
- `Re:` is allowed only where an earlier email was sent, on an answer to a reply, or on an
  opener saved for someone from the owner's own correspondence.
- Approving words that are still tagged is refused: 422 `still_tagged_as_spam` with the
  reasons, or outcome `tagged_as_spam` in a bulk approval. The send-time check stays behind it.
- A held email also shows every other review reason (an earlier objection, a stalled deal).
- A mailbox signature that would be tagged by itself is refused when it is saved. One saved
  earlier is named in the reason, because editing the email cannot remove it.
- One salesy word never tags an email. Trade capitals (HVAC, NFPA) do not count.

Stored on `messages`: `spam_tagged` (the first check tagged it), `spam_verdict`
(`clean` / `fixed` / `tagged`), `spam_score`, `spam_reasons_json` (codes only),
`spam_checked_at`. NULL on mail sent before this. Migration `0148_spam_gate_reply_patterns`.

Switch: `spam_gate_enabled` in /admin/settings, **on by default**.

## Not covered

- Account emails and booking confirmations, WhatsApp, LinkedIn and calls.
- No "send anyway" control for a false tag: edit the words, or switch the gate off.
- The rewrite prompt has no golden cases yet, and no live evaluation (GAP-EVAL-01).
- Its tests are not sealed (GAP-GATE-06). PostgreSQL and live sending are untested.

Tests: `tests/test_spam_rules.py`, `tests/test_spam_gate.py`,
`tests/test_spam_gate_migration.py`.
