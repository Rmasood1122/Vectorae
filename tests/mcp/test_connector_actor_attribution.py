"""The connector recorded the workspace OWNER as the actor, and never checked
the acting member's role.

`app/mcp/context.py` resolves a workspace with `workspaces.resolve`, which
proves membership and returns the member's ROLE. Both facts were then thrown
away:

* The role was never consulted, so a VIEWER -- read-only everywhere in the
  REST API -- could call a workspace WRITE tool and have it carried out as the
  owner. A rule enforced in the route and not where the connector reaches it
  is enforced for one caller only (M-93).
* `ToolCall` carries both `user` (the workspace owner, whose data is touched)
  and `actor` (the signed-in member). `actor` was assigned once in
  `tool_call` and read NOWHERE: both copies of `audit()` wrote
  `user_id=call.user.id, owner_user_id=call.user.id`, the owner twice. So every
  cross-workspace write was attributed to the owner and the member who made it
  was discarded -- while `security_audit.record` had taken both ids all along.

Own-workspace calls are unaffected: there `actor is user`, so the rows read
exactly as before.
"""

from __future__ import annotations

import pytest

from app.db import models as m
from tests.mcp.conftest import call_tool, data, error_text_safe

WRITE = "leadpilot:read leadpilot:write"


def _their_workspace(db, world, role: str) -> str:
    """`me` joins the OTHER account's workspace with `role`."""
    from app.services import workspaces

    ws = workspaces.personal_workspace(db, world.other)
    # Requirement changed (M-62; docs/features/sequence-permissions.md, #440):
    # the enrol tool now runs sequence_launch.launch_checks, which refuse an
    # unverified strategy, so the setup supplies a VERIFIED one.
    world.theirs.strategy.status = m.StrategyStatus.VERIFIED
    # Same requirement: handling sequences is owner/manager, or a grant from
    # one of them. An sdr therefore needs can_manage_sequences to enrol; the
    # ungranted refusal is pinned in test_workspace_operations_tools.py.
    db.add(m.WorkspaceMember(workspace_id=ws.id, user_id=world.me.id, role=role,
                             can_manage_sequences=(role == "sdr")))
    db.add(m.SequenceStep(sequence_id=world.theirs.sequence.id, step_no=1,
                          template="brief", delay_days=0))
    db.commit()
    return str(ws.id)


def _my_workspace(db, world) -> str:
    from app.services import workspaces

    ws = workspaces.personal_workspace(db, world.me)
    # Requirement changed (M-62; docs/features/sequence-permissions.md, #440):
    # launch checks refuse an unverified strategy.
    world.mine.strategy.status = m.StrategyStatus.VERIFIED
    db.add(m.SequenceStep(sequence_id=world.mine.sequence.id, step_no=1,
                          template="brief", delay_days=0))
    db.commit()
    return str(ws.id)


def _enrol(world, workspace_id: str, sequence):
    return call_tool(world.me, "enroll_leads_in_sequence_cross_workspace",
                     {"sequence_id": str(sequence.id), "workspace_id": workspace_id},
                     scope=WRITE)


def _mcp_rows(db):
    return db.execute(
        m.sa.select(m.SecurityAuditEvent) if hasattr(m, "sa") else
        __import__("sqlalchemy").select(m.SecurityAuditEvent)
    ).scalars().all()


# ---------------------------------------------------------------------------
# Authorization: the member's role decides, as it does in the REST API.
# ---------------------------------------------------------------------------

class TestRoleIsEnforced:
    def test_viewer_cannot_write_in_another_workspace(self, world, db_session):
        """Before the fix a viewer's enrolment SUCCEEDED, performed as the
        owner. `rbac.enforce` gives viewers read-only access everywhere else."""
        ws = _their_workspace(db_session, world, "viewer")
        result = _enrol(world, ws, world.theirs.sequence)
        assert result.is_error, "a viewer must not write in someone else's workspace"
        assert "read-only" in error_text_safe(result).lower(), error_text_safe(result)

    def test_viewer_may_still_read_in_another_workspace(self, world, db_session):
        """Only WRITE is gated: a viewer is a legitimate reader, so gating reads
        too would be a second, invented policy (R-C1)."""
        ws = _their_workspace(db_session, world, "viewer")
        # NOT list_sequences_in_workspace: that tool calls
        # `sequence_engine.list_sequences`, which does not exist, so it raises
        # AttributeError for every caller (found by this test; reported under
        # GAP-OUT-16, not fixed here -- R-C1).
        out = data(call_tool(world.me, "get_leads_in_workspace",
                             {"strategy_id": str(world.theirs.strategy.id),
                              "workspace_id": ws}))
        assert out["total"] == 2, out

    @pytest.mark.parametrize("role", ["sdr", "manager"])
    def test_sdr_and_manager_may_write(self, world, db_session, role):
        """Mirrors REST exactly: these tools are non-safe methods on a path no
        SDR rule blocks, so anyone from sdr up may call them."""
        ws = _their_workspace(db_session, world, role)
        result = _enrol(world, ws, world.theirs.sequence)
        assert not result.is_error, error_text_safe(result)


# ---------------------------------------------------------------------------
# Attribution: who acted, and whose data it was.
# ---------------------------------------------------------------------------

class TestAuditNamesTheActor:
    def test_cross_workspace_write_records_the_member_not_the_owner(
            self, world, db_session):
        ws = _their_workspace(db_session, world, "manager")
        assert not _enrol(world, ws, world.theirs.sequence).is_error

        rows = [r for r in _mcp_rows(db_session)
                if r.action == "mcp.enroll_leads_in_sequence_cross_workspace"]
        assert len(rows) == 1, rows
        row = rows[0]
        assert row.user_id == world.me.id, (
            "the signed-in member must be the actor; before the fix this was "
            "the workspace owner, so the log blamed the wrong person")
        assert row.owner_user_id == world.other.id, (
            "the owner still owns the data that was touched")

    def test_own_workspace_is_unchanged(self, world, db_session):
        """actor is user here, so both ids stay the owner's -- the fix must not
        alter the ordinary single-account case."""
        ws = _my_workspace(db_session, world)
        assert not _enrol(world, ws, world.mine.sequence).is_error

        rows = [r for r in _mcp_rows(db_session)
                if r.action == "mcp.enroll_leads_in_sequence_cross_workspace"]
        assert len(rows) == 1, rows
        assert rows[0].user_id == world.me.id
        assert rows[0].owner_user_id == world.me.id


# ---------------------------------------------------------------------------
# The duplicate. `audit()` exists twice; fixing one copy is not fixing it.
# ---------------------------------------------------------------------------

class TestBothCopiesOfAuditUseTheActor:
    @pytest.mark.parametrize("path", [
        "app/mcp/tools/campaigns.py",
        "app/mcp/tools/workspace_operations.py",
    ])
    def test_audit_passes_the_actor(self, path):
        """`workspace_operations` keeps its own nested copy of `audit`. A fix
        applied to one copy leaves the other recording the owner, which is how
        this reached production in the first place."""
        source = __import__("pathlib").Path(path).read_text()
        assert "user_id=(call.actor or call.user).id" in source, (
            f"{path} must attribute the write to the signed-in actor")
        assert "owner_user_id=call.user.id" in source, (
            f"{path} must still record the owner of the data")
