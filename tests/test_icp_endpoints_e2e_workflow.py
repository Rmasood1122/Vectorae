"""End-to-end workflow test for ICP endpoints: GET → PATCH → GET cycle.

Tests the full realistic workflow: retrieve empty criteria, update with new data,
verify persistence. Offline (R-G6): SQLite, no network.
"""

from __future__ import annotations

import pytest

from app.db import models as m


class TestIcpWorkflowGetUpdateGetCycle:
    def test_icp_workflow_get_update_get_cycle(
        self, client, product_with_strategy, db_session
    ) -> None:
        """Full workflow: GET empty → PATCH update → GET verify persistence.

        This test exercises both endpoints in a realistic user workflow:
        1. Create a strategy in test DB with a known user
        2. GET /strategies/{id}/icp - expect initial empty response
        3. PATCH /strategies/{id}/icp with new criteria
        4. GET /strategies/{id}/icp - expect updated data persisted
        5. Verify all three responses are consistent
        """
        # Setup: Create a strategy in test DB with a known user
        _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)
        strategy_id = strategy.id

        # Step 1: GET /strategies/{id}/icp - expect initial empty response
        response = client.get(f"/strategies/{strategy_id}/icp")
        assert response.status_code == 200, f"Initial GET failed: {response.text}"

        initial_data = response.json()
        assert initial_data["strategy_id"] == str(strategy_id)
        assert initial_data["icp"] == {}, "Initial ICP should be empty dict"
        assert initial_data["has_criteria"] is False, "Initial has_criteria should be False"

        # Step 2: PATCH /strategies/{id}/icp with new criteria
        new_criteria = {
            "industries": ["HVAC", "Plumbing"],
            "locations": ["California", "Texas"],
        }
        response = client.patch(
            f"/strategies/{strategy_id}/icp",
            json={"icp": new_criteria},
        )
        assert response.status_code == 200, f"PATCH failed: {response.text}"

        patch_data = response.json()
        assert patch_data["strategy_id"] == str(strategy_id)
        assert patch_data["icp"] == new_criteria, "PATCH response should contain updated criteria"
        assert "summary" in patch_data, "PATCH response should include summary"

        # Verify summary contains the industries and locations
        summary = patch_data["summary"]
        assert "HVAC" in summary, f"Summary should contain HVAC: {summary}"
        assert "Plumbing" in summary, f"Summary should contain Plumbing: {summary}"
        assert "California" in summary, f"Summary should contain California: {summary}"
        assert "Texas" in summary, f"Summary should contain Texas: {summary}"

        # Step 3: GET /strategies/{id}/icp again - verify persistence
        response = client.get(f"/strategies/{strategy_id}/icp")
        assert response.status_code == 200, f"Follow-up GET failed: {response.text}"

        final_data = response.json()
        assert final_data["strategy_id"] == str(strategy_id)
        assert final_data["icp"] == new_criteria, "GET response should match PATCH update"
        assert final_data["has_criteria"] is True, "has_criteria should be True after update"
        # Note: GET endpoint returns {strategy_id, icp, has_criteria} but not summary

        # Step 4: Verify all three responses are consistent
        # Initial GET had empty criteria
        assert initial_data["has_criteria"] is False
        assert initial_data["icp"] == {}

        # PATCH updated the criteria and provided a summary
        assert patch_data["icp"] == new_criteria
        assert "summary" in patch_data

        # Final GET reflects the PATCH update
        assert final_data["icp"] == patch_data["icp"], "GET should match PATCH update"
        assert final_data["has_criteria"] is True
        # GET endpoint does not return summary, only PATCH does
        assert "summary" not in final_data, "GET should not include summary"

    def test_icp_workflow_empty_clear_cycle(
        self, client, product_with_strategy, db_session
    ) -> None:
        """Workflow: GET with data → PATCH clear → GET verify cleared.

        Verifies that criteria can be set, then cleared by sending empty dict.
        """
        # Setup: Create a strategy with pre-populated criteria
        _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)
        initial_criteria = {
            "industries": ["HVAC"],
            "locations": ["Florida"],
        }
        strategy.icp_criteria_json = initial_criteria
        db_session.commit()
        strategy_id = strategy.id

        # Step 1: GET /strategies/{id}/icp - verify initial data exists
        response = client.get(f"/strategies/{strategy_id}/icp")
        assert response.status_code == 200

        initial_data = response.json()
        assert initial_data["icp"] == initial_criteria
        assert initial_data["has_criteria"] is True

        # Step 2: PATCH /strategies/{id}/icp to clear criteria (send empty dict)
        response = client.patch(
            f"/strategies/{strategy_id}/icp",
            json={"icp": {}},
        )
        assert response.status_code == 200

        patch_data = response.json()
        assert patch_data["icp"] == {}
        assert patch_data["summary"] == "", "Empty criteria should produce empty summary"

        # Step 3: GET /strategies/{id}/icp - verify cleared
        response = client.get(f"/strategies/{strategy_id}/icp")
        assert response.status_code == 200

        final_data = response.json()
        assert final_data["icp"] == {}, "ICP should be empty after clearing"
        assert final_data["has_criteria"] is False, "has_criteria should be False after clearing"

    def test_icp_workflow_multiple_updates(
        self, client, product_with_strategy, db_session
    ) -> None:
        """Workflow: GET → PATCH with data1 → GET → PATCH with data2 → GET.

        Verifies that criteria can be updated multiple times in sequence.
        """
        _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)
        strategy_id = strategy.id

        # Initial GET - empty
        response = client.get(f"/strategies/{strategy_id}/icp")
        assert response.status_code == 200
        assert response.json()["icp"] == {}

        # First PATCH - set criteria
        criteria_1 = {
            "industries": ["HVAC"],
            "locations": ["California"],
        }
        response = client.patch(
            f"/strategies/{strategy_id}/icp",
            json={"icp": criteria_1},
        )
        assert response.status_code == 200
        assert response.json()["icp"] == criteria_1

        # GET after first PATCH
        response = client.get(f"/strategies/{strategy_id}/icp")
        assert response.status_code == 200
        assert response.json()["icp"] == criteria_1

        # Second PATCH - update criteria
        criteria_2 = {
            "industries": ["HVAC", "Plumbing", "Electrical"],
            "locations": ["California", "Texas", "Florida"],
        }
        response = client.patch(
            f"/strategies/{strategy_id}/icp",
            json={"icp": criteria_2},
        )
        assert response.status_code == 200
        patch_data_2 = response.json()
        assert patch_data_2["icp"] == criteria_2

        # Verify all new industries and locations are in summary
        summary = patch_data_2["summary"]
        for industry in ["HVAC", "Plumbing", "Electrical"]:
            assert industry in summary, f"Summary should contain {industry}"
        for location in ["California", "Texas", "Florida"]:
            assert location in summary, f"Summary should contain {location}"

        # Final GET - verify second update persisted
        response = client.get(f"/strategies/{strategy_id}/icp")
        assert response.status_code == 200
        final_data = response.json()
        assert final_data["icp"] == criteria_2, "Final GET should reflect latest update"
        assert final_data["has_criteria"] is True
