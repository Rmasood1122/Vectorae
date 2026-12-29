# Mailbox planner

**Page** `/mailboxes` (`frontend/src/app/(app)/mailboxes/page.tsx`) ·
**Routes** `GET /mailbox-plan`, `GET /mailbox-plan/quote`, `PUT /mailbox-plan`
(`app/api/mailbox_plan.py`) · **Service** `app/services/mailbox_plan.py` ·
**Prices and sizes** `app/core/mailbox_catalog.py` · **Migration**
`0146_mailbox_plan_mail` · **Tests** `tests/test_mailbox_plan.py`,
`frontend/src/tests/mailboxPlan.test.tsx`

## What it does

1. Shows how many emails the account can send in a week.
2. The user picks how many mailboxes they want and the name on each.
3. Each one is a mailbox they already have (connected on the same page), a new
   one that is not warmed, or a pre-warmed one with a price.
4. Saving emails the owner and every administrator: what changed, when, and what
   it affects. Saving the same plan again emails nobody.

It connects nothing, charges nothing and changes no send path (R-L1).

## How the weekly number is made

`weekly_emails` is the lower of two figures.

| Figure | Where it comes from |
|---|---|
| What the mailboxes carry | Connected SMTP mailboxes at the limit in force (`custom_smtp_service.warmup_limits`), planned ones at 25 a day once warm, times the sending days (5 while weekends are skipped) |
| What the plan is sized for | The monthly volume each plan was **priced** for in `docs/features/cost-based-pricing.md` section 3: Starter 2,400, Growth 7,200, Scale 24,000; pay per meeting 2,400 |

**No plan has an email limit in the code** (`app/core/plans.py`), so the second
figure is a guide and the page says so. Making it a limit is a pricing decision.
Free has no figure and shows none.

If the account sends from Gmail or Microsoft 365 and adds another mailbox, the
old one stops counting: the send path never falls back to it while an SMTP
mailbox exists. The page says this before the user saves.

## Warm-up: what the page must not claim

Vectorae sends no warm-up mail. Since 2026-12-29 it does limit a connected SMTP
mailbox to 10, 15 and 20 emails a day over its first 20 sending days
(`docs/features/sending-ramp.md`); the page still tells the user
to set a low limit and raise it weekly, which stays safe advice. The week-by-week table is
advice: 5, 10, 15, 20, 25 a day for a new mailbox (the ramp the code had until
2026-12-15) and 10, 15, 20, 25 for a pre-warmed one.

## Prices

    price = (vendor cost + owners' profit + $0.30) / (1 - 2.9% - 25%), rounded up to $1

25% is the sales commission on what is charged, 2.9% + $0.30 is Stripe. The
owners' profit is a founder decision of 2026-12-25, together and before income
tax: **$1 a month on a local mailbox** (`LOCAL_PROFIT_CENTS`) and **$3 on a
Google or Microsoft one** (`GOOGLE_MICROSOFT_PROFIT_CENTS`). "Local" is read as
private SMTP hosting, not Google or Microsoft.

| Option | Vendor cost | Price a month | Owners keep |
|---|---|---|---|
| Existing mailbox | none | free | none |
| New local, not warmed | $3.00 | $6 | $1.02 |
| New Google or Microsoft, not warmed | $3.00 | $9 | $3.18 |
| Pre-warmed 2 to 4 weeks | $6.00 | $13 | $3.07 |
| Pre-warmed 4 to 8 weeks | $7.00 | $15 | $3.51 |
| Pre-warmed 8+ weeks | $9.00 | $18 | $3.67 |
| Domain, per 3 mailboxes | $15.00 | $22 a year | $0.56 |

Google and Microsoft costs were read on <https://www.inboxkit.com/pricing> on
2026-12-25. The local cost is Mailforge's list price as third parties report it
(<https://woodpecker.co/blog/mailforge-pricing/>), with a 10-mailbox minimum;
it was not read on Mailforge's own page. These are list prices, not contracts.
No price was found for a pre-warmed local mailbox, so none is offered. The customer sees the price
only; cost and profit appear in the administrators' email.

## Names

The user must confirm that every name is a real person who agreed, or the
business. Outreach from an invented person has a false "From" line, which
CAN-SPAM forbids.

## Emails

One row per saved version in `mailbox_plan_changes`; the newest is the plan.
Each side (owner, administrators) has its own once-only claim, so a retry never
repeats the side that worked. The hourly `product-mail-sweep` sends what a
stopped broker or worker left behind, for 7 days.

## Not done

- **No checkout.** An administrator arranges the mailboxes by hand and must
  agree the price with the customer before billing.
- **No vendor contract**, and no lawyer or platform review. Mailbox resellers and
  warm-up networks can breach Google's and Microsoft's terms; check the chosen
  vendor before selling its mailboxes.
- The privacy policy does not mention names collected here (sealed, R-G1).
