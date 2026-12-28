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
| `GET` on the link | changes nothing, shows the page | `page_viewed`, at most once an hour per lead |
| The page's button, held about 1 second | unsubscribed | `human` |
| "Can't press and hold?", then "Confirm unsubscribe" | unsubscribed | `human` + reason `click_confirm` |
| The form shown when JavaScript is off | unsubscribed | `unverified` + reason `no_script` (before 2026-12-28: `human`) |
| Any of the three with something odd about it | unsubscribed | `automation_suspected` |
| Clear automation | **not** unsubscribed, page says how to do it | `automation_blocked` |
| `POST` with `List-Unsubscribe=One-Click` (the mail app's own button) | unsubscribed at once, no page | `mail_app` |
| A bare `POST` with neither | not unsubscribed | `automation_blocked` |

Every opt-out is committed before anything about it is recorded, and none is ever rate
limited. A failure to record cannot undo one.

The form reports nothing about who sent it, so it is honoured and never called a person's.

**With either setting**, `HEAD` on a valid link answers 200 and changes nothing. It used to
be 405 with the page off, which a link checker reads as a broken unsubscribe link.

### Links that arrive damaged

Mail programs break links: quoted-printable that was never decoded (`=3D`, a line that ends
in `=`), a full stop, comma, bracket or quote stuck to the end, the last `=` left off. Each
of those is undone and the link is checked again (`app/api/unsubscribe.py` (_read_link)).
The seal is still checked, so this cannot open a link we did not make. A changed letter or a
missing end cannot be undone: that page says to reply with "unsubscribe".

These routes are open to everybody, so a link of more than 1,000 characters is refused
before anything reads it, with the same page (`app/services/unsubscribe_page.py`
(MAX_TOKEN)). Ours have 548 for an address of 254 characters and 632 for 320, the most a
lead can hold. Before, 16,000 exclamation marks held the whole API for 2 seconds. The
repair and the reader of the mail app's one-click body now go over their text once. An
address with more than about 100 letters outside a-z makes a longer link; the check before
a send asks this same route, so such an email is held and never sent with a dead link.

### Two opt-outs at once

A person who clicks twice, or a mail app and a scanner together, used to get a 500 on the
second request: both looked, neither was suppressed yet, and the second insert was refused.
`app/services/consent.py` (insert_suppression) writes each row in a savepoint and reads a
refusal as "suppressed already". This covers replies, STOP messages and requests on calls
too, because they use the same function.

### One person is one opt-out

The first use of a link writes one `UNSUBSCRIBED` outcome. Every later use is still applied
(it stops a sequence that was started since) and writes none. Rows from before 2026-12-28
hold one per click (79 for 11 people on one account), so every report counts people:
Analytics, the campaign page, weekly send health, mailbox health, the audit panel and
strategy evolution.

First clicks at the same moment can still write one row each (8 clicks, 8 rows). That is
left as it is. The opt-out is committed first and the outcome after it, so a lock on the
lead is gone before the row it should protect is written; and waiting for a lock that a
worker holds would delay an opt-out. No figure changes, because reports count people.

### When the database does not answer

The request is tried once more on a live connection. If that fails too, the reader gets a
page that says they have not been unsubscribed yet and can reply instead, with status 503
and `Retry-After`. It used to be a JSON 500. The log line names the kind of error only.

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
python3 -m pytest tests/test_unsubscribe_route_repairs.py -q
python3 -m pytest tests/integration/test_opt_out_race_pg.py -q                    # needs PostgreSQL
python3 -m pytest tests/test_compliance.py tests/test_account_erasure.py -q      # sealed, unchanged
```
A browser run against a local API on PostgreSQL 16 unsubscribed by holding, by the ordinary
button with the keyboard only, and with JavaScript off. A plain Playwright browser was refused.
