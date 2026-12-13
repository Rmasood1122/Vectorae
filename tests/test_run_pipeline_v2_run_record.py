"""Run Pipeline v2 wiring, point 1: the run record and the kickoff mails
(app/services/pipeline_run.py run; docs/features/run-pipeline-v2-orchestrator.md
and run-pipeline-v2-run-notice.md).

OFF IS UNCHANGED: with `run_notice_enabled` and `run_weekly_digest_enabled`
at their defaults, `run` enters none of the record, claim or notice code,
writes no row of theirs, mails nobody, and returns the dict it returned
before -- no `run_id`.

ON: the record is committed BEFORE the first step (M-110), closed at the end
(also when a step failed or the run raised), the kickoff goes to the owner and
every manager once per run, and neither a record nor a mail that fails ever
fails the run.

Offline: the in-process mailbox (R-S6), pinned clocks (M-69), synthetic
example.com people (R-S5), logs read from caplog AND structlog (M-108).
"""

from __future__ import annotations

import inspect
import logging
import re
from pathlib import Path

import pytest
import structlog
from sqlalchemy import func, select

from app.config import settings
from app.core.exceptions import ComplianceError
from app.db import models as m
from app.services import pipeline_claims, pipeline_run, run_notice, system_settings
from app.services.pipeline_stages import record
from tests.test_pipeline_run import (  # noqa: F401  (fixtures used by name)
    NOW,
    _run,
    _stand,
    advances,
    chains,
    clock,
    sends,
    with_icp,
)

ROOT = Path(__file__).resolve().parents[1]
OWNER_MAIL = "owner-v2@example.com"
MANAGER_MAIL = "manager-v2@example.com"


@pytest.fixture(autouse=True)
def _memory_transport(monkeypatch):
    monkeypatch.setattr(settings, "email_provider", "memory")
    monkeypatch.setattr(settings, "frontend_url", "https://app.example.com")


@pytest.fixture()
def owner(db_session, test_user) -> m.User:
    test_user.email = OWNER_MAIL
    test_user.full_name = "Olive Owner"
    db_session.commit()
    return test_user


@pytest.fixture()
def manager(db_session, owner) -> m.User:
    user = m.User(email=MANAGER_MAIL, password_hash="x", email_verified=True,
                  full_name="Max Manager")
    db_session.add(user)
    db_session.flush()
    ws = m.Workspace(name="Synthetic workspace", slug="synthetic-v2", owner_user_id=owner.id)
    db_session.add(ws)
    db_session.flush()
    db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="manager"))
    db_session.commit()
    return user


def _on(db, *keys) -> None:
    for key in keys:
        system_settings.set(db, key, True)
    db.commit()


def _count(db, model) -> int:
    return db.execute(select(func.count(model.id))).scalar_one()


def _runs(db) -> list[m.PipelineRun]:
    db.expire_all()
    return list(db.execute(select(m.PipelineRun).order_by(m.PipelineRun.started_at)).scalars())


# --------------------------------------------------------------------------
# Off is unchanged
# --------------------------------------------------------------------------


class V2Entered(AssertionError):
    """Record, claim or notice code ran while both switches were off."""


@pytest.fixture()
def tripwires(monkeypatch) -> list[str]:
    entered: list[str] = []
    for module, names in ((record, ("start", "finish")),
                          (run_notice, ("send_kickoff", "deliver")),
                          (pipeline_claims, ("claim", "release", "for_run")),
                          (pipeline_run, ("_record_finish", "_kickoff"))):
        for name in names:
            def trip(*_a, _where=f"{module.__name__}.{name}", **_k):
                entered.append(_where)
                raise V2Entered(_where)
            monkeypatch.setattr(module, name, trip)
    return entered


class TestOffIsUnchanged:
    def test_both_switches_default_to_off(self, db_session):
        assert system_settings.DEFAULTS[pipeline_run.NOTICE_FLAG][0] is False
        assert system_settings.DEFAULTS[pipeline_run.DIGEST_FLAG][0] is False
        assert pipeline_run._flag(db_session, pipeline_run.NOTICE_FLAG) is False

    def test_a_run_enters_nothing_writes_nothing_and_mails_nobody(
            self, db_session, owner, manager, verified_strategy, with_icp, chains,
            tripwires, mailbox):
        steps: list[dict] = []
        real = pipeline_run._run_steps

        def spy(*args, **kwargs):
            out = real(*args, **kwargs)
            steps.append(dict(out))
            return out
        pipeline_run._run_steps, restore = spy, real
        try:
            result = pipeline_run.run(db_session, verified_strategy, owner, now=NOW)
        finally:
            pipeline_run._run_steps = restore

        assert tripwires == []
        assert result == steps[0], "run() returns _run_steps' own dict, untouched"
        assert "run_id" not in result
        assert result["sourcing"] == "started" and len(chains) == 1
        assert _count(db_session, m.PipelineRun) == 0
        assert _count(db_session, m.PipelineClaim) == 0
        assert mailbox == []

    def test_the_route_answers_as_before(self, client, db_session, verified_strategy,
                                         with_icp, tripwires, mailbox):
        r = _run(client, verified_strategy)

        assert r.status_code == 202, r.text
        assert "run_id" not in r.json() and r.json()["sourcing"] == "started"
        assert tripwires == [] and mailbox == []
        assert _count(db_session, m.PipelineRun) == 0

    @pytest.mark.parametrize("junk", ["true", 1, "yes", None, {"v": True}])
    def test_a_junk_settings_row_is_still_off(self, db_session, owner, verified_strategy,
                                              with_icp, tripwires, mailbox, junk):
        """Only a stored boolean true is on (M-82)."""
        for key in (pipeline_run.NOTICE_FLAG, pipeline_run.DIGEST_FLAG):
            db_session.add(m.SystemSetting(key=key, value_json={"v": junk}))
        db_session.commit()

        result = pipeline_run.run(db_session, verified_strategy, owner, now=NOW)

        assert "run_id" not in result and tripwires == [] and mailbox == []
        assert _count(db_session, m.PipelineRun) == 0

    def test_naming_the_trigger_changes_nothing_while_off(
            self, db_session, owner, verified_strategy, with_icp, tripwires, mailbox):
        with pipeline_run.triggered_by(record.TRIGGER_SCHEDULE):
            result = pipeline_run.run(db_session, verified_strategy, owner, now=NOW)

        assert "run_id" not in result and tripwires == []
        assert _count(db_session, m.PipelineRun) == 0


# --------------------------------------------------------------------------
# On: the record
# --------------------------------------------------------------------------


class TestTheRecord:
    def test_the_row_is_committed_before_the_first_step(
            self, db_session, owner, verified_strategy, with_icp, monkeypatch):
        _on(db_session, pipeline_run.NOTICE_FLAG)
        seen: list[tuple] = []
        real = pipeline_run._run_steps

        def spy(db, *args, **kwargs):
            db.rollback()       # only what was COMMITTED survives this
            seen.extend(db.execute(
                select(m.PipelineRun.status, m.PipelineRun.finished_at)).all())
            return real(db, *args, **kwargs)
        monkeypatch.setattr(pipeline_run, "_run_steps", spy)

        pipeline_run.run(db_session, verified_strategy, owner, now=NOW)

        assert seen == [(record.RUNNING, None)]

    def test_a_clean_run_is_closed_completed_with_counts_only(
            self, db_session, owner, verified_strategy, with_icp):
        _on(db_session, pipeline_run.NOTICE_FLAG)

        result = pipeline_run.run(db_session, verified_strategy, owner, now=NOW)

        (row,) = _runs(db_session)
        assert result["run_id"] == str(row.id)
        assert row.status == record.COMPLETED and row.finished_at is not None
        assert row.error is None and row.trigger_source == record.TRIGGER_MANUAL
        assert row.strategy_id == verified_strategy.id
        assert row.started_by_user_id == owner.id
        assert row.summary_json["sourcing"] == "started"
        assert row.summary_json["errors"] == [] and row.summary_json["ok"] is True
        # Codes and counts: no sentence, no name, no address (R-S5).
        for value in row.summary_json.values():
            assert value is None or isinstance(value, (bool, int, list)) or (
                isinstance(value, str) and re.fullmatch(r"[a-z_]+", value)), value

    def test_a_failed_step_closes_the_run_failed_and_names_the_step(
            self, db_session, owner, verified_strategy, with_icp, monkeypatch):
        _on(db_session, pipeline_run.NOTICE_FLAG)

        def boom(*_a, **_k):
            raise RuntimeError("provider said lena@leadco.example is unknown")
        monkeypatch.setattr(pipeline_run, "_source", boom)

        result = pipeline_run.run(db_session, verified_strategy, owner, now=NOW)

        (row,) = _runs(db_session)
        assert result["ok"] is False and "sourcing" in result["errors"]
        assert row.status == record.FAILED and row.error == "steps failed: sourcing"
        assert "leadco" not in (row.error or "")

    def test_a_run_that_raises_is_closed_failed_and_still_raises(
            self, db_session, owner, verified_strategy, with_icp, monkeypatch, mailbox):
        """A ComplianceError is never swallowed (R-L6); the record still ends."""
        _on(db_session, pipeline_run.NOTICE_FLAG)

        def refuse(*_a, **_k):
            raise ComplianceError("no lawful basis for lena@leadco.example")
        monkeypatch.setattr(pipeline_run, "_run_steps", refuse)

        with pytest.raises(ComplianceError):
            pipeline_run.run(db_session, verified_strategy, owner, now=NOW)

        (row,) = _runs(db_session)
        assert row.status == record.FAILED and row.finished_at is not None
        assert row.error == "raised: ComplianceError"
        assert mailbox == [], "no kickoff for a run that raised"

    def test_a_record_that_cannot_be_written_never_stops_the_run(
            self, db_session, owner, verified_strategy, with_icp, chains, monkeypatch, mailbox):
        _on(db_session, pipeline_run.NOTICE_FLAG)

        def broken(*_a, **_k):
            raise RuntimeError("table missing")
        monkeypatch.setattr(record, "start", broken)

        result = pipeline_run.run(db_session, verified_strategy, owner, now=NOW)

        assert result["sourcing"] == "started" and len(chains) == 1
        assert "run_id" not in result and mailbox == []
        assert _count(db_session, m.PipelineRun) == 0

    def test_the_digest_switch_alone_records_the_run_and_mails_nobody(
            self, db_session, owner, verified_strategy, with_icp, mailbox):
        """The weekly update counts its weeks from the first recorded run."""
        _on(db_session, pipeline_run.DIGEST_FLAG)

        result = pipeline_run.run(db_session, verified_strategy, owner, now=NOW)

        assert "run_id" in result and len(_runs(db_session)) == 1
        assert mailbox == [] and _count(db_session, m.PipelineClaim) == 0


# --------------------------------------------------------------------------
# On: who asked for the run
# --------------------------------------------------------------------------


class TestTheTrigger:
    def test_the_route_is_manual(self, client, db_session, test_user, verified_strategy,
                                 with_icp):
        _on(db_session, pipeline_run.DIGEST_FLAG)

        r = _run(client, verified_strategy)

        (row,) = _runs(db_session)
        assert r.status_code == 202 and r.json()["run_id"] == str(row.id)
        assert row.trigger_source == record.TRIGGER_MANUAL
        assert row.started_by_user_id == test_user.id

    @pytest.mark.parametrize("trigger", record.TRIGGERS)
    def test_a_named_trigger_is_what_is_recorded(self, db_session, owner, verified_strategy,
                                                 with_icp, trigger):
        _on(db_session, pipeline_run.DIGEST_FLAG)

        with pipeline_run.triggered_by(trigger):
            pipeline_run.run(db_session, verified_strategy, owner, now=NOW)
        pipeline_run.run(db_session, verified_strategy, owner, now=NOW)

        first, second = _runs(db_session)
        assert {first.trigger_source, second.trigger_source} == {trigger, "manual"}

    def test_the_connector_and_the_schedule_name_themselves(self):
        """Both call the one service inside `triggered_by`, so route, tools and
        schedule cannot drift apart (M-93)."""
        from app.mcp.tools import campaigns
        from app.workers import pipeline_schedule_tasks

        tool = inspect.getsource(campaigns.run_pipeline_tool)
        sweep = inspect.getsource(pipeline_schedule_tasks.pipeline_schedule_run_due)
        assert re.search(r'triggered_by\("connector"\):\s+result = pipeline_run\.run\(', tool)
        assert re.search(r'triggered_by\("schedule"\):\s+pipeline_run\.run\(', sweep)
        assert {"connector", "schedule"} <= set(record.TRIGGERS)
        # Neither tool module starts a run any other way.
        for path in ("app/mcp/tools/campaigns.py", "app/mcp/tools/workspace_operations.py"):
            source = (ROOT / path).read_text(encoding="utf-8")
            assert source.count("pipeline_run.run(") == (1 if "campaigns" in path else 0)


# --------------------------------------------------------------------------
# On: the kickoff mails
# --------------------------------------------------------------------------


class TestTheKickoff:
    def test_the_owner_and_the_manager_each_get_their_own_mail(
            self, db_session, owner, manager, verified_strategy, with_icp, mailbox):
        _on(db_session, pipeline_run.NOTICE_FLAG)

        result = pipeline_run.run(db_session, verified_strategy, owner, now=NOW)

        mails = {msg["to"]: msg for msg in mailbox}
        assert set(mails) == {OWNER_MAIL, MANAGER_MAIL} and len(mailbox) == 2
        assert mails[OWNER_MAIL]["text"] != mails[MANAGER_MAIL]["text"]
        for msg in mailbox:
            assert result["run_id"] in msg["text"]
            assert "search for up to" in msg["text"]
        keys = pipeline_claims.keys(db_session, pipeline_claims.SCOPE_RUN, result["run_id"])
        assert keys == sorted(["kickoff:owner", f"kickoff:manager:{manager.id}"])

    def test_with_no_manager_the_owner_alone_is_told_once(
            self, db_session, owner, verified_strategy, with_icp, mailbox):
        _on(db_session, pipeline_run.NOTICE_FLAG)

        pipeline_run.run(db_session, verified_strategy, owner, now=NOW)

        assert [msg["to"] for msg in mailbox] == [OWNER_MAIL]

    def test_a_repeat_for_the_same_run_mails_nobody_twice(
            self, db_session, owner, manager, verified_strategy, with_icp, mailbox):
        _on(db_session, pipeline_run.NOTICE_FLAG)
        result = pipeline_run.run(db_session, verified_strategy, owner, now=NOW)
        (row,) = _runs(db_session)
        assert len(mailbox) == 2

        pipeline_run._kickoff(db_session, verified_strategy, owner, row.id, row.started_at,
                              row.trigger_source, result)

        assert len(mailbox) == 2

    def test_a_mail_that_fails_never_fails_the_run_and_frees_its_slot(
            self, db_session, owner, manager, verified_strategy, with_icp, chains,
            mailbox, monkeypatch):
        _on(db_session, pipeline_run.NOTICE_FLAG)
        real = run_notice.send_email

        def flaky(*, to, subject, html, text):
            if to == MANAGER_MAIL:
                raise RuntimeError(f"550 rejected {to}")
            return real(to=to, subject=subject, html=html, text=text)
        monkeypatch.setattr(run_notice, "send_email", flaky)

        result = pipeline_run.run(db_session, verified_strategy, owner, now=NOW)

        assert result["ok"] is True and len(chains) == 1
        assert [msg["to"] for msg in mailbox] == [OWNER_MAIL]
        (row,) = _runs(db_session)
        assert row.status == record.COMPLETED
        assert pipeline_claims.keys(db_session, pipeline_claims.SCOPE_RUN,
                                    row.id) == ["kickoff:owner"]
        # The manager's slot was given back: a repeat mails the manager alone.
        monkeypatch.setattr(run_notice, "send_email", real)
        pipeline_run._kickoff(db_session, verified_strategy, owner, row.id, row.started_at,
                              row.trigger_source, result)
        assert [msg["to"] for msg in mailbox] == [OWNER_MAIL, MANAGER_MAIL]

    def test_a_notice_that_blows_up_never_fails_the_run(
            self, db_session, owner, verified_strategy, with_icp, chains, monkeypatch):
        _on(db_session, pipeline_run.NOTICE_FLAG)

        def boom(*_a, **_k):
            raise RuntimeError("template broke")
        monkeypatch.setattr(run_notice, "send_kickoff", boom)

        result = pipeline_run.run(db_session, verified_strategy, owner, now=NOW)

        assert result["ok"] is True and len(chains) == 1 and "run_id" in result

    def test_nothing_private_reaches_a_log_line(
            self, db_session, owner, manager, verified_strategy, with_icp, mailbox,
            monkeypatch, caplog):
        _on(db_session, pipeline_run.NOTICE_FLAG)

        def refuse(*, to, subject, html, text):
            raise RuntimeError(f"550 rejected {to}")
        monkeypatch.setattr(run_notice, "send_email", refuse)

        with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
            pipeline_run.run(db_session, verified_strategy, owner, now=NOW)

        logged = caplog.text + repr(events)
        for private in (OWNER_MAIL, MANAGER_MAIL, "Olive Owner", "Max Manager", "550 rejected"):
            assert private not in logged, private
