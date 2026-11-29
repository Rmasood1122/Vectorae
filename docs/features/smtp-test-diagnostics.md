# SMTP mailbox test: say why it failed

Spec (R-C6). Companion to `docs/features/sender-account-priority.md` and
`docs/features/smtp-connector-tools.md`.

**Why.** An account had 36 custom SMTP mailboxes, all `is_active: false`, and testing
them answered only "SMTP connection failed". `SmtpChannel.health_check` caught
`Exception`, logged it at DEBUG and returned `False`, so a rejected login, a blocked
port, a TLS mismatch and a rotated encryption key could not be told apart.

**What.** `SmtpChannel.diagnose()` runs the same connect / STARTTLS / login conversation
(10 s timeout, nothing sent) and tracks the step it is on.
`app/services/smtp_diagnostics.py` classifies a failure from the exception's **class**,
the **step** and the three-digit **SMTP status** — the "where did the conversation
break" rule `_send_failure` uses for sends (M-71). `health_check() -> bool` is unchanged
for callers; the detail is kept on `channel.last_check`. The `reason` vocabulary is
closed, and `smtp_diagnostics.MESSAGES` holds the one sentence the owner reads for each:

- `credentials_rejected` (+ `smtp_code`, e.g. 535) and `password_undecryptable` (key
  rotated; no connection is opened) — both `mailbox_unusable: true`, the causes the
  send path retires a mailbox for;
- `host_not_found` (DNS), `connection_refused`, `host_unreachable`, `timeout`,
  `connection_failed` (any other `OSError`);
- `tls_certificate_invalid`, `tls_failed` (also an SMTP error reply to STARTTLS),
  `starttls_not_offered`, `auth_not_offered`;
- `server_disconnected`, `unexpected_reply` (+ `smtp_code`), `unexpected_error`.

**Where.** `POST /smtp-accounts/{id}/test` still answers **422**, now with `detail =
{"error": "smtp_test_failed", "reason", "message", "smtp_code", "mailbox_unusable"}`
instead of a free-text string; the web app needs no change, because `normalizeError`
(`frontend/src/lib/api/client.ts`) already shows `detail.message`. The connector tool
`test_smtp_account` raises `SMTP connection failed (<reason>[, SMTP <code>]): <message>`
and its audit row keeps `outcome: failed` plus `detail: "reason=<reason> [smtp_code=<n>]"`.
The log line is `smtp_test_failed mailbox_id=… reason=… phase=… error_type=…` (WARNING).

**Never in any of them:** the password, the username, the server's reply text. A
server's answer to a rejected login repeats the username, so no exception text is read
at all — which is why `app.core.errors.public_detail` (it logs `str(exc)`) is not used.
Pinned per failure class by `tests/test_smtp_test_diagnostics.py`.

## Limits (known, not changed here)

- A test changes nothing: it neither deactivates a failing mailbox nor re-enables one.
- **The reason a mailbox was auto-deactivated during a send is not stored.**
  `custom_smtp_accounts` has only `is_active`; the send path writes a log line whose
  reason is the literal `credentials_rejected` even for an undecryptable password, and
  the failing message's `error`, which that message's next attempt replaces.
- The test now verifies the server certificate exactly as `send()` does
  (`starttls(context=…)`); the old `starttls(ctx)` passed the context as `keyfile`.
- `send()` and `_send_failure` do not use this vocabulary, and no real SMTP server was
  contacted: the exception-class mapping follows `smtplib`, not an observed provider.
