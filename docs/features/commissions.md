# Commissions

One place that shows, for every won client: the employee who chatted with them,
the employee who closed the meeting, what the client has paid, and how much
commission each person is owed or has already been sent. Amounts are in USD
(or the deal's own currency).

Page: **Commissions** in the app navigation (`/commissions`).
Code: `app/services/commissions.py`, `app/api/commissions.py`,
`frontend/src/app/(app)/commissions/page.tsx`. Migration `0111_commissions`.

## Where the data comes from

| Field | Source | Automatic |
|---|---|---|
| Client, contact | The deal's lead (company, name, email) | Yes |
| Deal value, close date | The won deal (`deals`) | Yes |
| **Chatted with the client** (setter) | The earliest of: a Reply Copilot answer the employee approved or copied for the lead, or a reply from the lead they marked handled in the Inbox. If neither exists, the lead's CRM owner. | Yes |
| **Closed the meeting** (closer) | The host of the lead's last meeting on or before the close date (any meeting if none is that early) | Yes |
| Employees | Everyone on the workspace (Team page) is added automatically; others can be added by name | Yes |
| Client paid | Bank transfers recorded by a manager (amount, date, bank reference) | Entered by hand |
| Commission owed | Calculated: amount the client has paid × the employee's rate | Yes |
| Commission sent | Recorded by a manager with "Mark as sent" | Entered by hand |

When the app cannot find who chatted or who closed, the line shows **Needs
assignment** and a manager picks the employee. Picking one by hand is recorded
as `manual`.

Inside a workspace, the Inbox and Reply Copilot record the member who clicked.
Before this feature they recorded the workspace owner, so for those older
records the setter is the owner.

## Rules

* Only deals in stage **won** appear. A record is created the first time the
  ledger is opened after the deal is won; nothing needs to be set up.
* Default rates: **10%** for chatting (setter), **15%** for closing (closer).
  Each employee can have their own rates. The rate is copied onto the deal
  when its record is created, so changing a rate later only affects deals won
  after the change.
* Commission is earned only on money the client has actually paid. If a
  client has paid half the deal, half of each person's commission is owed now;
  the rest unlocks when the balance arrives.
* A payment cannot exceed what the client still owes. A payout cannot exceed
  what is earned and not yet sent. A payment that a payout depends on cannot be
  removed until that payout is removed.
* Once commission has been sent to a person for a deal, that deal's setter or
  closer (and rate) for that role can no longer be changed.
* Money is stored as integer cents and rates as basis points (1000 = 10%).

## Statuses

Client payment: **Paid**, **Partially paid**, **Unpaid**, **Overdue** (past the
due date and not fully paid).

Commission payout: **Awaiting client payment** (nothing paid yet),
**Pending payout** (earned, not all sent), **Distributed** (everything earned
has been sent).

## Who can do what

| Role | Sees | Can change |
|---|---|---|
| Owner, manager | Every client and every employee | Employees and rates, setter/closer, invoice details, payments, payouts |
| SDR, viewer | Only the deals they are on, and only their own commission | Nothing |

The API enforces this (`app/api/commissions.py`); the page only hides controls.

## API

All amounts are integer cents.

* `GET /commissions/ledger`: summary and one row per won deal
* `GET /commissions/team`: per-employee totals
* `POST /commissions/members`, `PATCH /commissions/members/{id}`
* `PATCH /commissions/records/{id}`: setter, closer, rates, invoice ref, due date, notes
* `POST /commissions/records/{id}/payments`, `DELETE .../payments/{payment_id}`
* `POST /commissions/records/{id}/payouts` (no amount = everything owed now),
  `DELETE .../payouts/{payout_id}`

## Data retention

The four tables are included in the account data export and deleted with the
account (`app/services/account_export.py`, `app/services/account_erasure.py`).
They are the account's own business records, not Vectorae billing records.

## Not automated (yet)

* Bank transfers from clients are not read from the bank: a manager records
  them. Clients paying by Stripe could be marked paid automatically later.
* Payouts to employees are not sent by the app: a manager records them after
  paying.
* Chats that happen outside the app (personal WhatsApp, phone) are not seen;
  assign those deals by hand.
