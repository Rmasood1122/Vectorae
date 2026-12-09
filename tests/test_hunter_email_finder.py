"""Tests for Hunter email finder integration in the pipeline."""

import uuid
import pytest
from sqlalchemy.orm import Session

from app.db.models import Lead, LeadBatch, LeadStatus, BatchStage
from app.services.hunter_email_finder import should_use_hunter_email_finder, find_emails_with_hunter
from app.workers.lead_tasks import start_discovery_batch


class TestHunterEmailFinderIntegration:
    """Test Hunter email finder wiring into the pipeline."""

    def test_should_use_hunter_email_finder_when_set(self):
        """Check if Hunter email finder should be used when set in batch summary."""
        summary = {"email_finder_provider": "hunter"}
        assert should_use_hunter_email_finder(summary) is True

    def test_should_not_use_hunter_when_not_set(self):
        """Hunter should not be used when not in batch summary."""
        summary = {}
        assert should_use_hunter_email_finder(summary) is False

    def test_should_not_use_hunter_when_summary_none(self):
        """Hunter should not be used when batch summary is None."""
        assert should_use_hunter_email_finder(None) is False

    @pytest.mark.skip(reason="Requires full database setup and Celery infrastructure")
    def test_start_discovery_batch_stores_email_finder_provider(self, db_session, verified_strategy):
        """Verify start_discovery_batch stores email_finder_provider in summary_json."""
        batch = start_discovery_batch(
            db_session,
            verified_strategy.id,
            icp_criteria={"industries": ["test"]},
            source_provider="apollo",
            email_finder_provider="hunter"
        )

        assert batch.summary_json is not None
        assert batch.summary_json.get("email_finder_provider") == "hunter"

    @pytest.mark.skip(reason="Requires full database setup and Celery infrastructure")
    def test_start_discovery_batch_no_email_finder_provider(self, db_session, verified_strategy):
        """Verify start_discovery_batch works without email_finder_provider."""
        batch = start_discovery_batch(
            db_session,
            verified_strategy.id,
            icp_criteria={"industries": ["test"]},
            source_provider="apollo"
        )

        assert batch.summary_json is None or batch.summary_json.get("email_finder_provider") is None

    def test_choose_source_handles_hunter_request(self, db_session):
        """Verify choose_source handles source="hunter"."""
        from app.services import business_dataset

        # With source="hunter", should return the default lead provider (apollo)
        source = business_dataset.choose_source(
            db_session,
            {"industries": ["test"]},
            requested="hunter"
        )

        # Hunter is an email finder, not a lead source, so it should return the default provider
        assert source in ("apollo", "dataset")

    def test_choose_source_dataset_request(self, db_session):
        """Verify choose_source still handles dataset request."""
        from app.services import business_dataset

        source = business_dataset.choose_source(
            db_session,
            {"industries": ["test"]},
            requested="dataset"
        )

        assert source == "dataset"

    def test_choose_source_provider_request(self, db_session):
        """Verify choose_source still handles provider request."""
        from app.services import business_dataset

        source = business_dataset.choose_source(
            db_session,
            {"industries": ["test"]},
            requested="provider"
        )

        assert source == "dataset"  # choose_source always returns dataset (Apollo removed)


class TestHunterEmailFinderServiceIntegration:
    """Test the Hunter email finder service function."""

    @pytest.mark.skip(reason="Requires mock Hunter API")
    def test_find_emails_with_hunter_basic(self, db_session, batch_with_enriched_leads):
        """Test finding emails with Hunter for a batch of leads."""
        leads = db_session.query(Lead).filter(
            Lead.batch_id == batch_with_enriched_leads.id,
            Lead.status == LeadStatus.ENRICHED,
            Lead.email.is_(None)
        ).all()

        if not leads:
            pytest.skip("No enriched leads without emails")

        counts = find_emails_with_hunter(
            db_session,
            batch_with_enriched_leads.id,
            leads
        )

        assert isinstance(counts, dict)
        assert "found" in counts
        assert "already_had" in counts
        assert "dropped" in counts
        assert "dropped_by_reason" in counts

    @pytest.mark.skip(reason="Requires mock Hunter API")
    def test_find_emails_marked_as_verified(self, db_session, batch_with_enriched_leads):
        """Test that emails found by Hunter are marked as verified."""
        leads = db_session.query(Lead).filter(
            Lead.batch_id == batch_with_enriched_leads.id,
            Lead.status == LeadStatus.ENRICHED,
            Lead.email.is_(None),
            Lead.full_name.isnot(None)
        ).limit(1).all()

        if not leads:
            pytest.skip("No suitable leads")

        lead = leads[0]
        old_status = lead.status

        counts = find_emails_with_hunter(db_session, batch_with_enriched_leads.id, [lead])

        if counts["found"] > 0:
            # Reload from DB to see if status was updated
            db_session.refresh(lead)
            assert lead.status == LeadStatus.EMAIL_FOUND
            assert lead.email is not None
            assert lead.enrichment_json.get("verified_via") == "hunter"
