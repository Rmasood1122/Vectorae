# Connect Cloudflare Email Service as a sending mailbox

**Code** `app/services/cloudflare_smtp.py` (`cloudflare_smtp_account`) ·
**Tests** `tests/test_cloudflare_smtp.py`.

## What it does

Builds the request body for the existing `POST /smtp-accounts` route, so a
Cloudflare sending domain connects as an ordinary custom SMTP mailbox. The
sending itself is the existing `smtp_channel`; no new send path was added
(R-L1).

Fixed Cloudflare settings: host `smtp.mx.cloudflare.net`, port 465 with
implicit TLS, username `api_token`, and the Cloudflare API token as the
password. In this codebase `use_tls=False` selects implicit TLS
(`smtplib.SMTP_SSL`); `use_tls=True` means STARTTLS.

## Source and limits

Taken from Cloudflare's SMTP documentation through a search summary on
2026-12-21. The primary page could not be fetched from this session, so the
host, port and username must be re-checked against
developers.cloudflare.com/email-service/api/send-emails/smtp/ before relying
on them in production.

- The sender's domain must be onboarded for Email Sending on the Cloudflare
  account that owns the token; otherwise Cloudflare answers 550 5.7.1.
- The token needs the "Email Sending: Edit" permission.
- The token is a secret (R-S1): never logged, stored in code, or echoed in a
  refusal.

## Not done

No HTTP route or UI button yet; the payload is what a caller posts to the
existing route. Live sending to Cloudflare has not been tested (R-S6).

## Settings form (2026-12-21, branch `claude/smtp-tls-selector`)

The Add email account form in Settings now has an **Encryption** selector:
STARTTLS (usually 587, the previous and default behaviour) or implicit TLS /
SSL (usually 465). Before this, the form always sent `use_tls: true`, so a
Cloudflare host on port 465 could not be connected from the UI.

The provider preset **Cloudflare Email (API token)** fills host
`smtp.mx.cloudflare.net`, port 465, implicit TLS and username `api_token`.
Paste the Cloudflare API token into **Password**. Other presets set STARTTLS.

Tests: `frontend/src/tests/smtpTlsSelector.test.tsx`. Not verified against a
live Cloudflare account (R-S2).
