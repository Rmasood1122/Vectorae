"""`remove_sequence_step` and `reorder_sequence_steps`: scope, tenancy, the
audit row, and -- the point of the file -- that the SHAPE GATE comes from the
service, so the connector cannot drift from the REST route (M-93).

The operations themselves are covered in tests/test_sequence_shape_editing.py;
what is asserted here is the connector's half: a success path that reads the
result and the stored rows (M-91 -- the five SMTP tools were green while every
one of them crashed on success), one audit row per call, the read-scope
challenge, and another account's id reading as a missing one (R-C4).
"""

from __future__ import annotations

import inspect

from sqlalchemy import select

from app.db import models as m
from app.mcp import server as mcp_server
from app.mcp.tools import sequence_ops
from tests.mcp.conftest import call_tool, data, error_text, list_tools

WRITE = "leadpilot:read leadpilot:write"
REMOVE = "remove_sequence_step"
REORDER = "reorder_sequence_steps"
BRIEF = "Ask how they handle callbacks after hours and offer a short call."


def _fresh(db, world, *, steps: int = 3) -> m.Sequence:
    """A sequence with `steps` steps and NO mail -- the only state in which
    the shape may be changed at all. world.mine.sequence has SENT messages."""
    sequence = m.Sequence(strategy_id=world.mine.strategy.id, channel=m.ChannelType.EMAIL,
                          name="Shape me")
    db.add(sequence)
    db.flush()
    db.add_all(m.SequenceStep(sequence_id=sequence.id, step_no=n,
                              template=f"{BRIEF} (step {n})", delay_days=3)
               for n in range(1, steps + 1))
    db.commit()
    return sequence


def _step_nos(db, sequence) -> list[int]:
    db.expire_all()
    return sorted(db.execute(select(m.SequenceStep.step_no).where(
        m.SequenceStep.sequence_id == sequence.id)).scalars())


def _templates(db, sequence) -> dict[int, str]:
    db.expire_all()
    return {s.step_no: s.template for s in db.execute(select(m.SequenceStep).where(
        m.SequenceStep.sequence_id == sequence.id)).scalars()}


def _outcomes(db, tool: str) -> list[str]:
    db.expire_all()
    return [row.details_json["outcome"] for row in db.execute(select(m.SecurityAuditEvent).where(
        m.SecurityAuditEvent.action == f"mcp.{tool}")).scalars()]


# ---------------------------------------------------------------------------
# Success paths (M-91): read the RESULT and the stored rows, not just "no error"
# ---------------------------------------------------------------------------


def test_removing_a_step_renumbers_and_writes_one_audit_row(world, db_session):
    sequence = _fresh(db_session, world)
    before = _templates(db_session, sequence)

    out = data(call_tool(world.me, REMOVE,
                         {"sequence_id": str(sequence.id), "step_no": 2}, scope=WRITE))

    assert out["removed_step_no"] == 2 and out["step_count"] == 2
    # Step 3 became step 2; step 1 did not move, so it is not in the map.
    assert out["renumbered"] == {"3": 2}
    assert _step_nos(db_session, sequence) == [1, 2]
    assert _templates(db_session, sequence) == {1: before[1], 2: before[3]}
    assert _outcomes(db_session, REMOVE) == ["removed"]


def test_reordering_steps_renumbers_and_writes_one_audit_row(world, db_session):
    sequence = _fresh(db_session, world)
    before = _templates(db_session, sequence)

    out = data(call_tool(world.me, REORDER,
                         {"sequence_id": str(sequence.id), "order": [3, 1, 2]}, scope=WRITE))

    assert out["mapping"] == {"3": 1, "1": 2, "2": 3} and out["step_count"] == 3
    assert _step_nos(db_session, sequence) == [1, 2, 3]
    assert _templates(db_session, sequence) == {1: before[3], 2: before[1], 3: before[2]}
    assert _outcomes(db_session, REORDER) == ["reordered"]


# ---------------------------------------------------------------------------
# M-93: the gate lives in the SERVICE, so the tool inherits it. This is the
# most important test in the file -- a gate held in the route only would let
# a connector token renumber a cadence with mail queued against the old
# numbers, which silently rewrites what a prospect receives.
# ---------------------------------------------------------------------------


def test_the_shape_gate_is_inherited_from_the_service(world, db_session):
    sequence = _fresh(db_session, world)
    db_session.add(m.Message(sequence_id=sequence.id, lead_id=world.mine.leads[0].id,
                             channel=m.ChannelType.EMAIL, step_no=2, template="brief",
                             subject="Hello", body="body", status=m.MessageStatus.SCHEDULED))
    db_session.commit()

    removed = error_text(call_tool(world.me, REMOVE,
                                   {"sequence_id": str(sequence.id), "step_no": 2}, scope=WRITE))
    reordered = error_text(call_tool(world.me, REORDER,
                                     {"sequence_id": str(sequence.id), "order": [3, 1, 2]},
                                     scope=WRITE))

    for text in (removed, reordered):
        assert "1 message(s) still to go out" in text
        assert "appended" in text         # the refusal says what is still possible
    assert _step_nos(db_session, sequence) == [1, 2, 3]
    assert _outcomes(db_session, REMOVE) == ["refused"]
    assert _outcomes(db_session, REORDER) == ["refused"]


def test_the_only_remaining_step_cannot_be_removed(world, db_session):
    sequence = _fresh(db_session, world, steps=1)
    text = error_text(call_tool(world.me, REMOVE,
                                {"sequence_id": str(sequence.id), "step_no": 1}, scope=WRITE))
    assert "at least one step" in text
    assert _step_nos(db_session, sequence) == [1]
    assert _outcomes(db_session, REMOVE) == ["refused"]


def test_an_order_that_is_not_a_permutation_is_refused(world, db_session):
    sequence = _fresh(db_session, world)
    text = error_text(call_tool(world.me, REORDER,
                                {"sequence_id": str(sequence.id), "order": [3, 1, 1]},
                                scope=WRITE))
    assert "exactly once" in text
    assert _templates(db_session, sequence)[1].endswith("(step 1)")
    assert _outcomes(db_session, REORDER) == ["refused"]


def test_a_one_step_order_is_the_same_no_op_here_as_on_the_route(world, db_session):
    """The input rule has to be the SAME in both callers (M-93's shape, on an
    input bound rather than a state check). `order` carried `min_length=2`
    here while `StepsReorder.order` on the REST route carries `min_length=1`
    deliberately (a raw `{"detail": [...]}` schema error is not the
    documented `{"error", "message"}` envelope -- M-21), so a ONE-STEP
    sequence answered 200 through the route and a schema error through the
    tool. `{"order": [1]}` IS a valid permutation of a one-step sequence, so
    the honest answer is the no-op the caller asked for."""
    sequence = _fresh(db_session, world, steps=1)

    out = data(call_tool(world.me, REORDER,
                         {"sequence_id": str(sequence.id), "order": [1]}, scope=WRITE))

    assert out["mapping"] == {"1": 1} and out["step_count"] == 1
    assert _step_nos(db_session, sequence) == [1]
    assert _templates(db_session, sequence)[1].endswith("(step 1)")
    assert _outcomes(db_session, REORDER) == ["reordered"]


def test_an_empty_order_is_still_refused_by_the_schema(world, db_session):
    """`min_length=1` stays: an empty list names no step at all, and the
    service's permutation message would read as if the sequence were empty."""
    sequence = _fresh(db_session, world)
    assert error_text(call_tool(world.me, REORDER,
                                {"sequence_id": str(sequence.id), "order": []},
                                scope=WRITE))
    assert _step_nos(db_session, sequence) == [1, 2, 3]


# ---------------------------------------------------------------------------
# Scope and tenancy
# ---------------------------------------------------------------------------


def test_a_read_scoped_token_changes_nothing_for_either_tool(world, db_session):
    sequence = _fresh(db_session, world)
    assert "leadpilot:write" in error_text(call_tool(
        world.me, REMOVE, {"sequence_id": str(sequence.id), "step_no": 2}))
    assert "leadpilot:write" in error_text(call_tool(
        world.me, REORDER, {"sequence_id": str(sequence.id), "order": [3, 1, 2]}))
    assert _step_nos(db_session, sequence) == [1, 2, 3]


def test_another_accounts_sequence_reads_exactly_like_a_missing_one(world, db_session):
    """R-C4 / S-9: 404, not 403, and the same words -- differing messages tell
    a caller which sequence ids exist."""
    missing_id = "3f2b9c1e-0000-4000-8000-000000000000"
    theirs = str(world.theirs.sequence.id)

    assert error_text(call_tool(world.me, REMOVE, {"sequence_id": theirs, "step_no": 1},
                                scope=WRITE)) == error_text(call_tool(
        world.me, REMOVE, {"sequence_id": missing_id, "step_no": 1}, scope=WRITE))
    assert error_text(call_tool(world.me, REORDER, {"sequence_id": theirs, "order": [2, 1]},
                                scope=WRITE)) == error_text(call_tool(
        world.me, REORDER, {"sequence_id": missing_id, "order": [2, 1]}, scope=WRITE))
    assert "not found" in error_text(call_tool(
        world.me, REMOVE, {"sequence_id": theirs, "step_no": 1}, scope=WRITE))
    assert _step_nos(db_session, world.theirs.sequence) == []


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_both_are_registered_write_tools_with_destructive_hints(world):
    tools = {t.name: t for t in list_tools(world.me).tools}
    for name in (REMOVE, REORDER):
        assert name in tools, name
        assert len(name) <= 64
        assert tools[name].title
        assert len(tools[name].description) > 40, name
        assert tools[name].annotations.destructive_hint is True, name
        assert tools[name].annotations.read_only_hint is not True, name
        assert name in sequence_ops.WRITE_TOOLS, name


def test_the_scope_challenge_covers_this_module():
    """server.py builds the scope challenge from a hand-written union of each
    module's WRITE_TOOLS (M-89/GAP-OUT-08: a module missing from that union
    gives its write tool a read-scoped token). sequence_ops had no such test.
    Assert the module declares the tool AND that the union names the module."""
    assert "remove_sequence_step" in sequence_ops.WRITE_TOOLS
    assert "reorder_sequence_steps" in sequence_ops.WRITE_TOOLS

    source = inspect.getsource(mcp_server.running.__wrapped__)
    union = source.split("all_write_tools")[1].split(")")[0]
    assert "sequence_ops.WRITE_TOOLS" in union, (
        "sequence_ops.WRITE_TOOLS is missing from server.py's all_write_tools union")
