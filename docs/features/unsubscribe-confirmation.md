# Unsubscribe page that a person confirms

GAP-OUT-33, GAP-GATE-10, GAP-OPS-06. Branch `claude/quirky-shannon-yy1bby`. Not merged, not deployed, and
**switched off** until an operator turns it on.

## The problem

`GET /unsubscribe/{token}` unsubscribed the person. Mail scanners, link previews and AI
agents open every link in an email, so they were unsubscribing people who never asked.
Nothing recorded who or what had opened the link.

## What it does now

The system setting `unsubscribe_confirm_page_enabled` (`/admin/settings`) decides.

**Off (the default).** As before: opening the link unsubscribes. Each opt-out is now
recorded, with the verdict `unverified`.

**On.**

| Request | Result | Recorded as |
|---|---|---|
| `GET` or `HEAD` on the link | changes nothing, shows the page | `page_viewed`, at most once an hour per lead |
| The page's button, held about 1 second | unsubscribed | `human` |
| "Can't press and hold?", then "Confirm unsubscribe" | unsubscribed | `human` + reason `click_confirm` |
| The form shown when JavaScript is off | unsubscribed | `human` + reason `no_script` |
| Any of the three with something odd about it | unsubscribed | `automation_suspected` |
| Clear automation | **not** unsubscribed, page says how to do it | `automation_blocked` |
| `POST` with `List-Unsubscribe=One-Click` (the mail app's own button) | unsubscribed at once, no page | `mail_app` |
| A bare `POST` with neither | not unsubscribed | `automation_blocked` |

Every opt-out is committed before anything about it is recorded, and none is ever rate
limited. A failure to record cannot undo one.

### Clear and odd

Refusing a real person is the legal risk, so only clear cases are refused: a program that
names itself (`HeadlessChrome`, `ClaudeBot`, `curl`), `navigator.webdriver`, a challenge
that is missing, forged or older than 2 hours, an answer faster than 0.9 seconds, and for
the hold button alone, an event made by script or a hold that is too short or impossible.
Everything else that looks wrong is honoured and marked `automation_suspected`.

The ordinary button accepts an event made by script, because screen readers and voice
control press buttons that way. It is recorded as odd and still honoured.

A phone whose model name contains "BOT" (`X-BOT`, `S-CUBOT`, `ROBOT`) is a phone: the
Android device name is taken out before the user agent is searched for robots.

### A page left open

A refusal always carries a fresh challenge when the old one was not accepted. A tab opened
yesterday works on the second try, with or without JavaScript.

### The address that got the email

The link carries the address the email went to. When the lead's address has changed since,
that older address is suppressed too.

### What is kept

`unsubscribe_events` (migration 0148): the lead, the verdict, the method, short reason
codes, and a coarse program name. Never an IP address, a full user agent or an address.
Routes with a token in their path are logged as `/unsubscribe/{token}`
(`app/core/request_paths.py`): unsubscribe, its confirm and check routes, product mail,
WhatsApp opt-in, open and click tracking, ROI pages. The hosting provider keeps its own
request log, and this code cannot change that one.

## Legal position

16 CFR 316.5 lets a sender require no more than "sending a reply electronic mail message
or visiting a single Internet Web page". RFC 8058 (R-L2) requires the mail app's button to
work with no confirmation. The design keeps to both: one page, nothing to type, no address
asked for, a reply always works, and the one-click `POST` skips the page. The refusals
above are our reading, not legal advice. **No lawyer has reviewed this page** (GAP-OPS-06).
Do that before switching it on for real recipients.

## Why it is off

The sealed `tests/test_compliance.py` (TestUnsubscribeEndpoint) and
`tests/test_account_erasure.py` (TestUnsubscribeAfterErasure) require that opening the link
unsubscribes. A feature branch may not edit them (R-G1), so the new behaviour is behind a
setting. Changing the default is a gate PR (GAP-GATE-10).

## Known limits

- A robot that drives a normal browser, hides `navigator.webdriver` and holds the button is
  counted as a person. Without a CAPTCHA vendor that cannot be told apart, and one would
  not be a "single page".
- Without JavaScript we see only the user agent and the timing.
- No test file for this is on the sealed list (GAP-GATE-06).

## Evidence

```
python3 -m pytest tests/test_unsubscribe_page.py tests/test_unsubscribe_foundation.py -q
python3 -m pytest tests/test_compliance.py tests/test_account_erasure.py -q      # sealed, unchanged
```
A browser run against a local API on PostgreSQL 16 unsubscribed by holding, by the ordinary
button with the keyboard only, and with JavaScript off. A plain Playwright browser was refused.
