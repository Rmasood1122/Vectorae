"""The record of who, or what, used an unsubscribe link.

One row per use, so an owner can tell a person's opt-out from a mail scanner's.
It is evidence for a report and nothing else: whether somebody is suppressed is
decided by the caller and stored in suppression_list and the consent ledger.

`record` NEVER raises and works in a savepoint, because a row that could not be
written must not cost anyone their opt-out. It stores no address, IP or user
agent: a value that is not a short code is dropped, and logged by its size only.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import Lead, UnsubscribeEvent

logger = get_logger("services.unsubscribe_events")

# Verdicts: how sure we are that a person asked. An opt-out written in a reply,
# or made by the owner for somebody, is HUMAN with the method REPLY or MANUAL.
HUMAN = "human"
MAIL_APP = "mail_app"                          # RFC 8058 one-click, from the mail app
AUTOMATION_SUSPECTED = "automation_suspected"  # honoured, but it looked automatic
AUTOMATION_BLOCKED = "automation_blocked"      # NOT honoured: clearly automatic
UNVERIFIED = "unverified"        # honoured, nothing to check (page off, or its plain form)
PAGE_VIEWED = "page_viewed"                    # the page was opened; nothing decided
VERDICTS = frozenset({HUMAN, MAIL_APP, AUTOMATION_SUSPECTED, AUTOMATION_BLOCKED,
                      UNVERIFIED, PAGE_VIEWED})

# Methods: how it reached us.
PAGE = "page"
ONE_CLICK = "one_click"
REPLY = "reply"
LEGACY_LINK = "legacy_link"
MANUAL = "manual"
METHODS = frozenset({PAGE, ONE_CLICK, REPLY, LEGACY_LINK, MANUAL})

#: Scanners reload a page many times: one page view per lead in this window.
PAGE_VIEW_WINDOW = timedelta(hours=1)
AGENT_FAMILY_MAX = 60
MAX_REASONS = 20

# A coarse name such as "HeadlessChrome". No "/", ":", "@" or leading digit, so
# neither a whole user agent, an IP address nor an email address can match.
_AGENT_FAMILY = re.compile(r"[A-Za-z][A-Za-z0-9 ._-]{0,59}")
_REASON = re.compile(r"[a-z][a-z0-9_]{0,59}")


def _family(value: str | None) -> str | None:
    if not value:
        return None
    if _AGENT_FAMILY.fullmatch(value):
        return value
    logger.warning("unsubscribe_event_agent_dropped", length=len(value))
    return None


def _reasons(values: Iterable[str]) -> list[str]:
    given = list(values or ())
    kept = [v for v in given if isinstance(v, str) and _REASON.fullmatch(v)][:MAX_REASONS]
    if len(kept) != len(given):
        logger.warning("unsubscribe_event_reasons_dropped", count=len(given) - len(kept))
    return kept


def _viewed_recently(db: Session, lead_id: uuid.UUID, now: datetime) -> bool:
    return db.execute(select(UnsubscribeEvent.id).where(
        UnsubscribeEvent.lead_id == lead_id,
        UnsubscribeEvent.verdict == PAGE_VIEWED,
        UnsubscribeEvent.created_at > now - PAGE_VIEW_WINDOW).limit(1)).first() is not None


def record(db: Session, *, lead: Lead | None, message_id: uuid.UUID | None = None,
           user_id: uuid.UUID | None = None, verdict: str, method: str,
           reasons: Iterable[str] = (), agent_family: str | None = None,
           commit: bool = False) -> UnsubscribeEvent | None:
    """Store one event; None when nothing was written. Never raises.

    `user_id` defaults to the lead's owner. `reasons` are short snake_case
    codes. A PAGE_VIEWED repeated for a lead within the hour, or with no lead,
    is not stored. With `commit=True` a failed commit is rolled back, so commit
    the opt-out itself first.
    """
    from app.services.notifications import owner_of_lead  # noqa: PLC0415

    if verdict not in VERDICTS or method not in METHODS:
        logger.error("unsubscribe_event_refused", reason="unknown verdict or method")
        return None
    try:
        with db.begin_nested():
            now = datetime.now(timezone.utc)
            if verdict == PAGE_VIEWED and (lead is None or _viewed_recently(db, lead.id, now)):
                return None
            event = UnsubscribeEvent(
                user_id=user_id if user_id is not None else owner_of_lead(db, lead),
                lead_id=lead.id if lead is not None else None, message_id=message_id,
                verdict=verdict, method=method, reasons_json=_reasons(reasons),
                agent_family=_family(agent_family), created_at=now)
            db.add(event)
    except Exception as exc:  # noqa: BLE001 -- the opt-out matters, the record does not
        logger.error("unsubscribe_event_not_recorded", error_type=type(exc).__name__)
        return None
    if commit:
        try:
            db.commit()
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            logger.error("unsubscribe_event_not_committed", error_type=type(exc).__name__)
            return None
    return event
