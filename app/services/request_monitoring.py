"""Request monitoring middleware for slow endpoints and error tracking.

Logs slow endpoints (>5s), authentication failures, and workspace-specific errors.
Tracks error patterns by workspace and user to surface systemic issues early.
"""
from __future__ import annotations

import time
from typing import Any

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.core.logging import get_logger, get_request_id
from app.core.request_paths import loggable_path

logger = get_logger("api.monitoring")

# Configuration
SLOW_REQUEST_THRESHOLD_SECONDS = 5.0
TRACK_ERROR_CODES = {
    "auth_failed",
    "workspace_access_denied",
    "rate_limited",
    "external_api_error",
    "database_error",
    "internal_server_error",
}


class RequestMonitoringMiddleware(BaseHTTPMiddleware):
    """Log slow requests, auth failures, and workspace-scoped errors."""

    async def dispatch(self, request: Request, call_next) -> Response:
        """Monitor each request."""
        request_id = get_request_id()
        path = request.url.path
        shown_path = loggable_path(path)
        method = request.method
        start_time = time.time()

        # Try to extract workspace/user context from the request
        workspace_id = None
        user_id = None
        try:
            # Extract from path if workspace-scoped (e.g., /strategies/{id})
            if "/workspaces/" in path:
                parts = path.split("/")
                if "workspaces" in parts:
                    idx = parts.index("workspaces")
                    if idx + 1 < len(parts):
                        workspace_id = parts[idx + 1]
        except Exception:
            pass

        try:
            # Try to get user from auth header or session
            if "authorization" in request.headers:
                # Token extracted in auth layer
                pass
        except Exception:
            pass

        response = await call_next(request)
        duration_seconds = time.time() - start_time

        # Log slow requests
        if duration_seconds > SLOW_REQUEST_THRESHOLD_SECONDS:
            logger.warning(
                "slow_request_detected",
                path=shown_path,
                method=method,
                duration_seconds=round(duration_seconds, 2),
                status_code=response.status_code,
                workspace_id=workspace_id,
                user_id=user_id,
                request_id=request_id,
            )

        # Log auth failures (401, 403)
        if response.status_code in (401, 403):
            logger.warning(
                "auth_failure",
                path=shown_path,
                method=method,
                status_code=response.status_code,
                workspace_id=workspace_id,
                user_id=user_id,
                request_id=request_id,
            )

        # Log server errors (5xx)
        if response.status_code >= 500:
            logger.error(
                "server_error_in_request",
                path=shown_path,
                method=method,
                status_code=response.status_code,
                duration_seconds=round(duration_seconds, 2),
                workspace_id=workspace_id,
                user_id=user_id,
                request_id=request_id,
            )

        return response


class WorkspaceScopedErrorTracker:
    """Track errors by workspace and user to detect patterns."""

    def __init__(self):
        self.workspace_errors: dict[str, list[str]] = {}
        self.user_errors: dict[str, list[str]] = {}

    def record_error(
        self,
        error_code: str,
        workspace_id: str | None = None,
        user_id: str | None = None,
        details: str | None = None,
    ) -> None:
        """Record an error with workspace and user context."""
        if error_code not in TRACK_ERROR_CODES:
            return

        if workspace_id:
            if workspace_id not in self.workspace_errors:
                self.workspace_errors[workspace_id] = []
            self.workspace_errors[workspace_id].append(error_code)

        if user_id:
            if user_id not in self.user_errors:
                self.user_errors[user_id] = []
            self.user_errors[user_id].append(error_code)

        logger.warning(
            "workspace_error_recorded",
            error_code=error_code,
            workspace_id=workspace_id,
            user_id=user_id,
            details=details,
        )

    def get_workspace_error_summary(self, workspace_id: str) -> dict[str, Any]:
        """Get error summary for a workspace."""
        errors = self.workspace_errors.get(workspace_id, [])
        return {
            "workspace_id": workspace_id,
            "total_errors": len(errors),
            "error_types": list(set(errors)),
            "error_counts": {
                error: errors.count(error) for error in set(errors)
            },
        }

    def get_user_error_summary(self, user_id: str) -> dict[str, Any]:
        """Get error summary for a user."""
        errors = self.user_errors.get(user_id, [])
        return {
            "user_id": user_id,
            "total_errors": len(errors),
            "error_types": list(set(errors)),
            "error_counts": {
                error: errors.count(error) for error in set(errors)
            },
        }

    def get_top_failing_workspaces(self, limit: int = 10) -> list[dict[str, Any]]:
        """Get workspaces with most errors."""
        workspace_error_counts = {
            ws_id: len(errors)
            for ws_id, errors in self.workspace_errors.items()
        }
        sorted_ws = sorted(
            workspace_error_counts.items(),
            key=lambda x: x[1],
            reverse=True,
        )[:limit]
        return [
            {
                "workspace_id": ws_id,
                "error_count": count,
                **self.get_workspace_error_summary(ws_id),
            }
            for ws_id, count in sorted_ws
        ]


# Global instance
_error_tracker = WorkspaceScopedErrorTracker()


def get_error_tracker() -> WorkspaceScopedErrorTracker:
    """Get the global error tracker instance."""
    return _error_tracker
