"""Clearing a lead search that stopped and never finished
(docs/features/stuck-lead-search.md).

Founder report, from production: Run Pipeline answered "A lead search for this
strategy is listed as running but has not moved since 2026-11-24 15:53 UTC ...
ask your administrator to clear the stuck search." The founder IS the
administrator and nothing in the product could clear it, so the strategy got
no new leads for ten days: `lead_tasks.batch_in_flight` counts every batch
that is not FINALIZED or FAILED, and nothing ever moved that one (M-46).

Pinned here, offline and deterministic (R-G6: SQLite session, fakeredis, a
fixed NOW, every compared timestamp built from it -- M-69):

  * a stalled batch is marked FAILED, so the next click and the daily job
    start a new search; no lead is deleted and no lead changes status;
  * a batch that moved inside the heartbeat window is never touched: it may
    be running, and failing it lets a second paid search start (M-46);
  * the dry run writes nothing and reports exactly what applying does;
  * what can be done with the leads the dead batch holds is computed, and
    agrees with what the two existing recovery services then do;
  * a second clear, and a batch that moved between the read and the write,
    change nothing;
  * the route: another account's strategy is 404, it is rate limited, and an
    applied clear writes one security audit row;
  * the product no longer says "ask your administrator".
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.config import settings
from app.db import models as m
from app.services import (
    doctor,
    doctor_fixes,
    lead_batch_resume,
    lead_recovery,
    lead_search_recovery,
    pipeline_run,
)
from app.services import standing_enrollment as standing
from app.workers import lead_tasks

ICP = {"titles": ["Owner"], "industries": ["fire protection"], "locations": ["Texas"]}

#: THE clock of every test in this file (M-69). A Wednesday, 10:17 UTC.
NOW = datetime(2026, 12, 2, 10, 17, tzinfo=timezone.utc)
WINDOW = lead_batch_resume._active_window()
#: Last moved one minute longer ago than the window: stalled.
STALE = NOW - WINDOW - timedelta(minutes=1)
#: Last moved one minute inside the window: possibly running.
FRESH = NOW - WINDOW + timedelta(minutes=1)
#: The founder's batch: ten days without a change.
TEN_DAYS = NOW - timedelta(days=10)


@pytest.fixture(autouse=True)
def clock(monkeypatch) -> datetime:
    monkeypatch.setattr(pipeline_run, "_now", lambda: NOW, raising=False)
    monkeypatch.setattr(lead_search_recovery, "_now", lambda: NOW, raising=False)
    return NOW


@pytest.fixture(autouse=True)
def chains(monkeypatch) -> list[str]:
    """The sourcing chains a run would publish; none reaches a broker."""
    started: list[str] = []
    monkeypatch.setattr(lead_tasks, "start_lead_chain", started.append)
    return started


def _batch(db, strategy, stage, *, touched=NOW, started=None, icp=ICP) -> m.LeadBatch:
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=50, stage=stage,
                        icp_criteria_json=icp, source_provider="fakesource",
                        verifier_provider="fakeverifier",
                        created_at=started or touched, updated_at=touched)
    db.add(batch)
    db.commit()
    return batch


def _lead(db, strategy, batch, status, n, *, email=None) -> m.Lead:
    lead = m.Lead(strategy_id=strategy.id, batch_id=batch.id, source="fakesource",
                  external_id=f"X{n}", full_name=f"Lead {n}", title="Owner",
                  company=f"Co {n}", email=email, status=status)
    db.add(lead)
    db.commit()
    return lead


def _snapshot(db, strategy) -> list[tuple]:
    """Every lead of the strategy: id, status, email, batch. What a clear
    must leave exactly as it was."""
    return sorted(db.execute(
        select(m.Lead.id, m.Lead.status, m.Lead.email, m.Lead.batch_id)
        .where(m.Lead.strategy_id == strategy.id)).all(), key=lambda row: str(row[0]))


def _batch_state(db, batch) -> tuple:
    db.expire_all()
    row = db.get(m.LeadBatch, batch.id)
    return row.stage, row.error


def _audit_rows(db) -> list[m.SecurityAuditEvent]:
    return list(db.execute(select(m.SecurityAuditEvent).where(
        m.SecurityAuditEvent.action == lead_search_recovery.AUDIT_ACTION)).scalars().all())


def _clear(db, strategy, user=None, **kwargs):
    kwargs.setdefault("now", NOW)
    return lead_search_recovery.clear_stalled(db, strategy, actor=user, **kwargs)


def _other_tenant(db) -> m.Strategy:
    other = m.User(email="other@leadpilot.dev", email_verified=True)
    db.add(other)
    db.flush()
    product = m.Product(user_id=other.id, name="Other product", description="x",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                          status=m.StrategyStatus.VERIFIED)
    db.add(strategy)
    db.commit()
    return strategy


# --------------------------------------------------------------------------
# The service
# --------------------------------------------------------------------------


class TestClearingAStalledSearch:
    def test_a_stalled_sourcing_batch_with_no_leads_is_cleared_and_the_next_run_starts_one(
            self, db_session, test_user, verified_strategy, chains):
        dead = _batch(db_session, verified_strategy, m.BatchStage.SOURCING,
                      touched=TEN_DAYS)

        report = _clear(db_session, verified_strategy, test_user, dry_run=False)

        assert [b["batch_id"] for b in report["cleared"]] == [str(dead.id)]
        cleared = report["cleared"][0]
        assert cleared["stage"] == "sourcing"
        assert cleared["last_moved_at"] == TEN_DAYS.isoformat()
        assert cleared["leads_total"] == 0 and cleared["leads_by_status"] == {}
        assert cleared["next_steps"] == []
        assert report["can_search_again"] is True
        stage, error = _batch_state(db_session, dead)
        assert stage is m.BatchStage.FAILED
        # A fixed sentence naming who cleared it and when.
        assert error.startswith(lead_search_recovery.CLEARED_PREFIX)
        assert str(test_user.id) in error and "2026-12-02 10:17 UTC" in error
        assert lead_tasks.batch_in_flight(db_session, verified_strategy.id) is None

        result = pipeline_run.run(db_session, verified_strategy, test_user, now=NOW)

        assert result["sourcing"] == "started", result["summary"]
        assert len(chains) == 1 and chains[0] != str(dead.id)

    def test_a_stalled_finding_emails_batch_keeps_its_leads_and_points_at_lead_recovery(
            self, db_session, test_user, verified_strategy):
        dead = _batch(db_session, verified_strategy, m.BatchStage.FINDING_EMAILS,
                      touched=STALE)
        _lead(db_session, verified_strategy, dead, m.LeadStatus.ENRICHED, 1)
        _lead(db_session, verified_strategy, dead, m.LeadStatus.ENRICHED, 2)
        _lead(db_session, verified_strategy, dead, m.LeadStatus.EMAIL_FOUND, 3,
              email="lead3@co3.example")
        _lead(db_session, verified_strategy, dead, m.LeadStatus.SOURCED, 4)
        before = _snapshot(db_session, verified_strategy)

        report = _clear(db_session, verified_strategy, test_user, dry_run=False)

        assert _snapshot(db_session, verified_strategy) == before   # nothing deleted or moved
        assert report["leads_deleted"] == 0 and report["leads_changed"] == 0
        cleared = report["cleared"][0]
        assert cleared["stage"] == "finding_emails"
        assert cleared["leads_total"] == 4
        assert cleared["leads_by_status"] == {"enriched": 2, "email_found": 1, "sourced": 1}
        steps = {step["action"]: step for step in cleared["next_steps"]}
        assert steps["lead_recovery"]["leads"] == 2
        assert steps["resume_verification"]["leads"] == 1
        assert steps["none"]["leads"] == 1          # `sourced`: nothing re-runs it; said so
        assert all(step["message"] for step in cleared["next_steps"])
        # Computed, not guessed: the two existing services agree once it is cleared.
        recover = lead_recovery.recover(db_session, verified_strategy, dry_run=True, now=NOW)
        assert recover["stranded"] == steps["lead_recovery"]["leads"]
        resume = lead_batch_resume.resume_strategy(db_session, verified_strategy,
                                                   dry_run=True, now=NOW)
        assert resume["leads_to_verify"] == steps["resume_verification"]["leads"]
        assert resume["resumed"] == [str(dead.id)]

    def test_a_batch_that_moved_inside_the_window_is_never_touched(
            self, db_session, test_user, verified_strategy):
        running = _batch(db_session, verified_strategy, m.BatchStage.ENRICHING,
                         touched=FRESH)

        report = _clear(db_session, verified_strategy, test_user, dry_run=False)

        assert report["cleared"] == []
        assert [b["batch_id"] for b in report["skipped_running"]] == [str(running.id)]
        assert report["can_search_again"] is False
        assert _batch_state(db_session, running) == (m.BatchStage.ENRICHING, None)
        assert lead_tasks.batch_in_flight(db_session, verified_strategy.id) == running.id
        assert _audit_rows(db_session) == []

    def test_the_boundary_is_pipeline_runs_own(self, db_session, test_user,
                                               verified_strategy):
        """Exactly at the window is NOT stalled, for the click's report and for
        the clear alike: one rule, not a fourth (M-46)."""
        edge = _batch(db_session, verified_strategy, m.BatchStage.VERIFYING,
                      touched=NOW - WINDOW)

        report = _clear(db_session, verified_strategy, test_user, dry_run=False)
        result = pipeline_run.run(db_session, verified_strategy, test_user, now=NOW)

        assert report["cleared"] == [] and result["sourcing_stalled_since"] is None
        assert _batch_state(db_session, edge)[0] is m.BatchStage.VERIFYING

    def test_the_dry_run_is_the_default_changes_nothing_and_equals_the_applied_report(
            self, db_session, test_user, verified_strategy):
        dead = _batch(db_session, verified_strategy, m.BatchStage.FINDING_EMAILS,
                      touched=STALE)
        _lead(db_session, verified_strategy, dead, m.LeadStatus.ENRICHED, 1)
        before = _snapshot(db_session, verified_strategy)

        preview = _clear(db_session, verified_strategy, test_user)

        assert preview["dry_run"] is True
        assert _batch_state(db_session, dead) == (m.BatchStage.FINDING_EMAILS, None)
        assert _snapshot(db_session, verified_strategy) == before
        assert _audit_rows(db_session) == []

        applied = _clear(db_session, verified_strategy, test_user, dry_run=False)

        assert applied["dry_run"] is False
        same = lambda report: {k: v for k, v in report.items() if k != "dry_run"}
        assert same(preview) == same(applied)

    def test_a_second_clear_does_nothing_more(self, db_session, test_user,
                                              verified_strategy):
        dead = _batch(db_session, verified_strategy, m.BatchStage.SOURCING, touched=STALE)
        first = _clear(db_session, verified_strategy, test_user, dry_run=False)
        error = _batch_state(db_session, dead)[1]

        second = _clear(db_session, verified_strategy, test_user, dry_run=False,
                        now=NOW + timedelta(hours=1))

        assert len(first["cleared"]) == 1 and second["cleared"] == []
        assert _batch_state(db_session, dead) == (m.BatchStage.FAILED, error)
        assert len(_audit_rows(db_session)) == 1

    def test_a_batch_that_moves_between_the_read_and_the_write_is_left_alone(
            self, db_session, test_user, verified_strategy, monkeypatch):
        """The chain was alive after all and reported progress while the clear
        was reading: the write is conditional on the row still being stalled."""
        dead = _batch(db_session, verified_strategy, m.BatchStage.SOURCING, touched=STALE)
        real = lead_search_recovery._describe

        def progress_meanwhile(db, strategy, batch, *args, **kwargs):
            out = real(db, strategy, batch, *args, **kwargs)
            db.execute(m.LeadBatch.__table__.update()
                       .where(m.LeadBatch.id == batch.id)
                       .values(stage=m.BatchStage.ENRICHING, updated_at=NOW))
            return out

        monkeypatch.setattr(lead_search_recovery, "_describe", progress_meanwhile)

        report = _clear(db_session, verified_strategy, test_user, dry_run=False)

        assert report["cleared"] == []
        assert [b["batch_id"] for b in report["skipped_running"]] == [str(dead.id)]
        assert _batch_state(db_session, dead) == (m.BatchStage.ENRICHING, None)
        assert _audit_rows(db_session) == []

    def test_applying_locks_the_strategy_row_before_it_reads_the_batches(
            self, db_session, test_user, verified_strategy, monkeypatch):
        """The lock the sourcing path takes (pipeline_run, the daily job,
        start_discovery_batch), taken first, so a clear cannot interleave with
        a batch start. SQLite ignores FOR UPDATE, so the order is asserted."""
        _batch(db_session, verified_strategy, m.BatchStage.SOURCING, touched=STALE)
        order: list[str] = []
        real_lock = standing.lock_strategy
        real_find = lead_search_recovery._in_flight_batches

        def lock(db, strategy_id):
            assert strategy_id == verified_strategy.id
            order.append("lock")
            return real_lock(db, strategy_id)

        def find(db, strategy_id):
            order.append("read")
            return real_find(db, strategy_id)

        monkeypatch.setattr(standing, "lock_strategy", lock)
        monkeypatch.setattr(lead_search_recovery, "_in_flight_batches", find)

        _clear(db_session, verified_strategy, test_user, dry_run=False)

        assert order[:2] == ["lock", "read"], order

    def test_only_this_strategys_stalled_batches_and_never_a_finished_one(
            self, db_session, test_user, verified_strategy):
        mine = _batch(db_session, verified_strategy, m.BatchStage.SOURCING, touched=STALE)
        finalized = _batch(db_session, verified_strategy, m.BatchStage.FINALIZED,
                           touched=STALE)
        failed = _batch(db_session, verified_strategy, m.BatchStage.FAILED, touched=STALE)
        failed.error = "ExternalAPIError: boom"
        db_session.commit()
        sibling = m.Strategy(product_id=verified_strategy.product_id,
                             flow_type=m.FlowType.WITH_CLIENTS,
                             status=m.StrategyStatus.VERIFIED)
        db_session.add(sibling)
        db_session.commit()
        siblings = _batch(db_session, sibling, m.BatchStage.SOURCING, touched=STALE)
        theirs = _batch(db_session, _other_tenant(db_session), m.BatchStage.SOURCING,
                        touched=STALE)

        report = _clear(db_session, verified_strategy, test_user, dry_run=False)

        assert [b["batch_id"] for b in report["cleared"]] == [str(mine.id)]
        assert _batch_state(db_session, finalized) == (m.BatchStage.FINALIZED, None)
        assert _batch_state(db_session, failed) == (m.BatchStage.FAILED,
                                                    "ExternalAPIError: boom")
        assert _batch_state(db_session, siblings) == (m.BatchStage.SOURCING, None)
        assert _batch_state(db_session, theirs) == (m.BatchStage.SOURCING, None)

    def test_a_stalled_batch_beside_a_running_one_is_cleared_and_the_search_stays_blocked(
            self, db_session, test_user, verified_strategy):
        dead = _batch(db_session, verified_strategy, m.BatchStage.SOURCING, touched=STALE)
        running = _batch(db_session, verified_strategy, m.BatchStage.VERIFYING,
                         touched=FRESH)

        report = _clear(db_session, verified_strategy, test_user, dry_run=False)

        assert [b["batch_id"] for b in report["cleared"]] == [str(dead.id)]
        assert [b["batch_id"] for b in report["skipped_running"]] == [str(running.id)]
        assert report["can_search_again"] is False
        assert "still running" in report["message"]

    def test_nothing_in_flight_says_so(self, db_session, test_user, verified_strategy):
        _batch(db_session, verified_strategy, m.BatchStage.FINALIZED)

        report = _clear(db_session, verified_strategy, test_user)

        assert report["cleared"] == [] and report["skipped_running"] == []
        assert report["can_search_again"] is True
        assert report["message"] == lead_search_recovery.NOTHING_STUCK

    def test_the_daily_job_starts_a_batch_for_the_strategy_after_the_clear(
            self, db_session, test_user, verified_strategy, chains):
        dead = _batch(db_session, verified_strategy, m.BatchStage.ENRICHING,
                      touched=TEN_DAYS)

        assert lead_tasks.auto_discover_leads_impl(db_session) == {"started": 0, "skipped": 1}
        assert chains == []

        _clear(db_session, verified_strategy, test_user, dry_run=False)

        assert lead_tasks.auto_discover_leads_impl(db_session) == {"started": 1, "skipped": 0}
        assert len(chains) == 1 and chains[0] != str(dead.id)


# --------------------------------------------------------------------------
# The route
# --------------------------------------------------------------------------

PATH = "/strategies/{}/leads/search/clear-stalled"


def _post(client, strategy, **body):
    return client.post(PATH.format(strategy.id), json=body)


class TestRoute:
    def test_the_default_is_a_dry_run(self, client, db_session, verified_strategy):
        dead = _batch(db_session, verified_strategy, m.BatchStage.SOURCING, touched=STALE)

        r = client.post(PATH.format(verified_strategy.id))

        assert r.status_code == 200, r.text
        body = r.json()
        assert body["dry_run"] is True and body["strategy_id"] == str(verified_strategy.id)
        assert [b["batch_id"] for b in body["cleared"]] == [str(dead.id)]
        assert _batch_state(db_session, dead) == (m.BatchStage.SOURCING, None)
        assert _audit_rows(db_session) == []

    def test_applying_clears_it_and_writes_one_audit_row(
            self, client, db_session, test_user, verified_strategy):
        dead = _batch(db_session, verified_strategy, m.BatchStage.SOURCING, touched=STALE)

        r = _post(client, verified_strategy, dry_run=False)

        assert r.status_code == 200, r.text
        assert r.json()["dry_run"] is False
        assert _batch_state(db_session, dead)[0] is m.BatchStage.FAILED
        rows = _audit_rows(db_session)
        assert len(rows) == 1
        row = rows[0]
        assert row.user_id == test_user.id and row.owner_user_id == test_user.id
        assert row.target_type == "strategy" and row.target_id == str(verified_strategy.id)
        assert row.details_json == {"batches": 1, "batch_ids": [str(dead.id)],
                                    "stages": ["sourcing"]}

    def test_another_accounts_strategy_is_404_and_untouched(self, client, db_session):
        theirs = _other_tenant(db_session)
        dead = _batch(db_session, theirs, m.BatchStage.SOURCING, touched=STALE)

        for dry_run in (True, False):
            r = _post(client, theirs, dry_run=dry_run)
            assert r.status_code == 404, r.text

        assert _batch_state(db_session, dead) == (m.BatchStage.SOURCING, None)
        assert _audit_rows(db_session) == []

    def test_applying_while_the_search_is_still_running_is_refused_and_changes_nothing(
            self, client, db_session, verified_strategy):
        running = _batch(db_session, verified_strategy, m.BatchStage.ENRICHING,
                         touched=FRESH)

        r = _post(client, verified_strategy, dry_run=False)

        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["error"] == "lead_search_still_running"
        assert "still running" in detail["message"]
        assert _batch_state(db_session, running) == (m.BatchStage.ENRICHING, None)
        assert _audit_rows(db_session) == []
        # The preview of the same state is an answer, not an error.
        preview = _post(client, verified_strategy, dry_run=True)
        assert preview.status_code == 200 and preview.json()["cleared"] == []

    def test_applying_with_nothing_stuck_is_refused(self, client, db_session,
                                                    verified_strategy):
        r = _post(client, verified_strategy, dry_run=False)

        assert r.status_code == 409, r.text
        assert r.json()["detail"]["error"] == "no_stalled_lead_search"
        assert _audit_rows(db_session) == []

    def test_it_is_rate_limited(self, client, db_session, verified_strategy, monkeypatch):
        """Requirement change (docs/features/stuck-lead-search.md, "The
        route"): this test used to spend the apply's two slots on PREVIEWS and
        expect the apply to be refused. A preview must never block the apply
        it informs, so previews are now counted in their own bucket; the
        apply is limited exactly as before, by applies."""
        monkeypatch.setattr(settings, "RATE_LIMIT_AI_ACTION", 2)

        assert _post(client, verified_strategy, dry_run=False).status_code == 409
        assert _post(client, verified_strategy, dry_run=False).status_code == 409
        r = _post(client, verified_strategy, dry_run=False)

        assert r.status_code == 429, r.text
        assert r.json()["detail"]["error"] == "rate_limit_exceeded"

    def test_previews_never_use_up_the_applys_slots(self, client, db_session,
                                                    verified_strategy, monkeypatch):
        monkeypatch.setattr(settings, "RATE_LIMIT_AI_ACTION", 2)
        dead = _batch(db_session, verified_strategy, m.BatchStage.SOURCING, touched=STALE)

        for _ in range(5):
            assert _post(client, verified_strategy).status_code == 200
        r = _post(client, verified_strategy, dry_run=False)

        assert r.status_code == 200, r.text
        assert _batch_state(db_session, dead)[0] is m.BatchStage.FAILED

    def test_previews_have_a_limit_of_their_own(self, client, db_session,
                                                verified_strategy, monkeypatch):
        monkeypatch.setattr(settings, lead_search_recovery.PREVIEW_RATE_SETTING, 2)

        assert _post(client, verified_strategy).status_code == 200
        assert _post(client, verified_strategy).status_code == 200
        r = _post(client, verified_strategy)

        assert r.status_code == 429, r.text
        assert lead_search_recovery.PREVIEW_RATE_SETTING != lead_search_recovery.RATE_SETTING

    def test_the_route_is_in_the_rate_limit_ordering_guard(self):
        from tests.test_rate_limit_ordering import RATE_LIMITED_ROUTES

        assert ("/strategies/{strategy_id}/leads/search/clear-stalled",
                "POST") in RATE_LIMITED_ROUTES


# --------------------------------------------------------------------------
# What Run Pipeline now says about it
# --------------------------------------------------------------------------


class TestRunPipelineSaysWhatToDo:
    def test_the_stalled_sentence_is_plain_and_names_the_action(
            self, client, db_session, verified_strategy):
        started = TEN_DAYS - timedelta(minutes=30)
        dead = _batch(db_session, verified_strategy, m.BatchStage.ENRICHING,
                      touched=TEN_DAYS, started=started)

        body = client.post(f"/strategies/{verified_strategy.id}/run-outbound").json()

        assert body["sourcing"] == "in_flight"
        assert body["sourcing_batch_id"] == str(dead.id)
        assert body["sourcing_stalled_since"] == TEN_DAYS.isoformat()
        assert body["sourcing_action"] == pipeline_run.ACTION_CLEAR_STALLED == "clear_stalled"
        message = body["sourcing_message"]
        assert f"started on {started:%Y-%m-%d}" in message
        assert "stopped and never finished" in message
        assert "Clear it to start a new one" in message
        for text in (message, body["summary"], body["nothing_happened_reason"] or ""):
            assert "administrator" not in text.lower()
        # Still only a report: the click itself fails nothing (M-46).
        assert _batch_state(db_session, dead) == (m.BatchStage.ENRICHING, None)

    def test_a_healthy_search_and_a_clean_start_carry_no_action(
            self, client, db_session, verified_strategy):
        _batch(db_session, verified_strategy, m.BatchStage.FINALIZED)
        assert client.post(f"/strategies/{verified_strategy.id}/run-outbound"
                           ).json()["sourcing_action"] is None      # started
        body = client.post(f"/strategies/{verified_strategy.id}/run-outbound").json()
        assert body["sourcing"] == "in_flight" and body["sourcing_action"] is None

    def test_no_sourcing_sentence_sends_the_owner_to_an_administrator(self):
        for reason, sentence in pipeline_run._SOURCING_TEXT.items():
            assert "administrator" not in sentence.lower(), reason
        stalled = pipeline_run.stalled_message(TEN_DAYS, TEN_DAYS)
        assert "administrator" not in stalled.lower()

    def test_every_sourcing_reason_still_has_a_sentence(self):
        """Read from the module's own constants, as the enrolment reasons are
        (tests/test_pipeline_run.py). SPEND_REFUSED is the one exception: its
        sentence is the spend guard's own message, passed through."""
        import ast
        import inspect

        tree = ast.parse(inspect.getsource(pipeline_run))
        assigned = {node.targets[0].id: node for node in tree.body
                    if isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name)}
        first, last = assigned["BATCH_IN_FLIGHT"].lineno, assigned["_SOURCING_TEXT"].lineno
        reasons = {node.value.value for node in assigned.values()
                   if first <= node.lineno < last and isinstance(node.value, ast.Constant)
                   and isinstance(node.value.value, str)}
        assert {"batch_in_flight", "no_icp", "publish_failed"} <= reasons
        for reason in reasons - {pipeline_run.SPEND_REFUSED}:
            sentence = pipeline_run._SOURCING_TEXT.get(reason)
            assert sentence and sentence[0].isupper() and sentence.endswith("."), reason


# --------------------------------------------------------------------------
# The Doctor
# --------------------------------------------------------------------------


def _stuck_findings(db, user) -> list[dict]:
    report = doctor.examine_account(db, user.id, now=NOW)
    return [f for f in report["findings"] if f["code"] == "lead_search_stuck"]


class TestDoctor:
    def test_the_finding_uses_the_same_words_and_offers_the_clear(
            self, db_session, test_user, verified_strategy):
        _batch(db_session, verified_strategy, m.BatchStage.ENRICHING,
               touched=NOW - timedelta(hours=3))

        findings = _stuck_findings(db_session, test_user)

        assert len(findings) == 1
        found = findings[0]
        assert "stopped and never finished" in found["title"]
        assert "Clear it to start a new one" in found["fix"]
        assert "administrator" not in (found["title"] + found["fix"]).lower()
        assert found["strategy_id"] == str(verified_strategy.id)

    def test_a_search_dead_for_longer_than_the_doctors_week_is_still_reported(
            self, db_session, test_user, verified_strategy):
        """The founder's batch was ten days old; the Doctor read only batches
        created in the last seven and said nothing about it."""
        _batch(db_session, verified_strategy, m.BatchStage.ENRICHING, touched=TEN_DAYS)

        assert len(_stuck_findings(db_session, test_user)) == 1

    def test_the_fix_previews_then_clears(self, db_session, test_user, verified_strategy):
        dead = _batch(db_session, verified_strategy, m.BatchStage.SOURCING,
                      touched=TEN_DAYS)

        preview = doctor_fixes.apply_fix(db_session, test_user, "lead_search_stuck",
                                         strategy_id=verified_strategy.id)

        assert preview["applied"] is False and preview["dry_run"] is True
        assert [b["batch_id"] for b in preview["cleared"]] == [str(dead.id)]
        assert _batch_state(db_session, dead) == (m.BatchStage.SOURCING, None)

        applied = doctor_fixes.apply_fix(db_session, test_user, "lead_search_stuck",
                                         strategy_id=verified_strategy.id, dry_run=False)

        assert applied["applied"] is True and applied["finding_code"] == "lead_search_stuck"
        assert _batch_state(db_session, dead)[0] is m.BatchStage.FAILED
        assert len(_audit_rows(db_session)) == 1
        assert _stuck_findings(db_session, test_user) == []

    def test_the_fix_needs_a_strategy(self):
        assert "lead_search_stuck" in doctor_fixes.NEEDS_STRATEGY

    def test_a_cleared_search_is_not_then_reported_as_a_failure(
            self, db_session, test_user, verified_strategy):
        """Clearing writes an error on the batch; without this the Doctor
        would answer the owner's own click with a CRITICAL 'an unexpected
        error'."""
        _batch(db_session, verified_strategy, m.BatchStage.SOURCING,
               touched=NOW - timedelta(hours=3))
        _clear(db_session, verified_strategy, test_user, dry_run=False)

        codes = {f["code"] for f in
                 doctor.examine_account(db_session, test_user.id, now=NOW)["findings"]}

        assert "lead_search_failed" not in codes and "lead_search_stuck" not in codes
