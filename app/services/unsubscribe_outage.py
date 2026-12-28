"""One record of our own unsubscribe page not working, while it lasts.

While it does, unsubscribe_gate holds EVERY email, so somebody has to be told:
the owner of each account whose mail is waiting, once per outage and not once per
email, and whoever watches GET /health. The record is written by the check that
failed and removed by the next one that works.

Kept in Redis, because the worker finds out and the API answers /health. When
Redis cannot be reached a copy in this process keeps the notice to one per
account. Nothing here decides whether an email may leave, and nothing raises.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from app.core.logging import get_logger
from app.core.redis_client import get_sync_redis

logger = get_logger("services.unsubscribe_outage")

KEY = "unsubscribe:outage"
#: Longer than any gap between two checks; it only keeps a record from staying
#: for ever on a deployment that stopped sending.
TTL_SECONDS = 7 * 24 * 3600

#: The copy: {"outage": {...}, "told": {account, ...}}.
_local: dict = {}


def parse(raw: str | None) -> dict | None:
    try:
        entry = json.loads(raw or "")
        return entry if {"id", "since", "code", "reason"} <= entry.keys() else None
    except (ValueError, AttributeError, TypeError):
        return None


def current() -> dict | None:
    """{"id", "since", "code", "reason"} of the outage, or None."""
    try:
        return parse(get_sync_redis().get(KEY))
    except Exception:  # noqa: BLE001 -- Redis is down: what this process knows
        return _local.get("outage")


def record(code: str, reason: str) -> None:
    """Our page failed its check. The first failure starts the outage; a later
    one with another cause updates it and does not start a new one."""
    earlier = current()
    entry = {**(earlier or {"id": uuid.uuid4().hex,
                            "since": datetime.now(timezone.utc).isoformat()}),
             "code": code, "reason": reason}
    _local["outage"] = entry
    try:
        # Two workers may start it together: only one `set` wins.
        get_sync_redis().set(KEY, json.dumps(entry), ex=TTL_SECONDS, nx=earlier is None,
                             xx=earlier is not None)
    except Exception as exc:  # noqa: BLE001
        logger.warning("unsubscribe_outage_not_stored", error_type=type(exc).__name__)
    if earlier is None:
        logger.error("unsubscribe_page_outage", code=code)


def clear() -> None:
    """Our page works again."""
    known = _local.pop("outage", None)
    _local.pop("told", None)
    try:
        known = get_sync_redis().delete(KEY) or known
    except Exception as exc:  # noqa: BLE001
        logger.warning("unsubscribe_outage_not_cleared", error_type=type(exc).__name__)
    if known:
        logger.info("unsubscribe_page_back")


def tell(user_id: uuid.UUID | None) -> bool:
    """Tell this account's owner, once per outage. True when it was sent now."""
    entry = current()
    if entry is None or user_id is None:
        return False
    try:
        first = bool(get_sync_redis().set(f"{KEY}:told:{entry['id']}:{user_id}", "1",
                                          nx=True, ex=TTL_SECONDS))
    except Exception:  # noqa: BLE001
        told = _local.setdefault("told", set())
        first = user_id not in told
        told.add(user_id)
    if not first:
        return False
    from app.workers.notification_tasks import enqueue_event  # noqa: PLC0415

    enqueue_event(
        user_id, "deliverability_warning", title="Your emails are waiting",
        body=(f"No email is going out: {entry['reason']}. Nothing is lost. The waiting "
              "emails go out by themselves once this is fixed. If you do not run this "
              "Vectorae server, tell the person who does."),
        deep_link="/why", data={"code": entry["code"], "since": entry["since"]})
    return True
