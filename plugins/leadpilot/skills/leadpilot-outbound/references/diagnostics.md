# Diagnosing "no leads" and "nothing is sending"

Walk the pipeline in order and report the first stage that is empty or blocked:

1. **Strategy**: `get_strategy` (status, `campaign_state` and its pause
   reason) and `get_pipeline_status` (steps done, error).
2. **Leads per status**: `list_leads(strategy_id, status=..., limit=1)` and
   read `total`, once each for sourced, enriched, email_found, verified,
   flagged, dropped. Only `verified` leads can be enrolled, so zero verified
   means nothing can send, whatever else is true.
3. **Why leads dropped**: `recover_leads(strategy_id, dry_run=true)` writes
   nothing and breaks recoverable drops down by reason. Leads parked at
   `email_found`: `resume_lead_verification`. Unscored leads:
   `rescore_leads_fpta`. The last two spend money, so ask first.
4. **Sequences**: `list_sequences` (does one exist, `enrollment_count`,
   what each step's brief says).
5. **Messages**: `list_messages(strategy_id, status=...)` for scheduled,
   failed, skipped and awaiting_review; then `get_message` and read its
   `error`, which when set says why that message failed or was held back.
   Messages waiting for a person: `list_review_queue`.
6. **Approval**: `get_send_approval_state` (today's decision, approved
   channels, queued counts) and `get_pre_auth`.
7. **Mailboxes**: `list_smtp_accounts`. Active custom SMTP mailboxes are
   used before Gmail; Gmail is used only when the user has no active SMTP
   mailbox. When SMTP mailboxes exist but all are at their daily cap, mail
   waits; it does not fall back to Gmail. A mailbox with `is_active=false`
   is not used: a rejected login deactivates it automatically and nothing
   re-enables it but `update_smtp_account_status`.

Say which of these you checked and what each returned. Two limits to state
when they apply: replies, bounces and unsubscribe-by-reply to mail sent
from a custom SMTP mailbox are NOT detected by Vectorae, so the user must
watch those inboxes themselves; and a sequence cannot be paused, only its
whole strategy (`pause_campaign`) or one lead (`unenroll_lead`,
`set_lead_status`).
