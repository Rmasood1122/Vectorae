# Growth priced by cold-caller count (2026-12-23)

**Founder decision (2026-12-23).** Growth is no longer one price. A client
chooses how many cold callers they need, 1 or 2, and that choice sets the price:

| Cold callers | Monthly price (`COLD_CALLER_PRICE_CENTS`) |
|---|---|
| 1 | $1,420 (142,000 cents) |
| 2 | $6,260 (626,000 cents) |

Starter moved to $609/month in the same change (`TIER_PRICE_CENTS["starter"]`).

## Derivation

Both Growth prices come from the founder's worked model, not from a vendor
price list in this repository. For Starter at $609 the model shows the
owner-after-tax target was reached. For the two Growth prices the model
assumes a Stripe card rate of 2.9% + $0.30, a 25% sales commission on gross
revenue, $400/month of data and infrastructure, Pakistan minimum-wage caller
(PKR 40,000 at PKR 280/USD), a US caller at $38,329/year plus 7.65% FICA, and
owner tax placeholders (US 25%, Pakistan 30%). Those are assumptions, not
verified figures; change the number only together with this derivation.

## What is stored and how it flows

- `billing_subscriptions.cold_callers` (migration `0145_growth_cold_callers`,
  nullable, NULL for every tier except Growth) holds the chosen count.
- `POST /billing/checkout` takes `cold_callers` (1 or 2). Growth without it is
  422; any other tier with it is 422. Annual Growth is not offered (see below).
- The Stripe checkout bills the catalog price with `price_data`, never a
  configured `stripe_price_growth` id, because a fixed id cannot follow the
  caller count. The count goes into the Checkout Session and subscription
  metadata, and the webhook stores it back on the row.
- Renewals, notices and the subscription view read the stored count, so a
  renewal charges the price the client chose.

## Not in this change

- **Annual Growth.** Growth is excluded from `annual_tier`, so it is not offered
  on annual billing until an annual price per caller count is decided.
- **Calling is not cleared to sell.** GAP-CALL-01 says do-not-call law, registry
  scrubbing, telephonic-seller registration and call recording need a lawyer
  before any call. Selling the caller choice before that is a legal risk the
  founder has accepted in writing only for the price, not for the calling.
- **Pay per meeting and Scale.** Unchanged.

## Tests

- `tests/test_growth_cold_callers.py` — prices, validation, stub and live
  checkout, webhook persistence.
- `tests/test_founder_pricing.py`, `tests/test_billing.py` — the pinned prices
  moved, each with its requirement change named in the test.
- `tests/test_annual_billing*.py` — annual checkout moved to Starter, because
  Growth is not offered annually (requirement change, named in the tests).
- `frontend/src/tests/pricing.test.ts` — the payload carries the chosen count.
