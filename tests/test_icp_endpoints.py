"""Tests for ICP endpoints and related functionality."""

import uuid

import pytest

from app.db.models import FlowType, Strategy, StrategyStatus


class TestIcpCriteria:
    def test_strategy_has_icp_criteria_json_field(self, db_session):
        """Test that Strategy.icp_criteria_json field exists and persists to DB."""
        # Create a test strategy with icp_criteria_json
        test_id = uuid.uuid4()
        test_product_id = uuid.uuid4()

        icp_criteria = {
            "industries": ["technology", "healthcare"],
            "company_size": {"min": 10, "max": 500},
            "keywords": ["cloud", "AI"],
            "locations": ["US", "CA"]
        }

        strategy = Strategy(
            id=test_id,
            product_id=test_product_id,
            flow_type=FlowType.NO_CLIENTS,
            status=StrategyStatus.PENDING,
            icp_criteria_json=icp_criteria,
        )

        db_session.add(strategy)
        db_session.commit()

        # Retrieve the strategy and verify the field persists
        result = db_session.query(Strategy).filter(Strategy.id == test_id).first()
        assert result is not None
        assert result.icp_criteria_json == icp_criteria
        assert result.icp_criteria_json["industries"] == ["technology", "healthcare"]
        assert result.icp_criteria_json["company_size"]["max"] == 500
