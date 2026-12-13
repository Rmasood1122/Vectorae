# GAP-OUT-25 — custom SMTP "Test" failed for every account, every provider

## Problem

Clicking "Test" on any custom SMTP mailbox (Settings → Custom email accounts)
answered 422 `SMTP connection failed -- check host, port, credentials and TLS
setting`, regardless of provider -- reported against both an Outlook/Office
365 account and two Namecheap Private Email accounts (`mail.privateemail.com:587`,
a correctly-configured host/port) in the same workspace.

## Root cause

`app/services/smtp_channel.py`'s `health_check()` (the Test button) and
`send()` (every real SMTP send) both call raw `smtplib.SMTP(...)` +
`ssl.create_default_context()` with no `cafile`/`capath` of their own. That
falls back to OpenSSL's OS default trust store, normally `/etc/ssl/certs`.

The Dockerfile's `production` stage (the image Render actually runs)
`apt-get install`ed only `curl`, the WeasyPrint/Pango packages and
`fonts-dejavu-core` -- never `ca-certificates`. The package is installed in
the separate, throwaway `native-builder` stage (for its own `curl`/`rustup`
use), but that stage's filesystem is never copied into `production` beyond
the compiled wheels. So the shipped image's `/etc/ssl/certs` was empty: zero
trusted root certificates.

With zero CA certs loaded, `ssl.create_default_context()` cannot verify
*any* real server's TLS certificate -- not a specific provider's, not a
misconfigured one's, every one's -- so every STARTTLS/implicit-TLS handshake
to a legitimate mail server (Outlook, Namecheap, Gmail, Zoho, Yahoo) fails
with a certificate-verification error. `health_check()`'s `except Exception`
(by design -- `health_check` reports a bool, so no provider text can reach
the response, per the route's own docstring) swallows that specific error
into the same generic message, which reads like the user typed the wrong
host, port or password. They had not.

This did not affect the rest of the product's outbound HTTPS calls
(Anthropic, Hunter, Apollo, Gmail OAuth, Microsoft Graph): those go through
`httpx`/`requests`, which bundle their own `certifi` CA bundle as a Python
package, independent of the OS trust store. Only the two raw-`ssl`+`smtplib`
callers -- this file, and `app/services/smtp_inbox.py`'s IMAP reader
(GAP-OUT-19/GAP-OUT-22's reply/bounce polling) -- read the OS store and were
affected.

## Fix

Add `ca-certificates` to the `production` stage's `apt-get install` list in
`Dockerfile`. One line; no code change in `smtp_channel.py` or anywhere else
-- the handshake logic was always correct, it had nothing to verify against.

## What this does NOT fix

- A genuinely wrong host/port (the screenshot's third account,
  `outlook.office365.com:995` -- port 995 is POP3S, not SMTP; Office 365's
  real SMTP endpoint is `smtp.office365.com:587`, which the frontend's own
  preset already fills correctly) still fails Test, correctly, once this
  image fix lands -- the certificate handshake will no longer be the thing
  masking that.
- A genuinely wrong password or a provider that requires an app password
  still fails Test, correctly.
- `smtp_inbox.py`'s IMAP reader uses the same OS trust store and was equally
  broken; this fix repairs it too, with no code change there either.
- Nothing retroactively re-tests or re-activates a mailbox a prior rejected
  login already deactivated (M-71) -- the owner still presses Test or
  re-enables it themselves.

## Verification

`tests/test_smtp_tls_ca_certificates.py`:
- Asserts `ca-certificates` is installed in the Dockerfile's `production`
  stage specifically (not just anywhere in the file, and not only in the
  throwaway `native-builder` stage, which already had it and would have let
  a stage-unscoped check false-pass on the broken Dockerfile).
- Reproduces the mechanism directly (no Docker or live network needed):
  `ssl.create_default_context()`, called exactly as `smtp_channel.py` calls
  it, loads zero CA certificates when the OS trust-store search paths point
  at nothing -- the state the image was actually in.
- Pins the premise the fix depends on (`smtp_channel.py` relies on the OS
  store, not `certifi`), so a future change to that assumption is a prompt to
  revisit this fix rather than a silent regression.

Confirmed red before the Dockerfile fix, green after:
`python3 -m pytest tests/test_smtp_tls_ca_certificates.py -q` -- 4 passed.
Full SMTP-area suite unaffected:
`python3 -m pytest tests/test_smtp_tls_ca_certificates.py tests/test_sender_account_priority.py tests/test_inactive_mailboxes.py tests/test_smtp_account_removal.py tests/mcp/test_smtp_account_tools.py -q`
-- 99 passed.

Not verified: an actual rebuild-and-run of the production image against a
real mail server (no Docker daemon or raw SMTP-port egress in this
environment, R-S2/R-S6). The fix is a one-line, standard, low-risk addition
of a common system package; `verify-image`'s own CI job builds this exact
Dockerfile stage and will prove the built image boots.
