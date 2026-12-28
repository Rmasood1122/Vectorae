"""Mailbox sizing and prices for the mailbox planner, as code.

Spec: docs/features/mailbox-planner.md. Like app/core/billing_catalog.py, a
price changes by a deploy, and the page and the email read this one module.

PRICES ARE QUOTES. Nothing here is charged by the software: a saved plan emails
the owner and the administrators, and a person arranges the mailboxes.

PRICE = (vendor cost + owners' profit + Stripe's fixed fee)
        / (1 - Stripe's percentage - sales commission), rounded UP to a dollar,
so the owners keep at least `profit_cents` on every mailbox, every month,
before income tax. Rounding up means it is never less than the target.

Vendor cost (read on the vendor's own page, 2026-12-25, inboxkit.com/pricing):
fresh mailbox $3.00 a month; pre-warmed $6.00 (2-4 weeks of history), $7.00
(4-8 weeks), $9.00 (8+ weeks); domain fee $15 for a .com. A local (private SMTP)
mailbox: $3.00, Mailforge's list price as reported by third parties on
2026-12-25, not read on its own page. Re-check before changing a price.
"""
from __future__ import annotations

from typing import Any

#: Founder decision, 2026-12-25: what the owners keep, together, per provisioned
#: mailbox per month, before income tax. $1 on a local mailbox (private SMTP
#: hosting), $3 on a Google or Microsoft one. The only place it is set.
LOCAL_PROFIT_CENTS = 100
GOOGLE_MICROSOFT_PROFIT_CENTS = 300
#: Stripe, US card: 2.9% + $0.30. Sales commission: 25% of what is charged.
STRIPE_FIXED_CENTS = 30
STRIPE_PER_MILLE = 29
COMMISSION_PER_MILLE = 250

EXISTING, LOCAL, FRESH = "existing", "local", "fresh"
PREWARMED_2_4, PREWARMED_4_8, PREWARMED_8 = "prewarmed_2_4", "prewarmed_4_8", "prewarmed_8"

#: One domain carries at most this many mailboxes; its fee is a yearly cost.
MAILBOXES_PER_DOMAIN = 3
DOMAIN_COST_CENTS = 1500

#: Campaign emails a day one mailbox should send once warm. Equal to the
#: default daily limit of a connected mailbox (app/api/smtp_accounts.py).
WARM_DAILY = 25
_NEW_RAMP = (5, 10, 15, 20, WARM_DAILY)
_PREWARMED_RAMP = (10, 15, 20, WARM_DAILY, WARM_DAILY)
RAMP_WEEKS = 5

#: Monthly emails each plan was PRICED for (docs/features/cost-based-pricing.md
#: section 3; pay per meeting: 600 messages x 4 meetings). A guide, not a limit:
#: no plan has an email cap in app/core/plans.py. Absent = no figure exists.
PLAN_MONTHLY_EMAILS = {"starter": 2400, "growth": 7200, "scale": 24000,
                       "pay_per_meeting": 2400}

KINDS: dict[str, dict[str, Any]] = {
    EXISTING: {"label": "A mailbox I already have", "cost_cents": 0,
               "profit_cents": 0,
               "ramp": (WARM_DAILY,) * RAMP_WEEKS,
               "note": "Free. You connect it yourself. If it has never sent outreach, "
                       "treat it as new and warm it up first."},
    LOCAL: {"label": "New local mailbox, not warmed", "cost_cents": 300,
            "profit_cents": LOCAL_PROFIT_CENTS, "ramp": _NEW_RAMP,
            "note": "Private email hosting, not Google or Microsoft. Needs about 2 to 4 "
                    "weeks of warm-up before full volume."},
    FRESH: {"label": "New Google or Microsoft mailbox, not warmed", "cost_cents": 300,
            "profit_cents": GOOGLE_MICROSOFT_PROFIT_CENTS, "ramp": _NEW_RAMP,
            "note": "Needs about 2 to 4 weeks of warm-up before full volume."},
    PREWARMED_2_4: {"label": "Pre-warmed Google or Microsoft, 2 to 4 weeks of history",
                    "cost_cents": 600,
                    "profit_cents": GOOGLE_MICROSOFT_PROFIT_CENTS, "ramp": _PREWARMED_RAMP,
                    "note": "Can send in week 1, starting slowly."},
    PREWARMED_4_8: {"label": "Pre-warmed Google or Microsoft, 4 to 8 weeks of history",
                    "cost_cents": 700,
                    "profit_cents": GOOGLE_MICROSOFT_PROFIT_CENTS, "ramp": _PREWARMED_RAMP,
                    "note": "Can send in week 1, starting slowly."},
    PREWARMED_8: {"label": "Pre-warmed Google or Microsoft, 8 or more weeks of history",
                  "cost_cents": 900,
                  "profit_cents": GOOGLE_MICROSOFT_PROFIT_CENTS, "ramp": _PREWARMED_RAMP,
                  "note": "Can send in week 1, starting slowly."},
}


def _charge(cost_cents: int, profit_cents: int) -> int:
    """The whole-dollar price, in cents, that covers cost, fees and profit."""
    keep = 1000 - STRIPE_PER_MILLE - COMMISSION_PER_MILLE
    needed = (cost_cents + profit_cents + STRIPE_FIXED_CENTS) * 1000
    return -(-needed // (keep * 100)) * 100


def monthly_price_cents(kind: str) -> int:
    """What the customer pays a month for one mailbox of `kind`."""
    spec = KINDS[kind]
    return _charge(spec["cost_cents"], spec["profit_cents"]) if spec["cost_cents"] else 0


def domain_price_cents() -> int:
    """One domain for a year, passed on at cost plus fees."""
    return _charge(DOMAIN_COST_CENTS, 0)


def net_profit_cents(price_cents: int, cost_cents: int) -> int:
    """What the owners keep of one charge, before income tax (rounded down)."""
    keep = 1000 - STRIPE_PER_MILLE - COMMISSION_PER_MILLE
    return price_cents * keep // 1000 - STRIPE_FIXED_CENTS - cost_cents


def options() -> list[dict[str, Any]]:
    """The choices as a CUSTOMER sees them: a price, never a cost or a profit."""
    return [{"kind": kind, "label": spec["label"], "note": spec["note"],
             "monthly_price_cents": monthly_price_cents(kind)}
            for kind, spec in KINDS.items()]
