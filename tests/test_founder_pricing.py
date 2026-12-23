"""Founder pricing, re-priced 2026-11-18 on a cost model.

REQUIREMENT CHANGE (why the expected numbers in this file moved, R-G2 / M-62):
the 2026-11-10 prices were set with no cost model behind them and were wrong by
one to three orders of magnitude (Scale was $547,520/month). The founder
decision of 2026-11-18 re-derives every price from the measured cost of serving
one account for a month, and re-opens pay per meeting at a price derived from
the cost of producing one booked meeting. The whole derivation, every vendor
rate with its source, and the arithmetic per tier are in
docs/features/cost-based-pricing.md.

What must hold:
  * every monthly price is the founders' price: Starter $609, Growth $1,420 (1 cold caller; 2 = $6,260),
    Scale $1,799, Leads Only $459 (the 2026-11-18 cost-based prices plus the
    founders' +$200/month of 2026-11-26); annual is 10x that;
  * pay per meeting costs $109 per booked meeting and is OPEN to new accounts;
  * the cap rule: on every sold tier, max_ai_spend_usd_per_day x 30 does not
    exceed that tier's monthly price, so an account pinned to its cap every day
    of the month still cannot cost more in model spend than it pays -- and no
    plan is allowed more model spend than a plan above it;
  * the re-price changed prices and caps only: every OTHER limit is unchanged;
  * the running costs never leave the backend (not in GET /billing/catalog);
  * Leads Only is a real, enforced plan: it can research leads but every
    sending channel is refused with a 402-style limit;
  * Enterprise is no longer sold (a new checkout is refused) but an account
    already on it keeps its plan through plan sync and renewal notices.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.core import billing_catalog as catalog
from app.core.plans import PLANS, PlanLimitExceeded, check_channel, check_send_channel
from app.db import models as m
from app.services import billing

UTC = timezone.utc
CONSENT = {"accept_renewal_terms": True, "disclosure_version": catalog.DISCLOSURE_VERSION}


class TestPrices:
    @pytest.mark.parametrize("tier_id, price", [
        ("starter", 60_900),
        ("growth", 142_000),  # REQUIREMENT CHANGE 2026-12-23: 1-caller price
        ("scale", 179_900),
        ("leads_only", 45_900),
    ])
    def test_price_is_the_founders_fixed_price(self, tier_id, price):
        assert catalog.TIER_PRICE_CENTS[tier_id] == price
        # Growth is priced by its cold-caller count (2026-12-23): its 1-caller price.
        callers = 1 if tier_id == "growth" else None
        assert catalog.price_cents("monthly", tier_id, callers) == price
        if tier_id != "growth":   # Growth is not offered on annual billing yet (2026-12-23)
            assert catalog.price_cents("annual", tier_id) == price * catalog.ANNUAL_MONTHS_CHARGED

    def test_the_reprice_changed_prices_and_caps_only(self):
        # 2026-11-18: prices and max_ai_spend_usd_per_day (the last element)
        # moved together. Every OTHER limit is what each tier had before, so a
        # buyer on the new price gets the same product.
        #
        # 2026-12-10: growth's max_leads_per_strategy is 100000, not the 2500 it
        # held at the reprice. PR #412 ("90k leads/month") raised it in
        # app/core/plans.py without touching this test, so this assertion has
        # been red on master since; the founder confirmed 100000 as the Growth
        # limit on 2026-12-10 and the help-center copy and pricing snapshot were
        # corrected to match. This is therefore a requirement change, not a
        # loosened assertion (R-G2, M-62).
        #
        # 2026-12-13 (GAP-PRICE-07, founder decision): that PR broke the plan
        # ladder on its own most-cited limit -- Scale, the TOP sold tier, was
        # left at 10000 leads/strategy while Growth, the tier below it, sat at
        # 100000. A cheaper plan outselling the one above it on its headline
        # number is the "inverted ladder" the 2026-12-13 audit named (item 23).
        # Scale is 1,000,000 (founder's number, 2026-12-13; 10,000,000 was
        # written first in error), restoring Scale >= Growth.
        expected = {
            "starter": (10, 500, 10, ["gmail", "whatsapp"], True, True, False, 90, 9.0),
            "growth": (25, 100000, 15, ["gmail", "whatsapp", "linkedin"], True, True, True, 365, 18.0),
            "scale": (-1, 1_000_000, 20, ["gmail", "whatsapp", "linkedin", "phone"],
                      True, True, True, -1, 53.0),
            "leads_only": (10, 1000, 0, [], False, False, False, 90, 8.3),
        }
        for tier_id, limits in expected.items():
            p = PLANS[tier_id]
            assert (p["max_strategies"], p["max_leads_per_strategy"], p["max_sequence_steps"],
                    p["channels"], p["ab_testing"], p["playbook_access"], p["multi_variate"],
                    p["analytics_history_days"], p["max_ai_spend_usd_per_day"]) == limits, tier_id

    def test_running_costs_are_not_published(self, anon_client):
        body = anon_client.get("/billing/catalog").json()
        text = repr(body)
        assert "cost" not in text and "markup" not in text.lower()
        for tier in body["monthly"]["tiers"]:
            assert set(tier) >= {"id", "name", "price_cents", "tagline", "plan", "limits"}

    def test_catalog_lists_the_four_sold_tiers(self, anon_client):
        tiers = anon_client.get("/billing/catalog").json()["monthly"]["tiers"]
        assert [(t["name"], t["price_cents"]) for t in tiers] == [
            ("Starter", 60_900), ("Growth", 142_000), ("Scale", 179_900),
            ("Leads Only", 45_900)]


class TestLeadsOnly:
    def test_it_is_an_enforced_plan_with_no_sending(self):
        plan = PLANS["leads_only"]
        assert plan["channels"] == [] and plan["max_sequence_steps"] == 0
        assert plan["max_leads_per_strategy"] > 0 and plan["max_strategies"] > 0
        assert 0 < plan["max_ai_spend_usd_per_day"] < float("inf")
        assert plan["upgrade_to"] == "starter"
        assert not plan["linkedin_network"] and not plan["email_network"]
        assert m.PlanTier("leads_only") is m.PlanTier.LEADS_ONLY

    @pytest.mark.parametrize("channel", ["email", "whatsapp", "linkedin", "phone"])
    def test_every_send_channel_is_refused(self, channel):
        user = m.User(email="leads@x.dev", plan=m.PlanTier.LEADS_ONLY)
        with pytest.raises(PlanLimitExceeded) as exc:
            check_send_channel(user, channel)
        assert exc.value.upgrade_to == "starter"
        assert "no sending channels" in exc.value.message

    def test_checkout_grants_leads_only(self, client, db_session, test_user):
        resp = client.post("/billing/checkout",
                           json={"billing_model": "monthly", "tier": "leads_only", **CONSENT})
        assert resp.status_code == 200, resp.text
        assert resp.json()["subscription"]["price_cents"] == 45_900
        db_session.refresh(test_user)
        assert test_user.plan is m.PlanTier.LEADS_ONLY
        with pytest.raises(PlanLimitExceeded):
            check_channel(test_user, "gmail")


class TestEnterpriseIsLegacy:
    @pytest.mark.parametrize("model", ["monthly", "annual"])
    def test_a_new_checkout_cannot_buy_it(self, client, db_session, test_user, model):
        from app.services import system_settings
        system_settings.set(db_session, billing.ANNUAL_FLAG, True)
        resp = client.post("/billing/checkout",
                           json={"billing_model": model, "tier": "enterprise", **CONSENT})
        assert resp.status_code == 422, resp.text
        assert billing.get_subscription(db_session, test_user.id) is None
        db_session.refresh(test_user)
        assert test_user.plan is m.PlanTier.FREE

    @pytest.mark.parametrize("model", ["monthly", "annual"])
    def test_an_existing_subscriber_keeps_the_plan(self, db_session, test_user, model):
        sub = m.BillingSubscription(user_id=test_user.id, billing_model=model,
                                    tier="enterprise", status="active", is_stub=False,
                                    price_unit_amount_cents=149_900,
                                    price_interval="month" if model == "monthly" else "year")
        db_session.add(sub)
        db_session.commit()
        billing._sync_plan(db_session, sub)
        db_session.commit()
        db_session.refresh(test_user)
        assert test_user.plan is m.PlanTier.ENTERPRISE
        assert catalog.monthly_tier("enterprise")["name"] == "Enterprise"
        assert catalog.sellable_tier("enterprise") is None

    def test_renewal_notice_names_the_legacy_plan(self, db_session, test_user):
        sub = m.BillingSubscription(user_id=test_user.id, billing_model="monthly",
                                    tier="enterprise", status="active",
                                    price_unit_amount_cents=149_900, price_interval="month",
                                    current_period_end=datetime.now(UTC) + timedelta(days=20))
        subject, lines = billing.notice_content(sub, {"kind": "renewal", "amount_cents": 149_900,
                                                      "charge_at": sub.current_period_end})
        text = subject + "\n" + "\n".join(lines)
        assert "Vectorae Enterprise (monthly)" in text and "$1,499" in text


class TestPayPerMeetingIsOpen:
    """2026-11-18: re-opened to new accounts at a cost-based $109 per meeting.
    It was closed on 2026-11-09 because its $179 price had no cost model."""

    def test_the_catalog_offers_it_at_the_cost_based_price(self, anon_client):
        ppm = anon_client.get("/billing/catalog").json()["pay_per_meeting"]
        assert ppm["offered"] is True
        assert ppm["monthly_fee_cents"] == 0
        assert ppm["price_per_meeting_cents"] == 10_900
        assert ppm["grace_hours"] == 48
        assert catalog.meeting_price_cents() == 10_900

    def test_a_new_account_can_buy_it(self, client, db_session, test_user):
        resp = client.post("/billing/checkout", json={"billing_model": "pay_per_meeting"})
        assert resp.status_code == 200, resp.text
        db_session.refresh(test_user)
        assert test_user.plan is m.PlanTier.PAY_PER_MEETING
        assert billing.get_subscription(db_session, test_user.id) is not None

    def test_an_existing_account_can_reactivate(self, client, db_session, test_user):
        db_session.add(m.BillingSubscription(
            user_id=test_user.id, billing_model="pay_per_meeting", tier="pay_per_meeting",
            status="canceled", is_stub=True))
        db_session.commit()
        resp = client.post("/billing/checkout", json={"billing_model": "pay_per_meeting"})
        assert resp.status_code == 200, resp.text
        db_session.refresh(test_user)
        assert test_user.plan is m.PlanTier.PAY_PER_MEETING

    def test_monthly_is_cheaper_from_five_meetings_a_month(self):
        """The ladder the pricing page compares on: below the crossover the
        per-meeting plan wins, above it the monthly plan does, which is why
        monthly stays the Recommended option.

        REQUIREMENT CHANGE (2026-11-26, founders): every tier +$200/month while
        the per-meeting price stays $109, so the crossover moved from three
        meetings a month to five ($479 vs 4 x $109 = $436 and 5 x $109 = $545).
        REQUIREMENT CHANGE (2026-12-23, founder): Starter $609, so the crossover
        moves from five meetings to six ($609 vs 5 x $109 = $545 and 6 x $109 = $654)."""
        per_meeting = catalog.meeting_price_cents()
        starter = catalog.TIER_PRICE_CENTS["starter"]
        assert 5 * per_meeting < starter <= 6 * per_meeting


class TestCapsFitThePrices:
    """FOUNDER DECISION 2026-11-18 (docs/features/cost-based-pricing.md section 6).
    These are the invariants that make the new prices hold; a future price or
    cap change that breaks one of them reopens the hole this re-price closed."""

    SOLD = ("leads_only", "starter", "growth", "scale")
    # app/services/usage_meter.py:53 -- the cost of one full Flow-2 strategy.
    FULL_STRATEGY_USD = 8.29

    @pytest.mark.parametrize("tier_id", SOLD)
    def test_a_whole_month_at_the_cap_still_costs_less_than_the_price(self, tier_id):
        cap = PLANS[tier_id]["max_ai_spend_usd_per_day"]
        price_usd = catalog.TIER_PRICE_CENTS[tier_id] / 100
        assert cap > 0
        assert round(cap * 30, 2) <= price_usd, (
            f"{tier_id}: ${cap}/day is ${cap * 30:,.2f}/month against a "
            f"${price_usd:,.2f} price -- raise the price or lower the cap")

    @pytest.mark.parametrize("tier_id", SOLD)
    def test_the_cap_still_allows_one_full_strategy_a_day(self, tier_id):
        """A cap tight enough to break the product is not a saving."""
        assert PLANS[tier_id]["max_ai_spend_usd_per_day"] >= self.FULL_STRATEGY_USD

    def test_free_is_never_more_generous_than_a_paid_plan(self):
        paid = min(PLANS[t]["max_ai_spend_usd_per_day"] for t in self.SOLD)
        assert PLANS["free"]["max_ai_spend_usd_per_day"] <= paid

    def test_the_caps_never_fall_as_the_ladder_rises(self):
        caps = [PLANS[t]["max_ai_spend_usd_per_day"]
                for t in ("free", "starter", "growth", "scale")]
        assert caps == sorted(caps)

    def test_pay_per_meeting_is_capped_below_its_expected_bookings(self):
        """It has no monthly fee, so the cap is the ONLY bound on what an
        account costs before it books anything. At the benchmark 4 meetings per
        1,000 leads, a month at the cap must stay under what those meetings
        bill (docs/features/cost-based-pricing.md section 4)."""
        worst_month = PLANS["pay_per_meeting"]["max_ai_spend_usd_per_day"] * 30
        expected_bookings = 4 * catalog.meeting_price_cents() / 100
        assert worst_month < expected_bookings
