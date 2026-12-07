"""source_dataset_leads: queue a dataset-sourced lead batch from the connector.

What must hold (M-80, M-91):
- Success path: creates a LeadBatch row, writes one audit event, returns the
  expected dict. No real ICP extraction, spend-guard or Celery call happens.
- Cross-tenant: another account's strategy id → "not found" (R-C4).
- Unverified strategy: tool error naming the status, requires VERIFIED.
- dataset_no_match: 0 matching records → ToolError (not a 500).
- max_leads bounds: 0 or 501 → ToolError before any DB write.
- Write scope required: read-only token → insufficient_scope.
"""
from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from app.db import models as m
from tests.mcp.conftest import call_tool, data, error_text_safe

WRITE = "leadpilot:read leadpilot:write"

# --- helpers -----------------------------------------------------------------


def _make_verified(db, strategy):
    """Set a strategy to VERIFIED so the tool accepts it."""
    strategy.status = m.StrategyStatus.VERIFIED
    db.commit()


@contextmanager
def _mock_sourcing_path(*, dataset_count: int = 5, source_provider: str = "dataset"):
    """Monkeypatch every expensive call the tool makes after the status check.

    Nothing here touches the network, the AI model, or Celery (R-S6, R-G6).
    """
    mock_forecast = MagicMock()

    with (
        patch("app.workers.lead_tasks.strategy_lead_room", return_value=500),
        patch("app.api.metering.metered", return_value=_null_cm()),
        patch("app.services.icp_extraction.extract_icp_criteria",
              return_value={"industries": ["HVAC"]}),
        patch("app.services.icp_extraction.ensure_pattern_key"),
        patch("app.services.business_dataset.count", return_value=dataset_count),
        patch("app.services.business_dataset.choose_source",
              return_value=source_provider),
        patch("app.api.spend_guard.guard_enrichment_run",
              return_value=mock_forecast),
        patch("app.api.spend_guard.link"),
        patch("app.workers.lead_tasks.start_lead_chain"),
    ):
        yield mock_forecast


@contextmanager
def _null_cm():
    """A no-op context manager to stand in for `metered()`."""
    yield None


# --- tests -------------------------------------------------------------------


def test_success_creates_batch_and_audit(world, db_session):
    """Happy path: tool returns the right keys, one LeadBatch row is created,
    and one security_audit_events row is written (M-91)."""
    _make_verified(db_session, world.mine.strategy)

    with _mock_sourcing_path():
        result = call_tool(
            world.me,
            "source_dataset_leads",
            {"strategy_id": str(world.mine.strategy.id)},
            scope=WRITE,
        )

    out = data(result)
    assert "batch_id" in out
    assert "strategy_id" in out
    assert "requested_leads" in out
    assert "source_provider" in out
    assert "summary" in out
    assert str(world.mine.strategy.id) in out["strategy_id"]

    # LeadBatch row was committed
    db_session.expire_all()
    import uuid
    batch = db_session.get(m.LeadBatch, uuid.UUID(out["batch_id"]))
    assert batch is not None
    assert batch.strategy_id == world.mine.strategy.id

    # Exactly one audit row for this action (M-91)
    events = (
        db_session.query(m.SecurityAuditEvent)
        .filter_by(action="mcp.source_dataset_leads")
        .all()
    )
    assert len(events) == 1
    evt = events[0]
    # outcome and detail are stored in details_json (SecurityAuditEvent has no
    # top-level outcome column; audit() packs them into details_json)
    assert evt.details_json["outcome"] == "sourcing_started"
    assert str(batch.id) in evt.details_json.get("detail", "")


def test_success_with_explicit_max_leads(world, db_session):
    """max_leads is respected and the requested count lands on the batch row."""
    _make_verified(db_session, world.mine.strategy)

    with _mock_sourcing_path():
        result = call_tool(
            world.me,
            "source_dataset_leads",
            {"strategy_id": str(world.mine.strategy.id), "max_leads": 10},
            scope=WRITE,
        )

    out = data(result)
    assert out["requested_leads"] == 10


def test_cross_tenant_is_not_found(world, db_session):
    """Another account's strategy id returns a tool error, never 403 (R-C4)."""
    _make_verified(db_session, world.theirs.strategy)

    with _mock_sourcing_path():
        result = call_tool(
            world.me,
            "source_dataset_leads",
            {"strategy_id": str(world.theirs.strategy.id)},
            scope=WRITE,
        )

    text = error_text_safe(result)
    assert result.is_error
    assert "not found" in text.lower() or "strategy" in text.lower()


def test_unverified_strategy_is_refused(world, db_session):
    """A strategy that is not VERIFIED triggers a ToolError before any
    external call (status is never None in _tenant, but we can set a
    non-VERIFIED status explicitly)."""
    world.mine.strategy.status = m.StrategyStatus.PENDING
    db_session.commit()

    with _mock_sourcing_path():
        result = call_tool(
            world.me,
            "source_dataset_leads",
            {"strategy_id": str(world.mine.strategy.id)},
            scope=WRITE,
        )

    assert result.is_error
    text = error_text_safe(result)
    assert "verified" in text.lower()


def test_dataset_no_match_raises_tool_error(world, db_session):
    """When business_dataset.count returns 0 the tool surfaces dataset_no_match
    as a ToolError, not a 500 or a silent success."""
    _make_verified(db_session, world.mine.strategy)

    with _mock_sourcing_path(dataset_count=0):
        result = call_tool(
            world.me,
            "source_dataset_leads",
            {"strategy_id": str(world.mine.strategy.id)},
            scope=WRITE,
        )

    assert result.is_error
    text = error_text_safe(result)
    assert "dataset" in text.lower() or "match" in text.lower()


def test_criteria_the_dataset_cannot_filter_on_are_no_match(world, db_session):
    """GAP-OUT-17: an ICP of job titles only names nothing the dataset can be
    filtered on, so the tool refuses and creates no batch. The error message
    tells the user to add industries, keywords, or locations."""
    _make_verified(db_session, world.mine.strategy)

    with (_mock_sourcing_path(dataset_count=5),
          patch("app.services.icp_extraction.extract_icp_criteria",
                return_value={"titles": ["Owner"], "industries": [], "locations": [],
                              "keywords": [], "company_size_ranges": []})):
        result = call_tool(
            world.me,
            "source_dataset_leads",
            {"strategy_id": str(world.mine.strategy.id)},
            scope=WRITE,
        )

    assert result.is_error
    error_msg = error_text_safe(result).lower()
    # The dataset-only sourcing requires industries, keywords, or locations to filter
    assert "industries" in error_msg or "keywords" in error_msg or "locations" in error_msg or "match" in error_msg
    assert db_session.query(m.LeadBatch).count() == 0


def test_max_leads_zero_is_refused(world, db_session):
    """max_leads=0 is out of range (1–500) and must be caught before any DB
    write; the strategy need not be VERIFIED to hit this guard."""
    with _mock_sourcing_path():
        result = call_tool(
            world.me,
            "source_dataset_leads",
            {"strategy_id": str(world.mine.strategy.id), "max_leads": 0},
            scope=WRITE,
        )

    assert result.is_error
    text = error_text_safe(result)
    assert "max_leads" in text.lower() or "between" in text.lower()


def test_max_leads_over_500_is_refused(world, db_session):
    """max_leads=501 is out of range and refused before any DB write."""
    with _mock_sourcing_path():
        result = call_tool(
            world.me,
            "source_dataset_leads",
            {"strategy_id": str(world.mine.strategy.id), "max_leads": 501},
            scope=WRITE,
        )

    assert result.is_error
    text = error_text_safe(result)
    assert "max_leads" in text.lower() or "between" in text.lower()


def test_read_scope_is_refused(world, db_session):
    """A read-only token must not be able to call a write tool (M-59, M-91)."""
    _make_verified(db_session, world.mine.strategy)

    with _mock_sourcing_path():
        result = call_tool(
            world.me,
            "source_dataset_leads",
            {"strategy_id": str(world.mine.strategy.id)},
            scope="leadpilot:read",
        )

    assert result.is_error
    text = error_text_safe(result)
    # The MCP step-up error or a scope refusal both use "scope" or "write"
    assert "scope" in text.lower() or "write" in text.lower() or "permission" in text.lower()


# --- one search at a time (docs/features/stuck-lead-search.md, "Find leads") --
# The tool created its batch with neither the in-flight check nor the strategy
# row lock, so it could start a paid chain beside a running one (M-46). It now
# shares the Find-leads route's rule, pipeline_run.refuse_if_search_running
# (M-93). The clock and each compared timestamp are pinned (M-69).

from datetime import datetime, timedelta, timezone  # noqa: E402

from app.services import pipeline_run  # noqa: E402

_NOW = datetime(2026, 12, 2, 10, 17, tzinfo=timezone.utc)


def _in_flight_batch(db, strategy, touched) -> m.LeadBatch:
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=50,
                        stage=m.BatchStage.ENRICHING, source_provider="dataset",
                        created_at=touched, updated_at=touched)
    db.add(batch)
    db.commit()
    return batch


def test_a_running_search_refuses_a_second_one(world, db_session, monkeypatch):
    monkeypatch.setattr(pipeline_run, "_now", lambda: _NOW)
    _make_verified(db_session, world.mine.strategy)
    _in_flight_batch(db_session, world.mine.strategy, _NOW - timedelta(minutes=1))

    with _mock_sourcing_path() as forecast, \
            patch("app.workers.lead_tasks.start_lead_chain") as chain, \
            patch("app.services.icp_extraction.extract_icp_criteria") as icp:
        result = call_tool(world.me, "source_dataset_leads",
                           {"strategy_id": str(world.mine.strategy.id)}, scope=WRITE)

    assert result.is_error
    assert "already running" in error_text_safe(result)
    assert not chain.called and not icp.called and not forecast.called
    assert db_session.query(m.LeadBatch).count() == 1


def test_a_stalled_search_refuses_and_points_at_the_clear(world, db_session, monkeypatch):
    monkeypatch.setattr(pipeline_run, "_now", lambda: _NOW)
    _make_verified(db_session, world.mine.strategy)
    stale = _NOW - pipeline_run.stalled_after() - timedelta(minutes=1)
    _in_flight_batch(db_session, world.mine.strategy, stale)

    with _mock_sourcing_path(), patch("app.workers.lead_tasks.start_lead_chain") as chain:
        result = call_tool(world.me, "source_dataset_leads",
                           {"strategy_id": str(world.mine.strategy.id)}, scope=WRITE)

    assert result.is_error
    text = error_text_safe(result)
    assert "stopped and never finished" in text and "Clear stuck search" in text
    assert not chain.called and db_session.query(m.LeadBatch).count() == 1


def test_another_accounts_running_search_does_not_block_mine(world, db_session,
                                                             monkeypatch):
    monkeypatch.setattr(pipeline_run, "_now", lambda: _NOW)
    _make_verified(db_session, world.mine.strategy)
    _in_flight_batch(db_session, world.theirs.strategy, _NOW - timedelta(minutes=1))

    with _mock_sourcing_path():
        result = call_tool(world.me, "source_dataset_leads",
                           {"strategy_id": str(world.mine.strategy.id)}, scope=WRITE)

    assert not result.is_error
