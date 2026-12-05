"""Tests for deployment monitoring."""
from __future__ import annotations

import pytest
import time

from app.services.deployment_monitoring import (
    record_deploy_start,
    record_deploy_complete,
    record_migration_start,
    record_migration_complete,
    record_boot_error,
    record_health_check,
    get_deployment_status,
    reset_deployment_state,
    check_render_service_health,
)


class TestDeploymentMonitoring:
    """Test deployment monitoring functions."""

    def setup_method(self):
        """Reset state before each test."""
        reset_deployment_state()

    def test_deploy_lifecycle(self):
        """Test recording a deploy lifecycle."""
        record_deploy_start()
        status = get_deployment_status()
        assert status["deployment"]["last_deploy_status"] == "in_progress"
        assert status["deployment"]["is_deploying"] is True

        record_deploy_complete("success")
        status = get_deployment_status()
        assert status["deployment"]["last_deploy_status"] == "success"
        assert status["deployment"]["is_deploying"] is False

    def test_migration_lifecycle(self):
        """Test recording a migration lifecycle."""
        record_migration_start()
        status = get_deployment_status()
        assert status["migration"]["last_migration_status"] == "in_progress"
        assert status["migration"]["is_migrating"] is True

        record_migration_complete("success")
        status = get_deployment_status()
        assert status["migration"]["last_migration_status"] == "success"
        assert status["migration"]["is_migrating"] is False

    def test_boot_errors(self):
        """Test recording boot errors."""
        record_boot_error("import_error", "Failed to import app/mcp/server.py")
        status = get_deployment_status()
        assert len(status["boot"]["boot_errors"]) == 1
        assert status["boot"]["has_boot_errors"] is True
        assert status["boot"]["boot_errors"][0]["error_type"] == "import_error"

    def test_health_check_tracking(self):
        """Test health check tracking."""
        record_health_check("ok")
        status = get_deployment_status()
        assert status["health"]["last_check_status"] == "ok"
        assert status["health"]["consecutive_failures"] == 0

        record_health_check("degraded")
        status = get_deployment_status()
        assert status["health"]["last_check_status"] == "degraded"
        assert status["health"]["consecutive_failures"] == 1

        record_health_check("degraded")
        status = get_deployment_status()
        assert status["health"]["consecutive_failures"] == 2

        # Reset counter on success
        record_health_check("ok")
        status = get_deployment_status()
        assert status["health"]["consecutive_failures"] == 0

    def test_render_service_health_ok(self):
        """Test render service health when everything is ok."""
        reset_deployment_state()
        health = check_render_service_health()
        assert health["status"] == "ok"
        assert len(health["issues"]) == 0

    def test_render_service_health_with_boot_errors(self):
        """Test render service health with boot errors."""
        reset_deployment_state()
        record_boot_error("import_error")
        health = check_render_service_health()
        assert health["status"] == "down"
        assert any("boot_errors" in issue for issue in health["issues"])

    def test_render_service_health_consecutive_failures(self):
        """Test render service health with consecutive health check failures."""
        reset_deployment_state()
        for _ in range(4):
            record_health_check("degraded")
        health = check_render_service_health()
        assert health["status"] == "down"
        assert any("consecutive_failures" in issue for issue in health["issues"])

    def test_multiple_deployment_events(self):
        """Test recording multiple deployment events in sequence."""
        # First deploy
        record_deploy_start()
        time.sleep(0.01)  # Simulate deploy time
        record_deploy_complete("success")

        # First migration
        record_migration_start()
        time.sleep(0.01)  # Simulate migration time
        record_migration_complete("success")

        # Health checks
        record_health_check("ok")

        # Boot error (shouldn't happen on success, but test it anyway)
        status = get_deployment_status()
        assert status["deployment"]["last_deploy_status"] == "success"
        assert status["migration"]["last_migration_status"] == "success"
        assert status["health"]["consecutive_failures"] == 0

    def test_reset_deployment_state(self):
        """Test resetting deployment state."""
        record_deploy_start()
        record_boot_error("test_error")
        reset_deployment_state()
        status = get_deployment_status()
        assert status["deployment"]["last_deploy_at"] is None
        assert len(status["boot"]["boot_errors"]) == 0
        assert status["health"]["consecutive_failures"] == 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
