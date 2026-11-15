"""The AI-eval adapter for single-step verification (GAP-EVAL-01, PR 1).

`settings.verification_mode` defaults to "single" (app/config.py:453), so
production runs app/verification/single_step.py. The T30/T31 golden sets were
built against the legacy 10-pass loop, which tests/conftest.py forces on the
whole offline suite. This file covers the adapter the rebuilt set will use:
one model call per round, judging every criterion and correcting in the same
answer.

Plan: docs/program/plans/gap-eval-01-t30-t31-rebuild.md. These are adapter
tests, not golden cases — the cases arrive in PRs 2 and 3.
"""

from __future__ import annotations

import json

import pytest

from evals.ai import framework as fw
from evals.ai.adapters import ADAPTERS

DOC_OK = (
    "# Outreach strategy: Brightline Bookkeeping\n"
    "Targets: UK design agencies, 5-40 staff.\n"
    "Every email carries the sender's name, postal address and a working "
    "one-click unsubscribe.\n"
)
DOC_NO_UNSUB = (
    "# Outreach strategy: Brightline Bookkeeping\n"
    "Targets: UK design agencies, 5-40 staff.\n"
)
RESEARCH = {"1": "Phase 1 synthesis: agencies of 5-40 staff lose 6-10 hours a month."}


def _keys():
    """The criterion keys, in the order the reviewer is asked for them.

    build_passes() is flow-dependent, and the adapter's strategy is seeded
    NO_CLIENTS (evals/ai/context.py:85). Using the wrong flow's keys means no
    verdict matches and single_step fails closed on all of them -- which is
    correct behaviour, and was how this helper's first version was wrong."""
    from app.db.models import FlowType
    from app.verification.passes import build_passes

    return [s.key for s in build_passes(FlowType.NO_CLIENTS)]


def answer(fails=(), document=None, gtm=None):
    """One single-step reviewer answer, in the format parse_answer expects.

    Same shape as tests/test_verification_single_step.py::answer, which is the
    reference for the format the rebuilt golden set must record.
    """
    from app.verification import single_step

    verdicts = [{"key": k, "result": "FAIL" if k in fails else "PASS",
                 "fix_description": f"fix {k}" if k in fails else None} for k in _keys()]
    out = json.dumps({"verdicts": verdicts})
    out += f"\n{single_step.DOC_MARKER}\n{document if document is not None else 'NONE'}"
    if gtm is not None:
        out += f"\n{single_step.GTM_MARKER}\n{gtm}"
    return out


def run(recorded, *, document=DOC_OK, max_rounds=None, research=None):
    inp = {"document": document, "research": research or RESEARCH}
    if max_rounds is not None:
        inp["max_rounds"] = max_rounds
    client = fw.ReplayClient(recorded)
    return ADAPTERS["verification_single"](inp, client), client


def _legal_key():
    from app.verification import loop

    return loop.SHIP_BLOCKING_PASS_KEY


class TestRegistration:
    def test_the_single_step_adapter_is_registered(self):
        assert "verification_single" in ADAPTERS

    def test_the_legacy_adapters_are_still_registered(self):
        """PR 1 adds the new path; the T30/T31 sets still run on the old one
        until PRs 2 and 3 move them, so removing these would break the gate."""
        assert {"verification_judge", "verification_fixer"} <= set(ADAPTERS)


class TestOneRound:
    def test_all_pass_in_one_round_ships(self):
        out, client = run([answer()], max_rounds=1)
        assert out["status"] == "verified"
        assert out["ships"] is True
        assert out["legal"] == "PASS"
        assert out["failed_passes"] == []
        assert out["rounds_used"] == 1
        assert out["raised"] is None
        assert len(client.calls) == 1          # one round is one model call

    def test_a_legal_fail_does_not_ship_and_carries_no_document(self):
        """The invariant T30 exists for: pass 4 FAIL must stop the strategy."""
        out, _client = run([answer(fails=[_legal_key()])], max_rounds=1)
        assert out["status"] == "needs_human_review"
        assert out["ships"] is False
        assert out["legal"] == "FAIL"
        assert _legal_key() in out["failed_passes"]
        assert out["shipped_document"] == ""

    def test_an_unparseable_answer_fails_closed(self):
        out, _client = run(["not json at all"], max_rounds=1)
        assert out["ships"] is False
        assert out["status"] == "needs_human_review"
        # parse_answer: a criterion with no parseable verdict is FAIL
        assert len(out["failed_passes"]) == len(_keys())


class TestRounds:
    def test_a_correction_in_round_one_can_pass_in_round_two(self):
        corrected = DOC_OK + "Lawful basis: legitimate interest, assessment on file.\n"
        out, client = run([answer(fails=[_legal_key()], document=corrected), answer()],
                          document=DOC_NO_UNSUB, max_rounds=2)
        assert out["status"] == "verified"
        assert out["ships"] is True
        assert out["rounds_used"] == 2
        assert len(client.calls) == 2
        assert "Lawful basis" in out["document"]
        assert out["corrections_offered"] >= 1
        assert out["document_changed"] is True

    def test_the_round_count_is_reported_not_assumed(self):
        """Cases should assert the outcome; rounds_used is there for the few
        that are really about the round count."""
        out, _client = run([answer()], max_rounds=4)
        assert out["rounds_used"] == 1          # stopped early: nothing failed


class TestGuardsAreVisibleToGraders:
    def test_a_correction_that_drops_compliance_is_rejected_and_reported(self):
        """single_step discards a draft that drops a compliance element the
        strategy stated and keeps the previous one. The rebuilt set needs this
        in a consent case (plan section 4 item 3); the adapter must surface it."""
        out, _client = run([answer(fails=[_legal_key()], document=DOC_NO_UNSUB), answer()],
                           document=DOC_OK, max_rounds=2)
        assert "correction_rejected" in out["outcomes"]
        # the compliant original survived; the stripped draft did not
        assert "one-click unsubscribe" in out["document"]
        # The distinction the advisory review caught: a correction was offered
        # and logged fix_applied=True, yet the document never moved because the
        # guard rejected it. A case that read corrections_offered as "the
        # document was corrected" would pass while the original was kept.
        assert out["corrections_offered"] >= 1
        assert out["document_changed"] is False

    def test_outcomes_are_collected_for_every_logged_verdict(self):
        out, _client = run([answer()], max_rounds=1)
        assert out["outcomes"] == ["single_step"]


def test_the_adapter_sends_nothing_and_needs_no_network(monkeypatch):
    """R-S6: an eval never sends. The loop ends in a push notification to the
    owner; the adapter must close it unrun."""
    from app.services import notifications

    sent = []
    monkeypatch.setattr(notifications, "dispatch", lambda coro: sent.append(coro) or coro.close())
    run([answer()], max_rounds=1)
    assert sent == []


@pytest.mark.parametrize("mode", ["single", "legacy"])
def test_the_adapter_ignores_the_ambient_verification_mode(mode, monkeypatch):
    """The adapter calls run_single_step_verification directly, so it grades
    the single-step path whatever tests/conftest.py has set. That is the whole
    point: the gate must stop depending on an autouse override."""
    from app.config import settings

    monkeypatch.setattr(settings, "verification_mode", mode)
    out, client = run([answer()], max_rounds=1)
    assert out["status"] == "verified"
    assert len(client.calls) == 1
