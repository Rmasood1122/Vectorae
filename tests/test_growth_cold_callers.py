"""Growth is priced by the number of cold callers a client needs (1 or 2).

Founder decision 2026-12-23: 1 cold caller = $1,420/month, 2 = $6,260/month.
Spec: docs/features/growth-cold-callers.md. The count is stored on the
subscription so a renewal charges the price the client chose.
"""

from __future__ import annotations

import pytest

from app.core import billing_catalog as catalog
from app.db import models as m
from app.services import billing
from tests.test_billing import CONSENT, live_stripe  # noqa: F401 (fixture)


def test_the_two_growth_prices_are_the_founders_prices():
    assert catalog.price_cents("monthly", "growth", 1) == 142_000
    assert catalog.price_cents("monthly", "growth", 2) == 626_000


def test_growth_without_a_caller_count_has_no_price():
    assert catalog.price_cents("monthly", "growth") is None
    assert catalog.price_cents("monthly", "growth", 3) is None


def test_growth_is_not_offered_annually_until_its_caller_count_can_be_billed():
    assert catalog.annual_tier("growth") is None
    assert "growth" not in [t["id"] for t in catalog.annual_tiers()]


def test_every_other_tier_takes_no_caller_count():
    assert catalog.cold_callers_valid("starter", None)
    assert not catalog.cold_callers_valid("starter", 1)


def test_the_catalog_publishes_the_caller_options(anon_client):
    tiers = anon_client.get("/billing/catalog").json()["monthly"]["tiers"]
    growth = next(t for t in tiers if t["id"] == "growth")
    assert growth["cold_caller_options"] == [
        {"cold_callers": 1, "price_cents": 142_000},
        {"cold_callers": 2, "price_cents": 626_000},
    ]


class TestCheckoutChoosesACallerCount:
    def test_growth_without_a_count_is_refused(self, client):
        resp = client.post("/billing/checkout", json={
            "billing_model": "monthly", "tier": "growth", **CONSENT})
        assert resp.status_code == 422
        assert "1 or 2" in resp.text

    def test_a_count_outside_one_or_two_is_refused(self, client):
        resp = client.post("/billing/checkout", json={
            "billing_model": "monthly", "tier": "growth", "cold_callers": 3, **CONSENT})
        assert resp.status_code == 422

    def test_a_count_on_another_tier_is_refused(self, client):
        resp = client.post("/billing/checkout", json={
            "billing_model": "monthly", "tier": "starter", "cold_callers": 1, **CONSENT})
        assert resp.status_code == 422

    @pytest.mark.parametrize("callers, price", [(1, 142_000), (2, 626_000)])
    def test_stub_checkout_stores_the_count_and_charges_its_price(
            self, client, db_session, test_user, callers, price):
        resp = client.post("/billing/checkout", json={
            "billing_model": "monthly", "tier": "growth", "cold_callers": callers, **CONSENT})
        assert resp.status_code == 200, resp.text
        assert resp.json()["subscription"]["cold_callers"] == callers
        assert resp.json()["subscription"]["price_cents"] == price
        sub = billing.get_subscription(db_session, test_user.id)
        assert sub.cold_callers == callers
        assert sub.consent_price_cents == price

    def test_two_callers_is_a_different_plan_from_one(self, client):
        one = {"billing_model": "monthly", "tier": "growth", "cold_callers": 1, **CONSENT}
        two = {**one, "cold_callers": 2}
        assert client.post("/billing/checkout", json=one).status_code == 200
        assert client.post("/billing/checkout", json=two).status_code == 200


class TestLiveCheckoutBillsTheChosenPrice:
    def test_growth_is_billed_at_the_caller_price_not_a_configured_id(
            self, client, live_stripe):
        resp = client.post("/billing/checkout", json={
            "billing_model": "monthly", "tier": "growth", "cold_callers": 2, **CONSENT})
        assert resp.status_code == 200, resp.text
        (call,) = live_stripe["create_subscription_checkout"]
        assert call["price_id"] is None          # a fixed Stripe id would bill the wrong amount
        assert call["unit_amount_cents"] == 626_000
        assert call["cold_callers"] == 2
        assert call["session_metadata"]["cold_callers"] == "2"


class TestWebhookKeepsTheCount:
    def test_apply_subscription_reads_the_count_from_stripe_metadata(self, db_session, test_user):
        sub = m.BillingSubscription(user_id=test_user.id, billing_model="monthly",
                                    tier="growth", status="incomplete")
        db_session.add(sub)
        billing._apply_subscription(sub, {
            "status": "active", "metadata": {"tier": "growth", "cold_callers": "2"},
            "items": {"data": [{"price": {"unit_amount": 626_000,
                                          "recurring": {"interval": "month"}}}]}})
        assert sub.cold_callers == 2
        assert sub.price_unit_amount_cents == 626_000

    def test_a_non_growth_subscription_carries_no_count(self, db_session, test_user):
        sub = m.BillingSubscription(user_id=test_user.id, billing_model="monthly",
                                    tier="starter", status="incomplete", cold_callers=2)
        db_session.add(sub)
        billing._apply_subscription(sub, {"status": "active",
                                          "metadata": {"tier": "starter"}})
        assert sub.cold_callers is None
