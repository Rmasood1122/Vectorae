"""The price list — two ways to pay, as code (Section E).

Like app/core/plans.py, prices are code rather than rows: they change rarely,
a deploy is the right review gate for a price change, and a pricing page that
reads the same module the checkout charges from cannot advertise a number the
checkout does not charge.

OPTION 1 — MONTHLY SUBSCRIPTION (the Recommended option)
  Four tiers (Starter, Growth, Scale, Leads Only), each with a free trial and
  each at the fixed monthly price in TIER_PRICE_CENTS. Each tier's ENTITLEMENTS are the matching
  key in app/core/plans.py::PLANS -- and every limit advertised here is one the
  code already enforces there (strategies, leads per strategy, sequence steps,
  channels, A/B and multi-variate testing, analytics history). Nothing is sold
  that the product does not police.

OPTION 1b — ANNUAL SUBSCRIPTION (flag `annual_billing_enabled`, default off)
  The same four tiers and the same entitlements, billed once a year at
  monthly price x ANNUAL_MONTHS_CHARGED (Stripe interval "year"). Auto-renews
  yearly until cancelled; see docs/features/annual-billing.md for the
  disclosure, consent, notices and cancel path the auto-renewal laws need.

OPTION 2 — PAY PER MEETING BOOKED (open to new accounts again, 2026-11-18)
  No monthly fee. One charge per prospect who books a meeting through the
  platform, held for a cancellation grace period first and charged once per
  prospect. Metered by app/services/usage_meter.py::record_meeting_usage.

Prices are integer US cents, the unit Stripe charges in.
See BUILD_DECISIONS.md (Section E) for how the numbers were chosen.
"""

from __future__ import annotations

from typing import Any

CURRENCY = "usd"
# FOUNDER DECISION (2026-11-10): no free trial. A monthly or annual checkout
# charges the card at checkout. 0 means "no trial" everywhere (billing.py
# trial_end_for, checkout_terms, and Stripe gets no trial_period_days). The
# only remaining trial is the pilot-safe one: an account with an ACTIVE F09
# pilot is still not charged before the pilot's verdict.
TRIAL_DAYS = 0

MONTHLY = "monthly"
ANNUAL = "annual"
PAY_PER_MEETING = "pay_per_meeting"
BILLING_MODELS = (MONTHLY, ANNUAL, PAY_PER_MEETING)
# The models that are a Stripe subscription with a trial, a period end and
# cancel-at-period-end. Pay per meeting is a saved card, charged per meeting.
SUBSCRIPTION_MODELS = (MONTHLY, ANNUAL)

# FOUNDER PRICING DECISION TO CONFIRM (docs/features/annual-billing.md):
# an annual plan costs this many months of the monthly price -- 10 = "two
# months free". THE ONLY PLACE the annual price is defined; the pricing page,
# checkout, Stripe price_data and the renewal notices all read it.
ANNUAL_MONTHS_CHARGED = 10
# Stub mode's period for an annual plan (Stripe decides the real one).
ANNUAL_PERIOD_DAYS = 365
MONTHLY_PERIOD_DAYS = 30

# Auto-renewal notices (needs founder/legal confirmation -- see the spec):
#   RENEWAL_NOTICE_DAYS  annual renewal reminder, inside California ARL's
#                        15-45 days (terms of 1 year+) and NY GOL 5-903's
#                        15-30 days
#   NOTICE_LATE_DAYS     a renewal notice sent with fewer days left than this
#                        is outside the NY window: still sent, logged as late
#   TRIAL_NOTICE_DAYS    trial-ending notice, inside California ARL's 3-21
#                        days for trials longer than 31 days
#   LONG_TRIAL_DAYS      a trial longer than this gets the trial notice even
#                        on a monthly plan (only a pilot-extended trial is)
RENEWAL_NOTICE_DAYS = 30
NOTICE_LATE_DAYS = 15
TRIAL_NOTICE_DAYS = 7
LONG_TRIAL_DAYS = 31

# The version of the auto-renewal disclosure the pricing page shows next to
# the consent checkbox (frontend/src/lib/pricing.ts RENEWAL_DISCLOSURE_VERSION
# -- a test pins that the two are equal). A checkout must echo it back; the
# consent stored on the subscription records which wording was agreed to.
# Bump BOTH when the disclosure wording changes.
DISCLOSURE_VERSION = "2026-11-10.1"

# FOUNDER PRICING DECISION (2026-11-18, supersedes 2026-11-10): every price is
# COST-BASED -- the measured cost of serving ONE account for a month at
# realistic use, plus a stated margin. The 2026-11-10 numbers were set without
# a cost model and were wrong by one to three orders of magnitude (Scale was
# $547,520/mo). The full derivation, every vendor rate and its source, and the
# arithmetic per tier are in docs/features/cost-based-pricing.md -- change a
# number here only together with that document.
#
# Cost/mo at realistic use (that doc, 2026-11-18) -> price -> gross margin:
#   leads_only  ~$150 -> $259  (+$109; its $8.30/day cap is a product
#                              floor, see plans.py, and 30 x it is $249)
#   starter     ~$130 -> $279  (+$149)
#   growth      ~$334 -> $549  (+$215)
#   scale     ~$1,040 -> $1,599 (+$559)
# Each tier's max_ai_spend_usd_per_day in app/core/plans.py is set so that a
# runaway account's WORST-CASE month (cap x 30) still does not exceed its
# price. Raising a cap without raising the price here reopens that hole.
# Change a price here and the pricing page, checkout, Stripe price_data and
# the renewal notices all follow.
#
# FOUNDER PRICING DECISION (2026-11-26): every sold tier +$200/month on top of
# the 2026-11-18 cost-based price, so gross margin per tier grows by $200
# (leads_only +$309, starter +$349, growth +$415, scale +$759). The cap rule
# (cap x 30 <= price) still holds with more room; the caps are unchanged.
# FOUNDER PRICING DECISION (2026-12-23): Growth is priced by the number of cold
# callers the client needs (1 or 2), not by one fixed price. The caller count is
# stored on the subscription (billing_subscriptions.cold_callers) so renewals and
# webhooks charge the same price the client chose.
COLD_CALLER_TIER = "growth"
COLD_CALLER_PRICE_CENTS: dict[int, int] = {
    1: 142_000,                # $1,420 with one cold caller
    2: 626_000,                # $6,260 with two cold callers
}

TIER_PRICE_CENTS: dict[str, int] = {
    "starter": 60_900,         # $609 (founder, 2026-12-23; was $479)
    "growth": 142_000,         # $1,420 = the 1-cold-caller price (see COLD_CALLER_PRICE_CENTS)
    "scale": 179_900,          # $1,799 (was $1,599)
    "leads_only": 45_900,      # $459 (was $259)
}


# Order matters: it is the ladder the page renders. These are the tiers a NEW
# checkout may buy.
MONTHLY_TIERS: list[dict[str, Any]] = [
    {
        "id": "starter",
        "name": "Starter",
        "price_cents": TIER_PRICE_CENTS["starter"],
        "tagline": "For a founder running outbound themselves.",
        "plan": "starter",
    },
    {
        "id": "growth",
        "name": "Growth",
        "price_cents": TIER_PRICE_CENTS["growth"],
        "tagline": "For a small team adding LinkedIn to email.",
        "plan": "growth",
        "cold_caller_options": [
            {"cold_callers": n, "price_cents": COLD_CALLER_PRICE_CENTS[n]}
            for n in sorted(COLD_CALLER_PRICE_CENTS)],
    },
    {
        "id": "scale",
        "name": "Scale",
        "price_cents": TIER_PRICE_CENTS["scale"],
        "tagline": "For an agency running every channel at volume.",
        "plan": "scale",
    },
    {
        "id": "leads_only",
        "name": "Leads Only",
        "price_cents": TIER_PRICE_CENTS["leads_only"],
        "tagline": "Researched, scored leads. You run the outreach yourself.",
        "plan": "leads_only",
    },
]

# No longer sold (2026-11-09) but still billed: an account subscribed before
# the change keeps its tier, so webhooks, plan sync and renewal notices still
# resolve it. Never offered on the page or accepted by a new checkout.
LEGACY_TIERS: list[dict[str, Any]] = [
    {
        "id": "enterprise",
        "name": "Enterprise",
        "price_cents": 149_900,
        "tagline": "No caps on campaigns, leads or API throughput.",
        "plan": "enterprise",
    },
]

# FOUNDER DECISION (2026-11-18): pay per meeting is OPEN to new accounts
# again. It was closed on 2026-11-09 because its $179 price had no cost model
# behind it; it is re-opened at a price derived from the measured cost of
# producing one booked meeting (docs/features/cost-based-pricing.md).
PAY_PER_MEETING_FOR_NEW_ACCOUNTS = True

PAY_PER_MEETING_PLAN: dict[str, Any] = {
    "id": PAY_PER_MEETING,
    "name": "Pay per meeting",
    "monthly_fee_cents": 0,
    # FOUNDER PRICING DECISION (2026-11-18): $109 per booked meeting.
    #   -$30.00  delivery cost of one meeting (250 leads researched, verified
    #            and sequenced; docs/features/cost-based-pricing.md section 4)
    #   -$3.46   Stripe (2.9% + $0.30 on $109)
    #   =$75.54  net, which is PKR 20,947 at USD/PKR 277.3 (2026-11-18).
    # The founder's target is PKR 20,000 net per meeting; this price holds
    # that target down to USD/PKR 264.7. It also sits below the $150-$300 a
    # outsourced appointment setter charges per qualified meeting.
    # Re-check the FX assumption before changing it: the target is in PKR and
    # Stripe charges in USD, so a stronger rupee erodes the margin.
    "price_per_meeting_cents": 10_900,
    # A meeting cancelled inside this window is never charged. Measured from
    # the meeting's own scheduled end time, not from when it was booked
    # (GAP-PRICE-05) -- so a meeting booked two weeks out is charged 48h
    # after it would have been HELD, covering the common "held, then marked
    # a no-show or cancelled the next morning" case without holding revenue
    # for long. When no scheduled time is on record, it falls back to 48h
    # after the booking itself.
    "grace_hours": 48,
    "tagline": "Pay only when a prospect books a meeting through Vectorae.",
    "plan": PAY_PER_MEETING,
}

_SOLD = {tier["id"]: tier for tier in MONTHLY_TIERS}
_TIERS = {**{tier["id"]: tier for tier in LEGACY_TIERS}, **_SOLD}


def monthly_tier(tier_id: str | None) -> dict[str, Any] | None:
    """Any tier an account can be on, sold or legacy (webhooks, plan sync,
    notices). A new checkout uses sellable_tier instead."""
    return _TIERS.get((tier_id or "").strip().lower())


def sellable_tier(tier_id: str | None) -> dict[str, Any] | None:
    """A tier a NEW checkout may buy: MONTHLY_TIERS only, never a legacy one."""
    return _SOLD.get((tier_id or "").strip().lower())


def annual_tier(tier_id: str | None) -> dict[str, Any] | None:
    """A tier that can be bought yearly (sold, with a monthly price). Growth is
    priced by its cold-caller count, which an annual checkout does not carry yet,
    so it is not offered yearly (2026-12-23)."""
    tier = sellable_tier(tier_id)
    if tier is None or tier["id"] == COLD_CALLER_TIER:
        return None
    return tier if int(tier["price_cents"]) > 0 else None


def cold_callers_valid(tier_id: str | None, cold_callers: int | None) -> bool:
    """Whether a checkout's caller count is one the tier offers. Only Growth
    takes one; every other tier must carry none."""
    if (tier_id or "").strip().lower() != COLD_CALLER_TIER:
        return cold_callers is None
    return cold_callers in COLD_CALLER_PRICE_CENTS


def monthly_price_cents(tier_id: str | None, cold_callers: int | None = None) -> int | None:
    """One month's price for a sold or legacy tier, given the caller count for
    Growth. None when the tier is unknown or Growth has no valid caller count."""
    tier = monthly_tier(tier_id)
    if tier is None:
        return None
    if tier["id"] == COLD_CALLER_TIER:
        return COLD_CALLER_PRICE_CENTS.get(cold_callers) if cold_callers is not None else None
    return int(tier["price_cents"])


def annual_price_cents(tier_id: str | None, cold_callers: int | None = None) -> int | None:
    tier = annual_tier(tier_id)
    if tier is None:
        return None
    monthly = monthly_price_cents(tier_id, cold_callers)
    return monthly * ANNUAL_MONTHS_CHARGED if monthly is not None else None


def price_cents(billing_model: str, tier_id: str | None,
                cold_callers: int | None = None) -> int | None:
    """What one billing period of a subscription costs, or None."""
    if billing_model == ANNUAL:
        return annual_price_cents(tier_id, cold_callers)
    if billing_model == MONTHLY:
        return monthly_price_cents(tier_id, cold_callers)
    return None


def interval_for(billing_model: str) -> str:
    """The Stripe recurring interval of a subscription model."""
    return "year" if billing_model == ANNUAL else "month"


def annual_tiers() -> list[dict[str, Any]]:
    out = []
    for tier in MONTHLY_TIERS:
        if annual_tier(tier["id"]) is None:
            continue
        annual = annual_price_cents(tier["id"])
        out.append({
            "id": tier["id"], "name": tier["name"], "tagline": tier["tagline"],
            "plan": tier["plan"], "monthly_price_cents": int(tier["price_cents"]),
            "annual_price_cents": annual,
            # Rounded half-up to the cent, for display only: Stripe charges
            # annual_price_cents once a year.
            "monthly_equivalent_cents": (annual * 2 + 12) // 24,
            "savings_cents": int(tier["price_cents"]) * 12 - annual,
            "months_charged": ANNUAL_MONTHS_CHARGED,
        })
    return out


def plan_for(billing_model: str, tier_id: str | None) -> str | None:
    """The app/core/plans.py key a paid selection grants, or None if invalid.
    Annual grants exactly what the same monthly tier grants."""
    if billing_model == PAY_PER_MEETING:
        return PAY_PER_MEETING_PLAN["plan"]
    if billing_model == MONTHLY:
        tier = monthly_tier(tier_id)
        return tier["plan"] if tier else None
    if billing_model == ANNUAL:
        # Any tier, sold or legacy: an account already on a legacy annual
        # tier keeps its plan. Whether a NEW annual checkout may buy the tier
        # is annual_tier's question (app/services/billing.py _validate).
        tier = monthly_tier(tier_id)
        return tier["plan"] if tier else None
    return None


def meeting_price_cents() -> int:
    return int(PAY_PER_MEETING_PLAN["price_per_meeting_cents"])


def catalog(*, annual_enabled: bool = False) -> dict[str, Any]:
    """The full price list with each tier's enforced entitlements attached.
    The `annual` block is present only when annual billing is offered."""
    from app.core.plans import PLANS  # noqa: PLC0415

    def _limits(plan_key: str) -> dict[str, Any]:
        plan = PLANS[plan_key]
        return {key: plan[key] for key in (
            "max_strategies", "max_leads_per_strategy", "max_sequence_steps",
            "channels", "ab_testing", "multi_variate", "playbook_access",
            "website_builder", "max_site_pages", "analytics_history_days")}

    out = {
        "currency": CURRENCY,
        "trial_days": TRIAL_DAYS,
        "annual_available": bool(annual_enabled),
        "renewal_disclosure_version": DISCLOSURE_VERSION,
        "recommended": MONTHLY,
        "monthly": {
            "id": MONTHLY,
            "name": "Monthly subscription",
            "recommended": True,
            "tiers": [{**tier, "trial_days": TRIAL_DAYS, "limits": _limits(tier["plan"])}
                      for tier in MONTHLY_TIERS],
        },
        "pay_per_meeting": {**PAY_PER_MEETING_PLAN, "recommended": False,
                            "offered": PAY_PER_MEETING_FOR_NEW_ACCOUNTS,
                            "limits": _limits(PAY_PER_MEETING_PLAN["plan"])},
    }
    if annual_enabled:
        out["annual"] = {
            "id": ANNUAL,
            "name": "Annual subscription",
            "months_charged": ANNUAL_MONTHS_CHARGED,
            "term_months": 12,
            "renewal_notice_days": RENEWAL_NOTICE_DAYS,
            "tiers": [{**tier, "trial_days": TRIAL_DAYS, "limits": _limits(tier["plan"])}
                      for tier in annual_tiers()],
        }
    return out
