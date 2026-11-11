"""Owner alert calls — Vectorae calls the account owner when it needs their attention.

Uses Vapi to place an outbound call to the owner's phone_number.
Only fires when:
  1. owner.phone_verified is True
  2. owner.phone_number is set
  3. phone_calling_enabled system setting is True (or ALERT_OVERRIDE env var)
  4. The same alert category has not fired in the last 24h (simple in-memory dedup)

If Vapi is not configured, the alert is logged at ERROR level instead of dropped
silently — the owner must still know something is wrong.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# In-process dedup: {(user_id_str, category): last_fired_utc}
_last_fired: dict[tuple[str, str], datetime] = {}
_DEDUP_HOURS = 24


class OwnerAlertResult(NamedTuple):
    fired: bool
    reason: str  # "called", "logged_only", "skipped_dedup", "no_phone", "disabled"


def _dedup_ok(user_id_str: str, category: str) -> bool:
    """True when this category has not fired for this user in the last 24h."""
    key = (user_id_str, category)
    last = _last_fired.get(key)
    if last is None:
        return True
    return datetime.now(timezone.utc) - last > timedelta(hours=_DEDUP_HOURS)


def _record_fired(user_id_str: str, category: str) -> None:
    _last_fired[(user_id_str, category)] = datetime.now(timezone.utc)


def call_owner(db: Session, user_id, reason: str, details: str,
               category: str | None = None) -> OwnerAlertResult:
    """Place an outbound Vapi call to the account owner to alert them.

    `reason`   — short one-liner shown as the call's subject
    `details`  — extra context read out if the owner picks up
    `category` — dedup key (defaults to reason[:50]); same category not re-fired for 24h
    """
    from app.db.models import User  # noqa: PLC0415
    from app.services import system_settings  # noqa: PLC0415

    cat = (category or reason[:50]).strip()
    user_id_str = str(user_id)

    # Dedup first (cheap)
    if not _dedup_ok(user_id_str, cat):
        logger.info("owner_alerts: skipping %r for user %s — fired < %dh ago",
                    cat, user_id_str, _DEDUP_HOURS)
        return OwnerAlertResult(fired=False, reason="skipped_dedup")

    # Check phone_calling_enabled unless ALERT_OVERRIDE env is set
    if not os.getenv("OWNER_ALERT_OVERRIDE"):
        try:
            enabled = system_settings.get(db, "phone_calling_enabled")
        except Exception:  # noqa: BLE001
            enabled = False
        if not enabled:
            logger.error(
                "owner_alerts: phone_calling_enabled=False — cannot call owner "
                "(user=%s reason=%r). Set OWNER_ALERT_OVERRIDE=1 to bypass. %s",
                user_id_str, reason, details,
            )
            return OwnerAlertResult(fired=False, reason="disabled")

    user = db.get(User, user_id)
    if user is None or not getattr(user, "phone_number", None):
        logger.error(
            "owner_alerts: no phone number for user %s — logging alert instead. "
            "reason=%r details=%s", user_id_str, reason, details,
        )
        return OwnerAlertResult(fired=False, reason="no_phone")

    if not getattr(user, "phone_verified", False):
        logger.error(
            "owner_alerts: phone not verified for user %s — logging alert. "
            "reason=%r details=%s", user_id_str, reason, details,
        )
        return OwnerAlertResult(fired=False, reason="no_phone")

    # Attempt the Vapi call
    try:
        result = _place_vapi_call(db, user, reason=reason, details=details)
        if result:
            _record_fired(user_id_str, cat)
            logger.info("owner_alerts: called owner %s for %r (call_id=%s)",
                        user_id_str, reason, result.get("id"))
            return OwnerAlertResult(fired=True, reason="called")
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "owner_alerts: Vapi call failed for user %s reason=%r: %s — "
            "alerting via log. %s", user_id_str, reason, exc, details,
        )

    # Fallback: at minimum log at ERROR so the owner sees it on monitoring
    logger.error(
        "OWNER ALERT (phone unavailable) user=%s reason=%r details=%s",
        user_id_str, reason, details,
    )
    return OwnerAlertResult(fired=False, reason="logged_only")


def _place_vapi_call(db: Session, user, reason: str, details: str) -> dict | None:
    """POST to Vapi to call the owner. Returns the response dict or None."""
    from app.integrations import voice_providers  # noqa: PLC0415
    from app.config import settings  # noqa: PLC0415

    vapi, _ = voice_providers.get_clients(db, user.id)
    if vapi is None:
        logger.warning("owner_alerts: Vapi not configured for user %s", user.id)
        return None

    base = settings.public_base_url.rstrip("/")
    first_message = (
        f"Hello, this is Vectorae calling on behalf of your account. "
        f"{reason}. {details}. Please log in to your Vectorae dashboard to "
        f"review and take action. This is an automated alert."
    )
    system_prompt = (
        f"You are Vectorae's automated alert system. You have called the account "
        f"owner to inform them: {reason}. Details: {details}. "
        f"If they have questions, tell them to check their Vectorae dashboard. "
        f"Keep the call under two minutes. This is an AI-generated alert."
    )

    return vapi.create_call(
        to_number=user.phone_number,
        customer_name=getattr(user, "full_name", None) or "Account Owner",
        system_prompt=system_prompt,
        first_message=first_message,
        voicemail_message=(
            f"Hi, this is Vectorae. {reason}. Please check your dashboard. "
            f"This is an automated message."
        ),
        server_url=f"{base}/webhooks/vapi",
        server_secret=None,
        metadata={"alert": True, "reason": reason},
    )
