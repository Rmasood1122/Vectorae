"""`append_sequence_steps`: the tool's scope, tenancy, audit row and
registration. The success path reads the result and the stored rows (M-91);
the operation itself is covered in tests/test_sequence_append_steps.py."""

from __future__ import annotations

import inspect

from sqlalchemy import select

from app.db import models as m
from app.mcp import server as mcp_server
from app.mcp.tools import sequence_ops
from tests.mcp.conftest import call_tool, data, error_text, list_tools

WRITE = "leadpilot:read leadpilot:write"
TOOL = "append_sequence_steps"
BRIEF = "Share one short customer story and ask whether a call next week suits."


def _step_nos(db, sequence) -> list[int]:
    db.expire_all()
    return sorted(db.execute(select(m.SequenceStep.step_no).where(
        m.SequenceStep.sequence_id == sequence.id)).scalars())


def _outcomes(db) -> list[str]:
    db.expire_all()
    return [row.details_json["outcome"] for row in db.execute(select(m.SecurityAuditEvent).where(
        m.SecurityAuditEvent.action == f"mcp.{TOOL}")).scalars()]


def _seed(db, sequence, count: int) -> None:
    db.add_all(m.SequenceStep(sequence_id=sequence.id, step_no=n, template="existing brief",
                              delay_days=3) for n in range(1, count + 1))
    db.commit()


def _args(sequence, count: int = 1, brief: str = BRIEF) -> dict:
    return {"sequence_id": str(sequence.id), "steps": [{"brief": brief, "delay_days": 4}] * count}


def test_it_appends_persists_and_writes_one_audit_row(world, db_session):
    """The fixture's sequence has SENT mail, which is the case that matters."""
    sequence = world.mine.sequence
    _seed(db_session, sequence, 3)
    db_session.add(m.SequenceEnrollment(sequence_id=sequence.id, lead_id=world.mine.leads[0].id,
                                        status=m.EnrollmentStatus.COMPLETED, current_step=3))
    db_session.commit()

    out = data(call_tool(world.me, TOOL, _args(sequence, 2), scope=WRITE))

    assert out["added_step_nos"] == [4, 5] and out["step_count"] == 5
    assert out["enrollments"]["completed_not_resumed"] == 1
    assert "1 completed" in out["summary"]
    assert _step_nos(db_session, sequence) == [1, 2, 3, 4, 5]
    stored = db_session.execute(select(m.SequenceStep).where(
        m.SequenceStep.sequence_id == sequence.id, m.SequenceStep.step_no == 4)).scalar_one()
    assert (stored.template, stored.delay_days) == (BRIEF, 4)
    assert _outcomes(db_session) == ["appended"]


def test_a_read_scoped_token_or_another_accounts_sequence_adds_nothing(world, db_session):
    assert "leadpilot:write" in error_text(call_tool(world.me, TOOL, _args(world.mine.sequence)))
    theirs = call_tool(world.me, TOOL, _args(world.theirs.sequence), scope=WRITE)
    assert "not found" in error_text(theirs)
    assert _step_nos(db_session, world.mine.sequence) == []
    assert _step_nos(db_session, world.theirs.sequence) == []


def test_a_refusal_is_audited_explained_and_adds_nothing(world, db_session):
    sequence = world.mine.sequence
    _seed(db_session, sequence, 4)
    over = error_text(call_tool(world.me, TOOL, _args(sequence, 2), scope=WRITE))
    assert "plan allows 5 sequence steps" in over
    blocked = _args(sequence, brief="Tell them results are guaranteed, act now.")
    assert "guaranteed" in error_text(call_tool(world.me, TOOL, blocked, scope=WRITE))
    assert _step_nos(db_session, sequence) == [1, 2, 3, 4]
    assert _outcomes(db_session) == ["refused", "refused"]


def test_it_is_a_write_tool_everywhere_a_write_tool_must_be(world):
    """M-89: the scope challenge is built from a hand-written union."""
    tool = {t.name: t for t in list_tools(world.me).tools}[TOOL]
    assert tool.annotations.destructive_hint is True
    assert tool.annotations.read_only_hint is not True
    assert TOOL in sequence_ops.WRITE_TOOLS
    union = inspect.getsource(mcp_server.running.__wrapped__).split("all_write_tools")[1]
    assert "sequence_ops.WRITE_TOOLS" in union.split(")")[0]
