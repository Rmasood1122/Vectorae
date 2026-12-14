"""Run Pipeline v2, the lead-chain half, with each switch ON.

What is pinned here (specs: docs/features/run-pipeline-v2-website-stage.md,
-website-problems.md, -pain-freshness.md, -scoring-gate.md, -gate-verifier.md,
-lead-target.md):

  * the website stage cannot fail its batch, on its last retry included, and
    a run of it either stores something or stops (review findings A and B);
  * website problems are checked per lead after its record is committed;
  * pain freshness is RECORDED and acts on nothing (no-evidence = advance);
  * a lead that fails the scoring gate is dropped with its own reason, only
    from a settled status, and the pass count lands in the batch summary;
  * the gate verifier's answer, when it ran, is the final one;
  * the 3x lead target replaces the batch size only for a targeted strategy.

The other half -- every switch at its default changes nothing -- is
tests/test_run_pipeline_v2_off_is_unchanged.py.
Offline: canned pages, pinned clocks (M-69), synthetic data (R-S5).
"""

from __future__ import annotations

import copy
import datetime as dt
import uuid
from types import SimpleNamespace

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import select

from app.db import models as m
from app.db.models import LeadStatus
from app.services import gate_verifier as gv
from app.services import lead_evidence as le
from app.services import (
    lead_recovery,
    lead_target,
    lead_target_multiplier,
    lead_website,
    pain_freshness,
    pipeline_run,
    system_settings,
    website_problems,
)
from app.services import scoring_gate as sg
from app.workers import lead_tasks
from tests.test_website_stage import (  # noqa: F401  (fixtures used by name)
    NOW,
    _batch,
    _leads,
    _records,
    _run,
    _switch_on,
    _Task,
    pinned,
    stage_session,
    web,
)

STAMP = NOW.isoformat()


class _LastRetry(_Task):
    """The task on the attempt after which Celery schedules nothing."""

    class request:
        retries = 3


def _on(db, *keys) -> None:
    for key in keys:
        system_settings.set(db, key, True)
    db.commit()


def _fresh(db, lead) -> m.Lead:
    db.expire_all()
    return db.get(m.Lead, lead.id)


# --------------------------------------------------------------------------
# Review finding A: the website stage cannot fail its batch
# --------------------------------------------------------------------------

class TestTheWebsiteStageCannotFailTheBatch:
    @pytest.mark.parametrize("error,stopped", [
        (SoftTimeLimitExceeded(), lead_tasks.STOPPED_TIME_LIMIT),
        (RuntimeError("boom at https://one.example.com/"), lead_tasks.STOPPED_STAGE_ERROR)])
    def test_on_its_last_retry_an_escaping_error_stops_the_stage_not_the_batch(
            self, stage_session, verified_strategy, pinned, monkeypatch, error, stopped):
        """The first lead's read runs out of time (nothing stored, so there is
        nothing to hand over), or the stage breaks outside its per-lead
        `try`. Before: `_run_stage` wrote `batch.error`, and on the last
        retry set the batch FAILED, which strands its verified leads."""
        batch = _batch(stage_session, verified_strategy)
        _leads(stage_session, verified_strategy, batch, ["one.example.com"])
        _switch_on(stage_session)
        batch_id = batch.id

        def breaks(*_args, **_kwargs):
            raise error
        target = ("settle" if isinstance(error, SoftTimeLimitExceeded)
                  else "batch_due_lead_ids")
        monkeypatch.setattr(lead_website, target, breaks)
        monkeypatch.setattr(stage_session, "close", lambda: None)

        result = lead_tasks._run_stage(lead_tasks.read_lead_websites_impl, str(batch_id),
                                       _LastRetry(), optional=True)

        assert result["stopped"] == stopped
        assert result["error_class"] == type(error).__name__
        assert "example.com" not in str(result), "the class only, never the text"
        after = stage_session.get(m.LeadBatch, batch_id)
        assert after.stage is m.BatchStage.VERIFYING, "never FAILED by this stage"
        assert after.error is None

    def test_the_registered_task_runs_the_stage_as_optional(
            self, stage_session, verified_strategy, pinned, monkeypatch):
        """The real task, forced to its last attempt, with the impl broken."""
        batch = _batch(stage_session, verified_strategy)
        batch_id = batch.id
        monkeypatch.setattr(stage_session, "close", lambda: None)
        monkeypatch.setattr(lead_tasks, "_retries_exhausted", lambda task: True)

        def breaks(_session, _batch_id):
            raise SoftTimeLimitExceeded()
        monkeypatch.setattr(lead_tasks, "read_lead_websites_impl", breaks)

        result = lead_tasks.read_lead_websites(batch_id=str(batch_id))

        assert result == {"stopped": "time_limit", "error_class": "SoftTimeLimitExceeded"}
        assert stage_session.get(m.LeadBatch, batch_id).stage is m.BatchStage.VERIFYING

    def test_a_mandatory_stage_still_fails_its_batch_on_the_last_retry(
            self, stage_session, verified_strategy, pinned, monkeypatch):
        """The control: `optional` is what changed, not `_run_stage`'s rule
        for the stages that must not be skipped (GAP-LV-18)."""
        batch = _batch(stage_session, verified_strategy)
        batch_id = batch.id
        monkeypatch.setattr(stage_session, "close", lambda: None)

        class _Retrying(_LastRetry):
            def retry(self, exc=None, countdown=None):
                return exc

        def breaks(_session, _batch_id):
            raise RuntimeError("down")

        with pytest.raises(RuntimeError):
            lead_tasks._run_stage(breaks, str(batch_id), _Retrying())
        assert stage_session.get(m.LeadBatch, batch_id).stage is m.BatchStage.FAILED

    def test_time_running_out_after_progress_hands_over(
            self, db_session, verified_strategy, web, pinned, monkeypatch):
        domains = ["one.example.com", "two.example.com"]
        web(*domains)
        batch = _batch(db_session, verified_strategy)
        leads = _leads(db_session, verified_strategy, batch, domains)
        _switch_on(db_session)
        real = lead_website.settle
        seen = []

        def second_runs_out(session, lead, **kwargs):
            seen.append(lead.id)
            if len(seen) == 2:
                raise SoftTimeLimitExceeded()
            return real(session, lead, **kwargs)
        monkeypatch.setattr(lead_website, "settle", second_runs_out)

        with pytest.raises(lead_tasks.StageIncomplete):
            _run(db_session, batch)
        first, second = _records(db_session, leads)
        assert first is not None and second is None


# --------------------------------------------------------------------------
# Review finding B: a run stores something or stops
# --------------------------------------------------------------------------

class TestTheWebsiteStageAlwaysMakesProgress:
    def _failing_batch(self, db, strategy, count):
        domains = [f"site{i}.example.com" for i in range(count)]
        batch = _batch(db, strategy)
        leads = _leads(db, strategy, batch, domains)
        _switch_on(db)
        return batch, leads

    def test_leads_that_always_fail_are_marked_so_the_handovers_are_bounded(
            self, db_session, verified_strategy, pinned, monkeypatch):
        """Seven leads whose read raises every time, two per run. Before: no
        record was left, so every handover selected the same two for ever."""
        batch, leads = self._failing_batch(db_session, verified_strategy, 7)
        monkeypatch.setattr(lead_tasks, "WEBSITE_CHUNK", 2)
        attempts = []

        def always_fails(_session, lead, **_kwargs):
            attempts.append(lead.id)
            raise RuntimeError("the reader broke")
        monkeypatch.setattr(lead_website, "settle", always_fails)

        runs = 0
        while True:
            runs += 1
            assert runs <= 4, "7 leads at 2 a run is 4 runs, never more"
            try:
                result = _run(db_session, batch)
            except lead_tasks.StageIncomplete:
                continue
            break

        assert runs == 4
        assert sorted(attempts) == sorted(lead.id for lead in leads), "each lead once"
        records = _records(db_session, leads)
        assert all(r is not None for r in records)
        assert {(r["status"], r["reason"]) for r in records} == {("error", "unexpected")}
        assert result["errors"] == 1 and "stopped" not in result
        # And it is settled: one more run selects nobody.
        attempts.clear()
        _run(db_session, batch)
        assert attempts == []

    def test_when_even_the_mark_cannot_be_stored_the_stage_stops_instead_of_looping(
            self, db_session, verified_strategy, pinned, monkeypatch):
        batch, leads = self._failing_batch(db_session, verified_strategy, 5)
        monkeypatch.setattr(lead_tasks, "WEBSITE_CHUNK", 2)

        def fails(*_args, **_kwargs):
            raise RuntimeError("broken")
        monkeypatch.setattr(lead_website, "settle", fails)
        monkeypatch.setattr(lead_website, "mark_unreadable", fails)

        result = _run(db_session, batch)        # no StageIncomplete

        assert result["stopped"] == lead_tasks.STOPPED_NO_PROGRESS
        assert result["errors"] == 2 and result["unmarked"] == 2
        assert _records(db_session, leads) == [None] * 5

    def test_the_failure_mark_is_one_of_the_readers_own_reasons(self):
        lead = m.Lead(enrichment_json={"company_domain": "one.example.com"})
        record = lead_website.mark_unreadable(lead, now=NOW)
        assert record["reason"] in lead_website.REASONS
        assert lead.enrichment_json[lead_website.KEY] == record
        assert lead.enrichment_json["company_domain"] == "one.example.com"


# --------------------------------------------------------------------------
# Website problems
# --------------------------------------------------------------------------

class TestWebsiteProblems:
    def test_on_each_lead_is_checked_after_its_record_is_stored(
            self, db_session, verified_strategy, web, pinned, monkeypatch):
        domains = ["one.example.com", "two.example.com"]
        web(*domains)
        batch = _batch(db_session, verified_strategy)
        leads = _leads(db_session, verified_strategy, batch, domains)
        _switch_on(db_session, website_problems_enabled=True)
        real = website_problems.check_lead
        seen = []

        def spy(db, lead, **kwargs):
            # The record is already on the row when the check reads it.
            seen.append((lead.id, bool((lead.enrichment_json or {}).get(lead_website.KEY)),
                         kwargs["commit"], kwargs["now"]))
            return real(db, lead, **kwargs)
        monkeypatch.setattr(website_problems, "check_lead", spy)

        result = _run(db_session, batch)

        assert seen == [(lead.id, True, False, NOW) for lead in leads]
        assert result["problems_checked"] == 2 and result["problem_errors"] == 0
        rows = db_session.execute(select(m.LeadEvidence)).scalars().all()
        assert len(rows) == result["problems_new"]
        assert {row.lead_id for row in rows} <= {lead.id for lead in leads}
        assert [lead.status for lead in map(lambda x: _fresh(db_session, x), leads)] == [
            LeadStatus.VERIFIED] * 2

    def test_a_check_that_raises_costs_neither_the_record_nor_the_batch(
            self, db_session, verified_strategy, web, pinned, monkeypatch):
        web("one.example.com", "two.example.com")
        batch = _batch(db_session, verified_strategy)
        leads = _leads(db_session, verified_strategy, batch,
                       ["one.example.com", "two.example.com"])
        _switch_on(db_session, website_problems_enabled=True)

        def breaks(*_args, **_kwargs):
            raise RuntimeError("detector broke")
        monkeypatch.setattr(website_problems, "check_lead", breaks)

        result = _run(db_session, batch)

        assert result["read"] == 2 and result["problem_errors"] == 2
        assert result["problems_checked"] == 0
        assert all(r is not None for r in _records(db_session, leads))


# --------------------------------------------------------------------------
# Pain freshness: recorded, acted on by nothing
# --------------------------------------------------------------------------

def _owner_id(db, strategy):
    from app.services import notifications
    return notifications.owner_of_strategy(db, strategy)


@pytest.fixture()
def finalizable(db_session, verified_strategy, pinned):
    """A batch at the end of its chain: verified, flagged, waiting, dropped."""
    batch = _batch(db_session, verified_strategy)
    batch.summary_json = {"search_cursor": {"page": 7}}
    leads = _leads(db_session, verified_strategy, batch, [None] * 4)
    for lead, status in zip(leads, (LeadStatus.VERIFIED, LeadStatus.VERIFIED,
                                    LeadStatus.FLAGGED, LeadStatus.DROPPED)):
        lead.status = status
        lead.email = f"pat{lead.external_id.lower()}@example.com"
    db_session.commit()
    return SimpleNamespace(db=db_session, batch=batch, leads=leads,
                           strategy=verified_strategy)


class TestPainFreshness:
    def test_on_the_verdict_is_recorded_and_nothing_else_moves(self, finalizable):
        f = finalizable
        with_pain, without, flagged, dropped = f.leads
        le.record(f.db, with_pain, kind=le.PAIN, source=le.SOURCE_WEBSITE,
                  observed_at=NOW - dt.timedelta(days=12), now=NOW)
        le.record(f.db, flagged, kind=le.PAIN, source=le.SOURCE_WEBSITE,
                  observed_at=NOW - dt.timedelta(days=400), now=NOW)
        f.db.commit()
        _on(f.db, pain_freshness.FLAG)
        before = [lead.status for lead in f.leads]

        summary = lead_tasks.finalize_lead_batch_impl(f.db, f.batch.id)

        got = summary[lead_tasks.PAIN_SUMMARY_KEY]
        assert got["no_evidence_policy"] == pain_freshness.POLICY_ADVANCE
        assert got["acted_on"] is False and got["as_of"] == STAMP
        assert got["considered"] == 3 and got["advance"] == 2 and got["hold_back"] == 1
        fresh = _fresh(f.db, with_pain).pain_freshness_json
        assert fresh["decision"] == pain_freshness.ADVANCE
        assert fresh["reason"] == pain_freshness.REASON_FRESH
        # Owner decision 2026-12-13: no recorded pain moves FORWARD.
        none = _fresh(f.db, without).pain_freshness_json
        assert (none["decision"], none["reason"]) == (
            pain_freshness.ADVANCE, pain_freshness.REASON_NO_EVIDENCE)
        held = _fresh(f.db, flagged).pain_freshness_json
        assert held["decision"] == pain_freshness.HOLD_BACK
        assert _fresh(f.db, dropped).pain_freshness_json is None
        # Recorded only: no status moved, the held-back lead included.
        assert [_fresh(f.db, lead).status for lead in f.leads] == before
        assert summary["search_cursor"] == {"page": 7}, "M-107"
        assert f.db.get(m.LeadBatch, f.batch.id).stage is m.BatchStage.FINALIZED
        assert lead_tasks.GATE_SUMMARY_KEY not in summary

    def test_a_step_that_raises_does_not_stop_finalize(self, finalizable, monkeypatch):
        f = finalizable
        _on(f.db, pain_freshness.FLAG)

        def breaks(*_args, **_kwargs):
            raise RuntimeError("evidence table unreachable")
        monkeypatch.setattr(pain_freshness, "select", breaks)

        summary = lead_tasks.finalize_lead_batch_impl(f.db, f.batch.id)

        assert summary[lead_tasks.PAIN_SUMMARY_KEY] == {
            "stopped": "stage_error", "error_class": "RuntimeError"}
        assert summary["total"] == 4 and summary["counts"]["verified"] == 2
        assert f.db.get(m.LeadBatch, f.batch.id).stage is m.BatchStage.FINALIZED


# --------------------------------------------------------------------------
# The scoring gate and its verifier
# --------------------------------------------------------------------------

def _inputs(passing: bool) -> dict:
    """73 of 95 (passes), or 48 with a title the gate does not read and no
    industry match (fails)."""
    base = {
        sg.RULE_EMAIL: {"status": "verified", "has_email": True},
        sg.RULE_TITLE: {"title": "Owner"},
        sg.RULE_INDUSTRY: {"industry_match": 1.0},
        sg.RULE_FPTA: {"dimensions": {
            "fit": {"score": 80, "evidence": True},
            "problem": {"score": 25, "evidence": False},
            "timing": {"score": 30, "evidence": False},
            "access": {"score": 45, "evidence": True}}},
        sg.RULE_EVIDENCE: {"as_of": STAMP, "live_count": 1, "newest": {
            "website_problem": (NOW - dt.timedelta(days=10)).isoformat()}},
    }
    if not passing:
        base[sg.RULE_TITLE] = {"title": "V.P. Operations"}
        base[sg.RULE_INDUSTRY] = {"industry_match": None}
    return base


def _gate(monkeypatch, failing: set) -> list:
    """The gate with its inputs dictated per lead; the rules are the real ones."""
    asked = []

    def score_lead(_db, lead_id, user, now):
        asked.append((lead_id, user.id, now))
        return sg.score(str(lead_id), _inputs(lead_id not in failing), now)
    monkeypatch.setattr(sg, "score_lead", score_lead)
    return asked


class TestScoringGate:
    def test_the_fixture_inputs_pass_and_fail_as_this_file_assumes(self):
        assert sg.score("a", _inputs(True), NOW).to_json()["passed"] is True
        assert sg.score("a", _inputs(False), NOW).to_json()["passed"] is False

    def test_on_a_failing_lead_is_dropped_with_its_own_reason(
            self, finalizable, monkeypatch):
        f = finalizable
        passes, fails, flagged, dropped = f.leads
        asked = _gate(monkeypatch, {fails.id, flagged.id})
        _on(f.db, sg.FLAG)

        summary = lead_tasks.finalize_lead_batch_impl(f.db, f.batch.id)

        owner = _owner_id(f.db, f.strategy)
        assert asked == [(lead.id, owner, NOW) for lead in (passes, fails, flagged)]
        kept = _fresh(f.db, passes)
        assert kept.status is LeadStatus.VERIFIED
        assert kept.scoring_gate_json["passed"] is True
        assert kept.gate_verification_json is None, "the verifier is off"
        for lead, was in ((fails, "verified"), (flagged, "flagged")):
            gone = _fresh(f.db, lead)
            assert gone.status is LeadStatus.DROPPED
            assert gone.scoring_gate_json["passed"] is False
            assert gone.enrichment_json["dropped_reason"] == "failed_scoring_gate"
            assert gone.enrichment_json[lead_tasks.GATE_DROPPED_FROM] == was
        assert _fresh(f.db, dropped).scoring_gate_json is None, "already dropped: not scored"
        gate = summary[lead_tasks.GATE_SUMMARY_KEY]
        assert {k: gate[k] for k in ("evaluated", "passed", "failed", "dropped",
                                     "failed_not_dropped", "verifier")} == {
            "evaluated": 3, "passed": 1, "failed": 2, "dropped": 2,
            "failed_not_dropped": 0, "verifier": False}
        assert gate["drop_reason"] == "failed_scoring_gate"
        assert gate["threshold"] == kept.scoring_gate_json["threshold"]
        # The status counts are taken again AFTER the drops.
        assert summary["counts"]["verified"] == 1 and summary["counts"]["dropped"] == 3
        assert summary["search_cursor"] == {"page": 7}

    def test_the_drop_reason_is_distinct_classified_and_fits(self):
        reason = lead_tasks.GATE_DROP_REASON
        assert reason == "failed_scoring_gate"
        assert reason not in lead_recovery.RECOVERABLE
        assert lead_recovery.classify(reason) == "terminal", (
            "re-running the email chain would undo the gate without asking it")
        assert len(reason) <= 30

    def test_a_lead_whose_email_is_not_settled_is_recorded_and_left(
            self, finalizable, monkeypatch):
        f = finalizable
        waiting, call_only, customer, _dropped = f.leads
        waiting.status = LeadStatus.EMAIL_FOUND
        call_only.status, call_only.email = LeadStatus.FLAGGED, None
        call_only.phone = "+1 555 010 0100"
        call_only.enrichment_json = {"status_hold": "call_only"}
        customer.status, customer.source = LeadStatus.VERIFIED, "customer_import"
        f.db.commit()
        from app.services import lead_status, local_business
        assert lead_status.is_call_only(call_only) and local_business.is_customer(customer)
        _gate(monkeypatch, {waiting.id, call_only.id, customer.id})
        _on(f.db, sg.FLAG)

        gate = lead_tasks.finalize_lead_batch_impl(f.db, f.batch.id)[
            lead_tasks.GATE_SUMMARY_KEY]

        assert (gate["failed"], gate["dropped"], gate["failed_not_dropped"]) == (3, 0, 3)
        for lead, status in ((waiting, LeadStatus.EMAIL_FOUND),
                             (call_only, LeadStatus.FLAGGED),
                             (customer, LeadStatus.VERIFIED)):
            after = _fresh(f.db, lead)
            assert after.status is status
            assert after.scoring_gate_json["passed"] is False
            assert "dropped_reason" not in (after.enrichment_json or {})

    def test_a_gate_that_raises_leaves_the_batch_finalized_and_nobody_dropped(
            self, finalizable, monkeypatch):
        f = finalizable

        def breaks(*_args, **_kwargs):
            raise RuntimeError("gate broke")
        monkeypatch.setattr(sg, "score_lead", breaks)
        _on(f.db, sg.FLAG)

        summary = lead_tasks.finalize_lead_batch_impl(f.db, f.batch.id)

        assert summary[lead_tasks.GATE_SUMMARY_KEY]["stopped"] == "stage_error"
        assert summary["counts"]["verified"] == 2
        assert f.db.get(m.LeadBatch, f.batch.id).stage is m.BatchStage.FINALIZED

    def test_the_real_gate_reads_the_real_lead(self, finalizable):
        """No stub: the stored breakdown follows from the inputs it records,
        carries this lead's id, and the drop follows the stored answer."""
        f = finalizable
        _on(f.db, sg.FLAG)

        lead_tasks.finalize_lead_batch_impl(f.db, f.batch.id)

        for lead in f.leads[:3]:
            after = _fresh(f.db, lead)
            stored = after.scoring_gate_json
            assert stored["lead_id"] == str(lead.id) and stored["as_of"] == STAMP
            assert sg.recompute(stored) == []
            assert (after.status is LeadStatus.DROPPED) is (not stored["passed"])


class TestGateVerifier:
    def test_the_verifier_alone_does_nothing(self, finalizable, monkeypatch):
        f = finalizable
        _on(f.db, gv.FLAG)

        def never(*_args, **_kwargs):
            raise AssertionError("the verifier ran without the gate")
        monkeypatch.setattr(gv, "verify_many", never)

        summary = lead_tasks.finalize_lead_batch_impl(f.db, f.batch.id)

        assert lead_tasks.GATE_SUMMARY_KEY not in summary

    def test_its_answer_is_final_and_failing_leads_are_asked_about_first(
            self, finalizable, monkeypatch):
        f = finalizable
        gate_pass, gate_fail, flagged, _dropped = f.leads
        _gate(monkeypatch, {gate_fail.id, flagged.id})
        _on(f.db, sg.FLAG, gv.FLAG)
        calls = []
        # The verifier overturns both ways: the gate's pass is a fail, the
        # first gate fail is a pass, the flagged one stands.
        final = {str(gate_pass.id): False, str(gate_fail.id): True, str(flagged.id): False}

        def verify_many(_db, payloads, *, user_id=None):
            calls.append(([p["lead_id"] for p in payloads], user_id))
            results = tuple(SimpleNamespace(
                passed=final[p["lead_id"]],
                to_json=lambda p=p: {"lead_id": p["lead_id"],
                                     "passed": final[p["lead_id"]]})
                for p in payloads)
            return SimpleNamespace(results=results, counts={"model_calls": len(payloads)})
        monkeypatch.setattr(gv, "verify_many", verify_many)

        gate = lead_tasks.finalize_lead_batch_impl(f.db, f.batch.id)[
            lead_tasks.GATE_SUMMARY_KEY]

        assert calls == [([str(gate_fail.id), str(flagged.id), str(gate_pass.id)],
                          _owner_id(f.db, f.strategy))], "once, failing first"
        assert _fresh(f.db, gate_fail).status is LeadStatus.VERIFIED, "the verifier passed it"
        assert _fresh(f.db, gate_pass).status is LeadStatus.DROPPED
        assert _fresh(f.db, flagged).status is LeadStatus.DROPPED
        for lead in (gate_pass, gate_fail, flagged):
            assert _fresh(f.db, lead).gate_verification_json == {
                "lead_id": str(lead.id), "passed": final[str(lead.id)]}
        assert (gate["passed"], gate["failed"], gate["dropped"]) == (1, 2, 2)
        assert gate["verifier"] is True and gate["verifier_counts"] == {"model_calls": 3}

    def test_the_real_verifier_with_a_model_that_agrees(
            self, finalizable, monkeypatch, fake_claude):
        f = finalizable
        passes, fails, flagged, _dropped = f.leads
        _gate(monkeypatch, {fails.id})
        _on(f.db, sg.FLAG, gv.FLAG)
        sent = []

        def agree(system, prompt, **kwargs):
            sent.append(prompt)
            return copy.deepcopy({"rules": [
                {"rule_id": rule.rule_id, "verdict": "agree", "input": "", "value": "",
                 "reason": "The points follow from the recorded inputs."}
                for rule in sg.RULES]})
        fake_claude.complete_json = agree

        gate = lead_tasks.finalize_lead_batch_impl(f.db, f.batch.id)[
            lead_tasks.GATE_SUMMARY_KEY]

        # (`sent` also holds the lead scorer's one prompt for the batch.)
        assert gate["verifier_counts"]["model_calls"] == 3
        assert len([p for p in sent if "RESULT:" in p]) == 3
        stored = _fresh(f.db, passes).gate_verification_json
        assert stored["outcome"] == gv.OUTCOME_AGREED and stored["passed"] is True
        assert _fresh(f.db, fails).status is LeadStatus.DROPPED
        assert _fresh(f.db, fails).gate_verification_json["passed"] is False
        assert _fresh(f.db, flagged).status is LeadStatus.FLAGGED


# --------------------------------------------------------------------------
# The 3x lead target
# --------------------------------------------------------------------------

DAY_1 = dt.datetime(2027, 4, 1, 12, 0, tzinfo=dt.timezone.utc)
ICP = {"industries": ["fire protection"], "locations": ["Texas"]}


def _plan(this_run: int, reason=None):
    return SimpleNamespace(this_run=this_run, reason=reason, limited_by="per_run_ceiling",
                           multiplier=3)


@pytest.fixture()
def targeted(db_session, monkeypatch):
    """A strategy with criteria on record, a monthly target and both the
    target switch and the multiplier switch on; no chain is published."""
    started: list = []
    monkeypatch.setattr(lead_tasks, "start_lead_chain", started.append)
    user = m.User(email="owner@leadpilot.dev", email_verified=True, plan=m.PlanTier.SCALE)
    db_session.add(user)
    db_session.flush()
    product = m.Product(user=user, name="P", description="p", type=m.ProductType.SKILL)
    db_session.add(product)
    db_session.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.NO_CLIENTS,
                          campaign_state="active")
    db_session.add(strategy)
    db_session.flush()
    db_session.add(m.LeadBatch(strategy_id=strategy.id, requested_leads=50,
                               stage=m.BatchStage.FINALIZED, icp_criteria_json=ICP,
                               created_at=dt.datetime(2027, 1, 5, tzinfo=dt.timezone.utc)))
    db_session.commit()
    lead_target.set_target(db_session, strategy, 3000)
    system_settings.set(db_session, lead_target.FLAG, True)
    system_settings.set(db_session, lead_target_multiplier.FLAG, True)
    db_session.commit()
    return SimpleNamespace(db=db_session, strategy=strategy, owner=user, started=started)


def _new_batch(db, strategy) -> m.LeadBatch | None:
    return db.execute(select(m.LeadBatch).where(
        m.LeadBatch.strategy_id == strategy.id,
        m.LeadBatch.stage == m.BatchStage.SOURCING)).scalars().first()


class TestLeadTargetMultiplier:
    def test_the_daily_job_asks_for_the_plans_number(self, targeted, monkeypatch):
        t = targeted
        asked = []

        def plan_for_run(db, strategy, **kwargs):
            asked.append((strategy.id, kwargs))
            return _plan(1234)
        monkeypatch.setattr(lead_target_multiplier, "plan_for_run", plan_for_run)

        result = lead_tasks.auto_discover_leads_impl(t.db, now=DAY_1)

        assert result["started"] == 1
        assert _new_batch(t.db, t.strategy).requested_leads == 1234
        (strategy_id, kwargs), = asked
        assert strategy_id == t.strategy.id
        assert kwargs["owner_user_id"] == t.owner.id and kwargs["now"] == DAY_1
        assert kwargs["criteria"] == ICP and kwargs["source"]

    def test_a_plan_that_asks_for_nothing_starts_nothing(self, targeted, monkeypatch):
        t = targeted
        monkeypatch.setattr(lead_target_multiplier, "plan_for_run",
                            lambda *a, **k: _plan(0, "goal_met"))

        lead_tasks.auto_discover_leads_impl(t.db, now=DAY_1)

        assert _new_batch(t.db, t.strategy) is None and t.started == []

    def test_a_multiplier_that_raises_keeps_the_paced_size(self, targeted, monkeypatch):
        t = targeted
        paced = lead_target.paced_size(t.db, t.strategy, DAY_1)

        def breaks(*_args, **_kwargs):
            raise RuntimeError("count failed")
        monkeypatch.setattr(lead_target_multiplier, "plan_for_run", breaks)

        assert lead_tasks.auto_discover_leads_impl(t.db, now=DAY_1)["started"] == 1
        assert _new_batch(t.db, t.strategy).requested_leads == paced

    def test_the_real_plan_is_three_times_bounded_by_its_own_ceilings(self, targeted):
        """No stub: whatever `plan_for_run` answers is what the batch asks for."""
        t = targeted
        from app.services import business_dataset
        plan = lead_target_multiplier.plan_for_run(
            t.db, t.strategy, now=DAY_1, owner_user_id=t.owner.id,
            source=business_dataset.choose_source(t.db, ICP), criteria=ICP)

        lead_tasks.auto_discover_leads_impl(t.db, now=DAY_1)

        batch = _new_batch(t.db, t.strategy)
        if plan.this_run > 0:
            assert batch.requested_leads == plan.this_run
        else:
            assert batch is None

    def test_no_target_keeps_the_fixed_size(self, targeted, monkeypatch):
        t = targeted
        t.strategy.monthly_lead_target = None
        t.db.commit()

        def never(*_args, **_kwargs):
            raise AssertionError("an untargeted strategy is not paced, so not multiplied")
        monkeypatch.setattr(lead_target_multiplier, "plan_for_run", never)

        lead_tasks.auto_discover_leads_impl(t.db, now=DAY_1)

        assert (_new_batch(t.db, t.strategy).requested_leads
                == lead_tasks.AUTO_DISCOVERY_LEADS_PER_RUN)

    def test_the_click_asks_for_the_plans_number(self, targeted, monkeypatch):
        t = targeted
        monkeypatch.setattr(lead_target_multiplier, "plan_for_run",
                            lambda *a, **k: _plan(777))

        answer = pipeline_run._decide_sourcing(t.db, t.strategy, [], DAY_1)

        assert answer["sourcing"] == pipeline_run.STARTED, answer
        assert answer["sourcing_requested_leads"] == 777
        assert _new_batch(t.db, t.strategy).requested_leads == 777

    def test_the_click_is_refused_with_a_stated_reason_when_the_target_is_met(
            self, targeted, monkeypatch):
        t = targeted
        monkeypatch.setattr(lead_target_multiplier, "plan_for_run",
                            lambda *a, **k: _plan(0, "goal_met"))

        answer = pipeline_run._decide_sourcing(t.db, t.strategy, [], DAY_1)

        assert answer["sourcing"] == pipeline_run.REFUSED
        assert answer["sourcing_reason"] == "lead_target_met"
        assert answer["sourcing_message"]
        assert _new_batch(t.db, t.strategy) is None

    @pytest.mark.parametrize("reason", [lead_target_multiplier.NO_TARGET,
                                        lead_target_multiplier.NOT_OWNER,
                                        lead_target_multiplier.FLAG_OFF])
    def test_a_plan_with_nothing_to_say_keeps_the_clicks_own_number(
            self, targeted, monkeypatch, reason):
        t = targeted
        monkeypatch.setattr(lead_target_multiplier, "plan_for_run",
                            lambda *a, **k: _plan(0, reason))

        answer = pipeline_run._decide_sourcing(t.db, t.strategy, [], DAY_1)

        assert answer["sourcing"] == pipeline_run.STARTED, answer
        assert answer["sourcing_requested_leads"] == lead_target.per_run(t.db)
