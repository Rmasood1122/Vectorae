"""Single-step verification (app/verification/single_step.py): one call per
round judges all criteria and returns the corrected document; rounds repeat
until all pass. Offline: scripted stub client."""

import json

import pytest

from app.config import settings
from app.db import models as m
from app.services.anthropic_client import TruncatedResponseError
from app.verification import loop, single_step
from app.verification.loop import run_verification_loop
from app.verification.passes import build_passes

DOC = ("# Strategy v1\nTarget fire-protection owners via referral-led outreach.\n"
       "Every email carries an unsubscribe link and our postal address.")


def answer(keys, fails=(), document=None):
    verdicts = [{"key": k, "result": "FAIL" if k in fails else "PASS",
                 "fix_description": f"fix {k}" if k in fails else None} for k in keys]
    body = document if document is not None else "NONE"
    return json.dumps({"verdicts": verdicts}) + f"\n{single_step.DOC_MARKER}\n{body}"


class Stub:
    def __init__(self, replies):
        self.replies, self.prompts = list(replies), []

    def complete(self, system, prompt, **kw):
        self.prompts.append(prompt)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def setup(db_session, product_with_strategy, monkeypatch):
    monkeypatch.setattr(settings, "verification_mode", "single")
    _, strategy = product_with_strategy(m.FlowType.WITH_CLIENTS)
    strategy.strategy_document = DOC
    db_session.commit()
    keys = [s.key for s in build_passes(strategy.flow_type)]

    def install(*replies):
        stub = Stub(replies)
        monkeypatch.setattr(single_step, "get_client", lambda: stub)
        return stub
    return strategy, keys, install


def test_all_pass_in_one_call(db_session, setup):
    strategy, keys, install = setup
    stub = install(answer(keys))
    assert run_verification_loop(db_session, strategy) is m.StrategyStatus.VERIFIED
    assert len(stub.prompts) == 1
    assert len(strategy.verified_passes_json) == 10


def test_fail_is_auto_corrected_then_confirmed(db_session, setup):
    strategy, keys, install = setup
    fixed = DOC + "\nKPIs are labelled as assumptions."
    stub = install(answer(keys, fails={"kpi_realism", "icp_fit"}, document=fixed),
                   answer(keys))
    assert run_verification_loop(db_session, strategy) is m.StrategyStatus.VERIFIED
    assert len(stub.prompts) == 2  # one correct, one confirm
    assert strategy.strategy_document == fixed


def test_legal_fail_never_passes_without_explicit_pass(db_session, setup):
    strategy, keys, install = setup
    fixed = DOC + "\nWhatsApp only via approved templates to opted-in numbers."
    install(answer(keys, fails={"legal_compliance"}, document=fixed),
            answer(keys, fails={"legal_compliance"}, document=fixed),
            answer(keys, fails={"legal_compliance"}))
    assert run_verification_loop(db_session, strategy) is m.StrategyStatus.NEEDS_HUMAN_REVIEW


def test_correction_dropping_compliance_is_rejected_and_retried(db_session, setup):
    strategy, keys, install = setup
    bad = "# Strategy v2\nNo footer at all."
    good = DOC + "\nCadence tightened."
    stub = install(answer(keys, fails={"kpi_realism"}, document=bad),
                   answer(keys, fails={"kpi_realism"}, document=good),
                   answer(keys))
    assert run_verification_loop(db_session, strategy) is m.StrategyStatus.VERIFIED
    assert strategy.strategy_document == good
    assert "removed compliance elements" in stub.prompts[1]


def test_correction_inventing_figures_is_rejected(db_session, setup):
    strategy, keys, install = setup
    install(answer(keys, fails={"kpi_realism"}, document=DOC + "\nA 87.3% reply rate."),
            answer(keys, fails={"kpi_realism"}, document=DOC + "\nAgain 87.3% reply rate."),
            answer(keys, fails={"kpi_realism"}))
    assert run_verification_loop(db_session, strategy) is m.StrategyStatus.NEEDS_HUMAN_REVIEW
    assert strategy.strategy_document == DOC  # never applied
    assert any(e.get("outcome") == "correction_rejected" for e in strategy.verified_passes_json)


def test_unparseable_answer_fails_closed(db_session, setup):
    strategy, keys, install = setup
    install("garbage", "garbage", "garbage")
    assert run_verification_loop(db_session, strategy) is m.StrategyStatus.NEEDS_HUMAN_REVIEW


def test_truncated_correction_is_never_saved(db_session, setup):
    strategy, keys, install = setup
    cut = TruncatedResponseError.__new__(TruncatedResponseError)
    cut.limit = 10 ** 9  # retry ceiling cannot exceed it -> no retry
    install(cut)
    assert run_verification_loop(db_session, strategy) is m.StrategyStatus.NEEDS_HUMAN_REVIEW
    assert strategy.strategy_document == DOC


def test_parse_answer_handles_missing_marker():
    specs = build_passes(m.FlowType.WITH_CLIENTS)
    verdicts, doc = single_step.parse_answer('{"verdicts": []}', specs)
    assert doc is None and all(not ok for ok, _ in verdicts.values())


def test_first_call_has_room_for_a_full_document(db_session, setup):
    """Regression (live 2026-11-08): at 18,432 every round was cut off and
    paid for a second call. The first call must use the larger ceiling."""
    strategy, keys, install = setup
    stub = install(answer(keys))
    seen = []
    original = stub.complete

    def spy(system, prompt, **kw):
        seen.append(kw.get("max_tokens"))
        return original(system, prompt, **kw)
    stub.complete = spy
    run_verification_loop(db_session, strategy)
    assert seen == [settings.verification_single_max_tokens]
    assert settings.verification_single_max_tokens >= 40_000
