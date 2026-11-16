"""Accounts the operator has exempted from every spend and quantity limit.

`LIMIT_EXEMPT_EMAILS` (app/config.py) is a comma-separated list of account
emails. An account on it has:

  * no daily AI limit        (usage_meter.account_daily_cap -> no cap)
  * no monthly spend cap     (spend_guard.cap_micros -> no cap, whatever the
                              account's own Usage-page setting says)
  * no strategy / run budget (usage_meter.scope does not arm one)
  * no plan quantity limit   (strategies, leads per strategy, site pages,
                              sequence steps up to the API's own maximum)

Spend is still RECORDED for the account (api_usage, enrichment_attempts), so
the Usage page and the admin cost reports keep showing what it costs.

What this does NOT touch: channels and features the plan does not include,
request rate limits, daily send approval, deliverability limits and every
send-path compliance check. Those are not spend limits.

The list is deployment configuration, not data: nothing in the database
changes, and removing an email from the variable restores every limit on the
next process start. An empty value (the default) exempts nobody.
"""

from __future__ import annotations

from functools import lru_cache

from app.config import settings


@lru_cache(maxsize=8)
def _parse(raw: str) -> frozenset[str]:
    return frozenset(part.strip().lower() for part in (raw or "").split(",") if part.strip())


def exempt_emails() -> frozenset[str]:
    return _parse(getattr(settings, "limit_exempt_emails", "") or "")


def is_exempt_email(email: str | None) -> bool:
    emails = exempt_emails()
    return bool(emails) and bool(email) and str(email).strip().lower() in emails


def is_exempt_user(user) -> bool:
    """True for a verified User on the exempt list.

    The email must also be VERIFIED. With email verification off and sign-up
    open, anyone could register a listed address first and inherit the
    exemption; a verified account proves it controls the address.
    """
    if not getattr(user, "email_verified", False):
        return False
    return is_exempt_email(getattr(user, "email", None))


def is_exempt_user_id(session, user_id) -> bool:
    """is_exempt_user for an account id. No query at all while the list is
    empty; otherwise one primary-key read (usually already in the session)."""
    if not exempt_emails() or user_id is None:
        return False
    import uuid  # noqa: PLC0415

    from app.db.models import User  # noqa: PLC0415

    try:
        uid = user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))
    except (TypeError, ValueError):
        return False
    return is_exempt_user(session.get(User, uid))
