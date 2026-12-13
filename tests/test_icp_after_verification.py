"""The ICP was extracted from research no fact-check had touched, before the
verification task was even enqueued.

Two separate facts, both read from the code:

* Verification rewrites ONLY `strategy.strategy_document`
  (`app/verification/consensus.py`). The `research_steps` rows it was derived
  from are never corrected.
* `extract_icp_criteria` read those raw rows, and the call sat in the tail of
  `run_pipeline`, which enqueued `run_verification` only afterwards.

So the criteria that decide WHO GETS EMAILED came from uncorrected text. This
is the cheap half of the fix: re-derive after verification, from the verified
document. Verifying the research steps themselves is the other, costlier half
and is not done here (R-C1).
"""

from __future__ import annotations

import inspect

import pytest

from app.db import models as m
from app.services import icp_extraction
from app.workers import tasks as worker_tasks


@pytest.fixture()
def strategy(db_session, test_user):
    product = m.Product(user_id=test_user.id, name="P", description="d",
                        type=m.ProductType.SKILL)
    db_session.add(product)
    db_session.flush()
    row = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                     budget_micros=15_000_000)
    db_session.add(row)
    db_session.flush()
    for step_no, phase in ((18, 2), (27, 3)):
        db_session.add(m.ResearchStep(
            strategy_id=row.id, pipeline=m.PipelineKind.STRATEGY, phase=phase,
            step_no=step_no, step_id=f"S{step_no}", name=f"Synthesis {phase}",
            output=f"RAW-PHASE-{phase}: plumbing contractors in Dallas",
            model="fake-claude"))
    db_session.commit()
    return row


class TestWhichTextTheIcpComesFrom:
    def test_a_verified_strategy_uses_its_verified_document(self, db_session, strategy):
        strategy.strategy_document = "# Client Acquisition Strategy\n\nVERIFIED-TEXT"
        strategy.status = m.StrategyStatus.VERIFIED
        db_session.commit()

        text, source = icp_extraction._research_text(db_session, strategy)
        assert source == icp_extraction.SOURCE_VERIFIED_DOCUMENT
        assert "VERIFIED-TEXT" in text
        # The whole point: the uncorrected rows are not what the model sees.
        assert "RAW-PHASE-2" not in text

    def test_an_unverified_strategy_is_unchanged(self, db_session, strategy):
        """Nothing about a strategy that has not passed verification changes --
        it still reads the raw phase 2/3 rows, exactly as before."""
        strategy.strategy_document = "# Client Acquisition Strategy\n\nDRAFT"
        strategy.status = m.StrategyStatus.VERIFYING
        db_session.commit()

        text, source = icp_extraction._research_text(db_session, strategy)
        assert source == icp_extraction.SOURCE_RAW_RESEARCH
        assert "RAW-PHASE-2" in text and "RAW-PHASE-3" in text

    def test_needs_human_review_does_not_count_as_verified(self, db_session, strategy):
        """A document that failed the factual pass is NOT a verified document;
        `consensus` leaves it unchanged and sets this status."""
        strategy.strategy_document = "# Client Acquisition Strategy\n\nREJECTED"
        strategy.status = m.StrategyStatus.NEEDS_HUMAN_REVIEW
        db_session.commit()

        _, source = icp_extraction._research_text(db_session, strategy)
        assert source == icp_extraction.SOURCE_RAW_RESEARCH

    def test_verified_with_no_document_falls_back(self, db_session, strategy):
        """Verified but nothing assembled (an empty or whitespace document) must
        not feed the model an empty brief."""
        strategy.strategy_document = "   \n  "
        strategy.status = m.StrategyStatus.VERIFIED
        db_session.commit()

        text, source = icp_extraction._research_text(db_session, strategy)
        assert source == icp_extraction.SOURCE_RAW_RESEARCH
        assert "RAW-PHASE-2" in text

    def test_an_override_still_wins_over_everything(self, db_session, strategy):
        """GAP-LV-25: criteria a person set by hand are used as set, with no
        model call at all -- this change must not reach past them."""
        strategy.strategy_document = "# Doc\n\nVERIFIED-TEXT"
        strategy.status = m.StrategyStatus.VERIFIED
        strategy.pattern_inputs_json = {"icp_override": {
            "industries": ["HVAC"], "titles": [], "locations": [],
            "company_size_ranges": [], "keywords": []}}
        db_session.commit()

        assert icp_extraction.extract_icp_criteria(
            db_session, strategy)["industries"] == ["HVAC"]


class TestWhenItRuns:
    def test_the_pipeline_no_longer_binds_the_icp(self):
        """It ran in the tail of `run_pipeline`, which enqueued
        `run_verification` only afterwards."""
        src = inspect.getsource(worker_tasks.run_pipeline)
        assert "extract_icp_criteria" not in src
        assert "ensure_pattern_key" not in src

    def test_verification_binds_it(self):
        src = inspect.getsource(worker_tasks.run_verification)
        assert "_bind_icp_and_send_time" in src

    def test_it_is_bound_before_autopilot_is_advanced(self):
        """`advance` sources leads, and sourcing needs the ICP. If these two
        ever swap, Autopilot would search with whatever was bound last run."""
        src = inspect.getsource(worker_tasks.run_verification)
        assert src.index("_bind_icp_and_send_time") < src.index("enqueue_advance")

    def test_the_send_time_plan_is_bound_after_the_icp(self):
        """It reads the ICP, so the order inside the helper matters too."""
        src = inspect.getsource(worker_tasks._bind_icp_and_send_time)
        assert src.index("ensure_pattern_key") < src.index("ensure_plan")

    def test_a_failure_never_fails_the_verification(self, db_session, strategy,
                                                    monkeypatch):
        """Best effort, as it was in run_pipeline: a strategy that verified
        cleanly must not be failed by the bucket binding."""
        def _boom(*a, **k):
            raise RuntimeError("model refused")

        monkeypatch.setattr("app.services.icp_extraction.extract_icp_criteria", _boom)
        monkeypatch.setattr("app.services.send_time.plan_wanted",
                            lambda *a, **k: False)
        worker_tasks._bind_icp_and_send_time(db_session, strategy, str(strategy.id))


def test_verification_still_rewrites_only_the_document():
    """The premise this whole change rests on. If verification ever corrects
    the `research_steps` rows as well, this test fails and preferring the
    document stops being necessary -- it is the premise, not a bug report."""
    from app.verification import consensus

    src = inspect.getsource(consensus)
    assert "strategy.strategy_document = revised" in src
    assert "ResearchStep.output =" not in src
