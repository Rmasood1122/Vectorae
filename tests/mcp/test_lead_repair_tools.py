"""The two repair tools: rescore_leads and recover_leads.

Spec: docs/features/lead-recovery.md, docs/features/fpta-both-ways.md.

Both exist because the diagnosis of GAP-LV-01/02 was done THROUGH this
connector and the fixes were not reachable from it: a strategy's prospects
could be read but neither rescored nor un-dropped without the web app.

What must hold: each is destructive and needs leadpilot:write; each refuses
another account's strategy as "not found" and changes nothing; recover_leads
is DRY RUN by default and never touches a lead dropped by a decision; and
every applied call is audited with actor_channel="mcp".

Offline and deterministic (R-G6): no network, no model, no Celery.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db import models as m
from tests.mcp.conftest import call_tool, data, error_text, list_tools, mcp_token

WRITE = "leadpilot:read leadpilot:write"
TOOLS = ("rescore_leads", "recover_leads")


@pytest.fixture(autouse=True)
def _no_chain(monkeypatch):
    """recover_leads dispatches a Celery chain; record it instead."""
    from app.workers import lead_tasks

    started: list[str] = []
    monkeypatch.setattr(lead_tasks, "start_recovery_chain", started.append)
    return started


def _audit_rows(db, action):
    db.expire_all()
    return db.execute(select(m.SecurityAuditEvent)
                      .where(m.SecurityAuditEvent.action == action)).scalars().all()


def _dropped(db, strategy, *, reason, ext):
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=5,
                        stage=m.BatchStage.FINALIZED, source_provider="dataset",
                        verifier_provider="fakeverifier")
    db.add(batch)
    db.commit()
    lead = m.Lead(strategy_id=strategy.id, batch_id=batch.id, source="dataset",
                  external_id=ext, full_name="John A Smith", company="Cool Air LLC",
                  status=m.LeadStatus.DROPPED,
                  enrichment_json={"dropped_reason": reason})
    db.add(lead)
    db.commit()
    return lead


class TestTheyAreWriteTools:
    @pytest.mark.parametrize("tool", TOOLS)
    def test_the_read_scope_alone_is_refused(self, world, tool):
        text = error_text(call_tool(world.me, tool,
                                    {"strategy_id": str(world.mine.strategy.id)}))
        assert "leadpilot:write" in text

    @pytest.mark.parametrize("tool", TOOLS)
    def test_each_is_announced_as_destructive(self, world, tool):
        tools = {t.name: t for t in list_tools(world.me).tools}
        assert tool in tools
        assert tools[tool].annotations.read_only_hint is False
        assert tools[tool].annotations.destructive_hint is True

    @pytest.mark.parametrize("tool", TOOLS)
    def test_another_accounts_strategy_is_not_found(self, world, tool):
        text = error_text(call_tool(world.me, tool,
                                    {"strategy_id": str(world.theirs.strategy.id)},
                                    scope=WRITE))
        assert "not found" in text.lower()


class TestRescoreLeads:
    def test_it_scores_and_reports(self, world, db_session):
        out = data(call_tool(world.me, "rescore_leads",
                             {"strategy_id": str(world.mine.strategy.id),
                              "only_unscored": True}, scope=WRITE))

        assert out["only_unscored"] is True
        assert isinstance(out["scored"], int)
        assert "summary" in out

    def test_both_scores_land_on_the_lead(self, world, db_session):
        """The point of "score both ways": the heuristic survives alongside
        whatever the model said."""
        data(call_tool(world.me, "rescore_leads",
                       {"strategy_id": str(world.mine.strategy.id),
                        "only_unscored": False}, scope=WRITE))

        db_session.expire_all()
        scored = db_session.execute(
            select(m.Lead).where(m.Lead.strategy_id == world.mine.strategy.id,
                                 m.Lead.fpta_reasons_json.is_not(None))).scalars().all()
        assert scored, "nothing was scored"
        entry = scored[0].fpta_reasons_json["fit"]
        assert "heuristic" in entry and "model" in entry and "used" in entry
        assert entry["heuristic"]["score"] == entry["baseline"]

    def test_a_silly_size_is_refused(self, world):
        """`max_leads`, not `limit`: in an MCP tool `limit` means a PAGE size
        and must cap at 50 (tests/mcp/test_read_tools.py). This caps work."""
        assert "max_leads" in error_text(call_tool(
            world.me, "rescore_leads",
            {"strategy_id": str(world.mine.strategy.id), "max_leads": 99999},
            scope=WRITE))

    def test_it_is_audited(self, world, db_session):
        data(call_tool(world.me, "rescore_leads",
                       {"strategy_id": str(world.mine.strategy.id)}, scope=WRITE))

        rows = _audit_rows(db_session, "mcp.rescore_leads")
        assert rows and rows[0].details_json["actor_channel"] == "mcp"


class TestRecoverLeads:
    def test_a_dry_run_is_the_default_and_writes_nothing(
            self, world, db_session, _no_chain):
        lead = _dropped(db_session, world.mine.strategy,
                        reason="domain_lookup_error", ext="MR1")

        out = data(call_tool(world.me, "recover_leads",
                             {"strategy_id": str(world.mine.strategy.id)},
                             scope=WRITE))

        assert out["dry_run"] is True
        assert out["recovered"] == 1
        assert out["by_reason"] == {"domain_lookup_error": 1}
        db_session.expire_all()
        assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.DROPPED
        assert _no_chain == []
        assert "dry_run=false" in out["summary"]

    def test_applying_it_returns_the_lead_and_re_runs_the_batch(
            self, world, db_session, _no_chain):
        lead = _dropped(db_session, world.mine.strategy,
                        reason="no_person_name", ext="MR2")

        out = data(call_tool(world.me, "recover_leads",
                             {"strategy_id": str(world.mine.strategy.id),
                              "dry_run": False}, scope=WRITE))

        db_session.expire_all()
        assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.ENRICHED
        assert out["recovered"] == 1
        assert len(_no_chain) == 1

    def test_a_suppressed_lead_is_never_recovered(
            self, world, db_session, _no_chain):
        """The guarantee: a person who asked not to be mailed stays dropped."""
        lead = _dropped(db_session, world.mine.strategy,
                        reason="suppressed", ext="MR3")

        out = data(call_tool(world.me, "recover_leads",
                             {"strategy_id": str(world.mine.strategy.id),
                              "dry_run": False}, scope=WRITE))

        db_session.expire_all()
        assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.DROPPED
        assert out["recovered"] == 0
        assert out["not_recoverable"] == {"suppressed": 1}

    def test_asking_for_a_terminal_reason_is_an_error_not_a_silent_no_op(
            self, world, db_session):
        _dropped(db_session, world.mine.strategy, reason="suppressed", ext="MR4")

        text = error_text(call_tool(world.me, "recover_leads",
                                    {"strategy_id": str(world.mine.strategy.id),
                                     "reasons": "suppressed", "dry_run": False},
                                    scope=WRITE))

        assert "suppressed" in text

    def test_reasons_narrows_the_set(self, world, db_session, _no_chain):
        keep = _dropped(db_session, world.mine.strategy,
                        reason="domain_lookup_error", ext="MR5")
        other = _dropped(db_session, world.mine.strategy,
                         reason="no_email_found", ext="MR6")

        out = data(call_tool(world.me, "recover_leads",
                             {"strategy_id": str(world.mine.strategy.id),
                              "reasons": "domain_lookup_error", "dry_run": False},
                             scope=WRITE))

        db_session.expire_all()
        assert db_session.get(m.Lead, keep.id).status is m.LeadStatus.ENRICHED
        assert db_session.get(m.Lead, other.id).status is m.LeadStatus.DROPPED
        assert out["recovered"] == 1

    def test_stranded_leads_are_reported_and_their_batch_re_run(
            self, world, db_session, _no_chain):
        """GAP-LV-18: `enriched`, no email, chain dead -- not dropped, so the
        tool has to say so separately (docs/features/stranded-lead-recovery.md)."""
        from datetime import datetime, timezone

        batch = m.LeadBatch(strategy_id=world.mine.strategy.id, requested_leads=5,
                            stage=m.BatchStage.FINDING_EMAILS, source_provider="dataset",
                            verifier_provider="fakeverifier", error="CircuitOpenError")
        db_session.add(batch)
        db_session.commit()
        batch.updated_at = datetime(2026, 1, 1, tzinfo=timezone.utc)   # pinned (M-69)
        db_session.add(m.Lead(strategy_id=world.mine.strategy.id, batch_id=batch.id,
                              source="dataset", external_id="MR8", full_name="John A Smith",
                              company="Cool Air LLC", status=m.LeadStatus.ENRICHED))
        db_session.commit()
        args = {"strategy_id": str(world.mine.strategy.id)}

        dry = data(call_tool(world.me, "recover_leads", args, scope=WRITE))
        assert dry["stranded"] == 1 and "1 stranded" in dry["summary"]
        assert _no_chain == []

        out = data(call_tool(world.me, "recover_leads", {**args, "dry_run": False},
                             scope=WRITE))
        assert out["stranded"] == 1 and _no_chain == [str(batch.id)]
        assert "stranded=1" in _audit_rows(db_session, "mcp.recover_leads")[0].details_json[
            "detail"]

    def test_only_an_applied_call_is_audited(self, world, db_session, _no_chain):
        """A dry run changed nothing, so there is nothing to audit."""
        _dropped(db_session, world.mine.strategy, reason="no_domain", ext="MR7")

        data(call_tool(world.me, "recover_leads",
                       {"strategy_id": str(world.mine.strategy.id)}, scope=WRITE))
        assert not _audit_rows(db_session, "mcp.recover_leads")

        data(call_tool(world.me, "recover_leads",
                       {"strategy_id": str(world.mine.strategy.id),
                        "dry_run": False}, scope=WRITE))

        rows = _audit_rows(db_session, "mcp.recover_leads")
        assert rows and rows[0].details_json["actor_channel"] == "mcp"


class TestTheyCannotBypassTheAccountCaps:
    """The advisory reviewer's Blocker on #291: both tools call services that
    spend (model calls for rescore, provider calls for an applied recovery),
    and neither `score_leads` nor `tool_call` opens a usage scope. Without the
    REST route's two guards the connector was a way around the daily AI cap
    (M-49) and the rate limit, while the tool description claimed otherwise.
    Sign-up is open (M-1), so that was reachable without a sale."""

    @pytest.fixture()
    def capped(self, monkeypatch):
        """An account that has already spent its daily AI limit."""
        from fastapi import HTTPException

        from app.api import metering

        def _refuse(db, user_id):
            raise HTTPException(status_code=429, detail={
                "error": "daily_ai_limit_reached",
                "message": "this account has used its whole daily AI limit"})

        monkeypatch.setattr(metering, "refuse_if_daily_limit_reached", _refuse)

    def test_rescore_is_refused_when_the_daily_cap_is_spent(self, world, capped):
        text = error_text(call_tool(world.me, "rescore_leads",
                                    {"strategy_id": str(world.mine.strategy.id)},
                                    scope=WRITE))

        assert "daily AI limit" in text

    def test_an_applied_recovery_is_refused_when_the_cap_is_spent(
            self, world, db_session, capped, _no_chain):
        _dropped(db_session, world.mine.strategy, reason="no_domain", ext="MC1")

        text = error_text(call_tool(world.me, "recover_leads",
                                    {"strategy_id": str(world.mine.strategy.id),
                                     "dry_run": False}, scope=WRITE))

        assert "daily AI limit" in text
        assert _no_chain == [], "a refused recovery must dispatch nothing"

    def test_a_dry_run_is_not_capped(self, world, db_session, capped, _no_chain):
        """It spends nothing, so it stays available even at the cap -- the
        same choice the REST handler makes."""
        lead = _dropped(db_session, world.mine.strategy, reason="no_domain", ext="MC2")

        out = data(call_tool(world.me, "recover_leads",
                             {"strategy_id": str(world.mine.strategy.id)},
                             scope=WRITE))

        assert out["dry_run"] is True
        db_session.expire_all()
        assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.DROPPED
