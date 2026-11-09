# Admin > Sales

Vectorae's own customer book. It shows who signs up and pays for Vectorae, who
leaves and why, which plans are used, and the commission owed to the Vectorae
sales team for each customer they brought in.

This is not the **Commissions** page in the main app sidebar
(`docs/features/commissions.md`). That page is a feature for customers who
track their own clients. This page is for Vectorae's founders.

Pages: Admin Panel → **Sales** (`/admin/sales`, `/admin/sales/customers`,
`/admin/sales/team`). Code: `app/services/sales_ledger.py`,
`app/api/admin_sales.py`, `frontend/src/app/(admin)/admin/sales/`.
Migration `0112_sales_ledger`.

## Who can see it

Only growth-dashboard viewers (`require_growth_viewer`): an admin **and** on
`GROWTH_DASHBOARD_VIEWERS`, the same people who see Admin > Growth. Every read
and write is logged with who made it.

## Where the data comes from

| What | Source | Automatic |
|---|---|---|
| Customers | Every account that is not an admin, not erased, and not a sales rep's own login | Yes |
| Plan, status, trial, renewal, cancel date | `billing_subscriptions` | Yes |
| Payments | Each paid Stripe invoice (subscription or pay-per-meeting) and credit purchase is recorded in `customer_payments`, once per Stripe id. A bank transfer can be added by hand. | Yes, from Stripe |
| Why they left | The cancel step in Profile → Plan asks "Why are you leaving?" (**optional**), and Stripe's `cancellation_details` when Stripe ends a subscription | Yes, when given |
| Who chatted (setter) / who closed (closer) | The **sales account** (System setting `sales_account_email`, set on the Sales page). A customer whose sign-up email matches a lead there is credited using the Commissions rules: the setter is the earliest rep who answered or handled the lead's replies, else the lead's CRM owner; the closer is the host of the lead's last meeting before the first payment. | Yes, when matched |
| Sales reps | Members of the sales account's workspace are added automatically; others are added by hand on Sales team | Yes, plus by hand |
| Commission paid | "Mark as paid" on the customer's page | By hand |

A customer the app can't match shows **Needs assignment**, and an admin picks
the salespeople.

## Commission

* Paid **once**, on the customer's **first payment**: setter rate × first
  payment and closer rate × first payment. Default rates are 10% and 15%; each
  rep can have their own.
* Nothing is owed until the first payment exists. Renewals earn nothing.
* Rates are copied onto the customer's record when a rep is assigned, so a
  later rate change never rewrites a past sale.
* A payout can't exceed what is still owed. Once a role has been paid, its rep
  and rate can't be changed. A hand-entered payment that a payout depends on
  can't be removed, and Stripe-recorded payments can't be removed at all.

## Why the cancel reason is optional

The founder asked for a required question. It is optional because
auto-renewal and click-to-cancel rules require cancelling to be as easy as
signing up: one button and one confirmation, with no extra required step. The
question appears inside the same confirmation, and "Yes, cancel my plan"
works without an answer.

## Data retention

`customer_payments`, `cancellation_feedback`, `customer_sales` and
`sales_payouts` are exported with the customer's data and **deleted when the
customer's account is erased** (`account_erasure.DELETED`). Whether payment and
commission history must be kept after an erasure (as `billing_subscriptions`
is) is a founder/legal decision that hasn't been taken yet. `sales_reps` is
platform data, excluded from the account export.

## Known limits

* Payments made before this release are not in `customer_payments`; add them
  by hand if their commission matters.
* Chats outside the sales account (personal WhatsApp, phone) aren't seen;
  assign those customers by hand.
* Payouts are recorded, not sent.
