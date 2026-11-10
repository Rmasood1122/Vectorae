"""Founder pricing, 2026-11-09, re-priced 2026-11-10 (app/core/billing_catalog.py).

What must hold:
  * every monthly price is the founders' fixed price: Starter $2,115, Growth
    $4,380, Scale $547,520, Leads Only $911; annual is 10x that;
  * the re-price changed prices only: each tier's limits are unchanged;
  * the running costs never leave the backend (not in GET /billing/catalog);
  * Leads Only is a real, enforced plan: it can research leads but every
    sending channel is refused with a 402-style limit;
  * Enterprise is no longer sold (a new checkout is refused) but an account
    already on it keeps its plan through plan sync and renewal notices;
  * pay per meeting is closed to new accounts (409, nothing written) and hidden
    by the catalog, while an account that already has it can still re-activate.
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
        ("starter", 211_500),
        ("growth", 438_000),
        ("scale", 54_752_000),
        ("leads_only", 91_100),
    ])
    def test_price_is_the_founders_fixed_price(self, tier_id, price):
        assert catalog.TIER_PRICE_CENTS[tier_id] == price
        assert catalog.price_cents("monthly", tier_id) == price
        assert catalog.price_cents("annual", tier_id) == price * catalog.ANNUAL_MONTHS_CHARGED

    def test_the_reprice_changed_no_limits(self):
        # 2026-11-10: prices only. These are the limits each tier had before.
        expected = {
            "starter": (10, 500, 10, ["gmail", "whatsapp"], True, True, False, 90, 25.0),
            "growth": (25, 2500, 15, ["gmail", "whatsapp", "linkedin"], True, True, True, 365, 60.0),
            "scale": (-1, 10000, 20, ["gmail", "whatsapp", "linkedin", "phone"],
                      True, True, True, -1, 150.0),
            "leads_only": (10, 1000, 0, [], False, False, False, 90, 25.0),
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
            ("Starter", 211_500), ("Growth", 438_000), ("Scale", 54_752_000),
            ("Leads Only", 91_100)]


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
        assert resp.json()["subscription"]["price_cents"] == 91_100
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


class TestPayPerMeetingClosed:
    def test_the_catalog_marks_it_not_offered(self, anon_client):
        ppm = anon_client.get("/billing/catalog").json()["pay_per_meeting"]
        assert ppm["offered"] is False

    def test_a_new_account_is_refused_and_nothing_is_written(self, client, db_session,
                                                             test_user):
        resp = client.post("/billing/checkout", json={"billing_model": "pay_per_meeting"})
        assert resp.status_code == 409
        assert "no longer offered" in resp.json()["detail"]
        assert billing.get_subscription(db_session, test_user.id) is None
        db_session.refresh(test_user)
        assert test_user.plan is m.PlanTier.FREE

    def test_an_existing_account_can_reactivate(self, client, db_session, test_user):
        db_session.add(m.BillingSubscription(
            user_id=test_user.id, billing_model="pay_per_meeting", tier="pay_per_meeting",
            status="canceled", is_stub=True))
        db_session.commit()
        resp = client.post("/billing/checkout", json={"billing_model": "pay_per_meeting"})
        assert resp.status_code == 200, resp.text
        db_session.refresh(test_user)
        assert test_user.plan is m.PlanTier.PAY_PER_MEETING
