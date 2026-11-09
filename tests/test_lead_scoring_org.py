"""Tests for lead_scoring._org() nested-enrichment path fix.

The production pipeline stores enrichment data at
enrichment_json["enrichment"][...]; _org() must resolve both the legacy
top-level path (used by existing tests) and the nested production path.
"""
import pytest

from app.db import models as m
from app.services import lead_scoring


class TestOrgNestedEnrichment:
    def _lead(self, db, strategy, enrichment_json):
        lead = m.Lead(
            strategy_id=strategy.id,
            source="dataset",
            full_name="Test Owner",
            company="Test Co",
            status=m.LeadStatus.ENRICHED,
            enrichment_json=enrichment_json,
        )
        db.add(lead)
        db.flush()
        return lead

    def test_nested_dataset_path(self, db_session, verified_strategy):
        """_org() reads enrichment_json['enrichment']['organization'] (dataset path)."""
        lead = self._lead(db_session, verified_strategy, {
            "enrichment": {
                "organization": {
                    "industry": "air conditioning contractor",
                    "city": "Houston",
                }
            }
        })
        org = lead_scoring._org(lead)
        assert org.get("industry") == "air conditioning contractor"
        assert org.get("city") == "Houston"

    def test_nested_apollo_path(self, db_session, verified_strategy):
        """_org() reads enrichment_json['enrichment']['person']['organization'] (Apollo path)."""
        lead = self._lead(db_session, verified_strategy, {
            "enrichment": {
                "person": {
                    "organization": {
                        "industry": "software",
                        "num_employees": 42,
                    }
                }
            }
        })
        org = lead_scoring._org(lead)
        assert org.get("industry") == "software"

    def test_legacy_top_level_person_org(self, db_session, verified_strategy):
        """_org() still reads legacy top-level enrichment_json['person']['organization']."""
        lead = self._lead(db_session, verified_strategy, {
            "person": {"organization": {"industry": "fire protection"}}
        })
        org = lead_scoring._org(lead)
        assert org.get("industry") == "fire protection"

    def test_legacy_top_level_organization(self, db_session, verified_strategy):
        """_org() still reads legacy top-level enrichment_json['organization']."""
        lead = self._lead(db_session, verified_strategy, {
            "organization": {"industry": "plumbing"}
        })
        org = lead_scoring._org(lead)
        assert org.get("industry") == "plumbing"

    def test_empty_enrichment_returns_empty_dict(self, db_session, verified_strategy):
        """_org() returns {} when enrichment_json is empty or None."""
        lead = self._lead(db_session, verified_strategy, {})
        assert lead_scoring._org(lead) == {}

    def test_industry_match_uses_nested_enrichment(self, db_session, verified_strategy):
        """industry_match() returns 1.0 when ICP industry matches the nested path."""
        lead = self._lead(db_session, verified_strategy, {
            "enrichment": {
                "organization": {"industry": "hvac contractor"}
            }
        })
        icp = {"industries": ["hvac"], "keywords": []}
        score = lead_scoring.industry_match(lead, icp)
        assert score == 1.0, f"Expected 1.0, got {score} (was returning 0.5 before fix)"
