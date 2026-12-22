"""Past incidents for the public status page, recorded by the checks themselves.

Spec: docs/features/status-history.md. The page used to list only incidents a
person had typed into the frontend, so it said "No incidents reported" after
every real one. GET /health (probed every few seconds by Render) and
GET /status/public hand their results to `observe`; a problem that lasts
MIN_INCIDENT_SECONDS or more is kept when it ends.

Redis, not a table: 50 small rows nobody joins to. The cost: while Redis
itself is down nothing is recorded. Only a component id, a public status and
two times are stored, never an error text. Never raises.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

OPEN_KEY, PAST_KEY = "status:open", "status:incidents"
MIN_INCIDENT_SECONDS = 120     # shorter than this is a deploy or a blip
KEEP = 50
OBSERVE_EVERY_SECONDS = 30     # /health is probed far more often than this

_SEVERITY = {"operational": 0, "maintenance": 1, "degraded": 2,
             "partial_outage": 3, "major_outage": 4}
_last = {"at": None}


def reset() -> None:
    _last["at"] = None


def due() -> bool:
    now = time.monotonic()
    if _last["at"] is not None and now - _last["at"] < OBSERVE_EVERY_SECONDS:
        return False
    _last["at"] = now
    return True


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).isoformat().replace("+00:00", "Z")


async def observe(redis, statuses: dict[str, str], now: float | None = None) -> None:
    now = time.time() if now is None else now
    try:
        open_now = await redis.hgetall(OPEN_KEY)
        for component, status in statuses.items():
            raw = open_now.get(component)
            entry = json.loads(raw) if raw else None
            if status not in ("operational", "maintenance"):
                if entry is None:
                    await redis.hsetnx(OPEN_KEY, component,
                                       json.dumps({"started": now, "status": status}))
                elif _SEVERITY[status] > _SEVERITY[entry["status"]]:
                    await redis.hset(OPEN_KEY, component,
                                     json.dumps({**entry, "status": status}))
            # Two API instances overlap during a deploy: whoever removes the
            # open entry is the one that writes the incident.
            elif (entry is not None and await redis.hdel(OPEN_KEY, component)
                    and now - entry["started"] >= MIN_INCIDENT_SECONDS):
                await redis.lpush(PAST_KEY, json.dumps({
                    "component": component, "status": entry["status"],
                    "started_at": _iso(entry["started"]), "resolved_at": _iso(now)}))
                await redis.ltrim(PAST_KEY, 0, KEEP - 1)
    except Exception:  # noqa: BLE001 -- a health check must not fail on its history
        logger.warning("status history not recorded", exc_info=True)


async def past(redis) -> list[dict]:
    try:
        return [json.loads(raw) for raw in await redis.lrange(PAST_KEY, 0, KEEP - 1)]
    except Exception:  # noqa: BLE001 -- the page still shows live status
        logger.warning("status history not read", exc_info=True)
        return []
