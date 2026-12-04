# Sender identity: who an outbound email is from, and a sign-off guard

**Identity** `app/services/sender_identity.py` · **Prompt** `app/services/message_personalization.py`
(`render_message`, `_with_sender`) · **Guard** `app/services/generated_copy_guard.py`
(`check_signoff`) · **Send path** `app/workers/outreach_tasks.py` (`_hold_signoff_placeholder`) ·
**Tests** `tests/test_sender_identity.py`, `tests/test_signoff_guard.py` · Added 2026-12-03

## Why

The copy prompt told the model to "write in first-person as that individual" and
carried the step brief, the playbook and the lead -- nothing about the sender. The
model signed with whatever name the brief happened to contain, or invented a person,
a company or a title. No guard looked at the sign-off.

## 1. The identity the model is given

| Fact | Source, in order |
|---|---|
| Sender's name | (1) the sending mailbox's `CustomSmtpAccount.display_name` -- the name in the From header (`smtp_channel.py`, `formataddr`); (2) the account's `User.full_name`; (3) none |
| Sender's company | the client the campaign is run for (`Strategy.client_workspace_id` -> `ClientWorkspace.name`), else `User.company_name` |
| What the sender offers | `Product.name` |

- The email send path passes the mailbox it picked, so the copy is signed with the
  name on the envelope. A preview or an eval has no mailbox yet: the account's active
  SMTP mailboxes are read and a name is used only when they all agree.
- **A client's campaign** takes the client as the company and does **not** fall back
  to the agency owner's `full_name` or `company_name` -- the same isolation the
  sending-domain pool enforces. Only the mailbox's display name can name the sender.
- A Gmail mailbox has no display name on record here (Google supplies it), so
  `User.full_name` is the only name for a Gmail sender.
- **No name on record** -> the model is told to close without a personal name.
- Not used: `settings.email_from_name` (the platform's own transactional mail) and
  `settings.sender_identity` (the postal line in the CAN-SPAM footer).

The block is appended to the existing prompt in front of its closing line; `_SYSTEM`
and `_PROMPT` are unchanged. Every value is user-entered text, so each goes through
`prompt_safety.inline` (R-L5). Because the model is told to *copy* the name into an
email, a value that carries a link or addresses the model
(`prompt_safety.guidance_problem`), or that is itself a placeholder, is dropped and
treated as not on record.

## 2. The backstop: `check_signoff`

A prompt rule is advisory (see `docs/features/research-claim-guard.md`), so a
model-written email is checked after rendering, beside `check_attachment` and
`check_research`:

1. a placeholder **token** anywhere in the subject or body -- a bracketed field name
   from a fixed vocabulary: `[Your Name]`, `{{first_name}}`, `<company>`;
2. **any** bracketed word in the sign-off itself (the last five non-empty lines of
   the copy, above the compliance footer): `[Insert signature]`;
3. a sign-off line that is, whole, an entry of `SIGNOFF_DENYLIST` (`Your Name`).

**It does not try to detect a wrong name or a wrong company.** That needs facts the
check does not have, and guessing would hold real mail. Negative controls in the test
file keep ordinary copy sendable: `NFPA 25 [2023 edition]`, `<2 hours`, a link or an
address in angle brackets, "send me your name".

Disposition, identical to the other two copy holds: **held, not failed** -- status
back to `scheduled`, `scheduled_at` + 24 h, `messages.error` prefixed
`copy_signoff_placeholder: ` with what matched and the remedy, audit decision
`held_copy_signoff_placeholder`. The owner's own words (saved openers, approved
replies, win-back copy) are not checked.

## Related changes of the same date, specified elsewhere

Three send-path changes shipped with this one and are specified in
`docs/features/sender-account-priority.md`, not here:

- a message with no sender at all is deferred (`deferred_no_sender`, `send_holds.NoSenderAccount`,
  retried after `outreach_tasks.NO_SENDER_RETRY`) instead of failing silently
  (`tests/test_no_sender_deferral.py`);
- the daily-cap deferral writes its reason to `messages.error` (`send_holds.DAILY_CAP_PREFIX`);
- `send_diagnostics.channel_readiness` counts an active custom SMTP mailbox as a sender
  (`tests/test_send_diagnostics.py`).

## Limits

- **A wrong but well-formed name is not caught.** If the model ignores the rule and
  signs "Alex", nothing here stops it. The prompt rule is unverified until a live
  eval runs (`tests/ai-golden-cases/MANIFEST.md`).
- **The hold is listed on the Needs-approval tab as a `copy_guard_hold` item**
  (`pending_items.COPY_GUARD_REASONS` carries `generated_copy_guard.SIGNOFF_ERROR_PREFIX`;
  `docs/features/needs-approval-tab.md`). It cannot be approved from there: the fix is a sender
  name on the mailbox or the account, or the step's text.
- `User.full_name` is documented in the model as display-only; using it to sign the
  account's own outreach is a new use, chosen because it is the only name on record
  for a Gmail sender. There is no per-strategy or per-product sender name.
- WhatsApp free-text and the Quickstart preview go through the same `render_message`
  and get the same block; LinkedIn, phone and Reply Copilot copy do not.
