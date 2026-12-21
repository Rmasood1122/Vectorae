"""app/services/bulk_verify_imported.py: a person declares a strategy's own
bulk-imported leads VERIFIED, after a preview.

WHY: VERIFIED is the send gate. The per-lead rule
(lead_status.bulk_import_manual_verify_allowed) lets the owner declare their
own uploaded leads verified; this is the same rule applied to a whole
strategy, so these pin that the set is exactly the eligible leads, that the
count guard refuses a stale confirmation, and that every move is audited.

Offline and deterministic (R-G6): SQLite session fixture, no network.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException

from app.db import models as m
from app.services import bulk_verify_imported


@pytest.fixture()
def strategy(db_session, test_user):
    product = m.Product(user=test_user, name="P", description="d",
                        type=m.ProductType.SKILL)
    db_session.add(product)
    db_session.flush()
    row = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db_session.add(row)
    db_session.commit()
    return row


def _lead(db_session, strategy, status, *, source="bulk_import", email=True,
          verdict=None, title="Owner"):
    lead = m.Lead(strategy_id=strategy.id, source=source, status=status,
                  email=f"{uuid.uuid4().hex[:8]}@example.com" if email else None,
                  title=title,
                  enrichment_json=({"email_verdict": {"verdict": verdict}}
                                   if verdict else {}))
    db_session.add(lead)
    db_session.commit()
    return lead


@pytest.mark.parametrize("status", [m.LeadStatus.SOURCED, m.LeadStatus.ENRICHED,
                                    m.LeadStatus.EMAIL_FOUND, m.LeadStatus.FLAGGED])
def test_an_imported_lead_in_a_pre_verified_status_is_eligible(
        db_session, strategy, status) -> None:
    lead = _lead(db_session, strategy, status)

    report = bulk_verify_imported.preview(db_session, strategy.id)

    assert report.eligible == 1
    assert report.lead_ids == [lead.id]


@pytest.mark.parametrize("status", [m.LeadStatus.VERIFIED, m.LeadStatus.DROPPED,
                                    m.LeadStatus.CONTACTED])
def test_an_imported_lead_already_past_verification_is_not_eligible(
        db_session, strategy, status) -> None:
    _lead(db_session, strategy, status)

    assert bulk_verify_imported.preview(db_session, strategy.id).eligible == 0


def test_sourced_and_dataset_leads_are_never_eligible(db_session, strategy) -> None:
    """GAP-LV-16 and GAP-LV-17 stay in force for leads the pipeline found itself."""
    _lead(db_session, strategy, m.LeadStatus.FLAGGED, source="dataset")
    _lead(db_session, strategy, m.LeadStatus.FLAGGED, source="apollo")
    _lead(db_session, strategy, m.LeadStatus.SOURCED, source="manual")

    assert bulk_verify_imported.preview(db_session, strategy.id).eligible == 0


def test_another_strategys_imported_leads_are_not_counted(
        db_session, strategy, test_user) -> None:
    other = m.Strategy(product_id=strategy.product_id, flow_type=m.FlowType.WITH_CLIENTS)
    db_session.add(other)
    db_session.commit()
    _lead(db_session, other, m.LeadStatus.FLAGGED)

    assert bulk_verify_imported.preview(db_session, strategy.id).eligible == 0


def test_a_call_only_lead_is_never_eligible(db_session, strategy) -> None:
    """A phone-only lead has no address to declare verified (docs/features/call-only-leads.md)."""
    lead = _lead(db_session, strategy, m.LeadStatus.FLAGGED, email=False)
    lead.enrichment_json = {"status_hold": "call_only"}
    db_session.commit()

    assert bulk_verify_imported.preview(db_session, strategy.id).eligible == 0


def test_preview_counts_leads_without_a_clean_verdict(db_session, strategy) -> None:
    _lead(db_session, strategy, m.LeadStatus.FLAGGED, verdict="valid")
    _lead(db_session, strategy, m.LeadStatus.FLAGGED, verdict="catch_all")
    _lead(db_session, strategy, m.LeadStatus.EMAIL_FOUND, verdict="invalid")
    _lead(db_session, strategy, m.LeadStatus.EMAIL_FOUND)  # never checked

    report = bulk_verify_imported.preview(db_session, strategy.id).as_dict()

    assert report["eligible"] == 4
    assert report["without_clean_verdict"] == 3
    assert report["by_status"] == {"email_found": 2, "flagged": 2}


def test_preview_changes_nothing(db_session, strategy) -> None:
    lead = _lead(db_session, strategy, m.LeadStatus.FLAGGED)

    bulk_verify_imported.preview(db_session, strategy.id)

    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.FLAGGED


def test_apply_verifies_every_eligible_lead_and_audits_each(
        db_session, strategy, test_user) -> None:
    leads = [_lead(db_session, strategy, m.LeadStatus.FLAGGED, verdict="catch_all"),
             _lead(db_session, strategy, m.LeadStatus.EMAIL_FOUND)]

    result = bulk_verify_imported.apply(
        db_session, strategy, reason="I uploaded these and know them",
        expected_count=2, owner_id=test_user.id)

    assert result["verified"] == 2
    assert result["without_clean_verdict"] == 2
    db_session.expire_all()
    assert all(db_session.get(m.Lead, lead.id).status is m.LeadStatus.VERIFIED
               for lead in leads)
    rows = db_session.query(m.ComplianceAuditLog).filter_by(
        decision=bulk_verify_imported.AUDIT_DECISION).all()
    assert len(rows) == 2, "one audit row per lead that moved"
    assert len(bulk_verify_imported.AUDIT_DECISION) <= 30, "String(30) (M-100)"
    assert {row.checks_json["bulk_run_id"] for row in rows} == {result["run_id"]}
    verdicts = {row.checks_json["verifier_verdict"] for row in rows}
    assert verdicts == {"catch_all", "none"}


def test_apply_refuses_a_stale_count_and_changes_nothing(
        db_session, strategy, test_user) -> None:
    lead = _lead(db_session, strategy, m.LeadStatus.FLAGGED)
    _lead(db_session, strategy, m.LeadStatus.FLAGGED)  # arrived after the preview

    with pytest.raises(HTTPException) as refused:
        bulk_verify_imported.apply(db_session, strategy, reason="ok",
                                   expected_count=1, owner_id=test_user.id)

    assert refused.value.status_code == 409
    assert refused.value.detail["error"] == "bulk_verify_count_changed"
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.FLAGGED
    assert db_session.query(m.ComplianceAuditLog).count() == 0


def test_apply_requires_a_reason(db_session, strategy, test_user) -> None:
    _lead(db_session, strategy, m.LeadStatus.FLAGGED)

    with pytest.raises(HTTPException) as refused:
        bulk_verify_imported.apply(db_session, strategy, reason="   ",
                                   expected_count=1, owner_id=test_user.id)

    assert refused.value.status_code == 422
    assert refused.value.detail["error"] == "bulk_verify_reason_required"


def test_apply_with_nothing_eligible_moves_nothing(db_session, strategy, test_user) -> None:
    result = bulk_verify_imported.apply(db_session, strategy, reason="nothing to do",
                                        expected_count=0, owner_id=test_user.id)

    assert result["verified"] == 0
    assert db_session.query(m.ComplianceAuditLog).count() == 0
