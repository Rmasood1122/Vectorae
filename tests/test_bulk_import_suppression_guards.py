"""SAFETY GUARD: a CSV import never turns a suppressed or excluded person into
a lead that can be contacted.

Imported leads skip the sourcing stage, where suppression and the F05
exclusion lists are normally checked. So the import's email check
(lead_tasks.prepare_import_verification) checks them first: such a lead is
DROPPED with its reason, is never sent to the paid verifier, and never becomes
VERIFIED (the only status a sequence enrolls).
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import guardrails, system_settings
from app.workers import bulk_import_worker, lead_tasks


@pytest.fixture()
def published(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(lead_tasks, "start_import_verification_chain",
                        lambda batch_id: calls.append(batch_id))
    return calls


def _import(db, user, strategy, rows):
    job = m.BulkImport(id=uuid.uuid4(), user_id=user.id, strategy_id=strategy.id,
                       filename="leads.csv", status=m.BulkImportStatus.IMPORTING,
                       total_rows=len(rows), valid_rows=len(rows), failed_rows=0)
    db.add(job)
    db.flush()
    for i, data in enumerate(rows, start=1):
        db.add(m.BulkImportRow(id=uuid.uuid4(), bulk_import_id=job.id, row_number=i,
                               raw_data_json={"client_name": f"Owner {i}", **data},
                               status=m.BulkImportRowStatus.VALIDATED))
    db.commit()
    return bulk_import_worker.process_bulk_import(str(job.id), db)


def _lead(db, strategy, email):
    return db.execute(select(m.Lead).where(m.Lead.strategy_id == strategy.id,
                                           m.Lead.email == email)).scalar_one()


def _owner(db, strategy):
    return db.get(m.Product, strategy.product_id).user_id


def test_a_suppressed_email_is_dropped_and_never_checked(
        db_session, test_user, verified_strategy, published, fake_verifier):
    db_session.add(m.SuppressionEntry(email="optedout@shop1.com", reason="unsubscribed"))
    db_session.commit()
    _import(db_session, test_user, verified_strategy,
            [{"email": "optedout@shop1.com"},
             # The positive control carries a title because an automatic
             # VERIFIED requires a named role to address
             # (docs/features/verified-requires-named-role.md). Without one
             # this lead would hold at FLAGGED and the control would stop
             # proving that a contactable lead gets through.
             {"email": "ok@shop2.com", "title": "Owner"}])
    lead_tasks.verify_emails_impl(db_session, uuid.UUID(published[0]), fake_verifier)

    gone = _lead(db_session, verified_strategy, "optedout@shop1.com")
    assert gone.status is m.LeadStatus.DROPPED
    assert gone.enrichment_json["dropped_reason"] == "suppressed"
    assert fake_verifier.verify_calls == 1  # only ok@shop2.com was paid for
    assert _lead(db_session, verified_strategy, "ok@shop2.com").status is m.LeadStatus.VERIFIED


def test_a_suppressed_phone_drops_the_lead(db_session, test_user, verified_strategy,
                                           published):
    db_session.add(m.SuppressionEntry(phone="+15550102000", reason="stop_reply"))
    db_session.commit()
    _import(db_session, test_user, verified_strategy,
            [{"email": "owner@shop1.com", "phone": "+1 (555) 010-2000"}])
    lead = _lead(db_session, verified_strategy, "owner@shop1.com")
    assert lead.status is m.LeadStatus.DROPPED
    assert lead.enrichment_json["dropped_reason"] == "suppressed"
    assert published == []  # nothing left to check: no paid call is queued


def test_an_excluded_domain_drops_the_lead(db_session, test_user, verified_strategy,
                                           published):
    system_settings.set(db_session, "guardrails_enabled", True)
    guardrails.upsert_exclusion(db_session, _owner(db_session, verified_strategy),
                                "domain", "customer-shop.com", reason="customer")
    db_session.commit()
    _import(db_session, test_user, verified_strategy,
            [{"email": "boss@customer-shop.com"}, {"email": "ok@shop2.com"}])

    lead = _lead(db_session, verified_strategy, "boss@customer-shop.com")
    assert lead.status is m.LeadStatus.DROPPED
    assert lead.enrichment_json["dropped_reason"] == "excluded"
    assert lead.enrichment_json["excluded_by"]
    assert _lead(db_session, verified_strategy, "ok@shop2.com").status is m.LeadStatus.EMAIL_FOUND


def test_a_dropped_import_lead_is_never_enrolled(db_session, test_user, verified_strategy,
                                                 published, fake_claude, email_sequence):
    from app.services.sequence_engine import enroll_leads

    db_session.add(m.SuppressionEntry(email="optedout@shop1.com", reason="unsubscribed"))
    db_session.commit()
    _import(db_session, test_user, verified_strategy, [{"email": "optedout@shop1.com"}])
    assert enroll_leads(db_session, email_sequence) == 0
