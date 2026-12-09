"""app/services/icp_criteria.py: ICP criteria CRUD functions.

Offline and deterministic (R-G6): the SQLite session fixture, no network.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException

from app.db import models as m


class TestGetIcpCriteria:
    def test_get_icp_criteria_returns_empty_dict_when_null(
        self, db_session, test_user, product_with_strategy
    ) -> None:
        """Get returns {} for NULL criteria."""
        from app.services.icp_criteria import get_icp_criteria

        _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)

        result = get_icp_criteria(db_session, strategy.id, test_user.id)
        assert result == {}

    def test_get_icp_criteria_returns_stored_criteria(
        self, db_session, test_user, product_with_strategy
    ) -> None:
        """Get returns actual criteria dict."""
        from app.services.icp_criteria import get_icp_criteria

        _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)
        criteria = {
            "industries": ["HVAC", "Plumbing"],
            "locations": ["California", "Texas"],
        }
        strategy.icp_criteria_json = criteria
        db_session.commit()

        result = get_icp_criteria(db_session, strategy.id, test_user.id)
        assert result == criteria

    def test_get_icp_criteria_raises_404_when_strategy_not_found(
        self, db_session, test_user
    ) -> None:
        """Get raises 404 when strategy does not exist."""
        from app.services.icp_criteria import get_icp_criteria

        fake_id = uuid.uuid4()
        with pytest.raises(HTTPException) as exc_info:
            get_icp_criteria(db_session, fake_id, test_user.id)
        assert exc_info.value.status_code == 404

    def test_get_icp_criteria_raises_404_when_user_does_not_own_strategy(
        self, db_session, test_user, product_with_strategy
    ) -> None:
        """Get raises 404 when user does not own the strategy (R-C4)."""
        from app.services.icp_criteria import get_icp_criteria

        _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)

        # Try to access with a different user_id
        other_user_id = uuid.uuid4()
        with pytest.raises(HTTPException) as exc_info:
            get_icp_criteria(db_session, strategy.id, other_user_id)
        assert exc_info.value.status_code == 404


class TestUpdateIcpCriteria:
    def test_update_icp_criteria_saves_to_strategy(
        self, db_session, test_user, product_with_strategy
    ) -> None:
        """Update persists criteria to DB."""
        from app.services.icp_criteria import update_icp_criteria

        _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)

        new_criteria = {
            "industries": ["HVAC", "Plumbing"],
            "locations": ["California", "Texas"],
        }
        result = update_icp_criteria(db_session, strategy.id, test_user.id, new_criteria)

        # Verify the return value
        assert result["strategy_id"] == str(strategy.id)
        assert result["icp"] == new_criteria
        assert "summary" in result
        assert "HVAC" in result["summary"]
        assert "California" in result["summary"]

        # Verify persistence
        db_session.refresh(strategy)
        assert strategy.icp_criteria_json == new_criteria

    def test_update_icp_criteria_generates_summary(
        self, db_session, test_user, product_with_strategy
    ) -> None:
        """Update generates summary from criteria."""
        from app.services.icp_criteria import update_icp_criteria

        _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)

        criteria = {
            "industries": ["HVAC", "Plumbing", "Electrical"],
            "locations": ["California", "Texas"],
        }
        result = update_icp_criteria(db_session, strategy.id, test_user.id, criteria)

        # Summary should contain industries and locations
        summary = result["summary"]
        assert "HVAC" in summary
        assert "Plumbing" in summary
        assert "Electrical" in summary
        assert "in California" in summary or "California" in summary
        assert "in Texas" in summary or "Texas" in summary

    def test_update_icp_criteria_raises_404_when_strategy_not_found(
        self, db_session, test_user
    ) -> None:
        """Update raises 404 when strategy does not exist."""
        from app.services.icp_criteria import update_icp_criteria

        fake_id = uuid.uuid4()
        criteria = {"industries": ["HVAC"]}
        with pytest.raises(HTTPException) as exc_info:
            update_icp_criteria(db_session, fake_id, test_user.id, criteria)
        assert exc_info.value.status_code == 404

    def test_update_icp_criteria_raises_404_when_user_does_not_own_strategy(
        self, db_session, test_user, product_with_strategy
    ) -> None:
        """Update raises 404 when user does not own the strategy (R-C4)."""
        from app.services.icp_criteria import update_icp_criteria

        _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)

        # Try to update with a different user_id
        other_user_id = uuid.uuid4()
        criteria = {"industries": ["HVAC"]}
        with pytest.raises(HTTPException) as exc_info:
            update_icp_criteria(db_session, strategy.id, other_user_id, criteria)
        assert exc_info.value.status_code == 404
