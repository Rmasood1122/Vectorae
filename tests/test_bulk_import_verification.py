"""CSV bulk import -> email check -> leads a sequence can enroll.

What must hold:
  * the strategy page's upload names its strategy, and only the caller's own
    strategy is accepted (another account's is 404, never revealed);
  * a job without a strategy creates no lead and says why once (before this,
    every row failed on leads.strategy_id NOT NULL);
  * the import's new leads go through the SAME verify -> finalize stages as
    sourced leads (no Apollo search, no enrichment) in one import batch;
  * deliverable -> VERIFIED (enrollable), risky -> FLAGGED, undeliverable ->
    DROPPED;
  * imported leads are never Autopilot's;
  * a broker failure loses no imported lead.
"""
from __future__ import annotations

import io
import uuid

import pytest
from sqlalchemy import select

from app.db import models as m
from app.integrations.base import EmailVerificationStatus
from app.workers import bulk_import_worker, lead_tasks
from tests.conftest import NOW, auth_headers


@pytest.fixture()
def published(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(lead_tasks, "start_import_verification_chain",
                        lambda batch_id: calls.append(batch_id))
    return calls


def make_job(db, user, strategy, emails):
    job = m.BulkImport(id=uuid.uuid4(), user_id=user.id,
                       strategy_id=strategy.id if strategy else None,
                       filename="leads.csv", status=m.BulkImportStatus.IMPORTING,
                       total_rows=len(emails), valid_rows=len(emails), failed_rows=0)
    db.add(job)
    db.flush()
    for i, email in enumerate(emails, start=1):
        db.add(m.BulkImportRow(id=uuid.uuid4(), bulk_import_id=job.id, row_number=i,
                               raw_data_json={"client_name": f"Owner {i}", "email": email,
                                              "company": f"Shop {i}", "title": "Owner"},
                               status=m.BulkImportRowStatus.VALIDATED))
    db.commit()
    return job


def leads_of(db, strategy):
    return db.execute(select(m.Lead).where(m.Lead.strategy_id == strategy.id)
                      .order_by(m.Lead.email)).scalars().all()


def run_chain(db, batch_id, verifier):
    lead_tasks.verify_emails_impl(db, uuid.UUID(batch_id), verifier)
    return lead_tasks.finalize_lead_batch_impl(db, uuid.UUID(batch_id))


class TestImportIsChecked:
    def test_new_leads_join_one_import_batch_and_the_chain_is_published(
            self, db_session, test_user, verified_strategy, published):
        job = make_job(db_session, test_user, verified_strategy,
                       ["a@shop1.com", "b@shop2.com"])
        result = bulk_import_worker.process_bulk_import(str(job.id), db_session)

        assert result["created"] == 2
        assert result["verification"]["queued"] == 2
        assert published == [result["verification"]["batch_id"]]
        batch = db_session.get(m.LeadBatch, uuid.UUID(published[0]))
        assert batch.source_provider == lead_tasks.IMPORT_SOURCE
        assert batch.stage is m.BatchStage.VERIFYING
        assert batch.strategy_id == verified_strategy.id
        leads = leads_of(db_session, verified_strategy)
        assert {lead.status for lead in leads} == {m.LeadStatus.EMAIL_FOUND}
        assert {lead.batch_id for lead in leads} == {batch.id}

    def test_verdicts_map_like_sourced_leads_and_verified_ones_enroll(
            self, db_session, test_user, verified_strategy, published, fake_verifier,
            fake_claude, email_sequence):
        from app.services.sequence_engine import enroll_leads

        job = make_job(db_session, test_user, verified_strategy,
                       ["good@shop1.com", "risky@shop2.com", "bad@shop3.com"])
        bulk_import_worker.process_bulk_import(str(job.id), db_session)
        fake_verifier.verdicts = {"risky@shop2.com": EmailVerificationStatus.RISKY,
                                  "bad@shop3.com": EmailVerificationStatus.UNDELIVERABLE}
        summary = run_chain(db_session, published[0], fake_verifier)

        by_email = {lead.email: lead.status for lead in leads_of(db_session, verified_strategy)}
        assert by_email == {"good@shop1.com": m.LeadStatus.VERIFIED,
                            "risky@shop2.com": m.LeadStatus.FLAGGED,
                            "bad@shop3.com": m.LeadStatus.DROPPED}
        assert fake_verifier.verify_calls == 3
        assert summary["counts"]["verified"] == 1
        batch = db_session.get(m.LeadBatch, uuid.UUID(published[0]))
        assert batch.stage is m.BatchStage.FINALIZED
        # The verified lead is what the manual launch enrolls.
        assert enroll_leads(db_session, email_sequence, now=NOW) == 1

    def test_an_import_with_no_new_lead_publishes_nothing(
            self, db_session, test_user, verified_strategy, published):
        first = make_job(db_session, test_user, verified_strategy, ["a@shop1.com"])
        bulk_import_worker.process_bulk_import(str(first.id), db_session)
        published.clear()
        again = make_job(db_session, test_user, verified_strategy, ["a@shop1.com"])
        result = bulk_import_worker.process_bulk_import(str(again.id), db_session)
        assert result["skipped"] == 1
        assert result["verification"] == {"queued": 0}
        assert published == []

    def test_a_broker_failure_keeps_the_imported_leads(
            self, db_session, test_user, verified_strategy, monkeypatch):
        def down(batch_id):
            raise ConnectionError("broker down")

        monkeypatch.setattr(lead_tasks, "start_import_verification_chain", down)
        job = make_job(db_session, test_user, verified_strategy, ["a@shop1.com"])
        result = bulk_import_worker.process_bulk_import(str(job.id), db_session)

        assert result["created"] == 1
        assert result["verification"]["error"] == "ConnectionError"
        db_session.refresh(job)
        assert job.status is m.BulkImportStatus.COMPLETED
        assert len(leads_of(db_session, verified_strategy)) == 1
        batch = db_session.get(m.LeadBatch, uuid.UUID(result["verification"]["batch_id"]))
        assert "broker down" in batch.error


class TestNoStrategy:
    def test_a_job_without_a_strategy_fails_once_with_the_reason(
            self, db_session, test_user, published):
        job = make_job(db_session, test_user, None, ["a@shop1.com"])
        result = bulk_import_worker.process_bulk_import(str(job.id), db_session)

        db_session.refresh(job)
        assert job.status is m.BulkImportStatus.FAILED
        assert result["error"] == bulk_import_worker.NO_STRATEGY
        assert job.error_summary["import_errors"][0]["error"] == bulk_import_worker.NO_STRATEGY
        assert db_session.execute(select(m.Lead)).scalars().all() == []
        assert published == []


class TestNotAutopilots:
    def test_the_import_batch_is_not_in_autopilots_snapshot(
            self, db_session, test_user, verified_strategy, published, fake_verifier):
        from app.services import autopilot

        job = make_job(db_session, test_user, verified_strategy, ["good@shop1.com"])
        bulk_import_worker.process_bulk_import(str(job.id), db_session)
        run_chain(db_session, published[0], fake_verifier)
        row = m.AutopilotLaunch(strategy_id=verified_strategy.id, enabled=True,
                                batch_ids_json=[])
        db_session.add(row)
        db_session.flush()
        assert autopilot._snapshot(db_session, row) == []


class TestUploadNamesItsStrategy:
    CSV = b"client_name,email,company,title\nJohn Doe,john@shop1.com,Shop 1,Owner\n"

    def _upload(self, client, user, strategy_id=None):
        data = {"strategy_id": strategy_id} if strategy_id is not None else {}
        return client.post("/bulk-import/upload",
                           files={"file": ("leads.csv", io.BytesIO(self.CSV))},
                           data=data, headers=auth_headers(user))

    def test_the_callers_strategy_is_stored_on_the_job(
            self, client, db_session, test_user, verified_strategy):
        response = self._upload(client, test_user, str(verified_strategy.id))
        assert response.status_code == 200
        job = db_session.get(m.BulkImport, uuid.UUID(response.json()["import_id"]))
        assert job.strategy_id == verified_strategy.id

    def test_another_accounts_strategy_is_not_found(
            self, client, db_session, verified_strategy):
        other = m.User(email="other-import@test.dev", email_verified=True)
        db_session.add(other)
        db_session.commit()
        response = self._upload(client, other, str(verified_strategy.id))
        assert response.status_code == 404
        assert db_session.execute(select(m.BulkImport)).scalars().all() == []

    def test_a_malformed_strategy_id_is_refused(self, client, test_user):
        assert self._upload(client, test_user, "not-a-uuid").status_code == 400


class TestNamesKeepTheirCase:
    """Messages are personalised from these fields: "Hi John", not "Hi john"."""

    def test_upload_to_lead_keeps_name_company_and_title(
            self, client, db_session, test_user, verified_strategy, published, monkeypatch):
        csv_bytes = (b"client_name,email,company,title\n"
                     b"John McKay,John.McKay@CoolAir.com,Cool Air LLC,Owner\n")
        response = client.post("/bulk-import/upload",
                               files={"file": ("leads.csv", io.BytesIO(csv_bytes))},
                               data={"strategy_id": str(verified_strategy.id)},
                               headers=auth_headers(test_user))
        import_id = response.json()["import_id"]
        # Run the import in this session instead of on a worker.
        monkeypatch.setattr(bulk_import_worker.process_bulk_import, "delay",
                            lambda job_id: None)
        assert client.post(f"/bulk-import/{import_id}/confirm",
                           headers=auth_headers(test_user)).status_code == 200
        bulk_import_worker.process_bulk_import(import_id, db_session)

        lead = leads_of(db_session, verified_strategy)[0]
        assert lead.full_name == "John McKay"
        assert lead.company == "Cool Air LLC"
        assert lead.title == "Owner"
        assert lead.email == "john.mckay@coolair.com"
