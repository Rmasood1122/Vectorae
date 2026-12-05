"""POST /strategies/{strategy_id}/leads/{lead_id}/approve.

WHY: a person releasing a FLAGGED lead is the decision that allows outreach to
it, so the route must be owner-scoped (R-C4: another account's ids answer 404,
never 403), refuse any lead not FLAGGED, and require a stated reason.

Offline and deterministic (R-G6).
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.db import models as m


def _approve(client, strategy_id, lead_id, reason="checked by hand: named owner"):
    return client.post(f"/strategies/{strategy_id}/leads/{lead_id}/approve",
                       json={"reason": reason})


@pytest.fixture()
def flagged(db_session, product_with_strategy):
    _, strategy = product_with_strategy(m.FlowType.WITH_CLIENTS)
    lead = m.Lead(strategy_id=strategy.id, source="manual",
                  email="flagged@example.com", status=m.LeadStatus.FLAGGED)
    db_session.add(lead)
    db_session.commit()
    return strategy, lead


def test_approve_succeeds_for_owner_with_flagged_lead(leads_client, db_session, flagged):
    strategy, lead = flagged
    r = _approve(leads_client, strategy.id, lead.id)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "approved"
    assert body["lead"]["id"] == str(lead.id)
    assert body["lead"]["status"] == "verified"
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.VERIFIED
    audit = db_session.execute(select(m.ComplianceAuditLog).where(
        m.ComplianceAuditLog.lead_id == lead.id)).scalars().all()
    assert len(audit) == 1


def test_approve_unknown_lead_is_404(leads_client, flagged):
    strategy, _ = flagged
    assert _approve(leads_client, strategy.id, uuid.uuid4()).status_code == 404


def test_approve_lead_of_another_strategy_is_404(leads_client, db_session, flagged,
                                                 product_with_strategy):
    _, other_strategy = product_with_strategy(m.FlowType.WITH_CLIENTS)
    _, lead = flagged
    assert _approve(leads_client, other_strategy.id, lead.id).status_code == 404
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.FLAGGED


@pytest.mark.parametrize("status", [m.LeadStatus.VERIFIED, m.LeadStatus.DROPPED])
def test_approve_not_flagged_is_409(leads_client, db_session, flagged, status):
    strategy, lead = flagged
    lead.status = status
    db_session.commit()
    r = _approve(leads_client, strategy.id, lead.id)
    assert r.status_code == 409
    assert r.json()["detail"]["error"] == "lead_not_flagged"
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is status


@pytest.mark.parametrize("reason", ["", "   "])
def test_approve_blank_reason_is_422(leads_client, db_session, flagged, reason):
    strategy, lead = flagged
    r = _approve(leads_client, strategy.id, lead.id, reason=reason)
    assert r.status_code == 422
    assert r.json()["detail"]["error"] == "approval_reason_required"
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.FLAGGED


def test_approve_without_reason_field_is_422(leads_client, flagged):
    strategy, lead = flagged
    r = leads_client.post(f"/strategies/{strategy.id}/leads/{lead.id}/approve", json={})
    assert r.status_code == 422


def test_approve_another_users_strategy_is_404_not_403(leads_client, db_session, flagged):
    """R-C4: the strategy belongs to someone else; same 404 as a missing one."""
    stranger = m.User(email="stranger@leadpilot.dev", email_verified=True)
    db_session.add(stranger)
    db_session.flush()
    product = m.Product(user=stranger, name="Theirs", description="d",
                        type=m.ProductType.SKILL)
    db_session.add(product)
    db_session.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db_session.add(strategy)
    db_session.flush()
    lead = m.Lead(strategy_id=strategy.id, source="manual",
                  email="theirs@example.com", status=m.LeadStatus.FLAGGED)
    db_session.add(lead)
    db_session.commit()

    r = _approve(leads_client, strategy.id, lead.id)
    assert r.status_code == 404
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.FLAGGED
