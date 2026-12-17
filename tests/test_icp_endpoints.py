"""Integration tests for GET/PATCH /strategies/{id}/icp endpoints.

Tests the HTTP endpoints that manage ICP criteria, including authentication
and response shapes. Offline (R-G6): SQLite, no network.
"""

from __future__ import annotations

import uuid

import pytest

from app.db import models as m


class TestGetIcpCriteria:
    def test_get_icp_criteria_returns_data(
        self, client, product_with_strategy, db_session
    ) -> None:
        """GET /strategies/{id}/icp returns {strategy_id, icp, has_criteria}."""
        _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)
        criteria = {
            "industries": ["HVAC", "Plumbing"],
            "locations": ["California"],
        }
        # Set criteria on the strategy
        strategy.icp_criteria_json = criteria
        db_session.commit()

        response = client.get(f"/strategies/{strategy.id}/icp")

        assert response.status_code == 200
        data = response.json()
        assert data["strategy_id"] == str(strategy.id)
        assert data["icp"] == criteria
        assert data["has_criteria"] is True

    def test_get_icp_criteria_returns_empty_dict_with_has_criteria_false(
        self, client, product_with_strategy
    ) -> None:
        """GET returns has_criteria=False when icp is empty/null."""
        _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)
        # Strategy is created with no criteria, so icp should be None or {}

        response = client.get(f"/strategies/{strategy.id}/icp")

        assert response.status_code == 200
        data = response.json()
        assert data["strategy_id"] == str(strategy.id)
        assert data["icp"] == {}
        assert data["has_criteria"] is False

    def test_get_icp_criteria_401_unauthorized(self) -> None:
        """GET returns 401 when not authenticated."""
        from fastapi.testclient import TestClient
        from app.main import app

        fake_id = uuid.uuid4()
        with TestClient(app) as unauthenticated_client:
            response = unauthenticated_client.get(f"/strategies/{fake_id}/icp")
            assert response.status_code == 401

    def test_get_icp_criteria_404_not_found(self, client) -> None:
        """GET returns 404 for non-existent strategy."""
        fake_id = uuid.uuid4()

        response = client.get(f"/strategies/{fake_id}/icp")

        assert response.status_code == 404


class TestPatchIcpCriteria:
    def test_patch_icp_criteria_updates_and_returns_summary(
        self, client, product_with_strategy
    ) -> None:
        """PATCH /strategies/{id}/icp updates and returns {strategy_id, icp, summary}."""
        _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)
        new_criteria = {
            "industries": ["HVAC", "Plumbing"],
            "locations": ["Texas", "California"],
        }

        response = client.patch(
            f"/strategies/{strategy.id}/icp",
            json={"icp": new_criteria},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["strategy_id"] == str(strategy.id)
        assert data["icp"] == new_criteria
        assert "summary" in data
        # Summary should contain industries and locations
        assert "HVAC" in data["summary"]
        assert "Plumbing" in data["summary"]
        assert "Texas" in data["summary"]
        assert "California" in data["summary"]

    def test_patch_icp_criteria_persists_to_database(
        self, client, product_with_strategy, db_session
    ) -> None:
        """PATCH updates are persisted and readable on subsequent GET."""
        _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)
        new_criteria = {
            "industries": ["Electrical"],
            "locations": ["Florida"],
        }

        # PATCH to update
        response = client.patch(
            f"/strategies/{strategy.id}/icp",
            json={"icp": new_criteria},
        )
        assert response.status_code == 200

        # GET to verify persistence
        response = client.get(f"/strategies/{strategy.id}/icp")
        assert response.status_code == 200
        data = response.json()
        assert data["icp"] == new_criteria
        assert data["has_criteria"] is True

    def test_patch_reaches_the_icp_the_pipeline_actually_reads(
        self, client, product_with_strategy, db_session
    ) -> None:
        """GAP-LI-08: PATCH wrote `strategies.icp_criteria_json` only -- a column
        no filter, scorer or sourcing path reads -- so a user who edited "their
        ICP" here changed who gets sourced by nothing at all. It must also write
        the override the pipeline reads (`pattern_inputs_json['icp_override']`,
        the input to pipeline_run.known_icp)."""
        from app.services import icp_extraction, pipeline_run  # noqa: PLC0415

        _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)
        criteria = {
            "titles": ["Owner"],
            "industries": ["dental"],
            "keywords": ["dental"],
            "locations": [],
            "company_size_ranges": [],
        }

        response = client.patch(f"/strategies/{strategy.id}/icp", json={"icp": criteria})
        assert response.status_code == 200

        db_session.expire_all()
        fresh = db_session.get(m.Strategy, strategy.id)
        assert icp_extraction.icp_override(fresh) is not None, (
            "PATCH did not write the override the sourcing path reads"
        )
        # The sourcing path: `extract_icp_criteria` returns the override before
        # any model call (icp_extraction.py, GAP-LV-25), so this is what a lead
        # search now targets.
        assert icp_extraction.extract_icp_criteria(db_session, fresh) == criteria
        # Reported, not fixed here (R-C1): `pipeline_run.known_icp` -- the "is
        # there an ICP on record" reader used by the daily job -- does NOT look
        # at the override; it reads the autopilot row, then batches, then
        # `stored_icp`. `update_icp` works around that by writing the autopilot
        # row too. Filed as GAP-LI-09.
        assert pipeline_run.known_icp(db_session, fresh.id) is None

    def test_patch_icp_criteria_401_unauthorized(
        self, product_with_strategy
    ) -> None:
        """PATCH returns 401 when not authenticated."""
        from fastapi.testclient import TestClient
        from app.main import app

        _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)

        with TestClient(app) as unauthenticated_client:
            response = unauthenticated_client.patch(
                f"/strategies/{strategy.id}/icp",
                json={"icp": {"industries": ["HVAC"]}},
            )
            assert response.status_code == 401

    def test_patch_icp_criteria_404_not_found(self, client) -> None:
        """PATCH returns 404 for non-existent strategy."""
        fake_id = uuid.uuid4()

        response = client.patch(
            f"/strategies/{fake_id}/icp",
            json={"icp": {"industries": ["HVAC"]}},
        )

        assert response.status_code == 404

    def test_patch_icp_criteria_accepts_empty_dict(
        self, client, product_with_strategy
    ) -> None:
        """PATCH can clear criteria by sending empty dict."""
        _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)

        response = client.patch(
            f"/strategies/{strategy.id}/icp",
            json={"icp": {}},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["icp"] == {}
        # Empty dict should give empty summary
        assert data["summary"] == ""
