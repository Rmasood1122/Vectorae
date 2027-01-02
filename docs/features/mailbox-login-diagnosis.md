# Say why a mailbox login failed, and let the owner correct it

Spec (R-C6). User report, 2027-01-02: "when I connect mailboxes and test them, many fail while
everything is correct".

## What was found

In the API log every recent failed **Test** stopped at its first step, the SMTP login: the mail
server refused it, mostly with code 554 and some with 535. The card said only "check the host,
port, password and encryption setting", so nobody could tell a wrong password from a provider
that limits or blocks logins. In the code:

1. `smtplib` tries each login method and raises the LAST refusal. A server that said "535 wrong
   password" and then "554 too many errors" was recorded as 554. One press is two refused logins.
2. The server's reason was dropped, in the log as well. So what the 554s meant is **not known**.
3. Until #523 (2026-12-30) typing an address by hand stored its first letter as the username.
   Mailboxes added that way before it still fail; the card did not show the username and no
   route could change it.
4. A space copied with the host or username was stored. Leaving the Cloudflare preset kept the
   username `api_token`. The browser could fill in the Vectorae sign-in.
5. A login answered "try again later" (4xx) during a send switched the mailbox off.

## What it does now

- `app/services/smtp_channel.py` (sign_in) makes the same attempts in the same order and raises the
  first refusal that is not "method not supported".
- `explain_login_failure` says which it is: wrong username or password, app password needed, outside apps
  blocked, too many logins, wrong encryption setting, unknown host, no answer. It names the
  username when that is not the mailbox address. Used by the Test button, by
  `POST /smtp-accounts/{id}/test` and by the connector tool `test_smtp_account`.
- `PATCH /smtp-accounts/{id}` accepts `smtp_username`. The card shows a username that differs
  from the address, and **Login** (or **Re-enter password**) corrects it.
- A 4xx login answer is a transient failure: the mailbox stays on. 5xx still switches it off.

## Safety

The screen gets our own sentence and the numeric code, never the server's words (R-S5). The log
also gets the RFC 3463 code, such as 5.7.8. No send check changed (R-L1).

## Limits

- It explains a refusal; it cannot make a provider accept a login.
- Some servers still see two refused logins per press. Trying one method could lock out a
  server that accepts only the second.
- Connecting a mailbox still does not test it. The reply poll still tries a mailbox whose IMAP
  login is refused on every round, which can keep a provider's limit in force.
- Not run against a live provider that refuses (R-S2, R-G6).

Tests: `tests/test_smtp_login_diagnosis.py`, `frontend/src/tests/mailboxLogin.test.tsx`.
