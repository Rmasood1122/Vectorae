# SMTP health_check() calls starttls() with a positional argument

## What was wrong

`SmtpChannel.health_check()` -- the function behind the Settings page's
"Test" button for a custom SMTP mailbox -- called:

```python
conn.starttls(ctx)
```

`smtplib.SMTP.starttls`'s real signature (confirmed against the production
base image, `python:3.11-slim`, CPython 3.11.18) is:

```python
def starttls(self, keyfile=None, certfile=None, context=None):
```

`context` is the **third** parameter, not the first. Calling it positionally
silently bound `ctx` (an `ssl.SSLContext`) to `keyfile`, with `certfile` and
`context` both left at their default of `None`.

`starttls()` then falls through to:

```python
if context is None:
    context = ssl._create_stdlib_context(certfile=certfile, keyfile=keyfile)
```

i.e. `ssl._create_stdlib_context(certfile=None, keyfile=<the ctx>)`, whose
own first check is:

```python
if keyfile and not certfile:
    raise ValueError("certfile must be specified")
```

An `SSLContext` instance is truthy, so this raised on **every** call, for
**every** provider (Office 365, Namecheap Private Email, confirmed live with
both), **every** time -- and only after the server had already answered
`220` to `STARTTLS`, so it looked like a real (if generic) connection
failure rather than a pure code bug.

`SmtpChannel.send()` (a few lines above `health_check()` in the same file)
already calls `conn.starttls(context=ssl.create_default_context())` with the
keyword, and was never affected -- outbound mail kept sending throughout.

## How this was found

1. A user reported the Settings page's "Test" button failing with
   `"SMTP connection failed -- check host, port, credentials and TLS
   setting"` for every custom mailbox they connected (Office 365 and
   Namecheap Private Email both).
2. `app/services/smtp_channel.py`'s `health_check()` swallowed the real
   exception behind that fixed string and logged it at `debug`, below
   production's log level (fixed separately in #453, which raised that log
   line to `warning`).
3. With #453 live, production logs showed the real exception type:
   `ValueError`, with no SMTP code -- i.e. the raw-smtplib/TLS layer never
   got the chance to run; something failed before any server round-trip.
4. Reading `smtplib`'s and `ssl`'s actual CPython 3.11.18 source (the exact
   minor version pinned in `Dockerfile`'s `PYTHON_IMAGE` default) traced the
   positional-argument mismatch to the exact `ValueError` and message shown
   above.

## The fix

```python
conn.starttls(context=ctx)
```

One keyword. No other code changed.

## Tests

- `test_health_check_calls_starttls_with_context_as_a_keyword`: asserts
  `starttls`'s mock receives `context` as a keyword and no positional
  arguments. Fails against the pre-fix code (confirmed by stashing the fix
  and re-running); passes after it.
- `test_premise_a_positional_starttls_context_raises_valueerror`: pins the
  exact stdlib mechanism (`ssl._create_stdlib_context`'s `certfile` check)
  directly, independent of any mock, so a future stdlib change that makes
  this premise false is caught here rather than only as a live `ValueError`
  again.

## What this does and does not fix

Fixes: the Settings-page "Test" button for every custom SMTP mailbox,
regardless of provider.

Does not change: `send()`'s call (already correct); any compliance, auth,
or send-path logic (R-L1 untouched); the two live mailboxes
(`akash@toplines.online`, `carladuggan@toplines.online`) still need to be
re-tested once this deploys, since their earlier Test failures were this
bug, not a credentials or host problem.
