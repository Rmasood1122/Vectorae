"""reschedule_messages: move a strategy's queued, unsent mail to a new time.

What must hold: a message carries sequence_id, NOT strategy_id, so the tool
has to reach the strategy through the sequence -- the merged first version
filtered on Message.strategy_id, a column that does not exist, so the tool
raised for every caller (GAP-OUT-08). Mail already sent is never rewritten;
another account's strategy is "not found" and untouched; the per-message
stagger is deterministic and spreads the queue instead of releasing it as
one burst; and the tool is destructive, so it needs leadpilot:write.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from tests.mcp.conftest import call_tool, data, list_tools

WRITE = "leadpilot:read leadpilot:write"
# A fixed instant: the stagger assertions compare against it exactly, so
# nothing here may read the wall clock (R-G6).
WHEN = datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc)


def _naive(value):
    """SQLite stores no timezone, so a row read back is naive while an
    in-memory snapshot is aware. Compare both without tzinfo."""
    if isinstance(value, (list, tuple)):
        return type(value)(_naive(v) for v in value)
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    return value


def _queue(db, tenant, count, *, sequence=None, start=WHEN):
    """`count` SCHEDULED, unsent messages on the tenant's sequence."""
    sequence = sequence or tenant.sequence
    rows = []
    for i in range(count):
        row = m.Message(
            sequence_id=sequence.id, lead_id=tenant.leads[i % len(tenant.leads)].id,
            channel=m.ChannelType.EMAIL, step_no=1, template="brief",
            subject=f"Queued {i}", body="body text",
            status=m.MessageStatus.SCHEDULED,
            scheduled_at=start + timedelta(minutes=i),
        )
        db.add(row)
        rows.append(row)
    db.commit()
    return rows


def test_it_moves_queued_mail_and_staggers_it(world, db_session):
    """The regression test for the missing join: filtering on a column the
    Message table does not have found nothing (or raised) for every caller."""
    _queue(db_session, world.mine, 3)

    out = data(call_tool(world.me, "reschedule_messages", {
        "strategy_id": str(world.mine.strategy.id),
        "new_scheduled_at": "2026-12-05T10:00:00Z",
        "offset_seconds": 60,
    }, scope=WRITE))

    assert out["updated_count"] == 3
    assert out["first_scheduled_at"].startswith("2026-12-05T10:00:00")
    # Last of three at a 60 s stagger sits two minutes after the first.
    assert out["last_scheduled_at"].startswith("2026-12-05T10:02:00")

    db_session.expire_all()
    moved = db_session.execute(
        select(m.Message)
        .where(m.Message.status == m.MessageStatus.SCHEDULED)
        .order_by(m.Message.scheduled_at)
    ).scalars().all()
    base = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
    assert [r.scheduled_at.replace(tzinfo=timezone.utc) for r in moved] == [
        base, base + timedelta(seconds=60), base + timedelta(seconds=120)]


def test_a_zero_offset_releases_them_together(world, db_session):
    """offset_seconds=0 is allowed and means "all at once" -- the caller's
    choice, but it is the thundering herd the default of 300 exists to avoid."""
    _queue(db_session, world.mine, 3)

    out = data(call_tool(world.me, "reschedule_messages", {
        "strategy_id": str(world.mine.strategy.id),
        "new_scheduled_at": "2026-12-05T10:00:00Z",
        "offset_seconds": 0,
    }, scope=WRITE))

    assert out["first_scheduled_at"] == out["last_scheduled_at"]


def test_sent_mail_is_never_rewritten(world, db_session):
    """The conftest tenant's three messages are SENT. A reschedule must not
    touch them: those rows are the record of what was mailed."""
    before = {r.id: _naive((r.status, r.sent_at, r.scheduled_at))
              for r in world.mine.messages}
    _queue(db_session, world.mine, 2)

    out = data(call_tool(world.me, "reschedule_messages", {
        "strategy_id": str(world.mine.strategy.id),
        "new_scheduled_at": "2026-12-05T10:00:00Z",
    }, scope=WRITE))

    assert out["updated_count"] == 2
    db_session.expire_all()
    for message_id, snapshot in before.items():
        row = db_session.get(m.Message, message_id)
        assert _naive((row.status, row.sent_at, row.scheduled_at)) == snapshot


def test_another_tenants_strategy_is_refused_and_untouched(world, db_session):
    """R-C4: the strategy is reached through Product.user_id, so another
    account's id must read as not found and move nothing."""
    theirs = _queue(db_session, world.theirs, 2)
    before = _naive([r.scheduled_at for r in theirs])

    out = data(call_tool(world.me, "reschedule_messages", {
        "strategy_id": str(world.theirs.strategy.id),
        "new_scheduled_at": "2026-12-05T10:00:00Z",
    }, scope=WRITE))

    assert "error" in out and "not found" in out["error"].lower()
    db_session.expire_all()
    assert _naive([db_session.get(m.Message, r.id).scheduled_at
                   for r in theirs]) == before


def test_my_strategy_never_moves_another_tenants_mail(world, db_session):
    """The join must not leak across tenants: rescheduling my strategy
    leaves the other account's queue exactly where it was."""
    theirs = _queue(db_session, world.theirs, 2)
    before = _naive([r.scheduled_at for r in theirs])
    _queue(db_session, world.mine, 2)

    out = data(call_tool(world.me, "reschedule_messages", {
        "strategy_id": str(world.mine.strategy.id),
        "new_scheduled_at": "2026-12-05T10:00:00Z",
    }, scope=WRITE))

    assert out["updated_count"] == 2
    db_session.expire_all()
    assert _naive([db_session.get(m.Message, r.id).scheduled_at
                   for r in theirs]) == before


def test_sequence_id_limits_the_move_to_one_cadence(world, db_session):
    second = m.Sequence(strategy_id=world.mine.strategy.id,
                        channel=m.ChannelType.EMAIL, name="Second cadence")
    db_session.add(second)
    db_session.commit()
    first_rows = _queue(db_session, world.mine, 2)
    other_rows = _queue(db_session, world.mine, 2, sequence=second)
    untouched = _naive([r.scheduled_at for r in other_rows])

    out = data(call_tool(world.me, "reschedule_messages", {
        "strategy_id": str(world.mine.strategy.id),
        "sequence_id": str(world.mine.sequence.id),
        "new_scheduled_at": "2026-12-05T10:00:00Z",
    }, scope=WRITE))

    assert out["updated_count"] == len(first_rows) == 2
    db_session.expire_all()
    assert _naive([db_session.get(m.Message, r.id).scheduled_at
                   for r in other_rows]) == untouched


def test_an_empty_queue_reports_zero_and_changes_nothing(world):
    out = data(call_tool(world.me, "reschedule_messages", {
        "strategy_id": str(world.mine.strategy.id),
        "new_scheduled_at": "2026-12-05T10:00:00Z",
    }, scope=WRITE))

    assert out["updated_count"] == 0
    assert "no pending messages" in out["summary"].lower()


@pytest.mark.parametrize("bad", ["not-a-date", "2026-13-45T99:00:00Z", ""])
def test_an_unparseable_time_is_refused(world, db_session, bad):
    """A bad timestamp must refuse rather than fall back to "now", which
    would release the whole queue immediately."""
    rows = _queue(db_session, world.mine, 2)
    before = _naive([r.scheduled_at for r in rows])

    out = data(call_tool(world.me, "reschedule_messages", {
        "strategy_id": str(world.mine.strategy.id),
        "new_scheduled_at": bad,
    }, scope=WRITE))

    db_session.expire_all()
    after = _naive([db_session.get(m.Message, r.id).scheduled_at for r in rows])
    if bad == "":
        # An empty string is falsy, so it means "now" -- documented default.
        assert out["updated_count"] == 2
    else:
        assert "error" in out and "ISO 8601" in out["error"]
        assert after == before


def test_it_is_declared_destructive_not_read_only(world):
    tool = {t.name: t for t in list_tools(world.me).tools}["reschedule_messages"]
    assert tool.annotations.destructive_hint is True
    assert tool.annotations.read_only_hint is not True


def test_the_scope_challenge_covers_this_module():
    """server.py builds the scope challenge from a hand-written union of each
    module's WRITE_TOOLS. The merged first version left messages.WRITE_TOOLS
    out of that union, so this write tool got no leadpilot:write challenge --
    a read-scoped token could move a send queue. Assert the module declares
    the tool AND that the union actually names the module."""
    import inspect

    from app.mcp import server as mcp_server
    from app.mcp.tools import messages

    assert "reschedule_messages" in messages.WRITE_TOOLS

    source = inspect.getsource(mcp_server.running.__wrapped__)
    union = source.split("all_write_tools")[1].split(")")[0]
    assert "messages.WRITE_TOOLS" in union, (
        "messages.WRITE_TOOLS is missing from server.py's all_write_tools union")
