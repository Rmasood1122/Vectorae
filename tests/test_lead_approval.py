"""app/services/lead_approval.py: a person approves a FLAGGED lead.

WHY: VERIFIED is the send gate (ENROLLABLE_STATUSES == {VERIFIED}), and leads
held at FLAGGED (no named role, risky verdict) can only leave it by a person
deciding. These pin that the decision is tenant-scoped (R-C4), only applies to
FLAGGED, moves the status through the one transition service, and is audited.

Offline and deterministic (R-G6): SQLite session fixture, no network.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException

from app.core.exceptions import ResourceNotFoundError
from app.db import models as m
from app.services import lead_approval


@pytest.fixture()
def make_strategy(db_session, test_user):
    def _make() -> m.Strategy:
        product = m.Product(user=test_user, name="P", description="d",
                            type=m.ProductType.SKILL)
        db_session.add(product)
        db_session.flush()
        strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
        db_session.add(strategy)
        db_session.commit()
        return strategy
    return _make


@pytest.fixture()
def make_lead(db_session):
    def _make(strategy: m.Strategy, status: m.LeadStatus) -> m.Lead:
        lead = m.Lead(strategy_id=strategy.id, source="manual",
                      email=f"{uuid.uuid4().hex[:8]}@example.com", status=status)
        db_session.add(lead)
        db_session.commit()
        return lead
    return _make


def test_a_flagged_lead_becomes_verified(db_session, make_strategy, make_lead) -> None:
    strategy = make_strategy()
    lead = make_lead(strategy, m.LeadStatus.FLAGGED)

    result = lead_approval.approve_lead(db_session, lead.id, strategy.id,
                                        "checked by hand: named owner")

    assert result.id == lead.id
    assert result.status is m.LeadStatus.VERIFIED
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.VERIFIED


def test_the_approval_is_written_to_the_audit_log(
        db_session, make_strategy, make_lead) -> None:
    strategy = make_strategy()
    lead = make_lead(strategy, m.LeadStatus.FLAGGED)

    lead_approval.approve_lead(db_session, lead.id, strategy.id, "owner confirmed")

    rows = db_session.query(m.ComplianceAuditLog).filter_by(lead_id=lead.id).all()
    assert len(rows) == 1
    assert rows[0].decision == lead_approval.AUDIT_DECISION
    assert len(rows[0].decision) <= 30, "column is String(30) and SQLite hides overflow (M-100)"
    assert rows[0].checks_json["reason"] == "owner confirmed"
    assert rows[0].checks_json["from_status"] == "flagged"


@pytest.mark.parametrize("status", [m.LeadStatus.VERIFIED, m.LeadStatus.DROPPED,
                                    m.LeadStatus.SOURCED, m.LeadStatus.CONTACTED])
def test_a_lead_that_is_not_flagged_is_refused_with_409(
        db_session, make_strategy, make_lead, status) -> None:
    strategy = make_strategy()
    lead = make_lead(strategy, status)

    with pytest.raises(HTTPException) as caught:
        lead_approval.approve_lead(db_session, lead.id, strategy.id, "why")

    assert caught.value.status_code == 409
    assert caught.value.detail["error"] == "lead_not_flagged"
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is status, "a refusal changes nothing"
    assert db_session.query(m.ComplianceAuditLog).count() == 0


def test_a_missing_lead_is_a_404(db_session, make_strategy) -> None:
    strategy = make_strategy()
    with pytest.raises(ResourceNotFoundError):
        lead_approval.approve_lead(db_session, uuid.uuid4(), strategy.id, "why")


def test_another_strategys_lead_is_indistinguishable_from_missing(
        db_session, make_strategy, make_lead) -> None:
    """R-C4: the id exists, but not under this strategy, so it answers 404."""
    mine = make_strategy()
    theirs = make_strategy()
    lead = make_lead(theirs, m.LeadStatus.FLAGGED)

    with pytest.raises(ResourceNotFoundError):
        lead_approval.approve_lead(db_session, lead.id, mine.id, "why")

    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.FLAGGED
    assert db_session.query(m.ComplianceAuditLog).count() == 0


def test_a_blank_reason_is_refused(db_session, make_strategy, make_lead) -> None:
    """Approving is the decision to allow outreach; it must say why."""
    strategy = make_strategy()
    lead = make_lead(strategy, m.LeadStatus.FLAGGED)
    with pytest.raises(HTTPException) as caught:
        lead_approval.approve_lead(db_session, lead.id, strategy.id, "   ")
    assert caught.value.status_code == 422
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.FLAGGED
