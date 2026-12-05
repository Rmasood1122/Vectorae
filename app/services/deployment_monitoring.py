"""Deployment monitoring for Render-hosted services.

Tracks recent deploys, checks service health, and logs boot errors/migrations.
Used by /health/deployment endpoint to surface infrastructure issues early.
"""
from __future__ import annotations

import os
import time
from typing import Any

from app.core.logging import get_logger

logger = get_logger("deployment.monitor")

# Track deployment events and service status
_deployment_state: dict[str, Any] = {
    "last_deploy_at": None,
    "last_deploy_status": None,
    "migration_at": None,
    "migration_status": None,
    "boot_errors": [],
    "last_health_check": None,
    "last_health_status": None,
    "consecutive_health_failures": 0,
}


def record_deploy_start() -> None:
    """Record the start of a deployment."""
    _deployment_state["last_deploy_at"] = time.time()
    _deployment_state["last_deploy_status"] = "in_progress"
    _deployment_state["migration_status"] = None
    _deployment_state["boot_errors"] = []
    logger.info("deployment_started")


def record_deploy_complete(status: str = "success") -> None:
    """Record the completion of a deployment."""
    _deployment_state["last_deploy_status"] = status
    duration = (
        time.time() - _deployment_state["last_deploy_at"]
        if _deployment_state["last_deploy_at"]
        else None
    )
    logger.info(
        "deployment_completed",
        status=status,
        duration_seconds=duration,
    )


def record_migration_start() -> None:
    """Record the start of database migrations."""
    _deployment_state["migration_at"] = time.time()
    _deployment_state["migration_status"] = "in_progress"
    logger.info("migration_started")


def record_migration_complete(status: str = "success") -> None:
    """Record the completion of database migrations."""
    _deployment_state["migration_status"] = status
    duration = (
        time.time() - _deployment_state["migration_at"]
        if _deployment_state["migration_at"]
        else None
    )
    logger.info(
        "migration_completed",
        status=status,
        duration_seconds=duration,
    )


def record_boot_error(error_type: str, details: str = "") -> None:
    """Record a boot error."""
    boot_error = {
        "timestamp": time.time(),
        "error_type": error_type,
        "details": details,
    }
    _deployment_state["boot_errors"].append(boot_error)
    logger.error(
        "boot_error_recorded",
        error_type=error_type,
        details=details,
    )


def record_health_check(status: str) -> None:
    """Record a health check result."""
    _deployment_state["last_health_check"] = time.time()
    _deployment_state["last_health_status"] = status
    if status == "ok":
        _deployment_state["consecutive_health_failures"] = 0
    else:
        _deployment_state["consecutive_health_failures"] += 1
    logger.info(
        "health_check_recorded",
        status=status,
        consecutive_failures=_deployment_state["consecutive_health_failures"],
    )


def get_deployment_status() -> dict[str, Any]:
    """Get current deployment and service status."""
    status = {
        "deployment": {
            "last_deploy_at": _deployment_state["last_deploy_at"],
            "last_deploy_status": _deployment_state["last_deploy_status"],
            "is_deploying": _deployment_state["last_deploy_status"] == "in_progress",
        },
        "migration": {
            "last_migration_at": _deployment_state["migration_at"],
            "last_migration_status": _deployment_state["migration_status"],
            "is_migrating": _deployment_state["migration_status"] == "in_progress",
        },
        "boot": {
            "boot_errors": _deployment_state["boot_errors"],
            "has_boot_errors": len(_deployment_state["boot_errors"]) > 0,
        },
        "health": {
            "last_check_at": _deployment_state["last_health_check"],
            "last_check_status": _deployment_state["last_health_status"],
            "consecutive_failures": _deployment_state["consecutive_health_failures"],
        },
    }
    return status


def reset_deployment_state() -> None:
    """Reset deployment state (for testing or manual reset)."""
    global _deployment_state
    _deployment_state = {
        "last_deploy_at": None,
        "last_deploy_status": None,
        "migration_at": None,
        "migration_status": None,
        "boot_errors": [],
        "last_health_check": None,
        "last_health_status": None,
        "consecutive_health_failures": 0,
    }
    logger.info("deployment_state_reset")


def check_render_service_health() -> dict[str, Any]:
    """Check Render service health using environment variables and system state.

    Returns a dict with:
    - status: "ok", "degraded", or "down"
    - render_service_name: from $RENDER_SERVICE_NAME (if available)
    - render_deployment_id: from $RENDER_DEPLOYMENT_ID (if available)
    - issues: list of detected issues
    """
    issues: list[str] = []
    service_name = os.getenv("RENDER_SERVICE_NAME", "unknown")
    deployment_id = os.getenv("RENDER_DEPLOYMENT_ID", "unknown")

    # Check for recent boot errors
    if _deployment_state["boot_errors"]:
        issues.append(f"boot_errors: {len(_deployment_state['boot_errors'])}")

    # Check if currently deploying
    if _deployment_state["last_deploy_status"] == "in_progress":
        deploy_duration = (
            time.time() - _deployment_state["last_deploy_at"]
            if _deployment_state["last_deploy_at"]
            else 0
        )
        if deploy_duration > 600:  # 10 minutes is too long
            issues.append(f"deploy_stuck: {deploy_duration}s")

    # Check if currently migrating
    if _deployment_state["migration_status"] == "in_progress":
        migration_duration = (
            time.time() - _deployment_state["migration_at"]
            if _deployment_state["migration_at"]
            else 0
        )
        if migration_duration > 300:  # 5 minutes is too long
            issues.append(f"migration_stuck: {migration_duration}s")

    # Check health check streak
    if _deployment_state["consecutive_health_failures"] > 3:
        issues.append(
            f"consecutive_failures: {_deployment_state['consecutive_health_failures']}"
        )

    status = "down" if issues else "ok"
    return {
        "status": status,
        "render_service_name": service_name,
        "render_deployment_id": deployment_id,
        "issues": issues,
        "current_state": get_deployment_status(),
    }
