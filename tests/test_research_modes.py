"""Research modes (max20 / advanced) and resume-after-deploy. Offline."""

from app.config import settings
from app.db import models as m
from app.pipeline import budget_plan, engine
from app.workers import tasks


def test_max20_caps_total_steps(monkeypatch):
    monkeypatch.setattr(settings, "research_mode", "max20")
    for flow, pipelines in ((m.FlowType.WITH_CLIENTS, 1), (m.FlowType.NO_CLIENTS, 2)):
        k = budget_plan.apply_research_mode(None, flow)
        total = len(budget_plan.planned_step_nos(k)) * pipelines
        assert total <= 20
        # every phase synthesis is still planned
        assert {9, 18, 27, 36, 45, 54, 63, 72} <= budget_plan.planned_step_nos(k)


def test_full_mode_unchanged(monkeypatch):
    monkeypatch.setattr(settings, "research_mode", "full")
    assert budget_plan.apply_research_mode(None, m.FlowType.NO_CLIENTS) is None
    assert budget_plan.apply_research_mode(4, m.FlowType.NO_CLIENTS) == 4


def test_advanced_mode_is_zero(monkeypatch):
    monkeypatch.setattr(settings, "research_mode", "advanced")
    assert budget_plan.apply_research_mode(None, m.FlowType.WITH_CLIENTS) == 0


class _AdvancedClient:
    def __init__(self, missing_phase=None):
        self.calls, self.missing_phase = 0, missing_phase

    def complete_json(self, **kw):
        self.calls += 1
        return {"phases": [{"phase": p, "synthesis": f"Phase {p} synthesis"}
                           for p in range(1, 9) if p != self.missing_phase]}


def test_advanced_runs_one_call_per_pipeline_and_resumes(db_session, product_with_strategy,
                                                       monkeypatch):
    _, strategy = product_with_strategy(m.FlowType.NO_CLIENTS)
    strategy.steps_per_phase = 0
    db_session.commit()
    client = _AdvancedClient()
    monkeypatch.setattr(engine, "get_client", lambda: client)

    assert engine.run_all_steps(db_session, strategy) == 16  # 8 syntheses x 2
    assert client.calls == 2
    # A resumed run (e.g. after a deploy) does nothing more: nothing goes back.
    assert engine.run_all_steps(db_session, strategy) == 0
    assert client.calls == 2
    engine.assemble_documents(db_session, strategy)
    assert "Phase 8 synthesis" in strategy.strategy_document


def test_advanced_fails_closed_on_missing_phase(db_session, product_with_strategy, monkeypatch):
    import pytest

    _, strategy = product_with_strategy(m.FlowType.WITH_CLIENTS)
    strategy.steps_per_phase = 0
    db_session.commit()
    monkeypatch.setattr(engine, "get_client", lambda: _AdvancedClient(missing_phase=5))
    with pytest.raises(RuntimeError):
        engine.run_all_steps(db_session, strategy)


def test_boot_resumes_interrupted_runs(db_session, product_with_strategy, monkeypatch):
    _, a = product_with_strategy(m.FlowType.WITH_CLIENTS)
    _, b = product_with_strategy(m.FlowType.WITH_CLIENTS)
    a.status, b.status = m.StrategyStatus.RESEARCHING, m.StrategyStatus.VERIFYING
    db_session.commit()
    sent = {"p": [], "v": []}
    monkeypatch.setattr(tasks, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)
    monkeypatch.setattr(tasks.run_pipeline, "delay", lambda sid: sent["p"].append(sid))
    monkeypatch.setattr(tasks.run_verification, "delay", lambda sid: sent["v"].append(sid))
    counts = tasks.resume_interrupted_runs()
    assert str(a.id) in sent["p"] and str(b.id) in sent["v"]
    assert counts["pipeline"] >= 1 and counts["verification"] >= 1
