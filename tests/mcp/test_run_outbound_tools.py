"""run_outbound / run_outbound_in_workspace: the connector's Run Pipeline.

One behaviour (M-93): both tools call app/services/pipeline_run.py, the same
service POST /strategies/{id}/run-outbound calls, so a result here is the
route's result. Before this, `run_outbound` repeated the route's body (and its
defects: `advance_queued: True` whatever happened, every tenant's due mail
dispatched), and `run_outbound_in_workspace` called `autopilot.advance` with a
Strategy where it takes an id and `.get()` on the string it returns -- it
raised for every caller, and it was listed as a READ tool.

Every tool gets a SUCCESS-path test that reads the result (M-91).
Offline (R-G6): the publish points are stubbed and recorded.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.config import settings
from app.db import models as m
from app.services import pipeline_run
from app.workers import lead_tasks, outreach_tasks
from tests.conftest import auth_headers
from tests.mcp.conftest import call_tool, data, error_text

ICP = {"titles": ["Owner"], "industries": ["fire protection"], "locations": ["Texas"]}
WRITE = "leadpilot:read leadpilot:write"

#: THE clock of every test in this file (M-69): the tools and the route run at
#: `pipeline_run._now()`, pinned by the autouse `clock` fixture, and every
#: timestamp compared against it is built from this constant.
NOW = datetime(2026, 12, 2, 10, 17, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def clock(monkeypatch) -> datetime:
    monkeypatch.setattr(pipeline_run, "_now", lambda: NOW, raising=False)
    return NOW


@pytest.fixture(autouse=True)
def chains(monkeypatch) -> list[str]:
    started: list[str] = []
    monkeypatch.setattr(lead_tasks, "start_lead_chain", started.append)
    return started


@pytest.fixture()
def advances(queued_jobs) -> list[str]:
    """The Autopilot advances a run enqueued. conftest's autouse `queued_jobs`
    stands in for `autopilot_tasks.enqueue_advance` with the real rule (an
    enabled Autopilot row, else nothing) and records instead of publishing."""
    return queued_jobs["autopilot"]


@pytest.fixture(autouse=True)
def sends(monkeypatch) -> list[str]:
    queued: list[str] = []
    monkeypatch.setattr(outreach_tasks.send_message, "apply_async",
                        lambda args=None, **kw: queued.append(args[0]), raising=False)
    return queued


def _batch(db, strategy, stage, *, icp=None) -> m.LeadBatch:
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=50, stage=stage,
                        icp_criteria_json=icp, source_provider="fakesource",
                        verifier_provider="fakeverifier", created_at=NOW, updated_at=NOW)
    db.add(batch)
    db.commit()
    return batch


def _due_message(db, sequence, lead) -> m.Message:
    row = m.Message(sequence_id=sequence.id, lead_id=lead.id, channel=m.ChannelType.EMAIL,
                    step_no=1, template="brief", subject="Hello", body="body",
                    status=m.MessageStatus.SCHEDULED,
                    scheduled_at=NOW - timedelta(minutes=5))
    db.add(row)
    db.commit()
    return row


class TestConnectorTools:
    @pytest.fixture()
    def mine(self, world, db_session):
        """world.mine, made runnable: verified, with an ICP on record."""
        strategy = world.mine.strategy
        strategy.status = m.StrategyStatus.VERIFIED
        db_session.commit()
        _batch(db_session, strategy, m.BatchStage.FINALIZED, icp=ICP)
        return strategy

    def _route(self, db_session, user, strategy):
        from fastapi.testclient import TestClient

        from app.db.base import get_db
        from app.main import app

        app.dependency_overrides[get_db] = lambda: db_session
        try:
            with TestClient(app) as c:
                return c.post(f"/strategies/{strategy.id}/run-outbound",
                              headers=auth_headers(user))
        finally:
            app.dependency_overrides.clear()

    def test_run_outbound_returns_what_the_route_returns(
            self, world, db_session, mine, chains):
        tool = data(call_tool(world.me, "run_outbound", {"strategy_id": str(mine.id)},
                              scope=WRITE))
        route = self._route(db_session, world.me, mine)

        assert route.status_code == 202, route.text
        assert tool["sourcing"] == "started" and len(chains) == 1
        # The second caller finds the first one's batch in flight; everything
        # else is the same dict from the same service.
        second = route.json()
        assert second["sourcing"] == "in_flight"
        assert second["sourcing_batch_id"] == tool["sourcing_batch_id"]
        assert set(tool) == set(second)
        for key in ("strategy_id", "ok", "standing_sequence", "enrollment", "autopilot",
                    "advance_queued", "messages_dispatched_now"):
            assert tool[key] == second[key], key
        assert tool["advance_queued"] is False and tool["autopilot"] == "off"

    def test_run_outbound_writes_one_audit_row(self, world, db_session, mine):
        data(call_tool(world.me, "run_outbound", {"strategy_id": str(mine.id)}, scope=WRITE))

        rows = db_session.execute(select(m.SecurityAuditEvent).where(
            m.SecurityAuditEvent.action == "mcp.run_outbound")).scalars().all()
        assert len(rows) == 1
        assert rows[0].details_json["outcome"] == "started"

    def test_run_outbound_dispatches_only_the_callers_strategy(
            self, world, db_session, mine, sends):
        world.theirs.strategy.status = m.StrategyStatus.VERIFIED
        db_session.commit()
        ours = _due_message(db_session, world.mine.sequence, world.mine.leads[0])
        theirs = _due_message(db_session, world.theirs.sequence, world.theirs.leads[0])

        out = data(call_tool(world.me, "run_outbound", {"strategy_id": str(mine.id)},
                             scope=WRITE))

        assert sends == [str(ours.id)] and str(theirs.id) not in sends
        assert out["messages_dispatched_now"] == 1

    def test_run_outbound_refuses_another_accounts_strategy(self, world, mine, chains):
        text = error_text(call_tool(world.me, "run_outbound",
                                    {"strategy_id": str(world.theirs.strategy.id)},
                                    scope=WRITE))
        assert "strategy not found" in text and chains == []

    def test_run_outbound_shares_the_routes_rate_limit(self, world, mine, monkeypatch):
        monkeypatch.setattr(settings, "RATE_LIMIT_LEADS_SOURCE", 1)
        data(call_tool(world.me, "run_outbound", {"strategy_id": str(mine.id)}, scope=WRITE))

        text = error_text(call_tool(world.me, "run_outbound", {"strategy_id": str(mine.id)},
                                    scope=WRITE))
        assert "rate limit exceeded" in text

    def test_the_workspace_tool_returns_the_same_result(self, world, db_session, mine, chains):
        out = data(call_tool(world.me, "run_outbound_in_workspace",
                             {"strategy_id": str(mine.id),
                              "workspace_id": str(self._workspace_id(db_session, world.me))},
                             scope=WRITE))

        assert out["sourcing"] == "started" and len(chains) == 1
        assert out["autopilot"] == "off" and out["advance_queued"] is False
        assert out["ok"] is True and out["workspace_id"]

    def test_the_workspace_tool_needs_the_write_scope(self, world, db_session, mine, chains):
        """It starts paid sourcing, enrols and dispatches: not a read."""
        from app.mcp.tools import workspace_operations
        text = error_text(call_tool(
            world.me, "run_outbound_in_workspace",
            {"strategy_id": str(mine.id),
             "workspace_id": str(self._workspace_id(db_session, world.me))}))

        assert "leadpilot:write" in text and chains == []
        assert "run_outbound_in_workspace" in workspace_operations.WRITE_TOOLS

    @staticmethod
    def _workspace_id(db_session, user):
        from app.services import workspaces

        return workspaces.personal_workspace(db_session, user).id
