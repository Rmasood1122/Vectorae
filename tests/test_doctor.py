"""The Doctor (app/services/doctor.py): diagnosis in plain words, and the only
two repairs it may make on its own.

What these pin:
  * every finding is scoped to the caller's own account;
  * a pipeline is "stuck" by its last research step OR row change, never by
    updated_at alone (the engine does not touch the strategy row per step);
  * the automatic resume goes through the same AI-limit / suspension checks as
    the Resume button, is recorded BEFORE it is enqueued, and happens at most
    once per strategy per week -- after that the strategy is marked FAILED;
  * a stuck strategy with a recorded error is failed, never restarted;
  * the Doctor never changes a message (a message stuck mid-send is reported,
    never resent) -- the property the zero-tolerance send posture needs;
  * raw error text never reaches a finding (only the classified cause);
  * switching doctor_autofix_enabled off makes it diagnose-only.
"""

from __future__ import annotations

import importlib.util
import os
from datetime import datetime, timedelta, timezone

import fakeredis
import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select

from app.db import models as m
from app.db.base import Base
from app.services import doctor, system_settings


def _now() -> datetime:
    # Real time: DoctorAction.created_at comes from the database clock.
    return datetime.now(timezone.utc)


@pytest.fixture()
def resumes(monkeypatch):
    """Every run_pipeline.delay the Doctor makes."""
    from app.workers import tasks as worker_tasks

    calls: list[str] = []
    monkeypatch.setattr(worker_tasks.run_pipeline, "delay", calls.append, raising=False)
    return calls


@pytest.fixture()
def no_redis(monkeypatch):
    """An empty fake Redis for the circuit-breaker read."""
    from app.integrations import plumbing

    fake = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(plumbing, "_redis", fake)
    return fake


def _strategy(db, user, *, status=m.StrategyStatus.RESEARCHING, idle=timedelta(hours=3),
              error=None, name="Fire ITM audits"):
    product = m.Product(user=user, name=name, description="d", type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                          status=status, error=error)
    db.add(strategy)
    db.commit()
    strategy.updated_at = _now() - idle
    db.commit()
    return strategy


def _other_user(db):
    user = m.User(email="someone-else@other.test", email_verified=True)
    db.add(user)
    db.commit()
    return user


def _codes(report):
    return [f["code"] for f in report["findings"]]


def _find(report, code):
    return next(f for f in report["findings"] if f["code"] == code)


# --------------------------------------------------------------------------
# Diagnosis
# --------------------------------------------------------------------------


class TestDiagnosis:
    def test_an_account_with_nothing_wrong_is_healthy(self, db_session, test_user, no_redis):
        report = doctor.examine_account(db_session, test_user.id)
        assert report["status"] == "healthy"
        assert report["findings"] == []
        assert report["summary"] == {"critical": 0, "warning": 0, "info": 0}

    def test_another_accounts_problems_are_never_shown(self, db_session, test_user, no_redis):
        other = _other_user(db_session)
        _strategy(db_session, other, error="RateLimitError: 429")
        _strategy(db_session, other, status=m.StrategyStatus.FAILED, error="boom")
        report = doctor.examine_account(db_session, test_user.id)
        assert report["findings"] == []

    def test_a_stuck_pipeline_is_critical_and_will_be_restarted(self, db_session, test_user,
                                                                no_redis):
        strategy = _strategy(db_session, test_user)
        f = _find(doctor.examine_account(db_session, test_user.id), "pipeline_stuck")
        assert f["severity"] == "critical" and f["category"] == "leads"
        assert f["strategy_id"] == str(strategy.id)
        assert f["auto_fix"] == doctor.FIX_RESUME
        assert "Fire ITM audits" in f["title"]

    def test_a_pipeline_writing_research_steps_is_not_stuck(self, db_session, test_user,
                                                            no_redis):
        """The engine commits a ResearchStep per step and never touches the
        strategy row, so an old updated_at alone must not mean 'stuck'."""
        strategy = _strategy(db_session, test_user, idle=timedelta(hours=5))
        db_session.add(m.ResearchStep(strategy_id=strategy.id, phase=1, step_no=1,
                                      step_id="s1.01", name="step", output="x", model="fake"))
        db_session.commit()
        assert "pipeline_stuck" not in _codes(doctor.examine_account(db_session, test_user.id))

    def test_a_recently_updated_pipeline_is_not_stuck(self, db_session, test_user, no_redis):
        _strategy(db_session, test_user, idle=timedelta(minutes=10))
        assert "pipeline_stuck" not in _codes(doctor.examine_account(db_session, test_user.id))

    def test_failed_and_budget_stopped_research_are_reported(self, db_session, test_user,
                                                             no_redis):
        _strategy(db_session, test_user, status=m.StrategyStatus.FAILED,
                  error="AuthenticationError: 401 invalid x-api-key sk-ant-secret")
        _strategy(db_session, test_user, status=m.StrategyStatus.BUDGET_EXHAUSTED)
        report = doctor.examine_account(db_session, test_user.id)
        failed = _find(report, "pipeline_failed")
        assert failed["detail"] == "Cause: the provider refused the credentials."
        assert _find(report, "pipeline_budget_exhausted")["category"] == "limits"

    def test_raw_error_text_never_reaches_a_finding(self, db_session, test_user, no_redis):
        secret = "sk-ant-api03-SECRET host=db.internal:5432"
        _strategy(db_session, test_user, status=m.StrategyStatus.FAILED, error=secret)
        _strategy(db_session, test_user, error=secret)
        assert "SECRET" not in repr(doctor.examine_account(db_session, test_user.id))


class TestLeadSearches:
    def _batch(self, db, strategy, **kw):
        batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=25, **kw)
        db.add(batch)
        db.commit()
        return batch

    def test_a_rate_limited_search_says_so_without_the_raw_error(self, db_session, test_user,
                                                                 no_redis):
        s = _strategy(db_session, test_user, status=m.StrategyStatus.VERIFIED)
        self._batch(db_session, s, stage=m.BatchStage.SOURCING,
                    error="RateLimitExceeded: [apollo] failed after 3 attempts (429 at "
                          "https://api.apollo.io/v1?key=abc)")
        f = _find(doctor.examine_account(db_session, test_user.id), "lead_search_failed")
        assert "rate limit" in f["title"] and "apollo.io" not in repr(f)
        assert "fewer leads" in f["fix"]

    def test_a_search_stopped_by_the_spend_cap_is_a_limit(self, db_session, test_user,
                                                          no_redis):
        from app.services import spend_guard

        s = _strategy(db_session, test_user, status=m.StrategyStatus.VERIFIED)
        self._batch(db_session, s, stage=m.BatchStage.FAILED,
                    error=f"{spend_guard.STOP_PREFIX}: $50.00 of $50.00")
        f = _find(doctor.examine_account(db_session, test_user.id), "lead_search_spend_cap")
        assert f["category"] == "limits"

    def test_a_search_that_found_nobody_usable_is_reported(self, db_session, test_user,
                                                           no_redis):
        s = _strategy(db_session, test_user, status=m.StrategyStatus.VERIFIED)
        self._batch(db_session, s, stage=m.BatchStage.FINALIZED,
                    summary_json={"counts": {"verified": 0, "dropped": 12}, "total": 12})
        f = _find(doctor.examine_account(db_session, test_user.id), "lead_search_found_none")
        assert "12 found, none verified" in f["title"]

    def test_only_the_latest_search_counts(self, db_session, test_user, no_redis):
        s = _strategy(db_session, test_user, status=m.StrategyStatus.VERIFIED)
        old = self._batch(db_session, s, stage=m.BatchStage.SOURCING, error="429")
        old.created_at = _now() - timedelta(hours=5)
        db_session.commit()
        self._batch(db_session, s, stage=m.BatchStage.FINALIZED,
                    summary_json={"counts": {"verified": 9}, "total": 9})
        codes = _codes(doctor.examine_account(db_session, test_user.id))
        assert "lead_search_failed" not in codes and "lead_search_found_none" not in codes


class TestSending:
    def test_a_revoked_gmail_grant_is_one_critical_account_finding(
            self, db_session, test_user, enrolled, gmail_account, verified_strategy, no_redis):
        msg = db_session.execute(select(m.Message)).scalars().first()
        msg.status, msg.sender_ref = m.MessageStatus.FAILED, str(gmail_account.id)
        msg.error = "RefreshError: invalid_grant: Token has been expired or revoked."
        db_session.commit()
        report = doctor.examine_account(db_session, test_user.id)
        token = _find(report, "gmail_token_invalid")
        assert token["severity"] == "critical" and token["count"] == 1
        assert token["link"] == "/settings?tab=integrations"
        failed = _find(report, "messages_failed_credentials")
        assert failed["count"] == 1 and failed["fix"] == "Reconnect Gmail."

    def test_a_message_stuck_mid_send_is_reported_and_never_touched(
            self, db_session, test_user, enrolled, resumes, no_redis):
        msg = db_session.execute(select(m.Message)).scalars().first()
        msg.status = m.MessageStatus.SENDING
        db_session.commit()
        msg.updated_at = _now() - timedelta(hours=2)
        db_session.commit()
        before = {r.id: (r.status, r.scheduled_at, r.body) for r in
                  db_session.execute(select(m.Message)).scalars()}

        f = _find(doctor.examine_account(db_session, test_user.id), "messages_stuck_sending")
        assert f["severity"] == "critical" and "never resends" in f["fix"]
        _strategy(db_session, test_user)       # give the repairs something to do
        doctor.apply_safe_fixes(db_session, test_user.id)
        doctor.sweep(db_session)

        db_session.expire_all()
        after = {r.id: (r.status, r.scheduled_at, r.body) for r in
                 db_session.execute(select(m.Message)).scalars()}
        assert after == before

    def test_a_running_campaign_with_nothing_wrong_has_no_sending_finding(
            self, db_session, test_user, enrolled, no_redis):
        # Changed 2026-12-28: emails that are late are something wrong
        # (queue_overdue). The fixture's are due at a fixed past date, so they
        # are given a time that has not come (M-69).
        soon = datetime.now(timezone.utc) + timedelta(hours=2)
        for message in db_session.execute(select(m.Message)).scalars():
            message.scheduled_at = soon
        db_session.commit()
        report = doctor.examine_account(db_session, test_user.id)
        assert not [f for f in report["findings"] if f["category"] == "sending"]


class TestLimits:
    def test_the_daily_ai_limit_reached_is_critical(self, db_session, test_user, no_redis,
                                                    monkeypatch):
        from app.services import usage_meter

        monkeypatch.setattr(usage_meter, "account_spent_today_micros",
                            lambda *a, **k: 10_000_000_000)
        f = _find(doctor.examine_account(db_session, test_user.id), "ai_daily_limit_reached")
        assert f["severity"] == "critical" and f["link"] == "/pricing"

    def test_a_paused_vendor_is_reported_and_resumes_by_itself(self, db_session, test_user,
                                                               no_redis):
        no_redis.setex("cb:apollo:open", 300, "1")
        f = _find(doctor.examine_account(db_session, test_user.id), "provider_paused_apollo")
        assert "Apollo" in f["title"] and "5 more minute" in f["title"]
        assert f["auto_fix"] is None and "resumes by itself" in f["fix"]

    def test_redis_down_does_not_break_the_owner_report(self, db_session, test_user,
                                                        monkeypatch):
        from app.integrations import plumbing

        class Down:
            def scan_iter(self, **_):
                raise ConnectionError("refused")

        monkeypatch.setattr(plumbing, "_redis", Down())
        report = doctor.examine_account(db_session, test_user.id)
        assert report["checks_failed"] == ["provider_pauses"]


@pytest.mark.parametrize("text, cause", [
    ("RateLimitExceeded: 429", "rate_limited"),
    ("CircuitOpenError: [apollo] circuit open", "provider_paused"),
    ("HTTP 402 Payment Required", "out_of_credits"),
    ("invalid_grant", "credentials"),
    ("550 5.1.1 user unknown", "bounced"),
    ("ReadTimeout: timed out", "network"),
    ("monthly spend cap reached: $10", "spend_cap"),
    ("KeyError: 'x'", "other"),
    (None, "unknown"),
])
def test_errors_are_classified_into_plain_causes(text, cause):
    assert doctor.classify_error(text)[0] == cause


# --------------------------------------------------------------------------
# Safe repairs
# --------------------------------------------------------------------------


def _actions(db, strategy):
    return db.execute(select(m.DoctorAction).where(m.DoctorAction.strategy_id == strategy.id)
                      .order_by(m.DoctorAction.created_at)).scalars().all()


class TestRepairs:
    def test_a_dead_pipeline_is_restarted_once_and_recorded_first(self, db_session, test_user,
                                                                  resumes, no_redis):
        strategy = _strategy(db_session, test_user)
        out = doctor.apply_safe_fixes(db_session, test_user.id)
        assert resumes == [str(strategy.id)]
        assert [a["outcome"] for a in out] == ["applied"]
        (row,) = _actions(db_session, strategy)
        assert (row.code, row.outcome, row.user_id) == (doctor.FIX_RESUME, "applied", test_user.id)

        # Within the stuck window: the restart is under way -- nothing again.
        assert doctor.apply_safe_fixes(db_session, test_user.id) == []
        assert resumes == [str(strategy.id)]

    def test_still_stuck_after_its_restart_it_is_failed_not_restarted_again(
            self, db_session, test_user, resumes, no_redis):
        strategy = _strategy(db_session, test_user)
        doctor.apply_safe_fixes(db_session, test_user.id)
        later = _now() + timedelta(hours=3)
        doctor.apply_safe_fixes(db_session, test_user.id, now=later)
        db_session.refresh(strategy)
        assert resumes == [str(strategy.id)]
        assert strategy.status is m.StrategyStatus.FAILED
        assert "after an automatic restart" in strategy.error
        assert [a.code for a in _actions(db_session, strategy)] == [doctor.FIX_RESUME,
                                                                     doctor.FIX_FAIL]

    def test_a_stuck_pipeline_with_a_recorded_error_is_failed_never_restarted(
            self, db_session, test_user, resumes, no_redis):
        strategy = _strategy(db_session, test_user, error="AuthenticationError: 401")
        f = _find(doctor.examine_account(db_session, test_user.id), "pipeline_stuck")
        assert f["auto_fix"] == doctor.FIX_FAIL
        doctor.apply_safe_fixes(db_session, test_user.id)
        db_session.refresh(strategy)
        assert resumes == []
        assert strategy.status is m.StrategyStatus.FAILED
        assert strategy.error == "AuthenticationError: 401"   # the real cause is kept

    def test_no_restart_past_the_daily_ai_limit(self, db_session, test_user, resumes, no_redis,
                                                monkeypatch):
        from app.services import usage_meter

        monkeypatch.setattr(usage_meter, "account_spent_today_micros",
                            lambda *a, **k: 10_000_000_000)
        strategy = _strategy(db_session, test_user)
        out = doctor.apply_safe_fixes(db_session, test_user.id)
        assert resumes == []
        assert [a["outcome"] for a in out] == ["refused"]
        db_session.refresh(strategy)
        assert strategy.status is m.StrategyStatus.RESEARCHING   # unchanged

    def test_a_suspended_account_is_not_restarted(self, db_session, test_user, resumes,
                                                  no_redis):
        test_user.is_suspended = True
        db_session.commit()
        _strategy(db_session, test_user)
        out = doctor.apply_safe_fixes(db_session, test_user.id)
        assert resumes == [] and out[0]["outcome"] == "refused"

    def test_switched_off_it_only_diagnoses(self, db_session, test_user, resumes, no_redis):
        system_settings.set(db_session, "doctor_autofix_enabled", False)
        strategy = _strategy(db_session, test_user)
        report = doctor.examine_account(db_session, test_user.id)
        assert _find(report, "pipeline_stuck")["auto_fix"] is None
        assert report["autofix_enabled"] is False
        assert doctor.apply_safe_fixes(db_session, test_user.id) == []
        assert doctor.sweep(db_session)["autofix"] is False
        assert resumes == [] and _actions(db_session, strategy) == []

    def test_the_sweep_repairs_every_account_and_only_stuck_ones(self, db_session, test_user,
                                                                 resumes, no_redis):
        other = _other_user(db_session)
        mine = _strategy(db_session, test_user)
        theirs = _strategy(db_session, other)
        healthy = _strategy(db_session, other, idle=timedelta(minutes=5))
        result = doctor.sweep(db_session)
        assert sorted(resumes) == sorted([str(mine.id), str(theirs.id)])
        assert str(healthy.id) not in resumes
        assert result == {"accounts": 2, "applied": 2, "refused": 0, "autofix": True}
        assert _actions(db_session, theirs)[0].user_id == other.id

    def test_the_owner_sees_what_the_doctor_did(self, db_session, test_user, resumes,
                                                no_redis):
        _strategy(db_session, test_user)
        doctor.apply_safe_fixes(db_session, test_user.id)
        (action,) = doctor.examine_account(db_session, test_user.id)["actions"]
        assert action["code"] == doctor.FIX_RESUME
        assert "Restarted research" in action["detail"]


# --------------------------------------------------------------------------
# System view (admins)
# --------------------------------------------------------------------------


class TestSystem:
    def test_workers_down_and_task_failures(self, db_session, no_redis):
        from app.models.task_error import TaskError

        # Created on the test's own database: whether the shared schema
        # template includes it depends on which module imported it first.
        TaskError.__table__.create(db_session.get_bind(), checkfirst=True)
        for _ in range(3):
            db_session.add(TaskError(task_name="leadpilot.outreach.send", error_type="RateLimitError",
                                     error_message="429 too many requests",
                                     ts=datetime.utcnow()))
        db_session.commit()
        report = doctor.examine_system(
            db_session, celery={"status": "degraded", "reason": "no heartbeat key found"})
        assert _find(report, "workers_down")["detail"] == "no heartbeat key found"
        task = _find(report, "task_failures")
        assert task["count"] == 3 and task["severity"] == "critical"
        assert "rate limit" in task["title"]

    def test_counts_problems_across_accounts_without_naming_them(self, db_session, test_user,
                                                                 no_redis):
        _strategy(db_session, test_user, name="Secret Product")
        _strategy(db_session, _other_user(db_session))
        report = doctor.examine_system(db_session)
        assert _find(report, "pipelines_stuck")["count"] == 2
        assert "Secret Product" not in repr(report)

    def test_redis_unreachable_is_critical(self, db_session, monkeypatch):
        from app.integrations import plumbing

        class Down:
            def scan_iter(self, **_):
                raise ConnectionError("refused")

        monkeypatch.setattr(plumbing, "_redis", Down())
        assert "redis_unreachable" in _codes(doctor.examine_system(db_session))


# --------------------------------------------------------------------------
# API, schedule, CLI, migration
# --------------------------------------------------------------------------


class TestApi:
    def test_get_doctor(self, client, db_session, test_user, no_redis):
        _strategy(db_session, test_user)
        r = client.get("/doctor")
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "critical" and r.json()["can_fix"] is True

    def test_post_fix_runs_the_repairs(self, client, db_session, test_user, resumes, no_redis):
        strategy = _strategy(db_session, test_user)
        r = client.post("/doctor/fix")
        assert r.status_code == 200, r.text
        assert r.json()["applied"][0]["outcome"] == "applied"
        assert resumes == [str(strategy.id)]

    @pytest.mark.parametrize("role", ["sdr", "viewer"])
    def test_only_a_manager_or_owner_may_run_repairs(self, db_session, role):
        from fastapi import HTTPException
        from starlette.requests import Request

        from app.api.doctor import run_doctor_fixes

        req = Request({"type": "http", "headers": [], "method": "POST", "path": "/doctor/fix"})
        req.state.workspace_role = role
        with pytest.raises(HTTPException) as exc:
            run_doctor_fixes(req, db_session, None)
        assert exc.value.status_code == 403

    def test_the_admin_view_is_admin_only(self, client, db_session, test_user, no_redis):
        from app.core.redis_client import get_redis
        from app.main import app

        app.dependency_overrides[get_redis] = lambda: fakeredis.aioredis.FakeRedis()
        assert client.get("/admin/doctor").status_code == 403
        test_user.is_admin = True
        db_session.commit()
        r = client.get("/admin/doctor")
        assert r.status_code == 200, r.text
        assert "workers_down" in _codes(r.json())   # the fake Redis has no heartbeat


def test_the_sweep_runs_once_per_beat_burst():
    import app.workers.health_tasks  # noqa: F401 -- `include` modules load lazily
    from app.config import settings
    from app.workers.celery_app import celery_app

    entry = celery_app.conf.beat_schedule["doctor-sweep"]
    assert entry["task"] == "app.workers.health_tasks.doctor_sweep"
    assert entry["task"] in celery_app.tasks
    assert entry["schedule"].minute == set(range(1, 60, settings.beat_sweep_minutes))


def test_the_cli_renders_a_report(db_session, test_user, no_redis):
    from app.cli.doctor import render

    _strategy(db_session, test_user)
    text = render(doctor.examine_account(db_session, test_user.id), "Account")
    assert "Account: CRITICAL" in text and "[CRITICAL] [leads]" in text
    assert "Doctor will: resume stuck pipeline" in text


def _load_migration():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        "m0110", os.path.join(root, "alembic", "versions", "0110_doctor_actions.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_chain_has_one_head_built_on_0110_and_activation_targets_it():
    import re

    from scripts.activate_with_keys import TARGET_REVISION

    versions = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "alembic", "versions")
    revisions, parents = set(), set()
    for name in os.listdir(versions):
        if name.endswith(".py"):
            source = open(os.path.join(versions, name), encoding="utf-8").read()
            rev = re.search(r'^revision\s*=\s*"([^"]+)"', source, re.M)
            down = re.search(r'^down_revision\s*=\s*(\([^)]*\)|[^\n]+)', source, re.M)
            if rev:
                revisions.add(rev.group(1))
            if down:
                parents.update(re.findall(r'"([^"]+)"', down.group(1)))
    # Was "0110 is the only head" while it was. Two 0111 revisions now follow
    # it (0111_commissions, then 0111_add_qualifying_batch_stage); this keeps
    # the single-head check, that 0110 is a parent in the chain, and that the
    # activation script targets the head.
    heads = revisions - parents
    assert len(heads) == 1
    assert "0110_doctor_actions" in parents
    assert {TARGET_REVISION} == heads


def test_the_migration_creates_exactly_the_model_table(tmp_path):
    def describe(inspector):
        return ({c["name"]: (str(c["type"]), c["nullable"])
                 for c in inspector.get_columns("doctor_actions")},
                {i["name"]: i["column_names"] for i in inspector.get_indexes("doctor_actions")},
                sorted((fk["referred_table"], tuple(fk["constrained_columns"]))
                       for fk in inspector.get_foreign_keys("doctor_actions")))

    models = sa.create_engine(f"sqlite:///{tmp_path / 'models.db'}")
    Base.metadata.create_all(models)
    migrated = sa.create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    module = _load_migration()
    assert (module.revision, module.down_revision) == ("0110_doctor_actions",
                                                       "0109_business_datasets")
    with migrated.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id CHAR(32) PRIMARY KEY)"))
        conn.execute(sa.text("CREATE TABLE strategies (id CHAR(32) PRIMARY KEY)"))
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
    assert describe(sa.inspect(migrated)) == describe(sa.inspect(models))
