"""Where a strategy's next provider search starts.

Spec: docs/features/run-pipeline.md ("The daily search continues where the
last one stopped").

WHY. `ApolloAdapter.search` always began at page 1 with the same filters, so
after the first day the daily job read the same people again; every one was
skipped as a duplicate before enrichment and daily sourcing yielded almost
nothing new.

WHAT. A source that can continue a search (it has `search_from`; Apollo does)
is asked to start at the record where the last search OF THE SAME CRITERIA
for the same strategy stopped. That position is kept in the batch's own
`summary_json["search_cursor"]` -- an existing JSON column, no schema change
-- written when the source stage has finished inserting its leads:

    {"provider": "apollo", "criteria": "<sha256 of the criteria>",
     "start": 50, "next": 100, "exhausted": false, "as_keywords": false}

RULES.
  * The start is read from EARLIER batches only, never from the batch itself,
    so a retried source stage reads the same records again (and the same
    cached pages), not the ones after them.
  * Different criteria are a different result list: a batch with other
    criteria is ignored, so changed criteria start at the first record.
  * An exhausted list (the provider had no more records, or its page ceiling
    was reached) is REPORTED in the stage result and on the batch, and the
    NEXT search starts again at the first record -- once per search, never a
    loop inside one. A restart finds whoever has newly appeared; everyone
    else is skipped by the strategy's dedupe.
  * A batch whose source stage never finished wrote no cursor, so the next
    search covers the same records; the dedupe skips what was inserted.

LIMITS. The provider's ordering is its own: people added or removed between
two searches shift the list, so a record can be read twice (skipped by the
dedupe) or missed until the next restart. The walk back over earlier batches
is bounded (`_LOOK_BACK`); beyond it the search starts at the first record.
"""

from __future__ import annotations

import hashlib
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import LeadBatch

#: The key in LeadBatch.summary_json.
KEY = "search_cursor"
#: Earlier batches of the strategy examined, newest first.
_LOOK_BACK = 200
_PAGE = 50


def criteria_key(criteria: dict | None) -> str:
    """A stable fingerprint of the search criteria (order of keys ignored;
    order inside a list kept, because the provider receives it as given)."""
    canonical = json.dumps(criteria or {}, sort_keys=True, separators=(",", ":"),
                           default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def can_continue(source) -> bool:
    return callable(getattr(source, "search_from", None))


def of(batch: LeadBatch) -> dict | None:
    cursor = (batch.summary_json or {}).get(KEY)
    return cursor if isinstance(cursor, dict) else None


def _int(value) -> int:
    # A hand-edited row is read defensively: anything odd starts at 0.
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def previous(session: Session, batch: LeadBatch, provider: str) -> dict | None:
    """The cursor of the newest EARLIER batch of this strategy that searched
    `provider` with these criteria, or None."""
    key = criteria_key(batch.icp_criteria_json)
    seen = 0
    while seen < _LOOK_BACK:
        rows = session.execute(
            select(LeadBatch.summary_json)
            .where(LeadBatch.strategy_id == batch.strategy_id, LeadBatch.id != batch.id,
                   LeadBatch.summary_json.is_not(None))
            .order_by(LeadBatch.created_at.desc(), LeadBatch.id.desc())
            .limit(_PAGE).offset(seen)
        ).scalars().all()
        for summary in rows:
            cursor = (summary or {}).get(KEY) if isinstance(summary, dict) else None
            if (isinstance(cursor, dict) and cursor.get("provider") == provider
                    and cursor.get("criteria") == key):
                return cursor
        if len(rows) < _PAGE:
            break
        seen += _PAGE
    return None


def start(session: Session, batch: LeadBatch, provider: str) -> tuple[int, bool]:
    """(offset, industries_as_keywords) for this batch's search: after the
    last search of the same criteria, or (0, False) when there is none, it
    was exhausted, or its stored position is not usable."""
    cursor = previous(session, batch, provider)
    if cursor is None or cursor.get("exhausted"):
        return 0, False
    offset = _int(cursor.get("next"))
    if not offset:
        return 0, False
    return offset, cursor.get("as_keywords") is True


def search(session: Session, batch: LeadBatch, source) -> tuple[list, dict]:
    """Run this batch's search where the last one stopped. Returns (raw
    leads, cursor); `record` the cursor once the leads are inserted."""
    provider = str(getattr(source, "provider", None) or batch.source_provider)
    offset, as_keywords = start(session, batch, provider)
    found = source.search_from(batch.icp_criteria_json or {}, batch.requested_leads,
                               offset=offset, industries_as_keywords=as_keywords)
    cursor = {"provider": provider, "criteria": criteria_key(batch.icp_criteria_json),
              "start": int(found.start_offset), "next": int(found.next_offset),
              "exhausted": bool(found.exhausted),
              "as_keywords": bool(found.industries_as_keywords)}
    return list(found.leads), cursor


def record(session: Session, batch: LeadBatch, cursor: dict) -> None:
    """Store the cursor on the batch (committed). Other keys are kept."""
    batch.summary_json = {**(batch.summary_json or {}), KEY: dict(cursor)}
    session.commit()


def carried(batch: LeadBatch) -> dict:
    """What a later writer of `summary_json` (finalize) must keep."""
    cursor = of(batch)
    return {KEY: cursor} if cursor is not None else {}
