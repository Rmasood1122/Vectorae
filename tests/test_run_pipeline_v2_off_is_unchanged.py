"""Run Pipeline v2: with every switch at its default, nothing changes.

"Build it But turn off in Production." tests/test_run_pipeline_v2_flags.py
pins that every switch is registered and defaults to off. This file pins what
OFF means for the lead chain: every function of every v2 module is replaced
by one that fails the test when entered (only each module's own `enabled`
read is left), and the chain is then run on a fixture batch. So:

  * no v2 function is entered;
  * no v2 column, summary key, evidence row or claim row is written;
  * lead statuses, the batch stage, the batch summary and the batch sizes
    are what the tests written before v2 expect
    (tests/test_lead_tasks.py, tests/test_website_stage.py,
    tests/test_lead_target.py, tests/test_pipeline_run.py);
  * a junk settings row (anything but a stored `true`) is still off (M-82).

Then, per switch: ON enters exactly its own step, and a step that raises
never fails the batch. The detailed behaviour of each step when ON is
tests/test_run_pipeline_v2_lead_chain.py.
Offline, pinned clocks (M-69), synthetic data (R-S5).
"""

from __future__ import annotations

import datetime as dt
import inspect
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.db import models as m
from app.db.models import LeadStatus
from app.services import (
    gate_verifier,
    job_posts,
    lead_domain_search,
    lead_search_cursor,
    lead_target,
    lead_target_multiplier,
    lead_website,
    pain_freshness,
    pipeline_run,
    scoring_gate,
    system_settings,
    website_problems,
)
from app.workers import lead_tasks
from tests.conftest import make_raw
from tests.test_run_pipeline_v2_flags import V2_FLAGS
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

#: Every v2 module the lead chain could reach. job_posts and
#: lead_domain_search are NOT wired at all, so for them `enabled` is tripped too.
WIRED = (website_problems, pain_freshness, scoring_gate, gate_verifier,
         lead_target_multiplier)
NOT_WIRED = (job_posts, lead_domain_search)
V2_COLUMNS = ("scoring_gate_json", "gate_verification_json", "pain_freshness_json")
V2_SUMMARY_KEYS = (lead_tasks.PAIN_SUMMARY_KEY, lead_tasks.GATE_SUMMARY_KEY)


class V2Entered(AssertionError):
    """A v2 function ran while its switch was off."""


def _functions(module) -> list[str]:
    return [name for name, value in vars(module).items()
            if inspect.isfunction(value) and value.__module__ == module.__name__
            and not name.startswith("_")]


class _Armed(list):
    """The names armed, and `entered`: every one that was called. The steps
    swallow a failing v2 call by design (it must not fail the batch), so the
    raise alone would be invisible; the record is what the tests assert."""

    def __init__(self) -> None:
        super().__init__()
        self.entered: list[str] = []


@pytest.fixture()
def tripwires(monkeypatch) -> _Armed:
    """Replace every public function of every v2 module by one that records
    the call and raises."""
    armed = _Armed()
    for module in (*WIRED, *NOT_WIRED):
        for name in _functions(module):
            if name == "enabled" and module in WIRED:
                continue        # reading its own switch is all an OFF step may do

            def entered(*_args, _where=f"{module.__name__}.{name}", **_kwargs):
                armed.entered.append(_where)
                raise V2Entered(_where)
            monkeypatch.setattr(module, name, entered)
            armed.append(f"{module.__name__.rsplit('.', 1)[-1]}.{name}")
    return armed


def _v2_columns(db, batch_id) -> list[tuple]:
    db.expire_all()
    return [tuple(getattr(lead, c) for c in V2_COLUMNS)
            for lead in db.execute(select(m.Lead).where(m.Lead.batch_id == batch_id))
            .scalars()]


def _nothing_of_v2_was_written(db, batch_id) -> None:
    assert set(_v2_columns(db, batch_id)) <= {(None, None, None)}
    assert db.execute(select(func.count(m.LeadEvidence.id))).scalar() == 0
    assert db.execute(select(func.count(m.PipelineClaim.id))).scalar() == 0
    reasons = {(lead.enrichment_json or {}).get("dropped_reason")
               for lead in db.execute(select(m.Lead).where(m.Lead.batch_id == batch_id))
               .scalars()}
    assert lead_tasks.GATE_DROP_REASON not in reasons
    summary = db.get(m.LeadBatch, batch_id).summary_json or {}
    assert not set(summary) & set(V2_SUMMARY_KEYS)


def _nothing_of_v2_ran(tripwires) -> None:
    assert tripwires.entered == []


# --------------------------------------------------------------------------
# The net itself
# --------------------------------------------------------------------------

class TestTheTripwires:
    def test_every_step_entry_point_is_armed(self, tripwires):
        for entry in ("website_problems.check_lead", "pain_freshness.select",
                      "scoring_gate.score_lead", "gate_verifier.verify_many",
                      "lead_target_multiplier.plan_for_run", "job_posts.check",
                      "lead_domain_search.run", "lead_domain_search.enabled"):
            assert entry in tripwires
        with pytest.raises(V2Entered):
            pain_freshness.select(None, [])
        assert tripwires.entered == ["app.services.pain_freshness.select"]

    @pytest.mark.parametrize("module,switch", [
        (pain_freshness, "pain_freshness_enabled"),
        (scoring_gate, "scoring_gate_enabled"),
        (lead_target_multiplier, "lead_target_multiplier_enabled")])
    def test_the_net_catches_a_step_that_runs(self, db_session, verified_strategy,
                                              pinned, tripwires, module, switch,
                                              monkeypatch):
        """The control: with a switch ON the same assertions must fail, or
        the off tests below prove nothing."""
        monkeypatch.setattr(lead_tasks, "start_lead_chain", lambda batch_id: None)
        batch = _batch(db_session, verified_strategy)
        batch.icp_criteria_json = ICP
        batch.stage = m.BatchStage.FINALIZED
        _leads(db_session, verified_strategy, batch, [None])
        verified_strategy.campaign_state = "active"
        verified_strategy.monthly_lead_target = 50
        system_settings.set(db_session, lead_target.FLAG, True)
        system_settings.set(db_session, switch, True)
        db_session.commit()

        lead_tasks.finalize_lead_batch_impl(db_session, batch.id)
        lead_tasks.auto_discover_leads_impl(db_session, now=DAY_1)

        assert [w for w in tripwires.entered if w.startswith(module.__name__ + ".")]

    def test_every_switch_is_off_by_default(self, db_session):
        for key in V2_FLAGS:
            assert system_settings.DEFAULTS[key][0] is False, key
            assert system_settings.get(db_session, key) is False, key


# --------------------------------------------------------------------------
# The chain, every switch at its default
# --------------------------------------------------------------------------

def _run_the_chain(db, batch, source, verifier) -> dict:
    """Every stage of `start_lead_chain`, in its order, as the impls."""
    lead_tasks.source_leads_impl(db, batch.id, source=source)
    lead_tasks.enrich_leads_impl(db, batch.id, source=source)
    lead_tasks.find_missing_emails_impl(db, batch.id, verifier=verifier)
    lead_tasks.verify_emails_impl(db, batch.id, verifier=verifier)
    website = lead_tasks.read_lead_websites_impl(db, batch.id)
    summary = lead_tasks.finalize_lead_batch_impl(db, batch.id)
    return {"website": website, "summary": summary}


def _feed(fake_source, fake_verifier) -> None:
    # tests/test_lead_tasks.py::TestFinalize's batch: two end verified, one
    # has no findable email and is dropped.
    fake_source.feed = [make_raw(1, email="a@a1.com"), make_raw(2), make_raw(3)]
    fake_verifier.findable[("Person 3", "acme3.com")] = None


class TestTheChainWithEverySwitchOff:
    def test_no_v2_function_is_entered_and_the_outcome_is_the_pre_v2_one(
            self, db_session, lead_batch, fake_source, fake_verifier, tripwires):
        _feed(fake_source, fake_verifier)

        out = _run_the_chain(db_session, lead_batch, fake_source, fake_verifier)

        # What tests/test_lead_tasks.py::TestFinalize expects, unchanged.
        batch = db_session.get(m.LeadBatch, lead_batch.id)
        assert batch.stage is m.BatchStage.FINALIZED and batch.error is None
        summary = out["summary"]
        assert summary["total"] == 3
        assert summary["counts"]["verified"] == 2 and summary["counts"]["dropped"] == 1
        # The summary has exactly the keys it had: the carried search position,
        # the counts and the total.
        assert set(summary) == {*lead_search_cursor.carried(batch), "counts", "total"}
        assert out["website"] == {"skipped": "disabled"}
        _nothing_of_v2_was_written(db_session, lead_batch.id)
        _nothing_of_v2_ran(tripwires)

    def test_the_chain_is_the_same_seven_tasks(self, monkeypatch):
        """No task was added for v2: a new task name is not known to the old
        worker during a deploy overlap (M-35)."""
        names = []

        class FakeChain:
            def __init__(self, *sigs):
                names.extend(sig.task for sig in sigs)

            def apply_async(self):
                return None
        monkeypatch.setattr(lead_tasks, "chain", FakeChain)

        lead_tasks.start_lead_chain("00000000-0000-0000-0000-000000000001")

        assert names == [
            "leadpilot.leads.source", "leadpilot.leads.enrich", "leadpilot.leads.qualify",
            "leadpilot.leads.find_emails", "leadpilot.leads.verify",
            lead_tasks.WEBSITE_TASK_NAME, "leadpilot.leads.finalize"]

    def test_the_website_stage_with_the_reader_on_and_v2_off(
            self, db_session, verified_strategy, web, pinned, tripwires):
        """The reader's own switch is not a v2 switch: with it on and every
        v2 switch off, the stage's result has the keys it always had."""
        web("one.example.com", "two.example.com")
        batch = _batch(db_session, verified_strategy)
        leads = _leads(db_session, verified_strategy, batch,
                       ["one.example.com", "two.example.com"])
        _switch_on(db_session)

        result = _run(db_session, batch)

        left = lead_website.batch_not_opened(db_session, batch.id, now=NOW, refresh_days=30)
        assert result == {"read": 2, "ok": 2, "copied": 0, "errors": 0, **left}
        assert all(r is not None for r in _records(db_session, leads))
        assert [lead.status for lead in leads] == [LeadStatus.VERIFIED] * 2
        _nothing_of_v2_was_written(db_session, batch.id)
        _nothing_of_v2_ran(tripwires)

    @pytest.mark.parametrize("junk", ["yes", 1, "true", None, [True], {"on": True}])
    def test_a_junk_settings_row_is_still_off(
            self, db_session, lead_batch, fake_source, fake_verifier, tripwires, junk):
        """A hand-edited row can hold anything; only a stored `true` is on."""
        for key in V2_FLAGS:
            db_session.add(m.SystemSetting(key=key, value_json={"v": junk}))
        db_session.commit()
        _feed(fake_source, fake_verifier)

        out = _run_the_chain(db_session, lead_batch, fake_source, fake_verifier)

        assert out["summary"]["counts"]["verified"] == 2
        _nothing_of_v2_was_written(db_session, lead_batch.id)
        _nothing_of_v2_ran(tripwires)

    def test_the_finalize_task_itself(self, stage_session, lead_batch, fake_source,
                                      fake_verifier, tripwires, monkeypatch):
        """Through `_run_stage`, as the worker runs it."""
        _feed(fake_source, fake_verifier)
        db = stage_session
        lead_tasks.source_leads_impl(db, lead_batch.id, source=fake_source)
        lead_tasks.enrich_leads_impl(db, lead_batch.id, source=fake_source)
        lead_tasks.find_missing_emails_impl(db, lead_batch.id, verifier=fake_verifier)
        lead_tasks.verify_emails_impl(db, lead_batch.id, verifier=fake_verifier)
        batch_id = lead_batch.id
        monkeypatch.setattr(db, "close", lambda: None)

        summary = lead_tasks._run_stage(lead_tasks.finalize_lead_batch_impl,
                                        str(batch_id), _Task())

        assert set(summary) == {"counts", "total"}
        assert db.get(m.LeadBatch, batch_id).stage is m.BatchStage.FINALIZED
        _nothing_of_v2_was_written(db, batch_id)
        _nothing_of_v2_ran(tripwires)


# --------------------------------------------------------------------------
# Batch sizes, every switch at its default
# --------------------------------------------------------------------------

DAY_1 = dt.datetime(2027, 4, 1, 12, 0, tzinfo=dt.timezone.utc)
ICP = {"industries": ["fire protection"], "locations": ["Texas"]}


@pytest.fixture()
def sourcing(db_session, monkeypatch):
    monkeypatch.setattr(lead_tasks, "start_lead_chain", lambda batch_id: None)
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
    return SimpleNamespace(db=db_session, strategy=strategy)


def _started(db, strategy) -> m.LeadBatch:
    return db.execute(select(m.LeadBatch).where(
        m.LeadBatch.strategy_id == strategy.id,
        m.LeadBatch.stage == m.BatchStage.SOURCING)).scalars().one()


class TestBatchSizesWithTheMultiplierOff:
    def test_the_daily_job_keeps_its_fixed_size(self, sourcing, tripwires):
        s = sourcing
        assert lead_tasks.auto_discover_leads_impl(s.db, now=DAY_1) == {
            "started": 1, "skipped": 0}
        assert (_started(s.db, s.strategy).requested_leads
                == lead_tasks.AUTO_DISCOVERY_LEADS_PER_RUN)
        _nothing_of_v2_ran(tripwires)

    def test_a_paced_strategy_keeps_its_paced_size(self, sourcing, tripwires):
        """Monthly targets ON (a pre-v2 switch), the multiplier off: the
        batch is the paced size, not three times anything."""
        s = sourcing
        lead_target.set_target(s.db, s.strategy, 3000)
        system_settings.set(s.db, lead_target.FLAG, True)
        s.db.commit()
        paced = lead_target.paced_size(s.db, s.strategy, DAY_1)
        assert paced and paced > 0

        lead_tasks.auto_discover_leads_impl(s.db, now=DAY_1)

        assert _started(s.db, s.strategy).requested_leads == paced
        _nothing_of_v2_ran(tripwires)

    def test_the_click_keeps_the_per_run_setting(self, sourcing, tripwires):
        s = sourcing
        lead_target.set_target(s.db, s.strategy, 3000)
        system_settings.set(s.db, lead_target.FLAG, True)
        s.db.commit()

        answer = pipeline_run._decide_sourcing(s.db, s.strategy, [], DAY_1)

        assert answer["sourcing"] == pipeline_run.STARTED, answer
        assert answer["sourcing_requested_leads"] == lead_target.per_run(s.db)
        assert _started(s.db, s.strategy).requested_leads == lead_target.per_run(s.db)
        _nothing_of_v2_ran(tripwires)


# --------------------------------------------------------------------------
# One switch on enters exactly its own step
# --------------------------------------------------------------------------

def _spy(monkeypatch, entered: list, module, name: str, answer) -> None:
    def spy(*_args, **_kwargs):
        entered.append(f"{module.__name__.rsplit('.', 1)[-1]}.{name}")
        return answer() if callable(answer) else answer
    monkeypatch.setattr(module, name, spy)


@pytest.fixture()
def entered(monkeypatch, tripwires) -> list[str]:
    """Every step's entry point answers harmlessly and records that it ran."""
    seen: list[str] = []
    _spy(monkeypatch, seen, website_problems, "check_lead", {"new": 0, "fixed": 0})
    _spy(monkeypatch, seen, pain_freshness, "select", lambda: SimpleNamespace(
        advance=(), hold_back=(), counts={"considered": 0}, no_evidence_policy="advance"))
    _spy(monkeypatch, seen, scoring_gate, "score_lead", lambda: SimpleNamespace(
        to_json=lambda: {"passed": True, "threshold": 50}))
    _spy(monkeypatch, seen, gate_verifier, "verify_many", lambda: SimpleNamespace(
        results=(), counts={}))
    return seen


def _finished_batch(db, strategy) -> m.LeadBatch:
    batch = _batch(db, strategy)
    _leads(db, strategy, batch, ["one.example.com"])
    return batch


class TestOneSwitchOnEntersOnlyItsOwnStep:
    @pytest.mark.parametrize("switch,expected,summary_key", [
        ("website_problems_enabled", ["website_problems.check_lead"], None),
        ("pain_freshness_enabled", ["pain_freshness.select"], lead_tasks.PAIN_SUMMARY_KEY),
        ("scoring_gate_enabled", ["scoring_gate.score_lead"], lead_tasks.GATE_SUMMARY_KEY),
        # The verifier checks the gate's work: alone it has nothing to check.
        ("gate_verifier_enabled", [], None),
    ])
    def test_it(self, db_session, verified_strategy, web, pinned, entered,
                switch, expected, summary_key):
        web("one.example.com")
        batch = _finished_batch(db_session, verified_strategy)
        _switch_on(db_session, **{switch: True})

        website = _run(db_session, batch)
        summary = lead_tasks.finalize_lead_batch_impl(db_session, batch.id)

        assert entered == expected
        assert ("problems_checked" in website) is (switch == "website_problems_enabled")
        assert {k for k in V2_SUMMARY_KEYS if k in summary} == (
            {summary_key} if summary_key else set())
        assert db_session.get(m.LeadBatch, batch.id).stage is m.BatchStage.FINALIZED

    def test_the_gate_and_its_verifier_together(self, db_session, verified_strategy,
                                                pinned, entered):
        batch = _finished_batch(db_session, verified_strategy)
        for key in ("scoring_gate_enabled", "gate_verifier_enabled"):
            system_settings.set(db_session, key, True)
        db_session.commit()

        lead_tasks.finalize_lead_batch_impl(db_session, batch.id)

        assert entered == ["scoring_gate.score_lead", "gate_verifier.verify_many"]


# --------------------------------------------------------------------------
# A v2 step that raises never fails the batch
# --------------------------------------------------------------------------

class TestAStepThatRaisesNeverFailsTheBatch:
    """Every v2 switch ON and every v2 function raising: the tripwires are
    now the failure. The chain's convention for an optional stage is the
    website stage's -- count it, log its class, go on."""

    def test_through_the_tasks_on_their_last_retry(
            self, stage_session, verified_strategy, web, pinned, tripwires, monkeypatch):
        db = stage_session
        web("one.example.com")
        batch = _finished_batch(db, verified_strategy)
        lead_ids = [lead.id for lead in db.execute(
            select(m.Lead).where(m.Lead.batch_id == batch.id)).scalars()]
        _switch_on(db, website_problems_enabled=True, pain_freshness_enabled=True,
                   scoring_gate_enabled=True, gate_verifier_enabled=True)
        batch_id = batch.id
        monkeypatch.setattr(db, "close", lambda: None)

        class LastRetry(_Task):
            class request:
                retries = 3

        website = lead_tasks._run_stage(lead_tasks.read_lead_websites_impl, str(batch_id),
                                        LastRetry(), optional=True)
        summary = lead_tasks._run_stage(lead_tasks.finalize_lead_batch_impl,
                                        str(batch_id), LastRetry())

        assert website["read"] == 1 and website["problem_errors"] == 1
        assert summary[lead_tasks.PAIN_SUMMARY_KEY] == {
            "stopped": "stage_error", "error_class": "V2Entered"}
        assert summary[lead_tasks.GATE_SUMMARY_KEY] == {
            "stopped": "stage_error", "error_class": "V2Entered"}
        after = db.get(m.LeadBatch, batch_id)
        assert after.stage is m.BatchStage.FINALIZED and after.error is None
        assert summary["counts"]["verified"] == 1 and summary["total"] == 1
        # The reader's record survived the failed check; nobody was dropped.
        lead = db.get(m.Lead, lead_ids[0])
        assert lead.status is LeadStatus.VERIFIED
        assert (lead.enrichment_json or {}).get(lead_website.KEY)
        assert set(_v2_columns(db, batch_id)) == {(None, None, None)}
