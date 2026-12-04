"""Standing sequence, unattended (docs/features/standing-sequence.md, decision F).

Product decision (project manager, 2026-12-03; the founder can change it):
enrolment must not depend on a lead batch finalizing or on someone pressing
Run Pipeline. `standing_enrollment.sweep` runs hourly from beat and calls
`enroll_new_leads` for every strategy whose standing sequence is switched on
and inside its auto-enrol period.

Pinned here, offline and deterministic (R-G6: SQLite session, an explicit
`now`, no network, no broker):

  * only switched-on, unexpired sequences are swept;
  * discovery is ONE query, whatever the number of strategies;
  * one strategy raising does not stop the others;
  * two accounts are each enrolled only into their own sequence (R-C4);
  * the Celery task is registered, routed and scheduled exactly once, hourly.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import event, select

from app.db import models as m
from app.services import standing_enrollment as standing
from app.workers import sequence_tasks
from app.workers.celery_app import celery_app
from tests.conftest import NOW

TASK = "app.workers.sequence_tasks.standing_enrollment_sweep"


def _account(db, tag: str, *, leads: int = 2, switched_on: bool = True):
    """One account with a verified strategy, an email sequence, a connected
    mailbox and `leads` verified leads. Synthetic data only (R-S5)."""
    from app.services import crypto

    user = m.User(email=f"{tag}@leadpilot.dev", email_verified=True,
                  phone_verified_at=NOW, phone_number="+15550100")
    db.add(user)
    db.flush()
    product = m.Product(user_id=user.id, name=f"{tag} product", description="x",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                          status=m.StrategyStatus.VERIFIED,
                          strategy_document="# Strategy\nverified")
    db.add(strategy)
    db.flush()
    sequence = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL,
                          name=f"{tag} standing", status=m.SequenceStatus.ACTIVE)
    db.add(sequence)
    db.flush()
    db.add(m.SequenceStep(sequence_id=sequence.id, step_no=1, template="Brief",
                          delay_days=0))
    db.add(m.GmailAccount(
        user_id=user.id, email_address=f"sender-{tag}@leadpilot.dev",
        token_ciphertext=crypto.encrypt_json({"access_token": "at", "refresh_token": "rt"}),
        token_expires_at=NOW + timedelta(hours=1), scopes="send read"))
    made = []
    for i in range(leads):
        lead = m.Lead(strategy_id=strategy.id, source="apollo", external_id=f"{tag}-{i}",
                      full_name=f"{tag.title()} Lead {i}", title="Owner",
                      company=f"{tag.title()} Co {i}", email=f"lead{i}@{tag}{i}.example.com",
                      status=m.LeadStatus.VERIFIED)
        db.add(lead)
        made.append(lead)
    db.commit()
    for account in db.execute(select(m.GmailAccount).where(
            m.GmailAccount.user_id == user.id)).scalars():
        account.created_at = NOW - timedelta(days=365)      # past the warm-up ramp
    db.commit()
    db.refresh(sequence)
    if switched_on:
        standing.set_auto_enroll(db, sequence, enabled=True, confirmed=True,
                                 text_version=standing.VERSION, actor_id=user.id,
                                 owner_id=user.id, now=NOW)
    return user, strategy, sequence, made


def _enrolled(db, sequence) -> set:
    return set(db.execute(select(m.SequenceEnrollment.lead_id).where(
        m.SequenceEnrollment.sequence_id == sequence.id)).scalars())


@pytest.fixture()
def two_accounts(db_session, fake_claude):
    return _account(db_session, "alpha"), _account(db_session, "beta")


class TestWhatIsSwept:
    def test_a_switched_on_sequence_is_enrolled_with_no_batch_and_no_click(
            self, db_session, fake_claude):
        _user, _strategy, sequence, leads = _account(db_session, "alpha")

        result = standing.sweep(db_session, now=NOW)

        assert result == {"strategies": 1, "enrolled": 2, "held_back": 0,
                          "in_progress": 0, "failed": 0}
        assert _enrolled(db_session, sequence) == {lead.id for lead in leads}
        db_session.refresh(sequence)
        assert sequence.auto_enroll_last_enrolled == 2

    def test_a_sequence_that_is_off_is_not_swept(self, db_session, fake_claude, monkeypatch):
        _user, _strategy, sequence, _leads = _account(db_session, "alpha",
                                                      switched_on=False)
        monkeypatch.setattr(standing, "enroll_new_leads", lambda *a, **k: pytest.fail(
            "a strategy with no switched-on sequence was visited"))

        assert standing.sweep(db_session, now=NOW)["strategies"] == 0
        assert _enrolled(db_session, sequence) == set()

    def test_a_sequence_switched_off_again_is_not_swept(
            self, db_session, fake_claude, monkeypatch):
        user, _strategy, sequence, _leads = _account(db_session, "alpha")
        standing.set_auto_enroll(db_session, sequence, enabled=False, actor_id=user.id,
                                 owner_id=user.id, now=NOW)
        monkeypatch.setattr(standing, "enroll_new_leads", lambda *a, **k: pytest.fail(
            "a switched-off sequence was visited"))

        assert standing.sweep(db_session, now=NOW)["strategies"] == 0

    def test_a_sequence_is_swept_until_its_end_date_and_enrols_nobody_after(
            self, db_session, fake_claude):
        """One second before the end it enrols; AT the end it enrols nobody.

        Was `test_a_sequence_past_its_end_date_is_not_swept`, which also
        asserted the sweep never VISITS an expired sequence. That expectation
        changed with the requirement below (the outcome and the owner notice
        must not depend on a batch or a click); that nobody is enrolled at or
        after the end date is unchanged and still asserted here."""
        _user, _strategy, sequence, leads = _account(db_session, "alpha")
        ends_at = standing._aware(sequence.auto_enroll_ends_at)
        assert ends_at == NOW + timedelta(days=30)

        at_end = standing.sweep(db_session, now=ends_at)
        assert at_end["enrolled"] == 0
        assert _enrolled(db_session, sequence) == set()

        sequence.auto_enroll_last_reason = None             # as before any run
        db_session.commit()
        inside = standing.sweep(db_session, now=ends_at - timedelta(seconds=1))
        assert (inside["strategies"], inside["enrolled"]) == (1, 2)
        assert _enrolled(db_session, sequence) == {lead.id for lead in leads}

    def test_an_expired_sequence_is_visited_once_so_the_owner_is_told(
            self, db_session, fake_claude, mailbox, queued_jobs, monkeypatch):
        """The "auto-enrol ended" outcome and its owner notice were written
        only by the finalize hook or a Run Pipeline click: a strategy with no
        batch and no click ended silently. The sweep now visits a sequence
        past its end date until that outcome is stored -- once -- and then
        leaves it alone."""
        user, _strategy, sequence, _leads = _account(db_session, "alpha", leads=2)
        ends_at = standing._aware(sequence.auto_enroll_ends_at)

        def notices():
            return [msg for msg in mailbox if "utomatic enrolment" in msg["subject"]]

        first = standing.sweep(db_session, now=ends_at + timedelta(minutes=5))

        assert (first["strategies"], first["enrolled"]) == (1, 0)
        db_session.refresh(sequence)
        assert sequence.auto_enroll_last_reason == standing.AUTO_ENROLL_ENDED
        assert _enrolled(db_session, sequence) == set(), "nobody is enrolled after the end"
        assert len(notices()) == 1 and notices()[0]["to"] == user.email
        assert "end date" in notices()[0]["text"]

        monkeypatch.setattr(standing, "enroll_new_leads", lambda *a, **k: pytest.fail(
            "an expired sequence that has been told was visited again"))
        for hour in (1, 2, 30):
            later = standing.sweep(db_session, now=ends_at + timedelta(hours=hour))
            assert later["strategies"] == 0
        assert len(notices()) == 1, "told once, not every hour"

    def test_a_new_end_date_is_swept_again(self, db_session, fake_claude):
        user, _strategy, sequence, leads = _account(db_session, "alpha")
        ends_at = standing._aware(sequence.auto_enroll_ends_at)
        after = ends_at + timedelta(hours=1)
        standing.sweep(db_session, now=after)
        assert _enrolled(db_session, sequence) == set()

        standing.set_auto_enroll(db_session, sequence, enabled=True, confirmed=True,
                                 text_version=standing.VERSION, actor_id=user.id,
                                 owner_id=user.id, now=after)
        result = standing.sweep(db_session, now=after + timedelta(hours=1))

        assert (result["strategies"], result["enrolled"]) == (1, 2)
        assert _enrolled(db_session, sequence) == {lead.id for lead in leads}

    def test_a_row_with_no_end_date_is_not_swept(self, db_session, fake_claude):
        _user, _strategy, sequence, _leads = _account(db_session, "alpha")
        sequence.auto_enroll_ends_at = None                 # a hand-edited row
        db_session.commit()

        assert standing.sweep(db_session, now=NOW)["strategies"] == 0
        assert _enrolled(db_session, sequence) == set()

    def test_discovery_is_one_query_however_many_strategies(
            self, db_session, fake_claude, monkeypatch):
        for tag in ("alpha", "beta", "gamma"):
            _account(db_session, tag, leads=0)
        visited = []
        monkeypatch.setattr(standing, "enroll_new_leads", lambda db, strategy, **k: (
            visited.append(strategy.id) or {"enrolled": 0, "held_back": 0,
                                            "reason": "no_new_leads"}))
        db_session.expunge_all()                # so each strategy must be loaded
        statements = []

        def record(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        bind = db_session.get_bind()
        event.listen(bind, "before_cursor_execute", record)
        try:
            result = standing.sweep(db_session, now=NOW)
        finally:
            event.remove(bind, "before_cursor_execute", record)

        assert result["strategies"] == 3 and len(visited) == 3
        discovery = [s for s in statements if "FROM sequences" in s]
        assert len(discovery) == 1
        assert "auto_enroll" in discovery[0] and "auto_enroll_ends_at" in discovery[0]
        # Beyond discovery: one primary-key load per strategy, nothing else.
        assert len(statements) == 1 + 3

    def test_the_switch_column_is_indexed(self):
        indexed = [{c.name for c in index.columns} for index in m.Sequence.__table__.indexes]
        assert {"auto_enroll"} in indexed

    def test_the_held_back_count_is_stored_for_the_next_run(self, db_session, fake_claude):
        from app.services import system_settings

        _user, _strategy, sequence, _leads = _account(db_session, "alpha", leads=3)
        system_settings.set(db_session, "outreach_segment_max_recipients", 2)

        first = standing.sweep(db_session, now=NOW)
        db_session.refresh(sequence)
        assert (first["enrolled"], first["held_back"]) == (2, 1)
        assert sequence.auto_enroll_last_held_back == 1

        second = standing.sweep(db_session, now=NOW + timedelta(hours=1))
        db_session.refresh(sequence)
        assert (second["enrolled"], second["held_back"]) == (1, 0)
        assert sequence.auto_enroll_last_held_back == 0


class TestOneStrategyFailing:
    def test_one_strategy_raising_does_not_stop_the_others(
            self, db_session, two_accounts, monkeypatch):
        (_, alpha_strategy, alpha_seq, _), (_, beta_strategy, beta_seq, beta_leads) = (
            two_accounts)
        real = standing.enroll_new_leads
        broken = min(alpha_strategy.id, beta_strategy.id, key=str)    # visited FIRST
        healthy_seq, healthy_leads = ((beta_seq, beta_leads) if broken == alpha_strategy.id
                                      else (alpha_seq, two_accounts[0][3]))

        def sometimes(db, strategy, **kwargs):
            if strategy.id == broken:
                raise RuntimeError("this strategy's run broke")
            return real(db, strategy, **kwargs)

        monkeypatch.setattr(standing, "enroll_new_leads", sometimes)

        result = standing.sweep(db_session, now=NOW)

        assert result == {"strategies": 2, "enrolled": 2, "held_back": 0,
                          "in_progress": 0, "failed": 1}
        assert _enrolled(db_session, healthy_seq) == {lead.id for lead in healthy_leads}

    def test_a_strategy_whose_run_is_in_progress_is_counted_not_failed(
            self, db_session, fake_claude):
        _user, strategy, sequence, _leads = _account(db_session, "alpha")

        with standing._run_lock(db_session, strategy.id) as held:
            assert held is True
            result = standing.sweep(db_session, now=NOW)

        assert result == {"strategies": 1, "enrolled": 0, "held_back": 0,
                          "in_progress": 1, "failed": 0}
        assert _enrolled(db_session, sequence) == set()

    def test_a_refused_strategy_is_visited_and_its_reason_stored(
            self, db_session, two_accounts):
        """A paused campaign is not filtered out of the sweep: the run
        refuses it, which is what stores the reason and tells the owner."""
        (_, alpha_strategy, alpha_seq, _), (_, _beta_strategy, beta_seq, beta_leads) = (
            two_accounts)
        alpha_strategy.campaign_state = "paused_manual"
        db_session.commit()

        result = standing.sweep(db_session, now=NOW)

        assert (result["strategies"], result["enrolled"], result["failed"]) == (2, 2, 0)
        db_session.refresh(alpha_seq)
        assert alpha_seq.auto_enroll_last_reason == "campaign_paused"
        assert _enrolled(db_session, alpha_seq) == set()
        assert _enrolled(db_session, beta_seq) == {lead.id for lead in beta_leads}


class TestTenancy:
    def test_two_accounts_are_each_enrolled_only_into_their_own_sequence(
            self, db_session, two_accounts):
        (alpha, alpha_strategy, alpha_seq, alpha_leads), (
            beta, beta_strategy, beta_seq, beta_leads) = two_accounts

        result = standing.sweep(db_session, now=NOW)

        assert (result["strategies"], result["enrolled"], result["failed"]) == (2, 4, 0)
        assert _enrolled(db_session, alpha_seq) == {lead.id for lead in alpha_leads}
        assert _enrolled(db_session, beta_seq) == {lead.id for lead in beta_leads}
        # Every scheduled email belongs to the sequence of its lead's strategy.
        for message in db_session.execute(select(m.Message)).scalars():
            lead = db_session.get(m.Lead, message.lead_id)
            sequence = db_session.get(m.Sequence, message.sequence_id)
            assert lead.strategy_id == sequence.strategy_id
        # Each account's audit rows are its own, under its own confirmation.
        for user, sequence in ((alpha, alpha_seq), (beta, beta_seq)):
            rows = db_session.execute(select(m.ComplianceAuditLog).where(
                m.ComplianceAuditLog.decision == standing.AUDIT_RUN_FINISHED,
                m.ComplianceAuditLog.user_id == user.id)).scalars().all()
            assert [(r.checks_json["sequence_id"], r.checks_json["confirmed_by_user_id"],
                     r.checks_json["enrolled"]) for r in rows] == [
                (str(sequence.id), str(user.id), 2)]

    def test_one_accounts_switch_does_not_enrol_the_others_leads(
            self, db_session, fake_claude):
        _alpha, _alpha_strategy, alpha_seq, alpha_leads = _account(db_session, "alpha")
        _beta, _beta_strategy, beta_seq, _beta_leads = _account(
            db_session, "beta", switched_on=False)

        result = standing.sweep(db_session, now=NOW)

        assert (result["strategies"], result["enrolled"]) == (1, 2)
        assert _enrolled(db_session, alpha_seq) == {lead.id for lead in alpha_leads}
        assert _enrolled(db_session, beta_seq) == set()
        assert len(db_session.execute(select(m.SequenceEnrollment)).scalars().all()) == 2


class TestTheTask:
    def test_it_is_registered_and_routed_to_the_queue_of_the_other_sequence_sweep(self):
        assert TASK in celery_app.tasks
        router = celery_app.amqp.router
        mine = router.route({}, TASK, args=(), kwargs={})["queue"].name
        other = router.route({}, "app.workers.sequence_tasks.end_expired_campaigns",
                             args=(), kwargs={})["queue"].name
        assert mine == other == "default"

    def test_it_is_scheduled_exactly_once_and_hourly(self):
        from celery.schedules import crontab

        entries = {name: entry for name, entry in celery_app.conf.beat_schedule.items()
                   if entry["task"] == TASK}
        assert list(entries) == ["standing-enrollment-sweep"]
        schedule = entries["standing-enrollment-sweep"]["schedule"]
        assert isinstance(schedule, crontab)
        assert len(schedule.minute) == 1 and len(schedule.hour) == 24
        assert len(schedule.day_of_week) == 7
        # The same slot as the campaign-duration sweep it sits beside.
        assert schedule == celery_app.conf.beat_schedule["end-expired-campaigns"]["schedule"]

    def test_the_task_runs_the_sweep_in_its_own_session_and_returns_its_counts(
            self, db_session, fake_claude, monkeypatch):
        import app.db.base as base

        class _Scoped:
            def __enter__(self):
                return db_session

            def __exit__(self, *exc):
                return False

        monkeypatch.setattr(base, "SessionLocal", lambda: _Scoped())
        seen = {}

        def fake_sweep(db, **kwargs):
            seen["db"], seen["kwargs"] = db, kwargs
            return {"strategies": 1, "enrolled": 2, "held_back": 0, "in_progress": 0,
                    "failed": 0}

        monkeypatch.setattr(standing, "sweep", fake_sweep)

        result = sequence_tasks.standing_enrollment_sweep.run()

        assert seen == {"db": db_session, "kwargs": {}}
        assert result == {"strategies": 1, "enrolled": 2, "held_back": 0,
                          "in_progress": 0, "failed": 0}

    def test_a_sweep_that_cannot_run_at_all_fails_the_task_loudly(self, monkeypatch):
        import app.db.base as base

        def no_database():
            raise RuntimeError("database is down")

        monkeypatch.setattr(base, "SessionLocal", no_database)

        with pytest.raises(RuntimeError):
            sequence_tasks.standing_enrollment_sweep.run()
