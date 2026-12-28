# Why: every bounce, unsent email, dropped lead and unsubscribe, with its reason

Branch `claude/quirky-shannon-yy1bby`. Not merged, not deployed.

## The problem

The reasons were stored in about a hundred different texts, in five tables, and no screen
showed them. "Why did 87 emails fail?" needed someone who could read the database.

## The page

**Why** in the menu (`/why`), for 7, 30 or 90 days or all time. Five groups:

| Group | Counts |
|---|---|
| Bounced | emails that were sent and returned |
| Not sent | messages that ended without going out, and messages stuck now |
| Dropped leads | leads that will not be contacted |
| Unsubscribed | people who opted out, and how sure we are that a person asked |
| Blocked AI and bot attempts | a program used the unsubscribe link and nobody else did |

Every item has exactly one reason, in plain words, with what to do when there is something
to do. The counts of the reasons add up to the total of the group. Text we have no
explanation for is shown as it was stored, under "Another reason", and never left out.

The reasons are data in `app/services/why_reasons.py`, and the count and the list are built
from the same SQL (`app/services/why_report.py`). A new reason in the code with no entry
there fails `tests/test_why_report.py`, which names it.

Details that decide a count:

- **Unsubscribed** separates the page, the ordinary button (`click_confirm`), the form
  without JavaScript (`no_script`), the mail app's button, a reply, a suspected robot, and
  opt-outs from before this was recorded. One within 2 minutes of the send is called
  "probably a mail scanner". Nobody is ever subscribed again.
- **A blocked attempt** lists the lead, and the owner can unsubscribe that person by hand.
- **A bounce with no message id** belongs to the last email the person was sent before it.
- The day a lead was dropped is not stored, so the period uses the day it last changed.

## Notices

An owner can explain a group of emails once: "Microsoft blocked our mailbox", a cause, a
note. Pick emails one by one, or all that match a mailbox, dates and states. The number is
always shown before anything is saved.

- Those emails are counted under **Notices** and in no group above. An email is in one
  notice at most.
- A notice changes **this report only**. The bounce-rate pause, the leads and the
  do-not-contact list never read it.
- It covers only the emails chosen. A later email to the same person that bounces is counted
  as a bounce.
- Only a sent, bounced, refused or failed email can be explained. `/why/items` returns each
  email's `status`, and the page offers "Add a notice" only where the server would accept it.

A provider such as Microsoft can accept an email and refuse it later, so refused emails are
often marked as sent. The filter can include those, and says so.

## Routes

`GET /why`, `GET /why/items`, `POST /why/unsubscribe-attempts/{lead_id}/honour`,
`GET|POST /delivery-notices`, `GET /delivery-notices/candidates`,
`PATCH|DELETE /delivery-notices/{id}`, `DELETE /delivery-notices/{id}/messages/{message_id}`.
All are limited to the signed-in account's own rows; another account's id is a 404 (R-C4).
Codes: `ERRORS.md` §3.

Tables (migration 0148): `delivery_notices`, `delivery_notice_messages`,
`unsubscribe_events`. The account export includes them and account erasure removes them.

## Known limits

- No connector (MCP) tool reads this report.
- The 87 real emails have not been explained: an agent may not touch production (R-S2).
  Many are probably stored as sent.

## Evidence

```
python3 -m pytest tests/test_why_report.py tests/test_delivery_notices.py -q
cd frontend && npx vitest run src/tests/whyPage.test.tsx
```
The same queries ran on PostgreSQL 16 with 600 synthetic leads: each group's total equalled
its list and the sum of its reasons. In a browser against the real API, a notice for 87
synthetic emails moved them out of "Not sent" and into "Notices".
