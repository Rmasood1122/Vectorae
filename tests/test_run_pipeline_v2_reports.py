"""Run Pipeline v2 wiring, point 2: the three scheduled reports
(app/workers/run_report_tasks.py; one beat entry each in
app/workers/celery_app.py).

OFF IS UNCHANGED: with each task's switch at its default the task returns
`{"status": "disabled"}` after one settings read. No strategy is read, no
claim is taken, no service is entered, no row is written, nobody is mailed.

ON: once per strategy per period (a claim under SCOPE_STRATEGY, taken before
the report is built, M-110); the health report is a report and writes nothing
to a message; the audit goes to managers, or the owner when there is none,
runs on a session of its own and may pause a campaign and nothing else.

Offline: in-process mailbox (R-S6), pinned clocks and pinned row timestamps
(M-69), synthetic example.com people (R-S5), logs read from caplog AND
structlog (M-108).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import pytest
import structlog
from sqlalchemy import select

from app.config import settings
from app.db import models as m
from app.services import (
    audit_panel,
    pipeline_claims,
    run_weekly_digest,
    send_health_rca,
    system_settings,
)
from app.workers import run_report_tasks as tasks
from app.workers.celery_app import celery_app
from tests.test_audit_panel import NOW as AUDIT_NOW
from tests.test_audit_panel import _every_row, build_tenant

STARTED = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
HEALTH_NOW = datetime(2026, 12, 16, 12, 3, tzinfo=timezone.utc)     # a Wednesday
TASKS = {
    "weekly_run_digest": ("run-weekly-digest", tasks.weekly_digest_impl, tasks.DIGEST_FLAG),
    "send_health_report": ("send-health-report", tasks.send_health_impl, tasks.HEALTH_FLAG),
    "strategy_audit_panel": ("strategy-audit-panel", tasks.audit_panel_impl, tasks.AUDIT_FLAG),
}


@pytest.fixture(autouse=True)
def _memory_transport(monkeypatch):
    monkeypatch.setattr(settings, "email_provider", "memory")
    monkeypatch.setattr(settings, "frontend_url", "https://app.example.com")


def _on(db, *keys) -> None:
    for key in keys:
        system_settings.set(db, key, True)
    db.commit()


def _manager(db, tenant, label="manager") -> m.User:
    tag = tenant["user"].email.split("@")[0]
    user = m.User(email=f"{label}-{tag}@example.com", password_hash="x", email_verified=True,
                  full_name="Max Manager")
    db.add(user)
    db.flush()
    ws = db.execute(select(m.Workspace).where(
        m.Workspace.owner_user_id == tenant["user"].id)).scalar_one_or_none()
    if ws is None:
        ws = m.Workspace(name="Synthetic workspace", slug=f"ws-{tag}",
                         owner_user_id=tenant["user"].id)
        db.add(ws)
        db.flush()
    db.add(m.WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="manager",
                             created_at=STARTED - timedelta(days=30)))
    db.commit()
    return user


@pytest.fixture()
def tenant(db_session):
    built = build_tenant(db_session, "a")
    db_session.commit()
    return built


def _claims(db, strategy_id) -> list[str]:
    return sorted(pipeline_claims.keys(db, pipeline_claims.SCOPE_STRATEGY, strategy_id, ""))


def _to(mailbox) -> list[str]:
    return sorted(mail["to"] for mail in mailbox)


# --------------------------------------------------------------------------
# The schedule
# --------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(TASKS))
def test_each_task_has_exactly_one_beat_entry_a_route_and_a_registration(name):
    full = f"app.workers.run_report_tasks.{name}"
    entries = [key for key, entry in celery_app.conf.beat_schedule.items()
               if entry["task"] == full]
    assert entries == [TASKS[name][0]]
    assert full in celery_app.tasks
    assert celery_app.conf.task_routes["app.workers.run_report_tasks.*"] == {"queue": "default"}
    assert celery_app.tasks[full].max_retries == 0


def test_every_switch_is_off_by_default(db_session):
    for key in (tasks.DIGEST_FLAG, tasks.HEALTH_FLAG, tasks.HEALTH_MODEL_FLAG,
                tasks.AUDIT_FLAG, tasks.AUDIT_MODEL_FLAG):
        assert system_settings.DEFAULTS[key][0] is False
        assert system_settings.get(db_session, key) is False


# --------------------------------------------------------------------------
# Off is unchanged
# --------------------------------------------------------------------------


class V2Entered(AssertionError):
    """Report code ran while its switch was off."""


@pytest.fixture()
def tripwires(monkeypatch) -> list[str]:
    entered: list[str] = []
    wires = ((tasks, ("sending_strategies", "last_audited", "_mail", "_release")),
             (pipeline_claims, ("claim", "release", "keys")),
             (run_weekly_digest, ("send_weekly",)),
             (send_health_rca, ("build_report",)),
             (audit_panel, ("run_panel", "due")))
    for module, names in wires:
        for name in names:
            def trip(*_a, _n=f"{module.__name__}.{name}", **_k):
                entered.append(_n)
                raise V2Entered(_n)
            monkeypatch.setattr(module, name, trip)
    return entered


class TestOffIsUnchanged:
    @pytest.mark.parametrize("name", sorted(TASKS))
    def test_a_disabled_task_reads_nothing_writes_nothing_and_mails_nobody(
            self, db_session, tenant, tripwires, mailbox, fake_claude, name):
        db_session.add(m.PipelineRun(strategy_id=tenant["strategy"].id,
                                     started_by_user_id=tenant["user"].id, trigger_source="manual", status="completed",
                                     started_at=STARTED))
        db_session.commit()
        _manager(db_session, tenant)
        before = _every_row(db_session)
        result = TASKS[name][1](db_session, AUDIT_NOW + timedelta(days=30))
        assert result == {"status": "disabled"}
        assert tripwires == []
        assert _every_row(db_session) == before
        assert list(mailbox) == []

    @pytest.mark.parametrize("name", sorted(TASKS))
    def test_one_switch_does_not_turn_on_another_task(
            self, db_session, tenant, tripwires, mailbox, name):
        others = [flag for key, (_, _, flag) in TASKS.items() if key != name]
        _on(db_session, *others, tasks.HEALTH_MODEL_FLAG, tasks.AUDIT_MODEL_FLAG)
        assert TASKS[name][1](db_session, AUDIT_NOW) == {"status": "disabled"}
        assert tripwires == [] and list(mailbox) == []

    @pytest.mark.parametrize("junk", [{"v": "true"}, {"v": 1}, {"v": None}, "true", 1])
    def test_only_a_stored_true_is_on(self, db_session, tenant, tripwires, junk):
        for _, _, flag in TASKS.values():
            db_session.merge(m.SystemSetting(key=flag, value_json=junk))
        db_session.commit()
        for _, impl, _ in TASKS.values():
            assert impl(db_session, AUDIT_NOW) == {"status": "disabled"}
        assert tripwires == []

    def test_the_celery_tasks_return_disabled_too(self, db_session, monkeypatch, tripwires):
        import contextlib

        from app.db import base

        monkeypatch.setattr(base, "SessionLocal", lambda: contextlib.nullcontext(db_session))
        monkeypatch.setattr(contextlib, "closing", lambda thing: thing)
        for name in TASKS:
            assert getattr(tasks, name)() == {"status": "disabled"}
        assert tripwires == []


# --------------------------------------------------------------------------
# The weekly update
# --------------------------------------------------------------------------


class TestWeeklyDigest:
    @pytest.fixture()
    def recorded(self, db_session, tenant):
        for n in (0, 2):        # Run Pipeline pressed twice: still one clock, one update
            db_session.add(m.PipelineRun(strategy_id=tenant["strategy"].id,
                                         started_by_user_id=tenant["user"].id, trigger_source="manual", status="completed",
                                         started_at=STARTED + timedelta(days=n)))
        db_session.commit()
        _on(db_session, tasks.DIGEST_FLAG)
        return tenant

    def test_no_update_before_a_week_has_passed(self, db_session, recorded, mailbox):
        result = tasks.weekly_digest_impl(db_session, STARTED + timedelta(days=6))
        assert result["status"] == "ran" and result["strategies"] == 1
        assert list(mailbox) == []

    def test_one_update_a_week_per_reader_however_often_the_sweep_runs(
            self, db_session, recorded, mailbox):
        manager = _manager(db_session, recorded)
        when = STARTED + timedelta(days=7, hours=3)
        tasks.weekly_digest_impl(db_session, when)
        assert _to(mailbox) == sorted([recorded["user"].email, manager.email])
        claimed = _claims(db_session, recorded["strategy"].id)
        assert len(claimed) == 2
        tasks.weekly_digest_impl(db_session, when + timedelta(hours=1))
        tasks.weekly_digest_impl(db_session, when + timedelta(days=1))
        assert len(mailbox) == 2
        assert _claims(db_session, recorded["strategy"].id) == claimed
        tasks.weekly_digest_impl(db_session, STARTED + timedelta(days=14, hours=3))
        assert len(mailbox) == 4

    def test_a_strategy_with_no_recorded_run_gets_nothing(self, db_session, tenant, mailbox):
        _on(db_session, tasks.DIGEST_FLAG)
        result = tasks.weekly_digest_impl(db_session, STARTED + timedelta(days=30))
        assert result["strategies"] == 0 and list(mailbox) == []

    def test_one_strategy_that_fails_does_not_cost_the_next(
            self, db_session, recorded, mailbox, monkeypatch):
        other = build_tenant(db_session, "b")
        db_session.add(m.PipelineRun(strategy_id=other["strategy"].id,
                                     started_by_user_id=other["user"].id, trigger_source="manual", status="completed",
                                     started_at=STARTED))
        db_session.commit()
        real = run_weekly_digest.send_weekly

        def flaky(db, strategy, **kw):
            if strategy.id == recorded["strategy"].id:
                raise RuntimeError("synthetic failure naming owner-a@example.com")
            return real(db, strategy, **kw)

        monkeypatch.setattr(run_weekly_digest, "send_weekly", flaky)
        result = tasks.weekly_digest_impl(db_session, STARTED + timedelta(days=8))
        assert result["errors"] == 1
        assert _to(mailbox) == [other["user"].email]


# --------------------------------------------------------------------------
# Weekly send health
# --------------------------------------------------------------------------


class TestSendHealth:
    def test_the_week_is_the_last_finished_iso_week_whatever_day_the_sweep_runs(self):
        monday = datetime(2026, 12, 14, tzinfo=timezone.utc)
        for day in range(7):
            assert tasks.health_week(monday + timedelta(days=day, hours=12)) == (
                monday, "2026W50")
        assert tasks.health_week(monday + timedelta(days=7))[1] == "2026W51"

    def test_an_unhealthy_week_is_reported_once_to_the_owner_and_every_manager(
            self, db_session, tenant, mailbox, fake_claude):
        manager = _manager(db_session, tenant)
        _on(db_session, tasks.HEALTH_FLAG)
        result = tasks.send_health_impl(db_session, HEALTH_NOW)
        assert result["reported"] == 1 and result["week"] == "2026W50"
        assert _to(mailbox) == sorted([tenant["user"].email, manager.email])
        assert fake_claude.completions == 0, "the model half has its own switch"
        assert _claims(db_session, tenant["strategy"].id) == ["health:2026W50"]
        again = tasks.send_health_impl(db_session, HEALTH_NOW + timedelta(days=2))
        assert again["already_done"] == 1 and again["reported"] == 0
        assert len(mailbox) == 2

    def test_a_healthy_week_mails_nobody(self, db_session, tenant, mailbox, monkeypatch):
        _on(db_session, tasks.HEALTH_FLAG)
        monkeypatch.setattr(send_health_rca, "build_report", lambda *a, **k: None)
        result = tasks.send_health_impl(db_session, HEALTH_NOW)
        assert result["healthy"] == 1 and list(mailbox) == []
        assert _claims(db_session, tenant["strategy"].id) == ["health:2026W50"]

    def test_it_is_a_report_and_never_a_gate(self, db_session, tenant, mailbox):
        """Owner answer 7: nothing is held, moved or paused by the health check."""
        _on(db_session, tasks.HEALTH_FLAG)
        before = _every_row(db_session)
        tasks.send_health_impl(db_session, HEALTH_NOW)
        after = _every_row(db_session)
        changed = {name for name in before if before[name] != after[name]}
        assert changed == {"pipeline_claims"}, changed
        assert len(mailbox) == 1

    def test_the_model_is_asked_only_when_its_own_switch_is_on(
            self, db_session, tenant, monkeypatch):
        seen = []
        real = send_health_rca.build_report

        def spy(*a, **k):
            seen.append(k["use_model"])
            return real(*a, **{**k, "use_model": False})

        monkeypatch.setattr(send_health_rca, "build_report", spy)
        _on(db_session, tasks.HEALTH_FLAG)
        tasks.send_health_impl(db_session, HEALTH_NOW)
        _on(db_session, tasks.HEALTH_MODEL_FLAG)
        tasks.send_health_impl(db_session, HEALTH_NOW + timedelta(days=7))
        assert seen == [False, True]

    def test_a_mail_that_fails_gives_the_slot_back_for_the_next_sweep(
            self, db_session, tenant, mailbox, monkeypatch):
        from app.services import email_sender

        _on(db_session, tasks.HEALTH_FLAG)
        real = email_sender.send_email

        def down(**_k):
            raise RuntimeError("synthetic gateway failure")

        monkeypatch.setattr(email_sender, "send_email", down)
        result = tasks.send_health_impl(db_session, HEALTH_NOW)
        assert result["mail_failed"] == 1
        assert _claims(db_session, tenant["strategy"].id) == []
        monkeypatch.setattr(email_sender, "send_email", real)
        assert tasks.send_health_impl(db_session, HEALTH_NOW)["reported"] == 1
        assert len(mailbox) == 1

    def test_nobody_mailable_means_no_mail_and_no_slot_kept(self, db_session, tenant, mailbox):
        tenant["user"].email_verified = False
        db_session.commit()
        _on(db_session, tasks.HEALTH_FLAG)
        result = tasks.send_health_impl(db_session, HEALTH_NOW)
        assert result["no_recipient"] == 1 and list(mailbox) == []
        assert _claims(db_session, tenant["strategy"].id) == []

    def test_a_strategy_with_no_active_sequence_or_a_stopped_campaign_is_skipped(
            self, db_session, tenant, mailbox):
        stopped = build_tenant(db_session, "s")
        stopped["strategy"].campaign_state = "stopped"
        idle = build_tenant(db_session, "i")
        for seq in db_session.execute(select(m.Sequence).where(
                m.Sequence.strategy_id == idle["strategy"].id)).scalars():
            seq.status = m.SequenceStatus.DRAFT
        paused = build_tenant(db_session, "p")
        paused["strategy"].campaign_state = "paused_manual"
        db_session.commit()
        ids = {sid for sid, _ in tasks.sending_strategies(db_session)}
        assert ids == {tenant["strategy"].id, paused["strategy"].id}
        owners = dict(tasks.sending_strategies(db_session))
        assert owners[paused["strategy"].id] == paused["user"].id

    def test_each_account_gets_only_its_own_report(self, db_session, tenant, mailbox):
        other = build_tenant(db_session, "b", sent_in_window=40)
        db_session.commit()
        _on(db_session, tasks.HEALTH_FLAG)
        tasks.send_health_impl(db_session, HEALTH_NOW)
        assert _to(mailbox) == sorted([tenant["user"].email, other["user"].email])


# --------------------------------------------------------------------------
# The audit panel
# --------------------------------------------------------------------------


class TestAuditPanel:
    @pytest.fixture()
    def audited(self, db_session, tenant, queued_jobs):
        _on(db_session, tasks.AUDIT_FLAG)
        return tenant

    def _sweep(self, db, now=AUDIT_NOW, **kw):
        import contextlib

        kw.setdefault("session_factory", lambda: contextlib.nullcontext(db))
        return tasks.audit_panel_impl(db, now, **kw)

    @pytest.fixture(autouse=True)
    def _shared_session(self, monkeypatch):
        """The suite's one in-memory session stands in for the panel's own;
        `closing` must not close it."""
        import contextlib

        monkeypatch.setattr(tasks.contextlib, "closing", lambda thing: thing)
        assert contextlib.closing is tasks.contextlib.closing

    def test_the_report_goes_to_the_owner_when_there_is_no_manager(
            self, db_session, audited, mailbox):
        result = self._sweep(db_session)
        assert result["audited"] == 1 and result["mailed"] == 1
        assert _to(mailbox) == [audited["user"].email]
        assert mailbox[0]["subject"].startswith("Vectorae strategy audit")

    def test_the_report_goes_to_the_managers_and_not_the_owner_when_there_are_any(
            self, db_session, audited, mailbox):
        first = _manager(db_session, audited, "manager1")
        second = _manager(db_session, audited, "manager2")
        self._sweep(db_session)
        assert _to(mailbox) == sorted([first.email, second.email])

    def test_it_runs_every_three_days_and_not_between(self, db_session, audited, mailbox):
        self._sweep(db_session)
        assert _claims(db_session, audited["strategy"].id) == ["audit:2026-12-13"]
        assert tasks.last_audited(db_session, audited["strategy"].id) == datetime(
            2026, 12, 13, tzinfo=timezone.utc)
        assert self._sweep(db_session)["not_due"] == 1
        assert self._sweep(db_session, AUDIT_NOW + timedelta(days=2))["not_due"] == 1
        assert len(mailbox) == 1
        later = self._sweep(db_session, AUDIT_NOW + timedelta(days=3))
        assert later["audited"] == 1 and len(mailbox) == 2

    def test_a_slot_already_taken_today_is_not_audited_twice(self, db_session, audited,
                                                             mailbox, monkeypatch):
        monkeypatch.setattr(tasks, "last_audited", lambda *_a: None)   # two beats, one moment
        pipeline_claims.claim(db_session, pipeline_claims.SCOPE_STRATEGY,
                              audited["strategy"].id, "audit:2026-12-13")
        assert self._sweep(db_session)["already_done"] == 1
        assert list(mailbox) == []

    def test_it_may_pause_the_campaign_and_changes_nothing_else(
            self, db_session, audited, mailbox, queued_jobs):
        before = _every_row(db_session)
        result = self._sweep(db_session)
        after = _every_row(db_session)
        changed = {name for name in before if before[name] != after[name]}
        assert changed == {"strategies", "pipeline_claims"}, changed
        assert result["paused"] == 1
        strategy = db_session.get(m.Strategy, audited["strategy"].id)
        assert strategy.campaign_state == "paused_manual"
        assert "Paused this campaign" in mailbox[0]["text"]

    def test_the_panel_is_told_it_may_act_and_runs_on_the_factory_session(
            self, db_session, audited, monkeypatch):
        seen = {}
        real = audit_panel.run_panel

        def spy(db, strategy_id, owner_id, **kw):
            seen.update(kw, db=db, owner=owner_id)
            return real(db, strategy_id, owner_id, **kw)

        monkeypatch.setattr(audit_panel, "run_panel", spy)
        marker = object()
        made = []

        def factory():
            import contextlib

            made.append(marker)
            return contextlib.nullcontext(db_session)

        self._sweep(db_session, session_factory=factory)
        assert made == [marker], "one session of its own per panel"
        assert seen["actions_enabled"] is True and seen["use_model"] is False
        assert seen["owner"] == audited["user"].id
        assert seen["recipient"].role == audit_panel.contract.ROLE_OWNER

    def test_a_panel_that_raises_gives_its_slot_back(self, db_session, audited, mailbox,
                                                     monkeypatch):
        def boom(*_a, **_k):
            raise RuntimeError("synthetic failure naming owner-a@example.com")

        monkeypatch.setattr(audit_panel, "run_panel", boom)
        result = self._sweep(db_session)
        assert result["errors"] == 1 and result["audited"] == 0
        assert _claims(db_session, audited["strategy"].id) == []
        assert list(mailbox) == []

    def test_a_failed_mail_keeps_the_slot_so_the_panel_cannot_act_twice(
            self, db_session, audited, monkeypatch):
        from app.services import email_sender

        def down(**_k):
            raise RuntimeError("synthetic gateway failure")

        monkeypatch.setattr(email_sender, "send_email", down)
        result = self._sweep(db_session)
        assert result["mail_failed"] == 1 and result["audited"] == 1
        assert _claims(db_session, audited["strategy"].id) == ["audit:2026-12-13"]


# --------------------------------------------------------------------------
# Logs
# --------------------------------------------------------------------------


def test_nothing_private_reaches_a_log_line(db_session, tenant, mailbox, caplog,
                                            monkeypatch, queued_jobs):
    import contextlib

    manager = _manager(db_session, tenant)
    db_session.add(m.PipelineRun(strategy_id=tenant["strategy"].id,
                                 started_by_user_id=tenant["user"].id, trigger_source="manual", status="completed",
                                 started_at=STARTED))
    db_session.commit()
    _on(db_session, tasks.DIGEST_FLAG, tasks.HEALTH_FLAG, tasks.AUDIT_FLAG)
    monkeypatch.setattr(tasks.contextlib, "closing", lambda thing: thing)
    with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
        tasks.weekly_digest_impl(db_session, STARTED + timedelta(days=8))
        tasks.send_health_impl(db_session, HEALTH_NOW)
        tasks.audit_panel_impl(db_session, AUDIT_NOW,
                               session_factory=lambda: contextlib.nullcontext(db_session))
    assert len(mailbox) >= 4
    logged = caplog.text + repr(events)
    for private in (tenant["user"].email, manager.email, "Max Manager", "example.com",
                    "Quillfeather", "Marblewick", "Vectorae strategy audit"):
        assert private not in logged, private
