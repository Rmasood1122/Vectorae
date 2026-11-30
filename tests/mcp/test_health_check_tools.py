"""The two pipeline-health connector tools (PR3 of 4,
docs/features/pipeline-health-checks.md): get_pipeline_health_report and
apply_pipeline_health_fix.

Both are thin wrappers over the exact services the REST routes call
(CONN-SERVICES): get_pipeline_health_report -> doctor.examine_account (the
same call GET /doctor makes), apply_pipeline_health_fix ->
doctor_fixes.apply_fix (the same call POST /doctor/fix/{finding_code}
makes). Rate limiting and the daily AI cap live inside apply_fix itself
(doctor_fixes' own module docstring), so this connector tool inherits them
by construction rather than re-implementing them.

What must hold: get_pipeline_health_report is read-only and returns real
finding data, never an empty/mocked shape; apply_pipeline_health_fix is
destructive, needs leadpilot:write, defaults to dry_run=true (writes
nothing), refuses a report-only code, an unknown code and a missing
strategy_id each with their own distinct message, refuses another tenant's
strategy_id as "not found", and audits BOTH a successful apply and a
refusal with actor_channel="mcp" (M-91: a write tool's success path, not
only its refusal path, must be exercised and its audit row's content
checked, not just that audit() didn't raise).

Offline and deterministic (R-G6): SQLite, fakeredis, injected chains.
"""

from __future__ import annotations

import fakeredis
import pytest
from sqlalchemy import select

from app.db import models as m
from tests.mcp.conftest import call_tool, data, error_text, list_tools

WRITE = "leadpilot:read leadpilot:write"


# ---------------------------------------------------------------------------
# Fixtures (same shapes as tests/test_doctor_fixes.py, reused through the
# connector instead of the REST route)
# ---------------------------------------------------------------------------


@pytest.fixture()
def no_redis(monkeypatch):
    """An empty fake Redis for the circuit-breaker read inside
    doctor.examine_account (same fixture shape as tests/test_doctor.py)."""
    from app.integrations import plumbing

    fake = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(plumbing, "_redis", fake)
    return fake


@pytest.fixture(autouse=True)
def _no_recovery_chain(monkeypatch):
    from app.workers import lead_tasks

    started: list[str] = []
    monkeypatch.setattr(lead_tasks, "start_recovery_chain", started.append)
    return started


def _other_user(db):
    user = m.User(email="other-health-check@leadpilot.dev", email_verified=True)
    db.add(user)
    db.commit()
    return user


def _strategy(db, user, *, status=m.StrategyStatus.VERIFIED):
    product = m.Product(user=user, name="Fire ITM audits", description="d",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                          status=status)
    db.add(strategy)
    db.commit()
    return strategy


def _batch(db, strategy):
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=10,
                        stage=m.BatchStage.FINALIZED, source_provider="dataset",
                        verifier_provider="fakeverifier")
    db.add(batch)
    db.commit()
    return batch


def _dropped(db, strategy, batch, *, reason, ext):
    lead = m.Lead(strategy_id=strategy.id, batch_id=batch.id, source="dataset",
                  external_id=ext, full_name="John A Smith", company="Cool Air LLC",
                  status=m.LeadStatus.DROPPED, enrichment_json={"dropped_reason": reason})
    db.add(lead)
    db.commit()
    return lead


def _audit_rows(db, action):
    db.expire_all()
    return db.execute(select(m.SecurityAuditEvent)
                      .where(m.SecurityAuditEvent.action == action)).scalars().all()


# ---------------------------------------------------------------------------
# get_pipeline_health_report (read tool)
# ---------------------------------------------------------------------------


class TestGetPipelineHealthReport:
    def test_it_is_announced_read_only(self, db_session, test_user, mcp_sessions):
        tools = {t.name: t for t in list_tools(test_user).tools}
        assert "get_pipeline_health_report" in tools
        tool = tools["get_pipeline_health_report"]
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False

    def test_it_returns_a_real_finding_not_an_empty_shape(
            self, db_session, test_user, mcp_sessions, no_redis):
        strategy = _strategy(db_session, test_user)
        batch = _batch(db_session, strategy)
        _dropped(db_session, strategy, batch, reason="domain_lookup_error", ext="H1")

        out = data(call_tool(test_user, "get_pipeline_health_report"))

        assert "status" in out and "summary" in out and "findings" in out
        codes = {f["code"] for f in out["findings"]}
        assert "leads_recoverable" in codes
        finding = next(f for f in out["findings"] if f["code"] == "leads_recoverable")
        assert finding["count"] == 1
        assert finding["strategy_id"] == str(strategy.id)
        assert "autofix_enabled" in out and "actions" in out and "checks_failed" in out

    def test_an_account_with_nothing_wrong_reports_healthy(
            self, db_session, test_user, mcp_sessions, no_redis):
        out = data(call_tool(test_user, "get_pipeline_health_report"))

        assert out["status"] == "healthy"
        assert out["findings"] == []

    def test_another_accounts_findings_are_never_shown(
            self, db_session, test_user, mcp_sessions, no_redis):
        other = _other_user(db_session)
        other_strategy = _strategy(db_session, other)
        other_batch = _batch(db_session, other_strategy)
        _dropped(db_session, other_strategy, other_batch, reason="domain_lookup_error",
                 ext="H2")

        out = data(call_tool(test_user, "get_pipeline_health_report"))

        assert out["findings"] == []


# ---------------------------------------------------------------------------
# apply_pipeline_health_fix (write tool)
# ---------------------------------------------------------------------------


class TestItIsAWriteTool:
    def test_the_read_scope_alone_is_refused(self, db_session, test_user, mcp_sessions):
        strategy = _strategy(db_session, test_user)
        text = error_text(call_tool(test_user, "apply_pipeline_health_fix",
                                    {"finding_code": "leads_recoverable",
                                     "strategy_id": str(strategy.id)}))
        assert "leadpilot:write" in text

    def test_it_is_announced_as_destructive(self, db_session, test_user, mcp_sessions):
        tools = {t.name: t for t in list_tools(test_user).tools}
        tool = tools["apply_pipeline_health_fix"]
        assert tool.annotations.read_only_hint is False
        assert tool.annotations.destructive_hint is True


class TestApplyingTheFix:
    def test_dry_run_is_the_default_and_writes_nothing(
            self, db_session, test_user, mcp_sessions, _no_recovery_chain):
        strategy = _strategy(db_session, test_user)
        batch = _batch(db_session, strategy)
        lead = _dropped(db_session, strategy, batch, reason="domain_lookup_error", ext="H3")

        out = data(call_tool(test_user, "apply_pipeline_health_fix",
                             {"finding_code": "leads_recoverable",
                              "strategy_id": str(strategy.id)}, scope=WRITE))

        assert out["dry_run"] is True and out["applied"] is False
        assert out["recovered"] == 1
        db_session.refresh(lead)
        assert lead.status is m.LeadStatus.DROPPED, "a dry run moved the lead"
        assert _no_recovery_chain == []

    def test_applying_it_recovers_the_lead_for_real(
            self, db_session, test_user, mcp_sessions, _no_recovery_chain):
        strategy = _strategy(db_session, test_user)
        batch = _batch(db_session, strategy)
        lead = _dropped(db_session, strategy, batch, reason="no_person_name", ext="H4")

        out = data(call_tool(test_user, "apply_pipeline_health_fix",
                             {"finding_code": "leads_recoverable",
                              "strategy_id": str(strategy.id), "dry_run": False},
                             scope=WRITE))

        assert out["applied"] is True and out["dry_run"] is False
        assert out["recovered"] == 1
        db_session.refresh(lead)
        assert lead.status is m.LeadStatus.ENRICHED
        assert _no_recovery_chain == [str(batch.id)]

    def test_leads_stranded_shares_the_same_fix(
            self, db_session, test_user, mcp_sessions, _no_recovery_chain):
        from datetime import datetime, timedelta, timezone

        strategy = _strategy(db_session, test_user)
        batch = _batch(db_session, strategy)
        batch.updated_at = datetime.now(timezone.utc) - timedelta(days=1)
        stranded = m.Lead(strategy_id=strategy.id, batch_id=batch.id, source="dataset",
                          external_id="H5", full_name="Pat Stranded", company="Co",
                          status=m.LeadStatus.ENRICHED, email=None)
        db_session.add(stranded)
        db_session.commit()

        out = data(call_tool(test_user, "apply_pipeline_health_fix",
                             {"finding_code": "leads_stranded",
                              "strategy_id": str(strategy.id)}, scope=WRITE))

        assert out["stranded"] == 1
        assert out["dry_run"] is True


class TestRefusals:
    def test_an_unknown_finding_code_is_refused_distinctly(
            self, db_session, test_user, mcp_sessions):
        text = error_text(call_tool(test_user, "apply_pipeline_health_fix",
                                    {"finding_code": "totally_bogus_code"}, scope=WRITE))
        assert "is not a Doctor finding code" in text

    def test_a_report_only_finding_is_refused_distinctly(
            self, db_session, test_user, mcp_sessions):
        text = error_text(call_tool(test_user, "apply_pipeline_health_fix",
                                    {"finding_code": "sequences_overlap"}, scope=WRITE))
        assert "no safe automatic fix" in text

    def test_a_fixable_code_without_a_strategy_id_is_refused_distinctly(
            self, db_session, test_user, mcp_sessions):
        text = error_text(call_tool(test_user, "apply_pipeline_health_fix",
                                    {"finding_code": "leads_recoverable"}, scope=WRITE))
        assert "needs a strategy_id" in text

    def test_another_tenants_strategy_is_not_found(
            self, db_session, test_user, mcp_sessions):
        other = _other_user(db_session)
        other_strategy = _strategy(db_session, other)

        text = error_text(call_tool(test_user, "apply_pipeline_health_fix",
                                    {"finding_code": "leads_recoverable",
                                     "strategy_id": str(other_strategy.id)}, scope=WRITE))
        assert "not found" in text.lower()

    def test_another_tenants_strategy_is_not_found_for_an_unknown_code_too(
            self, db_session, test_user, mcp_sessions):
        """Tenant isolation is checked before the finding code is classified
        at all (R-C4, mirrors tests/test_doctor_fixes.py::TestTenantIsolation):
        a probe pairing another tenant's strategy with a nonsense code must
        learn nothing about which codes exist."""
        other = _other_user(db_session)
        other_strategy = _strategy(db_session, other)

        text = error_text(call_tool(test_user, "apply_pipeline_health_fix",
                                    {"finding_code": "totally_bogus_code",
                                     "strategy_id": str(other_strategy.id)}, scope=WRITE))
        assert "not found" in text.lower()
        assert "is not a Doctor finding code" not in text


# ---------------------------------------------------------------------------
# Audit content (M-91): a success path AND a refusal, both checked for real
# row content, not just "audit() did not raise".
# ---------------------------------------------------------------------------


class TestAudit:
    def test_a_successful_apply_is_audited_with_its_detail(
            self, db_session, test_user, mcp_sessions, _no_recovery_chain):
        strategy = _strategy(db_session, test_user)
        batch = _batch(db_session, strategy)
        _dropped(db_session, strategy, batch, reason="domain_lookup_error", ext="H6")

        data(call_tool(test_user, "apply_pipeline_health_fix",
                       {"finding_code": "leads_recoverable",
                        "strategy_id": str(strategy.id), "dry_run": False}, scope=WRITE))

        rows = _audit_rows(db_session, "mcp.apply_pipeline_health_fix")
        assert len(rows) == 1
        row = rows[0]
        assert row.details_json["actor_channel"] == "mcp"
        assert row.details_json["outcome"] == "applied"
        assert "finding_code=leads_recoverable" in row.details_json["detail"]
        assert str(strategy.id) in row.details_json["detail"]

    def test_a_dry_run_is_also_audited_as_previewed(
            self, db_session, test_user, mcp_sessions, _no_recovery_chain):
        strategy = _strategy(db_session, test_user)
        batch = _batch(db_session, strategy)
        _dropped(db_session, strategy, batch, reason="domain_lookup_error", ext="H7")

        data(call_tool(test_user, "apply_pipeline_health_fix",
                       {"finding_code": "leads_recoverable",
                        "strategy_id": str(strategy.id)}, scope=WRITE))

        rows = _audit_rows(db_session, "mcp.apply_pipeline_health_fix")
        assert len(rows) == 1
        assert rows[0].details_json["outcome"] == "previewed"

    def test_a_refusal_is_audited_too(self, db_session, test_user, mcp_sessions):
        error_text(call_tool(test_user, "apply_pipeline_health_fix",
                             {"finding_code": "totally_bogus_code"}, scope=WRITE))

        rows = _audit_rows(db_session, "mcp.apply_pipeline_health_fix")
        assert len(rows) == 1
        row = rows[0]
        assert row.details_json["actor_channel"] == "mcp"
        assert row.details_json["outcome"] == "refused_404"
        assert "is not a Doctor finding code" in row.details_json["detail"]


# ---------------------------------------------------------------------------
# M-59 / M-89's checklist: the write tool must actually be scope-challenged.
# ---------------------------------------------------------------------------


def test_the_scope_challenge_covers_this_module():
    """server.py builds the scope challenge from a hand-written union of each
    module's WRITE_TOOLS (M-89/GAP-OUT-08: a module missing from that union
    gives its write tool a read-scoped token). Assert the module declares the
    tool AND that the union actually names the module."""
    import inspect

    from app.mcp import server as mcp_server
    from app.mcp.tools import health_check

    assert health_check.WRITE_TOOLS == frozenset({"apply_pipeline_health_fix"})

    source = inspect.getsource(mcp_server.running.__wrapped__)
    union = source.split("all_write_tools")[1].split(")")[0]
    assert "health_check.WRITE_TOOLS" in union, (
        "health_check.WRITE_TOOLS is missing from server.py's all_write_tools union")
