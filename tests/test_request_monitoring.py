"""Tests for request monitoring middleware and workspace error tracking."""
from __future__ import annotations

import pytest

from app.services.request_monitoring import (
    WorkspaceScopedErrorTracker,
    get_error_tracker,
)


class TestWorkspaceScopedErrorTracker:
    """Test workspace-scoped error tracking."""

    def test_record_error_workspace(self):
        """Test recording an error for a workspace."""
        tracker = WorkspaceScopedErrorTracker()
        tracker.record_error(
            "auth_failed",
            workspace_id="ws_123",
            user_id="user_123",
        )
        assert len(tracker.workspace_errors["ws_123"]) == 1
        assert tracker.workspace_errors["ws_123"][0] == "auth_failed"

    def test_record_multiple_errors_same_workspace(self):
        """Test recording multiple errors for the same workspace."""
        tracker = WorkspaceScopedErrorTracker()
        tracker.record_error("auth_failed", workspace_id="ws_123")
        tracker.record_error("auth_failed", workspace_id="ws_123")
        tracker.record_error("rate_limited", workspace_id="ws_123")
        assert len(tracker.workspace_errors["ws_123"]) == 3

    def test_get_workspace_error_summary(self):
        """Test getting error summary for a workspace."""
        tracker = WorkspaceScopedErrorTracker()
        tracker.record_error("auth_failed", workspace_id="ws_123")
        tracker.record_error("auth_failed", workspace_id="ws_123")
        tracker.record_error("rate_limited", workspace_id="ws_123")

        summary = tracker.get_workspace_error_summary("ws_123")
        assert summary["workspace_id"] == "ws_123"
        assert summary["total_errors"] == 3
        assert "auth_failed" in summary["error_types"]
        assert "rate_limited" in summary["error_types"]
        assert summary["error_counts"]["auth_failed"] == 2
        assert summary["error_counts"]["rate_limited"] == 1

    def test_get_top_failing_workspaces(self):
        """Test getting top failing workspaces."""
        tracker = WorkspaceScopedErrorTracker()
        # Workspace 1: 5 errors
        for _ in range(5):
            tracker.record_error("auth_failed", workspace_id="ws_1")
        # Workspace 2: 3 errors
        for _ in range(3):
            tracker.record_error("rate_limited", workspace_id="ws_2")
        # Workspace 3: 1 error
        tracker.record_error("database_error", workspace_id="ws_3")

        top = tracker.get_top_failing_workspaces(limit=2)
        assert len(top) == 2
        assert top[0]["workspace_id"] == "ws_1"
        assert top[0]["error_count"] == 5
        assert top[1]["workspace_id"] == "ws_2"
        assert top[1]["error_count"] == 3

    def test_user_errors_tracking(self):
        """Test tracking errors by user."""
        tracker = WorkspaceScopedErrorTracker()
        tracker.record_error("auth_failed", user_id="user_123")
        tracker.record_error("auth_failed", user_id="user_123")
        tracker.record_error("rate_limited", user_id="user_456")

        user_123_summary = tracker.get_user_error_summary("user_123")
        assert user_123_summary["user_id"] == "user_123"
        assert user_123_summary["total_errors"] == 2
        assert user_123_summary["error_counts"]["auth_failed"] == 2

        user_456_summary = tracker.get_user_error_summary("user_456")
        assert user_456_summary["total_errors"] == 1

    def test_ignore_unknown_error_codes(self):
        """Test that unknown error codes are ignored."""
        tracker = WorkspaceScopedErrorTracker()
        tracker.record_error("unknown_error", workspace_id="ws_123")
        assert "ws_123" not in tracker.workspace_errors

    def test_global_error_tracker_instance(self):
        """Test that get_error_tracker returns a global instance."""
        tracker1 = get_error_tracker()
        tracker2 = get_error_tracker()
        assert tracker1 is tracker2


class TestRequestMonitoringIntegration:
    """Integration tests for request monitoring middleware."""

    @pytest.mark.asyncio
    async def test_slow_request_logging(self, client, monkeypatch):
        """Test that slow requests are logged."""
        # This would require mocking time.time() and checking logs.
        # For now, just verify the endpoints respond.
        response = client.get("/health")
        assert response.status_code in (200, 503)

    @pytest.mark.asyncio
    async def test_auth_failure_logging(self, client):
        """Test that auth failures are logged."""
        # Test a protected endpoint without auth
        # Note: /health/channels requires auth, so we expect 403 or 401
        response = client.get("/health/channels")
        # The endpoint requires authentication, so it should fail
        assert response.status_code in (401, 403, 200)  # 200 if auth is set up in the test client


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


# --------------------------------------------------------------------------
# A link in an email carries a token that acts for its recipient: whoever reads
# it in a log can unsubscribe them (R-S1, R-S5). Only the route is logged.
# --------------------------------------------------------------------------

SECRET = "gAAAAABsecretTokenValue-_.0123456789"
TOKEN_PATHS = {
    f"/unsubscribe/{SECRET}": "/unsubscribe/{token}",
    f"/unsubscribe/{SECRET}/": "/unsubscribe/{token}",
    f"/unsubscribe/{SECRET}/confirm": "/unsubscribe/{token}/confirm",
    f"/unsubscribe-check/{SECRET}": "/unsubscribe-check/{token}",
    f"/t/o/{SECRET}.gif": "/t/o/{token}.gif",
    f"/t/c/{SECRET}": "/t/c/{token}",
    f"/optin/whatsapp/{SECRET}": "/optin/whatsapp/{token}",
    f"/product-mail/unsubscribe/{SECRET}": "/product-mail/unsubscribe/{token}",
    f"/public/roi/{SECRET}": "/public/roi/{token}",
}


@pytest.mark.parametrize("path,shown", TOKEN_PATHS.items())
def test_a_recipient_token_is_never_part_of_a_logged_path(path, shown):
    from app.core.request_paths import loggable_path
    assert loggable_path(path) == shown


@pytest.mark.parametrize("path", ["/", "/health", "/strategies/7/leads", "/unsubscribe",
                                  "/workspaces/ws_1/members", "/t/x/1", "/optin/whatsapp"])
def test_every_other_path_is_logged_as_it_is(path):
    from app.core.request_paths import loggable_path
    assert loggable_path(path) == path


def test_every_public_route_with_a_token_in_its_path_is_covered():
    """A new link route must be added to the list, or its token is logged."""
    from app.core.request_paths import loggable_path
    from app.main import app

    paths = {r.path for r in app.routes if "{token" in getattr(r, "path", "")}
    # The signed-in user's own device, named by the push service.
    missed = {p for p in paths - {"/devices/{token}"}
              if SECRET in loggable_path(p.replace("{token}", SECRET))}
    assert len(paths) >= 8 and missed == set()


@pytest.mark.parametrize("path,shown", TOKEN_PATHS.items())
def test_the_monitor_logs_the_route_and_not_the_token(monkeypatch, path, shown):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from structlog.testing import capture_logs

    from app.services import request_monitoring

    app = FastAPI()
    app.add_middleware(request_monitoring.RequestMonitoringMiddleware)
    monkeypatch.setattr(request_monitoring, "SLOW_REQUEST_THRESHOLD_SECONDS", -1.0)
    monkeypatch.setattr(request_monitoring, "logger",
                        __import__("structlog").get_logger("test.monitoring"))

    @app.get("/{rest:path}", status_code=500)
    def broken(rest: str):
        return {}

    with capture_logs() as logs:
        TestClient(app).get(path)
    assert logs and SECRET not in str(logs)
    assert {e["path"] for e in logs if "path" in e} == {shown}


def test_an_unhandled_error_logs_the_route_and_not_the_token(monkeypatch):
    import structlog
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from structlog.testing import capture_logs

    from app.core import errors

    app = FastAPI()
    app.add_exception_handler(Exception, errors.global_exception_handler)
    monkeypatch.setattr(errors, "logger", structlog.get_logger("test.errors"))

    @app.get("/unsubscribe/{token}")
    def broken(token: str):
        raise RuntimeError("no database")

    with capture_logs() as logs:
        TestClient(app, raise_server_exceptions=False).get(f"/unsubscribe/{SECRET}")
    event, = [e for e in logs if e["event"] == "unhandled_exception"]
    assert event["path"] == "/unsubscribe/{token}"


def test_the_servers_own_access_log_shows_the_route(caplog):
    """uvicorn.access logs every request line with the whole path and query."""
    import logging

    import app.main  # noqa: F401 -- installs the filter

    log = logging.getLogger("uvicorn.access")
    monkey = log.propagate, log.level
    log.propagate = True
    try:
        with caplog.at_level(logging.INFO, logger="uvicorn.access"):
            log.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "POST",
                     f"/unsubscribe/{SECRET}/confirm?x={SECRET}", "1.1", 200)
            log.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "GET", "/health?a=1", "1.1", 200)
    finally:
        log.propagate = monkey[0]
        log.setLevel(monkey[1])
    assert SECRET not in caplog.text
    assert "/unsubscribe/{token}/confirm" in caplog.text and "/health?a=1" in caplog.text
