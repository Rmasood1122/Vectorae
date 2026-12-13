"""`run_outbound_in_workspace` is the one workspace WRITE tool no role rule
covers, and `audit()` exists twice.

`app/mcp/context.py` resolves a workspace with `workspaces.resolve`, which
proves membership and returns the member's ROLE. Both that role and
`ToolCall.actor` -- the signed-in member, as against `user`, the workspace
owner whose data is touched -- were thrown away, so a VIEWER could call a
workspace write tool and have it carried out as the owner, logged as the
owner (GAP-OUT-25).

WHAT THIS FILE NOW COVERS, and why it is narrower than it was. The
sequence-permissions change landed a FINER rule for the two sequence tools --
owner/manager always, sdr/viewer on an explicit grant
(`campaigns.require_can_manage_sequences`) -- and
`tests/mcp/test_workspace_operations_tools.py` asserts both it and the actor
attribution (`rows[0].user_id == sdr.id`, `owner_user_id == world.me.id`).
That rule is better than a blanket one and it owns those two tools, so the
tests here that asserted "viewer refused / sdr allowed" on
`enroll_leads_in_sequence_cross_workspace`, and the two that re-asserted the
audit ids on it, are GONE rather than weakened (R-G2): their requirement
changed, and what replaced it is tested there (M-62).

`run_outbound_in_workspace` is NOT covered by that rule -- it is not
"managing sequences" -- and it is the tool that starts paid sourcing and a
dispatch. A blanket check in `tool_call` would forbid a GRANTED viewer, which
the grant model deliberately allows, so the rule lives on the tool, and this
file is what proves it is there. `mirrors REST` here means `("POST", "/")`:
a non-safe method on a path no SDR rule blocks, so viewer is refused and sdr
and above are allowed (R-C1).

Offline (R-G6): the sourcing publish point is stubbed and recorded.
"""

from __future__ import annotations

import pathlib

import pytest

from app.db import models as m
from app.workers import lead_tasks
from tests.mcp.conftest import call_tool, data, error_text_safe

ICP = {"titles": ["Owner"], "industries": ["fire protection"], "locations": ["Texas"]}
WRITE = "leadpilot:read leadpilot:write"


@pytest.fixture(autouse=True)
def chains(monkeypatch) -> list[str]:
    """`start_lead_chain` would publish to Celery; record instead (R-S6)."""
    started: list[str] = []
    monkeypatch.setattr(lead_tasks, "start_lead_chain", started.append)
    return started


def _their_runnable_workspace(db, world, role: str, *, can_manage: bool = False) -> str:
    """`me` joins the OTHER account's workspace with `role`, and that account's
    strategy is made runnable, so a refusal can only come from the role."""
    from app.services import workspaces

    ws = workspaces.personal_workspace(db, world.other)
    db.add(m.WorkspaceMember(workspace_id=ws.id, user_id=world.me.id, role=role,
                             can_manage_sequences=can_manage))
    world.theirs.strategy.status = m.StrategyStatus.VERIFIED
    db.add(m.LeadBatch(strategy_id=world.theirs.strategy.id, requested_leads=50,
                       stage=m.BatchStage.FINALIZED, icp_criteria_json=ICP,
                       source_provider="fakesource", verifier_provider="fakeverifier"))
    db.commit()
    return str(ws.id)


def _run(world, workspace_id: str, strategy):
    return call_tool(world.me, "run_outbound_in_workspace",
                     {"strategy_id": str(strategy.id), "workspace_id": workspace_id},
                     scope=WRITE)


# ---------------------------------------------------------------------------
# The one write tool the sequence grant does not reach.
# ---------------------------------------------------------------------------

class TestRunOutboundRoleGate:
    def test_viewer_cannot_run_the_pipeline_in_another_workspace(
            self, world, db_session, chains):
        """Before the fix this SUCCEEDED, performed as the owner: a read-only
        member started paid sourcing and a dispatch in someone else's
        workspace."""
        ws = _their_runnable_workspace(db_session, world, "viewer")
        result = _run(world, ws, world.theirs.strategy)

        assert result.is_error, "a viewer must not run the pipeline for another account"
        assert "read-only" in error_text_safe(result).lower(), error_text_safe(result)
        assert chains == [], "refused before anything was published"

    @pytest.mark.parametrize("role", ["sdr", "manager"])
    def test_sdr_and_manager_may_run_it(self, world, db_session, role, chains):
        """Mirrors REST: `/strategies/{id}/run-outbound` is a non-safe method
        on a path no SDR rule blocks. NOT the sequence grant -- running the
        pipeline is not managing sequences, so an ungranted sdr may do it."""
        ws = _their_runnable_workspace(db_session, world, role)
        out = data(_run(world, ws, world.theirs.strategy))

        assert out["ok"] is True, out
        assert out["workspace_id"] == ws
        assert len(chains) == 1, "the run really reached the pipeline"

    def test_the_gate_is_on_the_tool_not_in_tool_call(self):
        """A blanket `rbac.enforce` in `tool_call` would run BEFORE
        `require_can_manage_sequences` and refuse a GRANTED viewer, so it
        overrides the finer rule instead of duplicating it. Pinned because the
        obvious tidy-up -- 'move this to the one chokepoint' -- reintroduces
        exactly that, and the failure shows up in a sequence test, not here."""
        import ast

        tree = ast.parse(pathlib.Path("app/mcp/context.py").read_text(encoding="utf-8"))
        # The AST, not the text: the reason this check exists is written in a
        # COMMENT in that file that names `rbac.enforce`, and a substring scan
        # matches its own explanation (M-86's shape).
        calls = [n for n in ast.walk(tree)
                 if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute) and n.func.attr == "enforce"
                 and isinstance(n.func.value, ast.Name) and n.func.value.id == "rbac"]
        assert not calls, (
            "app/mcp/context.py must not gate every workspace write by role "
            f"(rbac.enforce called at line {[c.lineno for c in calls]}): "
            "that forbids a granted viewer the sequence rule allows")


class TestViewerMayStillRead:
    def test_viewer_may_still_read_in_another_workspace(self, world, db_session):
        """Only WRITE is gated: a viewer is a legitimate reader, so gating
        reads too would be a second, invented policy (R-C1)."""
        from app.services import workspaces

        ws = workspaces.personal_workspace(db_session, world.other)
        db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=world.me.id,
                                         role="viewer"))
        db_session.commit()

        out = data(call_tool(world.me, "get_leads_in_workspace",
                             {"strategy_id": str(world.theirs.strategy.id),
                              "workspace_id": str(ws.id)}))
        assert out["total"] == 2, out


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
        this reached production in the first place. Nothing else asserts this:
        the behavioural tests exercise one copy at a time."""
        source = pathlib.Path(path).read_text(encoding="utf-8")
        assert "user_id=(call.actor or call.user).id" in source, (
            f"{path} must attribute the write to the signed-in actor")
        assert "owner_user_id=call.user.id" in source, (
            f"{path} must still record the owner of the data")
