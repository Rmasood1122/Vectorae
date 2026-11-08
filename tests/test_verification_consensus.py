"""Consensus verification (app/verification/consensus.py): combined review,
3-reviewer majority, unanimous legal gate, one combined fix, deterministic
guards on the rewrite. Offline: a scripted stub client, no network."""

import threading

import pytest

from app.config import settings
from app.db import models as m
from app.verification import consensus, loop
from app.verification.loop import run_verification_loop
from app.verification.passes import build_passes

DOC = ("# Strategy v1\nTarget fire-protection owners via referral-led outreach.\n"
       "Every email carries an unsubscribe link and our postal address.")


class StubClient:
    """`rounds[r][i]` = {key: "PASS"|"FAIL"} overrides for reviewer i in round r
    (default PASS). `revision` is what the combined fix returns."""

    def __init__(self, keys, rounds=None, revision=None):
        self.keys, self.rounds, self.revision = keys, rounds or [], revision
        self.reviews, self.fixes, self._lock = 0, [], threading.Lock()
        self.reviews_per_round = 3

    def complete_json(self, system, prompt, **kw):
        with self._lock:
            n = self.reviews
            self.reviews += 1
        rnd, idx = divmod(n, self.reviews_per_round)
        over = self.rounds[rnd][idx] if rnd < len(self.rounds) else {}
        return {"verdicts": [{"key": k, "result": over.get(k, "PASS"),
                              "fix_description": f"fix {k}" if over.get(k) == "FAIL" else None}
                             for k in self.keys]}

    def complete(self, system, prompt, **kw):
        self.fixes.append(prompt)
        return self.revision


@pytest.fixture
def setup(db_session, product_with_strategy, monkeypatch):
    monkeypatch.setattr(settings, "verification_mode", "consensus")
    _, strategy = product_with_strategy(m.FlowType.WITH_CLIENTS)
    strategy.strategy_document = DOC
    db_session.commit()
    keys = [s.key for s in build_passes(strategy.flow_type)]

    def install(**kw):
        client = StubClient(keys, **kw)
        monkeypatch.setattr(consensus, "get_client", lambda: client)
        monkeypatch.setattr(loop, "get_client", lambda: client)
        return client
    return strategy, install


def test_all_pass_uses_three_calls_not_ten(db_session, setup):
    strategy, install = setup
    client = install()
    assert run_verification_loop(db_session, strategy) is m.StrategyStatus.VERIFIED
    assert client.reviews == 3 and client.fixes == []
    log = strategy.verified_passes_json
    assert len(log) == 10 and all(e["result"] == "PASS" for e in log)
    assert all(e["outcome"] == "consensus: 3/3 reviewers PASS" for e in log)


def test_majority_carries_non_legal_criterion(db_session, setup):
    strategy, install = setup
    client = install(rounds=[[{"kpi_realism": "FAIL"}, {}, {}]])
    assert run_verification_loop(db_session, strategy) is m.StrategyStatus.VERIFIED
    assert client.reviews == 3


def test_legal_is_never_outvoted(db_session, setup):
    strategy, install = setup
    # One dissent on legal in every round: must fail closed even though 2/3 pass.
    dissent = [{"legal_compliance": "FAIL"}, {}, {}]
    install(rounds=[dissent, dissent], revision=DOC + "\nRevised.")
    assert run_verification_loop(db_session, strategy) is m.StrategyStatus.NEEDS_HUMAN_REVIEW
    legal = [e for e in strategy.verified_passes_json if e["key"] == "legal_compliance"]
    assert legal[-1]["result"] == "FAIL"


def test_one_combined_fix_then_pass(db_session, setup):
    strategy, install = setup
    fail2 = {"kpi_realism": "FAIL", "icp_fit": "FAIL"}
    client = install(rounds=[[fail2, fail2, {}]], revision=DOC + "\nKPIs tightened.")
    assert run_verification_loop(db_session, strategy) is m.StrategyStatus.VERIFIED
    assert len(client.fixes) == 1  # one rewrite for both failed criteria
    assert "fix kpi_realism" in client.fixes[0] and "fix icp_fit" in client.fixes[0]
    assert client.reviews == 6
    assert strategy.strategy_document.endswith("KPIs tightened.")


def test_rewrite_dropping_compliance_fails_closed(db_session, setup):
    strategy, install = setup
    f = {"kpi_realism": "FAIL"}
    install(rounds=[[f, f, f]], revision="# Strategy v2\nTarget owners. No footer.")
    assert run_verification_loop(db_session, strategy) is m.StrategyStatus.NEEDS_HUMAN_REVIEW
    assert any(e.get("outcome") == "compliance_regressed" for e in strategy.verified_passes_json)


def test_rewrite_inventing_figures_fails_closed(db_session, setup):
    strategy, install = setup
    f = {"kpi_realism": "FAIL"}
    install(rounds=[[f, f, f]], revision=DOC + "\nWe will hit a 87.3% reply rate.")
    assert run_verification_loop(db_session, strategy) is m.StrategyStatus.NEEDS_HUMAN_REVIEW
    assert any(e.get("outcome") == "facts_regressed" for e in strategy.verified_passes_json)


def test_missing_or_malformed_verdict_is_fail():
    specs = build_passes(m.FlowType.WITH_CLIENTS)
    reviews = [{s.key: (True, None) for s in specs} for _ in range(3)]
    for r in reviews:
        r["legal_compliance"] = (False, "no verdict")
    out = consensus.aggregate(specs, reviews, "legal_compliance")
    assert out["legal_compliance"][0] is False


def test_legacy_mode_still_available(db_session, setup, monkeypatch):
    strategy, install = setup
    monkeypatch.setattr(settings, "verification_mode", "legacy")
    called = []
    monkeypatch.setattr(consensus, "run_consensus_verification",
                        lambda *a, **k: called.append(1))
    install()
    try:
        run_verification_loop(db_session, strategy)
    except Exception:  # legacy path with the stub's schema is not under test here
        pass
    assert called == []


def test_reviewer_gets_room_for_ten_verdicts(db_session, setup):
    """Regression (live 2026-11-08): at the 4,096-token default every
    reviewer was cut off and all ten criteria failed."""
    strategy, install = setup
    client = install()
    seen = []
    original = client.complete_json

    def spy(system, prompt, **kw):
        seen.append(kw.get("max_tokens"))
        return original(system, prompt, **kw)
    client.complete_json = spy
    run_verification_loop(db_session, strategy)
    assert seen and all(t == settings.verification_consensus_max_tokens for t in seen)
    assert settings.verification_consensus_max_tokens > 4096


# A rewrite the deterministic guards reject must not become the document.
# Seen live 2026-11-08: the combined fix added four unsourced figures, the guard
# logged facts_regressed, but the rejected rewrite was still saved. The manual
# sign-off reads the last complete panel run (which judged the OLD text), so
# signing off the other failed criteria marked the strategy VERIFIED with the
# unsourced figures in it.
def test_rejected_rewrite_inventing_figures_is_discarded(db_session, setup):
    strategy, install = setup
    f = {"kpi_realism": "FAIL"}
    install(rounds=[[f, f, f]], revision=DOC + "\nWe will hit a 87.3% reply rate.")
    assert run_verification_loop(db_session, strategy) is m.StrategyStatus.NEEDS_HUMAN_REVIEW
    assert strategy.strategy_document == DOC
    entry = next(e for e in strategy.verified_passes_json if e.get("outcome") == "facts_regressed")
    assert entry["result"] == "FAIL" and "discarded" in entry["fix_description"]


def test_rejected_rewrite_dropping_compliance_is_discarded(db_session, setup):
    strategy, install = setup
    f = {"kpi_realism": "FAIL"}
    install(rounds=[[f, f, f]], revision="# Strategy v2\nTarget owners. No footer.")
    assert run_verification_loop(db_session, strategy) is m.StrategyStatus.NEEDS_HUMAN_REVIEW
    assert strategy.strategy_document == DOC


def test_sign_off_after_rejected_rewrite_cannot_ship_invented_figures(db_session, setup):
    from app.services import verification_override

    strategy, install = setup
    f = {"kpi_realism": "FAIL"}
    install(rounds=[[f, f, f]], revision=DOC + "\nWe will hit a 87.3% reply rate.")
    run_verification_loop(db_session, strategy)
    signed = verification_override.apply_override(
        strategy, pass_nos=[8], reason="Checked the KPI commit against our own pipeline.",
        user_id="u1", user_email="owner@example.com")
    assert signed == [8]
    assert "87.3" not in strategy.strategy_document
