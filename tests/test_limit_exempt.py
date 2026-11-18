"""LIMIT_EXEMPT_EMAILS -- an operator-named account runs without spend or
quantity limits, and nobody else is affected.

Requirement (founder request 2026-11-16): one named customer account must not
be stopped by the plan's daily AI limit, the monthly spend cap, a strategy
budget or a plan quantity limit. The exemption is deployment configuration
(app/core/limit_exempt.py); the default -- an empty list -- changes nothing.

Offline: SQLite, no model call (the gate is exercised through check_budget).
"""

import uuid
from datetime import datetime, timezone

import pytest

from app.config import settings
from app.core import limit_exempt, plans
from app.db import models as m
from app.services import spend_guard as sg
from app.services import system_settings, usage_meter
from tests.conftest import auth_headers
from tests.test_strategy_budget import _strategy

# Derived from the source of truth, never re-pinned here: the free daily cap is
# a founder pricing decision (2026-11-18 moved it from $10.00 to $8.30 so that
# no free account is allowed more model spend than a paying one --
# docs/features/cost-based-pricing.md). This file tests EXEMPTION from the cap,
# not its value; the value is pinned by tests/test_founder_pricing.py.
FREE_CAP = int(plans.PLANS["free"]["max_ai_spend_usd_per_day"] * 1_000_000)


def _spend(db, user_id, micros, purpose="pipeline"):
    db.add(m.ApiUsage(user_id=user_id, strategy_id=None, provider="anthropic",
                      model="x", purpose=purpose, calls=1, input_tokens=0,
                      output_tokens=0, cost_micros=micros,
                      ts=datetime.now(timezone.utc)))
    db.commit()


@pytest.fixture()
def exempt(monkeypatch, test_user):
    """test_user is on the exempt list (written in another case, with spaces)."""
    monkeypatch.setattr(settings, "limit_exempt_emails",
                        f" someone@example.com , {test_user.email.upper()} ")
    return test_user


@pytest.fixture()
def other(db_session):
    user = m.User(email=f"other-{uuid.uuid4().hex[:6]}@example.com",
                  password_hash="x", email_verified=True)
    db_session.add(user)
    db_session.commit()
    return user


class TestTheList:
    def test_default_exempts_nobody(self, test_user):
        assert settings.limit_exempt_emails == ""
        assert limit_exempt.exempt_emails() == frozenset()
        assert not limit_exempt.is_exempt_user(test_user)

    def test_match_ignores_case_and_spaces(self, exempt):
        assert limit_exempt.is_exempt_user(exempt)
        assert limit_exempt.is_exempt_email(exempt.email)

    def test_other_accounts_are_not_exempt(self, exempt, other, db_session):
        assert not limit_exempt.is_exempt_user(other)
        assert not limit_exempt.is_exempt_user_id(db_session, other.id)
        assert not limit_exempt.is_exempt_user_id(db_session, uuid.uuid4())
        assert not limit_exempt.is_exempt_user_id(db_session, None)
        assert not limit_exempt.is_exempt_user_id(db_session, "not-a-uuid")

    def test_an_unverified_account_on_the_list_is_not_exempt(self, exempt, db_session):
        # Sign-up can be open, so a listed address that was never verified
        # must not inherit the exemption.
        pretender = m.User(email=exempt.email, password_hash="x", email_verified=False)
        assert not limit_exempt.is_exempt_user(pretender)

    def test_by_id(self, exempt, db_session):
        assert limit_exempt.is_exempt_user_id(db_session, exempt.id)
        assert limit_exempt.is_exempt_user_id(db_session, str(exempt.id))


class TestDailyAiLimit:
    def test_exempt_account_has_no_daily_cap(self, exempt, db_session):
        assert usage_meter.account_daily_cap(db_session, exempt.id) == (None, "free")

    def test_other_account_keeps_its_cap(self, exempt, other, db_session):
        assert usage_meter.account_daily_cap(db_session, other.id) == (FREE_CAP, "free")

    def test_model_call_past_the_plan_cap_is_allowed(self, exempt, db_session):
        _spend(db_session, exempt.id, FREE_CAP * 5)
        with usage_meter.scope(db_session, user_id=exempt.id,
                               purpose="lead_scoring") as active:
            usage_meter.check_budget(input_chars=30_000, max_output_tokens=4_096)
            assert active.account_budget_micros is None

    def test_same_spend_still_stops_a_non_exempt_account(self, exempt, other, db_session):
        _spend(db_session, other.id, FREE_CAP * 5)
        with usage_meter.scope(db_session, user_id=other.id, purpose="lead_scoring"):
            with pytest.raises(usage_meter.AccountBudgetExceededError):
                usage_meter.check_budget(input_chars=30_000, max_output_tokens=4_096)

    def test_spend_is_still_recorded(self, exempt, db_session):
        with usage_meter.scope(db_session, user_id=exempt.id, purpose="lead_scoring"):
            usage_meter.note("anthropic", "x", 1000, 1000)
        assert usage_meter.account_spent_today_micros(db_session, exempt.id) > 0

    def test_api_door_does_not_refuse(self, exempt, db_session):
        from app.api.metering import refuse_if_daily_limit_reached

        _spend(db_session, exempt.id, FREE_CAP * 5)
        refuse_if_daily_limit_reached(db_session, exempt.id)  # no 429


class TestStrategyBudget:
    def test_exempt_owner_runs_past_the_strategy_budget(
            self, exempt, db_session, product_with_strategy):
        strategy = _strategy(db_session, product_with_strategy, 50_000)  # $0.05
        with usage_meter.owner_scope(db_session, strategy, "pipeline") as active:
            assert active.budget_micros is None
            usage_meter.check_budget(input_chars=30_000, max_output_tokens=4_096)

    def test_non_exempt_owner_is_still_stopped(self, db_session, product_with_strategy):
        strategy = _strategy(db_session, product_with_strategy, 50_000)
        with usage_meter.owner_scope(db_session, strategy, "pipeline"):
            with pytest.raises(usage_meter.BudgetExceededError):
                usage_meter.check_budget(input_chars=30_000, max_output_tokens=4_096)

    def test_a_run_budget_with_its_own_ledger_is_not_armed(self, exempt, db_session):
        with usage_meter.scope(db_session, user_id=exempt.id, purpose="quickstart",
                               budget_micros=1, prior_micros=1) as active:
            assert active.budget_micros is None
            usage_meter.check_budget(input_chars=30_000, max_output_tokens=4_096)


class TestMonthlySpendCap:
    @pytest.fixture()
    def on(self, db_session):
        system_settings.set(db_session, sg.FLAG, True)
        return db_session

    def test_stored_cap_is_ignored_for_the_exempt_account(self, exempt, on):
        sg.set_cap(on, exempt.id, cap_usd=3.0, email_alerts=False)
        assert sg.cap_micros(on, exempt.id) is None
        _spend(on, exempt.id, 50_000_000)
        with usage_meter.scope(on, user_id=exempt.id, purpose="verification"):
            usage_meter.check_budget(input_chars=30_000, max_output_tokens=4_000)

    def test_other_account_is_still_stopped_by_its_cap(self, exempt, other, on):
        other.plan = m.PlanTier.ENTERPRISE
        sg.set_cap(on, other.id, cap_usd=3.0, email_alerts=False)
        _spend(on, other.id, 5_000_000)
        with usage_meter.scope(on, user_id=other.id, purpose="verification"):
            with pytest.raises(sg.MonthlySpendCapReached):
                usage_meter.check_budget(input_chars=300, max_output_tokens=10)


class TestPlanQuantities:
    def test_exempt_account_has_no_quantity_limits(self, exempt):
        plans.check_plan_limit(exempt, "max_strategies", 10_000)
        plans.check_plan_quantity(exempt, "max_leads_per_strategy", 42_000, "x")
        assert plans.plan_limit_remaining(exempt, "max_leads_per_strategy", 42_000) is None

    def test_other_account_keeps_them(self, exempt, other):
        with pytest.raises(plans.PlanLimitExceeded):
            plans.check_plan_limit(other, "max_strategies", 3)
        assert plans.plan_limit_remaining(other, "max_leads_per_strategy", 40) == 60

    def test_features_and_channels_are_not_unlocked(self, exempt):
        with pytest.raises(plans.PlanLimitExceeded):
            plans.check_feature(exempt, "ab_testing")
        with pytest.raises(plans.PlanLimitExceeded):
            plans.check_channel(exempt, "linkedin")

    def test_strategy_past_the_plan_cap_is_created(self, exempt, client, db_session,
                                                   enqueued):
        product = m.Product(user=exempt, name="P", description="d",
                            type=m.ProductType.SKILL)
        db_session.add(product)
        db_session.commit()
        for _ in range(plans.PLANS["free"]["max_strategies"]):
            db_session.add(m.Strategy(product_id=product.id,
                                      flow_type=m.FlowType.NO_CLIENTS))
        db_session.commit()
        _spend(db_session, exempt.id, FREE_CAP * 5)  # past the daily limit as well
        response = client.post(f"/products/{product.id}/strategies", json={},
                               headers=auth_headers(exempt))
        assert response.status_code in (200, 201, 202), response.text
