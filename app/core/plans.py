"""
Plan definitions and enforcement layer.

Plans are defined as code — not in the DB — so they're deployable without
migrations. Plan definitions rarely change; plan upgrades (writing to users.plan)
are the DB operation.

Enforcement returns HTTP 402 with structured body so the frontend can show
an "Upgrade your plan" modal immediately without additional API calls:
    {
        "error": "plan_limit_exceeded",
        "limit": "max_strategies",
        "current_plan": "free",
        "upgrade_to": "starter",
        "message": "Free plan allows 3 strategies. You have 3."
    }

Usage in route handlers:
    from app.core.plans import plan_requires, PlanGate

    @router.post("/products/{id}/strategies")
    async def create_strategy(
        ...,
        _gate: None = Depends(PlanGate("ab_testing")),
    ):
        ...

    # Or for count-based limits:
    check_plan_limit(user, "max_strategies", current_count=3)
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import Depends, HTTPException

from app.core.logging import get_logger

logger = get_logger("core.plans")

# ---------------------------------------------------------------------------
# Plan definitions (canonical — single source of truth)
# ---------------------------------------------------------------------------

# max_ai_spend_usd_per_day (P0-5): the most model spend one ACCOUNT may run up
# per UTC day across its pipelines, verification and lead scoring, enforced
# before each model call by app/services/usage_meter.py. Every plan has a
# finite number on purpose -- "unlimited" here is the $398/day-per-free-account
# hole the audit found.
#
# FOUNDER DECISION (2026-11-18, PRICE-COST): on every SOLD tier the cap is no
# longer a placeholder. It is set so that cap x 30 does not exceed that tier's
# monthly price in app/core/billing_catalog.py -- i.e. an account that runs
# flat out at its cap every single day of the month still cannot cost more in
# model spend than it pays. Before this, Starter's $25/day allowed $750/mo of
# model spend against a price the founders then set at $2,115; at the new
# cost-based $279 price that same cap would have been a 269%-of-revenue hole.
# A typical full Flow-2 strategy costs about $8.29, so each sold tier's cap
# still allows at least one full strategy launch per day.
# Derivation and the cost model: docs/features/cost-based-pricing.md.
# RAISE A CAP ONLY TOGETHER WITH THE PRICE. `free`, `pro` and `enterprise`
# are untouched here and are still the pre-2026-11-18 placeholders.
# The most steps one sequence can have, on any plan: the API refuses more
# (app/api/sequences.py SequenceCreate / StepIn). Plans used to say -1
# ("Unlimited") here while the API capped at 20 (product defect #18).
SEQUENCE_STEP_CAP = 20

# Product defect #18: `api_rate_limit_multiplier` was removed from every plan.
# Nothing read it, and scaling the rate limits by plan would loosen the
# cost-protecting limits (e.g. 2 strategies/hour) with no stated intent.
# `analytics_history_days` is enforced on the analytics time series
# (app/api/analytics.py); `multi_variate` gates GET /strategies/{id}/mv-results.
PLANS: dict[str, dict[str, Any]] = {
    "free": {
        "max_strategies": 3,
        # Never above the LOWEST paid cap (Leads Only's $8.30): a free account
        # must not be allowed more model spend than any paying one. Still one
        # full Flow-2 strategy (~$8.29) a day, exactly as before. The residual
        # exposure -- $249/mo of model spend on an account that pays nothing --
        # needs a MONTHLY or lifetime free-tier budget, which does not exist in
        # this module; reported in docs/features/cost-based-pricing.md section
        # 7, not invented here (R-C1).
        "max_ai_spend_usd_per_day": 8.3,
        "max_leads_per_strategy": 100,
        "max_sequence_steps": 5,
        "channels": ["gmail"],
        "ab_testing": False,
        "playbook_access": False,
        "multi_variate": False,
        # Website builder: the marketing pages that sell the product.
        "website_builder": False,
        "max_site_pages": 0,
        "analytics_history_days": 30,
        "display_name": "Free",
        "upgrade_to": "starter",
    },
    "starter": {
        "max_strategies": 10,
        # $9/day x 30 = $270/mo, under the $609 price. Was 25.0 ($750/mo).
        "max_ai_spend_usd_per_day": 9.0,
        "max_leads_per_strategy": 500,
        "max_sequence_steps": 10,
        "channels": ["gmail", "whatsapp"],
        "ab_testing": True,
        "playbook_access": True,
        "multi_variate": False,
        "website_builder": True,
        "max_site_pages": 10,
        "analytics_history_days": 90,
        "display_name": "Starter",
        "upgrade_to": "growth",
    },
    # Section E (app/core/billing_catalog.py): the four monthly tiers are
    # starter -> growth -> scale -> enterprise. `pro` is no longer sold; it
    # stays so accounts already on it keep exactly what they have.
    "growth": {
        "max_strategies": 25,
        # $18/day x 30 = $540/mo, under the $749 price. Was 60.0 ($1,800/mo).
        "max_ai_spend_usd_per_day": 18.0,
        "max_leads_per_strategy": 100000,
        "max_sequence_steps": 15,
        "channels": ["gmail", "whatsapp", "linkedin"],
        "ab_testing": True,
        "playbook_access": True,
        "multi_variate": True,
        "website_builder": True,
        "max_site_pages": 25,
        "analytics_history_days": 365,
        "display_name": "Growth",
        "upgrade_to": "scale",
    },
    "scale": {
        "max_strategies": -1,
        # $53/day x 30 = $1,590/mo, under the $1,799 price. Was 150.0 ($4,500/mo).
        "max_ai_spend_usd_per_day": 53.0,
        # GAP-PRICE-07 (founder decision, 2026-12-13): was 10,000 -- BELOW
        # Growth's 100,000, inverting the ladder on the plan's own most-cited
        # limit (the cheaper tier allowed 10x more leads than the pricier
        # one). Scale is the top sold tier, so it must allow more than every
        # tier under it, Growth included. Set to 1,000,000 on the founder's
        # own word 2026-12-13 ("1,000,000 is correct"); the 10,000,000 first
        # written here was not the number the founder gave.
        "max_leads_per_strategy": 1_000_000,
        "max_sequence_steps": SEQUENCE_STEP_CAP,
        "channels": ["gmail", "whatsapp", "linkedin", "phone"],
        "ab_testing": True,
        "playbook_access": True,
        "multi_variate": True,
        "website_builder": True,
        "max_site_pages": -1,
        "analytics_history_days": -1,
        "display_name": "Scale",
        "upgrade_to": "enterprise",
    },
    # Leads Only (founder pricing 2026-11-09): research and scoring, no
    # outreach. No channels, so check_channel refuses every send; no
    # sequences, no testing, no playbook. The spend cap matches Starter's:
    # research is the model spend this plan runs.
    "leads_only": {
        "max_strategies": 10,
        # Driven by the PRODUCT floor, not the price: this plan exists to run
        # research, and one full Flow-2 strategy costs ~$8.29, so a cap below
        # that would make the plan unable to do the only thing it sells. $8.30
        # is the tightest cap that still completes one strategy a day, so its
        # $459 price is set above 30 x that ($249). Was 25.0 ($750/mo).
        "max_ai_spend_usd_per_day": 8.3,
        "max_leads_per_strategy": 1000,
        "max_sequence_steps": 0,
        "channels": [],
        "ab_testing": False,
        "playbook_access": False,
        "multi_variate": False,
        "website_builder": False,
        "max_site_pages": 0,
        "analytics_history_days": 90,
        "display_name": "Leads Only",
        "upgrade_to": "starter",
    },
    # Section E option 2: no monthly fee, billed per booked meeting. Growth's
    # channels and testing, with tighter volume caps -- the account pays per
    # outcome, so the caps bound the platform's own sending cost.
    "pay_per_meeting": {
        "max_strategies": 10,
        # No monthly fee, so the cap is the ONLY bound on what an account can
        # cost before it books anything. $12/day x 30 = $360/mo; at the
        # benchmark 4 meetings per 1,000 leads that month also books roughly
        # 4 x $109 = $436. Was 60.0 ($1,800/mo against $0 guaranteed revenue).
        "max_ai_spend_usd_per_day": 12.0,
        "max_leads_per_strategy": 1000,
        "max_sequence_steps": 10,
        "channels": ["gmail", "whatsapp", "linkedin"],
        "ab_testing": True,
        "playbook_access": True,
        "multi_variate": False,
        "website_builder": False,
        "max_site_pages": 0,
        "analytics_history_days": 365,
        "display_name": "Pay per meeting",
        "upgrade_to": "growth",
    },
    "pro": {
        "max_strategies": -1,
        "max_ai_spend_usd_per_day": 150.0,
        "max_leads_per_strategy": -1,
        "max_sequence_steps": SEQUENCE_STEP_CAP,
        # Channels were not enforced before plan enforcement shipped, so every
        # Pro account could use all four. Pro is ranked above Growth
        # (_LINKEDIN_NETWORK_PLANS) and "keeps exactly what it has", so it
        # keeps all four. Founder decision PLAN-PRO in DECISIONS.md.
        "channels": ["gmail", "whatsapp", "linkedin", "phone"],
        "ab_testing": True,
        "playbook_access": True,
        "multi_variate": True,
        "website_builder": True,
        "max_site_pages": -1,
        "analytics_history_days": -1,
        "display_name": "Pro",
        "upgrade_to": None,
    },
    # Combined-build addition: M5 PlanTier includes 'enterprise';
    # mirror 'pro' entitlements so those users are never HTTP-402'd.
    "enterprise": {
        "max_strategies": -1,
        "max_ai_spend_usd_per_day": 400.0,
        "max_leads_per_strategy": -1,
        "max_sequence_steps": SEQUENCE_STEP_CAP,
        "channels": ["gmail", "whatsapp", "linkedin", "phone"],
        "ab_testing": True,
        "playbook_access": True,
        "multi_variate": True,
        "website_builder": True,
        "max_site_pages": -1,
        "analytics_history_days": -1,
        "display_name": "Enterprise",
        "upgrade_to": None,
    },
}

# Private LinkedIn network: Growth and every tier above it. `pro` is the legacy
# unlimited plan and `enterprise` mirrors it, so both sit above Growth.
# `pay_per_meeting` (founder decision 2026-11-09): a PPM account pays per booked
# meeting, so importing its own connections to find those meetings is included.
_LINKEDIN_NETWORK_PLANS = frozenset({"growth", "scale", "pro", "enterprise",
                                     "pay_per_meeting"})
# Email network (docs/features/email-network.md): the LinkedIn network's twin
# for the people a user already emails, with its own key so the 402 names the
# right feature. Same tiers, pay_per_meeting included (gate change 2026-11-09,
# docs/program/plans/gate-ppm-email-network.md). Every other email-network
# guard (server flag, own-contacts attestation, headers only, B2B filter,
# suppression, send chokepoint) applies to PPM exactly as to Growth.
_EMAIL_NETWORK_PLANS = frozenset({"growth", "scale", "pro", "enterprise",
                                  "pay_per_meeting"})
for _plan_key, _plan in PLANS.items():
    _plan["linkedin_network"] = _plan_key in _LINKEDIN_NETWORK_PLANS
    _plan["email_network"] = _plan_key in _EMAIL_NETWORK_PLANS

_PLAN_UPGRADE_PATH = {
    "free": "starter",
    "starter": "growth",
    "growth": "scale",
    "scale": "enterprise",
    "pay_per_meeting": "growth",
    "leads_only": "starter",
    "pro": None,
    "enterprise": None,
}


# One table for "what to upgrade to" (product defect #20: PLANS["starter"]
# said "pro", which is no longer sold, while the 402 path said "growth").
for _plan_key, _plan in PLANS.items():
    _plan["upgrade_to"] = _PLAN_UPGRADE_PATH[_plan_key]


class PlanLimitExceeded(Exception):
    def __init__(self, limit_key: str, current_plan: str, upgrade_to: Optional[str], message: str):
        self.limit_key = limit_key
        self.current_plan = current_plan
        self.upgrade_to = upgrade_to
        self.message = message


def get_plan(plan_name: str) -> dict[str, Any]:
    """Return plan definition. Defaults to 'free' if plan_name is unknown."""
    return PLANS.get(plan_name, PLANS["free"])


def _numeric_limit(user, plan: dict[str, Any], resource: str):
    """The plan's number for `resource`, or -1 (unlimited) for an account the
    operator exempted from limits (app/core/limit_exempt.py)."""
    from app.core import limit_exempt  # noqa: PLC0415

    if limit_exempt.is_exempt_user(user):
        return -1
    return plan.get(resource, -1)


def check_plan_limit(user, resource: str, current_count: int) -> None:
    """
    Raise PlanLimitExceeded if current_count would exceed the user's plan limit.

    resource: "max_strategies" | "max_leads_per_strategy" | "max_sequence_steps"
    """
    plan_name = getattr(user, "plan", "free") or "free"
    plan = get_plan(plan_name)
    limit = _numeric_limit(user, plan, resource)

    if limit == -1:
        return  # unlimited

    if current_count >= limit:
        upgrade_to = _PLAN_UPGRADE_PATH.get(plan_name)
        raise PlanLimitExceeded(
            limit_key=resource,
            current_plan=plan_name,
            upgrade_to=upgrade_to,
            message=(
                f"{plan['display_name']} plan allows {limit} {resource.replace('max_', '').replace('_', ' ')}. "
                f"You have {current_count}."
            ),
        )


def check_feature(user, feature: str) -> None:
    """
    Raise PlanLimitExceeded if the user's plan does not include a boolean feature.

    feature: "ab_testing" | "playbook_access" | "multi_variate"
    """
    plan_name = getattr(user, "plan", "free") or "free"
    plan = get_plan(plan_name)

    if not plan.get(feature, False):
        upgrade_to = _PLAN_UPGRADE_PATH.get(plan_name)
        raise PlanLimitExceeded(
            limit_key=feature,
            current_plan=plan_name,
            upgrade_to=upgrade_to,
            message=(
                f"{plan['display_name']} plan does not include {feature.replace('_', ' ')}. "
                f"{'Upgrade to ' + (PLANS.get(upgrade_to or '', {}).get('display_name', upgrade_to) or '') if upgrade_to else 'No upgrade path available.'}"
            ),
        )


# Cold-calling access (docs/features/cold-calling-access.md, founder's rule of
# 2026-12-14). Scale has the phone channel by plan. An administrator may allow
# it for a NAMED Growth account (users.cold_calling_allowed, migration 0136).
# The grant is read for this ONE plan and this ONE channel: the same flag on a
# free, starter, leads_only or pay_per_meeting account gives nothing.
COLD_CALLING_CHANNEL = "phone"
COLD_CALLING_GRANT_PLAN = "growth"


def cold_calling_granted(user) -> bool:
    """True when this account has the phone channel by an administrator's
    grant rather than by its plan: Growth AND users.cold_calling_allowed.

    `is True`, not truthiness: the stand-in users many tests pass (a
    MagicMock, a SimpleNamespace) must never read as granted, and a missing
    attribute is "not allowed". An entitlement only -- whether a call may be
    placed is still decided by phone_calling_enabled, the consent rule and
    the daily limit (app/services/phone_calls.py).
    """
    plan_name = getattr(user, "plan", "free") or "free"
    plan_name = getattr(plan_name, "value", plan_name)
    return (plan_name == COLD_CALLING_GRANT_PLAN
            and getattr(user, "cold_calling_allowed", False) is True)


def check_channel(user, channel: str) -> None:
    """Raise PlanLimitExceeded if the channel is not in the user's plan.

    One exception, for the phone channel only: a Growth account an
    administrator allowed (cold_calling_granted)."""
    plan_name = getattr(user, "plan", "free") or "free"
    plan = get_plan(plan_name)
    allowed = plan.get("channels", ["gmail"])

    if channel in allowed:
        return
    if channel == COLD_CALLING_CHANNEL and cold_calling_granted(user):
        return
    upgrade_to = _PLAN_UPGRADE_PATH.get(plan_name)
    message = (
        f"{plan['display_name']} plan does not include {channel} channel. "
        + (f"Allowed: {', '.join(allowed)}." if allowed
           else "It includes no sending channels.")
    )
    if (channel == COLD_CALLING_CHANNEL
            and getattr(plan_name, "value", plan_name) == COLD_CALLING_GRANT_PLAN):
        message += " An administrator can allow calling for this account."
    raise PlanLimitExceeded(
        limit_key="channels",
        current_plan=plan_name,
        upgrade_to=upgrade_to,
        message=message,
    )


def check_plan_quantity(user, resource: str, requested: int, what: str) -> None:
    """Raise PlanLimitExceeded if `requested` is more than the plan allows.

    For limits on the size of ONE thing (steps in a sequence, leads in a
    strategy), where check_plan_limit's "one more than you have" wording does
    not fit. `what` finishes the message ("This sequence has 7 steps.").
    -1 means unlimited.
    """
    plan_name = getattr(user, "plan", "free") or "free"
    plan = get_plan(plan_name)
    limit = _numeric_limit(user, plan, resource)
    if limit == -1 or requested <= limit:
        return
    raise PlanLimitExceeded(
        limit_key=resource,
        current_plan=plan_name,
        upgrade_to=_PLAN_UPGRADE_PATH.get(plan_name),
        message=(
            f"{plan['display_name']} plan allows {limit} "
            f"{resource.replace('max_', '').replace('_', ' ')}. {what}"
        ),
    )


def plan_limit_remaining(user, resource: str, used: int) -> Optional[int]:
    """How many more of `resource` the plan allows, or None for unlimited."""
    plan_name = getattr(user, "plan", "free") or "free"
    limit = _numeric_limit(user, get_plan(plan_name), resource)
    if limit == -1:
        return None
    return max(int(limit) - int(used), 0)


# Sequence/send channels (models.ChannelType values) -> the names PLANS uses.
# Email goes out through the connected Gmail account, so the plan calls it
# "gmail".
PLAN_CHANNEL_NAME = {"email": "gmail", "whatsapp": "whatsapp",
                     "linkedin": "linkedin", "phone": "phone"}


def check_send_channel(user, channel) -> None:
    """check_channel for a models.ChannelType (or its string value)."""
    value = str(getattr(channel, "value", channel))
    check_channel(user, PLAN_CHANNEL_NAME.get(value, value))


def plan_limit_response(exc: PlanLimitExceeded) -> dict:
    """Build the 402 response body from a PlanLimitExceeded exception."""
    return {
        "error": "plan_limit_exceeded",
        "limit": exc.limit_key,
        "current_plan": exc.current_plan,
        "upgrade_to": exc.upgrade_to,
        "message": exc.message,
    }


class PlanGate:
    """FastAPI Depends-compatible gate for boolean features."""

    def __init__(self, feature: str):
        self.feature = feature

    def __call__(self, current_user=Depends(None)):
        try:
            check_feature(current_user, self.feature)
        except PlanLimitExceeded as e:
            raise HTTPException(status_code=402, detail=plan_limit_response(e))
