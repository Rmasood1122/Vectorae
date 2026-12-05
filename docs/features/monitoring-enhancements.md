# Monitoring and Observability Enhancements

**Date: 2026-12-05**
**Purpose:** Catch infrastructure and service issues faster before they become 10-day outages.

## Problem

The 2026-11-13–2026-11-21 outage (GAP-LV-07, 8+ days, beat/worker OOM) went unnoticed because:

1. **Health probes cached DB checks** — `/health` cached database checks for 300 seconds, so a database that went down was reported "ok" until the cache expired
2. **Slow requests were invisible** — no logging of slow endpoints (the 5+ second queries that could indicate resource exhaustion)
3. **Auth failures were invisible** — no tracking of which users/workspaces were failing to authenticate
4. **Workspace-specific errors were invisible** — no way to surface "all Owner workspace users failing" vs "this one user hitting errors"
5. **Render deployment status was invisible** — `/health` did not expose deployment history, migration status, or boot errors
6. **Error patterns were invisible** — no aggregation of errors by workspace to detect systemic issues

## Solution

### 1. Enhanced `/health` Endpoint (Public, No Auth Required)

The existing `/health` endpoint continues to work unchanged:

```bash
GET /health
```

**Response:** `{"status": "ok/degraded/down", "components": {"database": {...}, "redis": {...}, "celery": {...}}}`

**Key unchanged behaviors:**
- Database: `SELECT 1` on every request (no caching)
- Redis: `PING` on every request
- Celery: Checks Redis heartbeat key (updated every 60 seconds by beat task)

### 2. New `/health/deployment` Endpoint (Admin-Only)

```bash
GET /health/deployment
```

**Response includes:**
- `deployment.last_deploy_at` / `last_deploy_status` — when did the last deploy start/complete?
- `deployment.is_deploying` — is a deploy currently stuck?
- `migration.last_migration_at` / `last_migration_status` — when did the last migration run?
- `migration.is_migrating` — is a migration currently stuck (>5 min)?
- `boot.boot_errors` — list of errors that occurred at boot
- `boot.has_boot_errors` — are there any unresolved boot errors?
- `health.consecutive_failures` — how many health checks have failed in a row? (reset on success)

**Example response when healthy:**

```json
{
  "status": "ok",
  "render_service_name": "leadpilot-api",
  "render_deployment_id": "deploy_abc123xyz",
  "issues": [],
  "current_state": {
    "deployment": {
      "last_deploy_at": 1733408652,
      "last_deploy_status": "success",
      "is_deploying": false
    },
    "migration": {
      "last_migration_at": 1733408670,
      "last_migration_status": "success",
      "is_migrating": false
    },
    "boot": {
      "boot_errors": [],
      "has_boot_errors": false
    },
    "health": {
      "consecutive_failures": 0
    }
  }
}
```

**Example response when degraded:**

```json
{
  "status": "down",
  "render_service_name": "leadpilot-api",
  "render_deployment_id": "deploy_abc123xyz",
  "issues": [
    "consecutive_failures: 5",
    "boot_errors: 2"
  ],
  "current_state": {...}
}
```

### 3. New `/health/workspace-errors` Endpoint (Admin-Only)

```bash
GET /health/workspace-errors
```

**Response includes:**
- List of workspaces with the most errors
- Error counts by type per workspace
- Error tracking by user

**Example response:**

```json
{
  "status": "ok",
  "summary": {
    "total_tracked_workspaces": 42,
    "total_tracked_users": 128
  },
  "top_failing_workspaces": [
    {
      "workspace_id": "ws_xyz_789",
      "error_count": 42,
      "total_errors": 42,
      "error_types": ["auth_failed", "external_api_error"],
      "error_counts": {
        "auth_failed": 25,
        "external_api_error": 17
      }
    },
    {
      "workspace_id": "ws_abc_123",
      "error_count": 18,
      "total_errors": 18,
      "error_types": ["rate_limited"],
      "error_counts": {
        "rate_limited": 18
      }
    }
  ]
}
```

### 4. Request Monitoring Middleware

**Logs slow requests (>5 seconds):**

```json
{
  "event": "slow_request_detected",
  "path": "/strategies/123/leads",
  "method": "GET",
  "duration_seconds": 7.42,
  "status_code": 200,
  "workspace_id": "ws_123",
  "user_id": "user_456"
}
```

**Logs auth failures (401, 403):**

```json
{
  "event": "auth_failure",
  "path": "/leads",
  "method": "POST",
  "status_code": 401,
  "workspace_id": "ws_123"
}
```

**Logs server errors (5xx):**

```json
{
  "event": "server_error_in_request",
  "path": "/strategies/123/run-outbound",
  "method": "POST",
  "status_code": 500,
  "duration_seconds": 1.2,
  "workspace_id": "ws_123"
}
```

### 5. Workspace-Scoped Error Tracking

The middleware tracks errors by workspace and user:

```python
from app.services.request_monitoring import get_error_tracker

tracker = get_error_tracker()

# Manually record an error
tracker.record_error(
    "external_api_error",
    workspace_id="ws_123",
    user_id="user_456",
    details="Apollo API rate limited"
)

# Get summary for a workspace
summary = tracker.get_workspace_error_summary("ws_123")
# Returns: {"workspace_id": "ws_123", "total_errors": 42, "error_types": [...], "error_counts": {...}}

# Get top failing workspaces
top = tracker.get_top_failing_workspaces(limit=20)
```

### 6. Deployment Monitoring Functions

**Available in `app/services/deployment_monitoring.py`:**

```python
from app.services.deployment_monitoring import (
    record_deploy_start,
    record_deploy_complete,
    record_migration_start,
    record_migration_complete,
    record_boot_error,
    record_health_check,
    get_deployment_status,
    check_render_service_health,
)

# At the start of a deployment
record_deploy_start()

# When deployment completes
record_deploy_complete("success")  # or "failed"

# When migrations start
record_migration_start()

# When migrations complete
record_migration_complete("success")  # or "failed"

# When a boot error occurs
record_boot_error("import_error", "Failed to import app/mcp/server.py")

# Track health check results
record_health_check("ok")  # or "degraded"
```

## Usage Examples

### Detecting a Stuck Deployment

```bash
curl -H "Authorization: Bearer $ADMIN_TOKEN" https://api.calendarharvest.com/health/deployment
```

If a deployment is stuck for >10 minutes, the response includes:

```json
{
  "issues": ["deploy_stuck: 625 seconds"]
}
```

### Detecting Systemic Workspace Failures

```bash
curl -H "Authorization: Bearer $ADMIN_TOKEN" https://api.calendarharvest.com/health/workspace-errors
```

If `ws_xyz_789` has 42 `auth_failed` errors, you can:

1. Check if all users in that workspace are failing
2. Check if it's a specific user issue
3. Check if the workspace's configuration is broken

### Monitoring Slow Requests

The request monitoring middleware automatically logs any request >5 seconds to structlog:

```bash
# View slow requests in logs
grep "slow_request_detected" /path/to/logs/vectorae.log

# Example log line:
# 2026-12-05T12:30:45.123Z [warning] slow_request_detected path=/strategies/123/leads method=GET duration_seconds=7.42 status_code=200 workspace_id=ws_123
```

### Monitoring Auth Failures

```bash
# View auth failures in logs
grep "auth_failure" /path/to/logs/vectorae.log

# Example log line:
# 2026-12-05T12:30:50.456Z [warning] auth_failure path=/leads method=POST status_code=401 workspace_id=ws_123
```

## Configuration

### Slow Request Threshold

Default: 5 seconds (`SLOW_REQUEST_THRESHOLD_SECONDS` in `app/services/request_monitoring.py`)

To change:

```python
# In app/services/request_monitoring.py
SLOW_REQUEST_THRESHOLD_SECONDS = 10.0  # 10 seconds instead of 5
```

### Error Codes to Track

Default: `auth_failed`, `workspace_access_denied`, `rate_limited`, `external_api_error`, `database_error`, `internal_server_error`

To add more:

```python
# In app/services/request_monitoring.py
TRACK_ERROR_CODES = {
    "auth_failed",
    "workspace_access_denied",
    "rate_limited",
    "external_api_error",
    "database_error",
    "internal_server_error",
    "your_custom_error",  # Add new code here
}
```

### Health Check Thresholds

In `app/services/deployment_monitoring.py`:

- **Deploy timeout:** 600 seconds (10 minutes)
- **Migration timeout:** 300 seconds (5 minutes)
- **Consecutive failures threshold:** 3 (triggers "down" after 4 consecutive failures)

## Integration Points

### For API Developers

When implementing a new route that could fail in a workspace-specific way:

```python
from app.services.request_monitoring import get_error_tracker

try:
    result = do_something_risky()
except SomeError as e:
    tracker = get_error_tracker()
    tracker.record_error(
        "external_api_error",
        workspace_id=str(workspace.id),
        user_id=str(user.id),
        details=str(e)
    )
    raise
```

### For DevOps / Monitoring

Set up monitoring to periodically check these endpoints:

```bash
# Check deployment health every 5 minutes
curl -s https://api.calendarharvest.com/health/deployment | jq '.status'

# Check workspace error patterns every hour
curl -s https://api.calendarharvest.com/health/workspace-errors | jq '.top_failing_workspaces | length'

# Alert if deployment.consecutive_failures > 3
curl -s https://api.calendarharvest.com/health/deployment | jq '.current_state.health.consecutive_failures'
```

## What This Prevents

1. **Silent deployment failures** — now visible in `/health/deployment`
2. **Silent migration hangs** — tracked with stuck status and duration
3. **Boot error ouages** — recorded and exposed in `/health/deployment`
4. **Slow endpoint cascades** — logged and queryable, can correlate with request volume
5. **Workspace-specific outages** — visible in `/health/workspace-errors` (e.g., "all Owner workspace users failing")
6. **User-specific issues** — separated from workspace-wide issues for better triage

## Test Coverage

- `tests/test_deployment_monitoring.py` — 9 tests covering deploy/migration/boot/health tracking
- `tests/test_request_monitoring.py` — 7 tests covering error tracking by workspace and user
- Existing `/health` tests in `tests/test_status_public.py` — ensure no regression

## Related Gaps

- **GAP-LV-07** (resolved): Worker OOM now detectable via `/health/deployment` consecutive failures
- **GAP-OUT-04** (partly resolved): Slow endpoints now logged and queryable
- **Future:** Real-time alerting on `/health/deployment` or `/health/workspace-errors` state changes
