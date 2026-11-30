# Cost-based pricing (2026-11-18)

**Decides** `app/core/billing_catalog.py` (`TIER_PRICE_CENTS`,
`PAY_PER_MEETING_PLAN`, `PAY_PER_MEETING_FOR_NEW_ACCOUNTS`) and the
`max_ai_spend_usd_per_day` of every sold tier in `app/core/plans.py` ·
**Tests** `tests/test_founder_pricing.py`, `tests/test_billing.py` ·
**Migration** none (prices are code, not rows).

## Problem

The 2026-11-10 prices were set without a cost model. They were wrong by one to
three orders of magnitude — Scale was **$547,520/month** — and no tier's price
was connected to what serving that account actually costs. At the same time
every tier's daily model-spend cap was an admitted placeholder
(`app/core/plans.py`, P0-5-CAPS), so the worst case an account could cost was
unrelated to what it paid.

This document fixes both together, because fixing either alone reopens the
other: a low price with a high cap loses money on a heavy account, and a cap
cut without a price cut just degrades the product.

## 1. Vendor rates — verified 2026-11-18

Every rate below was read from the vendor's own page on 2026-11-18, not from a
third-party summary. Re-verify before changing a price; these move.

| Input | Rate | Source |
|---|---|---|
| Claude Sonnet 4.6 (the configured model, `app/config.py:48`) | **$3 / MTok input, $15 / MTok output** | platform.claude.com/docs/en/about-claude/pricing |
| Voyage embeddings (`voyage-3.5-lite`) | $0.02 / MTok | docs.voyageai.com/docs/pricing |
| Hunter credits | Starter $49 / 2,000 ($0.0245 ea) · Growth $149 / 10,000 ($0.0149 ea) · Scale $299 / 25,000 ($0.01196 ea) | hunter.io/pricing |
| Resend email | Pro $20 / 50,000 (**$0.0004 / email**) · Scale $90 / 100,000 | resend.com/pricing |
| Neon Postgres | Launch, pay-as-you-go, ~$15/mo for a small database | neon.com/pricing |
| Stripe | **2.9% + $0.30** per successful US card charge; **+1.5%** international card, **+1%** currency conversion | stripe.com/pricing |
| USD → PKR | **277.3** mid-market (15–18 Nov 2026); open-market sell 279.75 | Pakistan Observer 18 Nov 2026; Valuta / Myfin 15 Nov 2026 |

**Render is the one gap.** Render's pricing page is client-rendered and its
numbers could not be read from a public source today. The compute *specs* are
confirmed (`render.com/docs/compute-plans`: Starter 0.5 CPU / 512 MB, Standard
1 CPU / 2 GB). The **$7 / $25 per month** figures for those two come from
MEMORY M-38 and a third-party post that predates Render's April 2026 plan
change, so they are treated as approximate. This matters little: the
infrastructure share is under 15% of every tier's cost, and both production
services currently run on `plan: free` (`render.yaml`).

## 2. Unit costs derived from the code

| Unit | Cost | How it is derived |
|---|---|---|
| One pipeline step | **$0.0435** | `pipeline_est_step_input_tokens` 7,000 and `pipeline_est_step_output_tokens` 1,500 (`app/config.py`) at $3/$15 per MTok |
| One full Flow-2 strategy | **$8.29** | `app/services/usage_meter.py:53` |
| Lead scoring, per lead | **$0.0015** | 2,500 in / 1,000 out per call ÷ 15 leads per call (`docs/features/f07-spend-guard.md`) |
| F-P-T-A scoring, per lead | **$0.0063** | `BATCH_SIZE = 10` with `max_tokens=3000` out and ~6,000 in per batch (`app/services/fpta_scoring.py:57,380`) |
| Hunter data, per lead | **$0.022 – $0.037** | 1.5 documented credits/lead, plus 1 more when `dataset_domain_lookup` is on (it is, by default), at the Growth per-credit rate |
| One generated message | **~$0.015** | ~2,000 in and 600–1,024 out (`app/services/network_messages.py:119`, `email_network_messages.py:352`) |
| Delivering one email | **$0.0004** | Resend Pro |

**Waste multiplier ×1.5 on lead data.** GAP-LV-01 measured 451 of 542 leads
(83%) dropped at `no_email_found`, most carrying a domain-lookup error, after
their credits were already spent. Until that is fixed, credits bought do not
equal leads usable. ×1.5 is deliberately conservative; today's measured waste
is worse.

## 3. Cost of one account per month

"Realistic use" is a working account, not an idle one and not one pinned to
its ceiling. Infrastructure is $20/account/month (Render + Neon + Upstash +
Vercel shared across a small account base).

| Tier | Assumed use | Research | Lead data | Messages | Infra | **Cost/mo** |
|---|---|---|---|---|---|---|
| Leads Only | 2 strategies, 3,000 leads, no sending | $17 | $113 | — | $20 | **~$150** |
| Starter | 2 strategies, 1,000 leads, 2,400 messages | $17 | $57 | $37 | $20 | **~$130** |
| Growth | 4 strategies, 3,000 leads, 7,200 messages | $33 | $170 | $111 | $20 | **~$334** |
| Scale | 10 strategies, 10,000 leads, 24,000 messages | $83 | $567 | $370 | $20 | **~$1,040** |

## 4. Cost of one booked meeting

No meeting has ever been booked through this system — the one production
strategy is at `paused_manual` with 542 leads and zero outcomes — so the
conversion rate is **not measured**, it is taken from published 2026 cold-email
benchmarks. Those benchmarks disagree: medians run from 0.34% to 0.45% of
contacts booking, roughly **3–6 meetings per 1,000 contacts**, with
signal-triggered sends higher and strict net-new cold lists lower.

**Assumption used: 4 meetings per 1,000 leads — one meeting per 250 leads.**
This is the single weakest number in this document. Replace it with measured
data as soon as meetings exist, and re-derive the per-meeting price.

| Line | Amount |
|---|---|
| 250 leads researched, scored and verified (×1.5 waste) | $14.18 |
| 600 generated and delivered messages | $9.24 |
| Share of one strategy's research ($8.29 over 1,000 leads) | $2.07 |
| Infrastructure share | $2.00 |
| **Delivery cost of one meeting** | **~$27.50 → priced at $30** |

## 5. The prices

| Plan | Price | Cost | Gross margin | Margin in PKR @ 277.3 |
|---|---|---|---|---|
| Leads Only | **$229/mo** | ~$150 | $79 | ~21,900 |
| Starter | **$279/mo** | ~$130 | $149 | ~41,300 |
| Growth | **$549/mo** | ~$334 | $215 | ~59,600 |
| Scale | **$1,599/mo** | ~$1,040 | $559 | ~155,000 |
| Pay per meeting | **$109/meeting**, $0/mo | $30 + $3.46 Stripe | $75.54 | **~20,947** |

**These are the 2026-11-18 cost-derived prices, NOT the prices sold today.**
Every monthly tier was raised a flat +$200 on 2026-11-26 (section 8): the
prices in code are Leads Only **$459**, Starter **$479**, Growth **$749**,
Scale **$1,799** (`app/core/billing_catalog.py:107-110`), with gross margin
correspondingly +$200 (leads_only $309, starter $349, growth $415, scale
$759 — `app/core/billing_catalog.py:104-106`). The Price column above is kept
as the derivation because each row reads `Price = Cost + Gross margin`; the
Cost column is still current. Note the Leads Only row's **$229** was superseded
by $259 before launch and never sold — section 8's table has the right figure.
Quote any live price from `billing_catalog.py`, never from this table.

Annual is unchanged in form: `ANNUAL_MONTHS_CHARGED = 10`, so a year costs ten
months of the new monthly price.

### Why $109 per meeting

The founder's target is **PKR 20,000 net per booked meeting**. Working back:
PKR 20,000 ÷ 277.3 = $72.12 net, plus $30 delivery cost, plus Stripe's 2.9% +
$0.30, lands at $105.7. Priced at **$109**, which nets $75.54 = PKR 20,947 and
keeps the target intact down to a USD/PKR rate of **264.7**.

Three things to watch:
- **The target is in PKR, the charge is in USD.** A stronger rupee cuts the
  margin. Below 264.7 this price stops meeting the target.
- **An international card costs 1.5% more, and currency conversion another
  1%.** Worst case is **5.4% + $0.30 = $6.19** rather than $3.46, so the net
  falls to $72.81 = **PKR 20,191** — still above target, but only just. The
  target then breaks at a rate of **274.7** instead of 264.8, and today's rate
  is 277.3. In other words there is roughly **1% of headroom** on a non-US
  card versus about 5% on a US one. If most customers turn out to be non-US,
  **$115 restores the buffer** ($78.49 net = PKR 21,765, breaking at 254.8);
  do not absorb the difference.
- $109 is well under the **$150–$300** an outsourced appointment setter charges
  per qualified meeting, so the plan is competitive on its own terms.

Break-even against the monthly ladder: Starter at $279 equals **3** meetings
($327) — so pay-per-meeting is cheaper for anyone booking two or fewer a month,
and monthly is cheaper above that. Monthly stays the Recommended option.

## 6. The cap rule (the part that makes the prices hold)

> **A sold tier's `max_ai_spend_usd_per_day` × 30 must not exceed that tier's
> monthly price.**

An account that runs flat out at its cap every day of the month still cannot
cost more in model spend than it pays. Before this change Starter's $25/day
allowed $750/month of model spend; against the then-new $279 price that is 269%
of revenue (against today's $479 it would be 157%).

| Tier | Cap before | Cap now | Worst-case month | Price |
|---|---|---|---|---|
| Free | $10/day | **$9/day** | $270 | $0 — see Known gaps |
| Leads Only | $25/day | **$7/day** | $210 | $229 |
| Starter | $25/day | **$9/day** | $270 | $279 |
| Growth | $60/day | **$18/day** | $540 | $549 |
| Scale | $150/day | **$53/day** | $1,590 | $1,599 |
| Pay per meeting | $60/day | **$12/day** | $360 | $0/mo + $109/meeting |

The Price column here is also the 2026-11-18 derivation, not what is sold: the
sold prices are $459 / $479 / $749 / $1,799 (section 8,
`app/core/billing_catalog.py:107-110`). **The caps did not change**, so
`cap × 30 <= price` holds with more room than the table shows, which is why
the figures are left as the tighter case they were checked against.

Every cap still allows at least one full Flow-2 strategy launch ($8.29) a day.
`pro` and `enterprise` are untouched: neither is sold, and both exist so
accounts already on them keep what they have.

Pay per meeting gets the strictest treatment relative to its revenue, because
it has **no monthly fee** — the cap is the only thing bounding what an account
costs before it books anything. $360/month of ceiling against roughly $436 of
expected bookings (4 × $109) at the benchmark rate.

## 7. Known gaps — reported, not fixed here (R-C1)

1. **The free tier is still an uncapped monthly hole.** $9/day is $270/month of
   model spend on an account that pays nothing. A daily cap cannot fix this;
   it needs a monthly or lifetime free-tier budget, which does not exist in
   `app/core/plans.py`. Aligning free to Starter's cap only removes the
   inversion this change would otherwise have created.
2. **Only AI spend is capped per account.** Hunter credits and Resend sends are
   bounded per *strategy* (`max_leads_per_strategy`), not per account per
   month, and lead data is the single largest cost line in every tier. A heavy
   account can still exceed its tier's data budget. A monthly data quota is the
   durable fix.
3. **The conversion rate is an assumption, not a measurement** (section 4).
4. **The ×1.5 data-waste multiplier is a patch over GAP-LV-01.** Fixing the
   domain-lookup failure lowers the real cost of every tier and of every
   meeting; re-derive these numbers when it is fixed.
5. **Render's dollar prices are unverified** (section 1).
6. **Existing subscribers are not re-priced by this change.** A live
   subscription carries its own `price_unit_amount_cents`; what happens to
   accounts already paying the old prices is a founder decision, not a code one.

## 8. Founder change 2026-11-26: every tier +$200/month

On 2026-11-26 the founders raised every sold monthly tier by a flat $200 on
top of the cost-based prices above. The cost model in sections 1–6 did not
change; the extra $200 is margin.

| Tier | 2026-11-18 | 2026-11-26 | Annual (×10) | Cap × 30 |
|---|---|---|---|---|
| Leads Only | $259 | **$459** | $4,590 | $249 |
| Starter | $279 | **$479** | $4,790 | $270 |
| Growth | $549 | **$749** | $7,490 | $540 |
| Scale | $1,599 | **$1,799** | $17,990 | $1,590 |

The cap rule (section 6) still holds with more room, so the caps are
unchanged. Pay per meeting stays at $0/month + $109 per meeting in code: a
monthly fee on it is not implemented, because nothing in the billing path
charges `monthly_fee_cents` (pay per meeting is a saved card charged per
meeting, not a subscription), so showing one would advertise a charge the
checkout never makes (D1/D4). Because the per-meeting price did not move, the
point where Starter becomes cheaper than pay per meeting moved from three
meetings a month to five. Gap 6 in section 7 applies again: existing
subscribers keep their stored `price_unit_amount_cents`.
