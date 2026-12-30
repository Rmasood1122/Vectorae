"""How many due messages one dispatch sweep queues, and whose.

Spec: docs/features/send-stagger.md, "A sweep queues only what fits in it".
A selection, never a gate (R-L1): a message left out stays SCHEDULED with its
old time, so the next sweep looks at it again, and every message queued still
passes the whole of send_message_impl.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from itertools import islice, zip_longest

from app.config import settings
from app.services.reply_copilot import ORIGIN as REPLY_ANSWER
from app.services.sequence_engine import CAMPAIGN_ACTIVE

logger = logging.getLogger(__name__)

_GAP = object()


def sends_per_sweep() -> int | None:
    """About how many sends the workers finish between two sweeps, or None
    when the limit is off. The whole interval, not the time left from now: a
    late or manual run may queue a little more than fits, and the next sweep
    then starts from the same oldest messages."""
    if not settings.send_seconds_estimate:
        return None
    return max((settings.beat_sweep_minutes * 60 - 60) // settings.send_seconds_estimate, 1)


def _take_turns(groups: Sequence[Sequence]) -> Iterator:
    """One item of each group in turn, until every group is empty."""
    for turn in zip_longest(*groups, fillvalue=_GAP):
        yield from (item for item in turn if item is not _GAP)


def fit(rows: Sequence, *, stagger: int, window: int) -> list:
    """The rows (id, step_no, campaign_state, owner, origin) this sweep queues.

    A batch that fits comes back as it was. A larger one is cut to one sweep:
    the account owners take turns, and within an account follow-ups and first
    emails take turns, each oldest first. An answer a person approved to a
    reply is always queued, and first. First emails beyond the account's
    stagger slots are not offered room: dispatch would hold them anyway."""
    limit = sends_per_sweep()
    if limit is None:
        return list(rows)
    slots = window // stagger + 1 if stagger else None
    answers: list = []
    owners: dict = {}
    for row in rows:
        if row[2] != CAMPAIGN_ACTIVE:
            continue
        if row[4] == REPLY_ANSWER:
            answers.append(row)
            continue
        follow_ups, firsts = owners.setdefault(row[3], ([], []))
        (firsts if row[1] == 1 else follow_ups).append(row)
    offered = [list(_take_turns([follow_ups, firsts[:slots]]))
               for follow_ups, firsts in owners.values()]
    waiting = sum(map(len, offered))
    if waiting <= limit:
        return list(rows)
    logger.info("dispatch: %d message(s) of %d account(s) are due and about %d fit in one "
                "sweep; %d wait for the next", waiting, len(offered), limit, waiting - limit)
    return answers + list(islice(_take_turns(offered), limit))
