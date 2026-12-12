"""Find leads never starts a second search beside one that is in flight
(docs/features/stuck-lead-search.md, "Find leads").

`POST /strategies/{id}/leads/source` created its batch with neither the
in-flight check nor the strategy row lock the daily job and Run Pipeline take,
so a second click -- or a click while the daily job's batch ran -- paid the
providers twice for the same criteria (M-46). The rule now lives in
`pipeline_run.refuse_if_search_running`, shared with the connector's
source_dataset_leads tool (M-93; tests/mcp/test_dataset_lead_sourcing.py).

Offline and deterministic (R-G6): the clock and every compared timestamp are
pinned (M-69); the chain is recorded, never published.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.db import models as m
from app.services import lead_search_recovery, pipeline_run
from app.services import standing_enrollment as standing
from app.workers import lead_tasks

NOW = datetime(2026, 12, 2, 10, 17, tzinfo=timezone.utc)
FRESH = NOW - timedelta(minutes=1)
STALE = NOW - pipeline_run.stalled_after() - timedelta(minutes=1)
ICP = {"titles": ["Owner"], "industries": ["fire protection"], "locations": ["Texas"],
       "company_size_ranges": [], "keywords": []}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(pipeline_run, "_now", lambda: NOW)
    monkeypatch.setattr(lead_search_recovery, "_now", lambda: NOW)


def _batch(db, strategy, stage, touched) -> m.LeadBatch:
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=50, stage=stage,
                        icp_criteria_json=ICP, source_provider="apollo",
                        verifier_provider="hunter", created_at=touched, updated_at=touched)
    db.add(batch)
    db.commit()
    return batch


@pytest.fixture(autouse=True)
def _dataset_matching_the_icp(db_session):
    """Sourcing is dataset-only, and from 2026-12-12 the route refuses when
    NOTHING in the shared dataset matches -- for every caller, not only one
    that passed the removed `source="dataset"`
    (docs/features/source-param-removal.md).

    This file is about the in-flight rule, so it needs a batch to be startable:
    one row the ICP above matches. Before the change these tests passed through
    the hole -- `_find` sent `source="provider"`, which skipped the guard, so
    the route queued a batch against an empty dataset. Synthetic (R-S5).
    """
    dataset = m.BusinessDataset(name="in-flight fixture",
                               source_url="upload:in-flight-fixture.csv",
                               status="ready", active=True)
    db_session.add(dataset)
    db_session.commit()
    db_session.add(m.BusinessRecord(
        dataset_id=dataset.id, external_key="in-flight-1",
        business_name="Lone Star Fire Protection LLC", contact_name="ROE, RAE",
        industry="fire protection", city="austin", state="tx",
        domain=None, phone=None, raw_json={}))
    db_session.commit()
    return dataset


def _find(client, strategy):
    # CHANGED REQUIREMENT: `source` was removed from the request on 2026-12-12
    # and extras are refused (422), so this helper no longer sends it; the
    # in-flight rule it exercises is unchanged
    # (docs/features/source-param-removal.md).
    return client.post(f"/strategies/{strategy.id}/leads/source",
                       json={"icp_criteria": ICP})


def _batches(db, strategy) -> int:
    return db.query(m.LeadBatch).filter_by(strategy_id=strategy.id).count()


class TestTheRoute:
    def test_a_running_search_refuses_a_second_one(self, leads_client, db_session,
                                                   verified_strategy, chain_calls):
        running = _batch(db_session, verified_strategy, m.BatchStage.ENRICHING, FRESH)

        r = _find(leads_client, verified_strategy)

        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["error"] == pipeline_run.SEARCH_IN_FLIGHT_ERROR == "lead_search_in_flight"
        assert detail["message"] == pipeline_run.SEARCH_RUNNING_TEXT
        assert "already running" in detail["message"]
        assert detail["batch_id"] == str(running.id)
        assert detail["action"] is None and detail["stalled_since"] is None
        assert chain_calls == [] and _batches(db_session, verified_strategy) == 1

    def test_a_stalled_search_refuses_and_points_at_the_clear(
            self, leads_client, db_session, verified_strategy, chain_calls):
        _batch(db_session, verified_strategy, m.BatchStage.SOURCING, STALE)

        r = _find(leads_client, verified_strategy)

        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["error"] == "lead_search_in_flight"
        assert detail["action"] == pipeline_run.ACTION_CLEAR_STALLED
        assert detail["stalled_since"] == STALE.isoformat()
        assert "stopped and never finished" in detail["message"]
        assert "Clear stuck search" in detail["message"]
        assert "administrator" not in detail["message"].lower()
        assert chain_calls == [] and _batches(db_session, verified_strategy) == 1

    def test_the_second_of_two_clicks_is_refused(self, leads_client, db_session,
                                                 verified_strategy, chain_calls):
        first = _find(leads_client, verified_strategy)
        second = _find(leads_client, verified_strategy)

        assert first.status_code == 202, first.text
        assert second.status_code == 409, second.text
        assert second.json()["detail"]["batch_id"] == first.json()["id"]
        assert len(chain_calls) == 1 and _batches(db_session, verified_strategy) == 1

    @pytest.mark.parametrize("stage", [m.BatchStage.FINALIZED, m.BatchStage.FAILED])
    def test_a_finished_search_does_not_block(self, leads_client, db_session,
                                              verified_strategy, chain_calls, stage):
        _batch(db_session, verified_strategy, stage, STALE)

        assert _find(leads_client, verified_strategy).status_code == 202
        assert len(chain_calls) == 1

    def test_another_strategys_search_does_not_block(self, leads_client, db_session,
                                                     verified_strategy, chain_calls):
        other = m.Strategy(product_id=verified_strategy.product_id,
                           flow_type=m.FlowType.WITH_CLIENTS,
                           status=m.StrategyStatus.VERIFIED)
        db_session.add(other)
        db_session.commit()
        _batch(db_session, other, m.BatchStage.ENRICHING, FRESH)

        assert _find(leads_client, verified_strategy).status_code == 202

    def test_nothing_is_paid_for_before_the_refusal(self, leads_client, db_session,
                                                    verified_strategy, monkeypatch):
        """Refused before the ICP model call and the spend forecast."""
        from app.api import leads as leads_api
        from app.api import spend_guard as spend_guard_api

        _batch(db_session, verified_strategy, m.BatchStage.ENRICHING, FRESH)
        paid: list[str] = []
        monkeypatch.setattr(leads_api, "extract_icp_criteria",
                            lambda *a, **k: paid.append("icp") or ICP)
        monkeypatch.setattr(spend_guard_api, "guard_enrichment_run",
                            lambda *a, **k: paid.append("forecast"))

        r = leads_client.post(f"/strategies/{verified_strategy.id}/leads/source", json={})

        assert r.status_code == 409 and paid == []

    def test_the_batch_row_is_written_under_the_strategy_lock(
            self, leads_client, db_session, verified_strategy, monkeypatch):
        """Order: lock, then the in-flight read, then the new row -- so two
        callers cannot both read "none" (the lock lives until the commit)."""
        order: list[str] = []
        real_lock, real_find = standing.lock_strategy, lead_tasks.batch_in_flight

        def lock(db, strategy_id):
            order.append("lock")
            return real_lock(db, strategy_id)

        def find(db, strategy_id):
            order.append("read")
            return real_find(db, strategy_id)

        monkeypatch.setattr(standing, "lock_strategy", lock)
        monkeypatch.setattr(lead_tasks, "batch_in_flight", find)
        monkeypatch.setattr(lead_tasks, "start_lead_chain",
                            lambda batch_id: order.append("publish"))

        assert _find(leads_client, verified_strategy).status_code == 202
        # The early, cheap read; then lock -> read -> (row committed) -> publish.
        assert order == ["read", "lock", "read", "publish"]

    def test_a_search_that_starts_between_the_two_checks_is_still_refused(
            self, leads_client, db_session, verified_strategy, chain_calls, monkeypatch):
        real_lock = standing.lock_strategy

        def lock(db, strategy_id):
            # Another caller's batch commits just before this one gets the lock.
            db.add(m.LeadBatch(strategy_id=strategy_id, requested_leads=50,
                               stage=m.BatchStage.SOURCING, icp_criteria_json=ICP,
                               created_at=FRESH, updated_at=FRESH))
            db.flush()
            return real_lock(db, strategy_id)

        monkeypatch.setattr(standing, "lock_strategy", lock)

        r = _find(leads_client, verified_strategy)

        assert r.status_code == 409, r.text
        assert r.json()["detail"]["error"] == "lead_search_in_flight"
        assert chain_calls == []


class TestTheSharedRule:
    def test_it_returns_for_a_strategy_with_nothing_in_flight(self, db_session,
                                                              verified_strategy):
        assert pipeline_run.refuse_if_search_running(db_session, verified_strategy,
                                                     now=NOW) is None

    def test_the_stalled_boundary_is_pipeline_runs_own(self, db_session, verified_strategy):
        """Exactly at the window is running, not stalled (stalled_since)."""
        _batch(db_session, verified_strategy, m.BatchStage.SOURCING,
               NOW - pipeline_run.stalled_after())

        with pytest.raises(pipeline_run.SearchInFlight) as raised:
            pipeline_run.refuse_if_search_running(db_session, verified_strategy, now=NOW)

        assert raised.value.action is None and raised.value.stalled_since is None
