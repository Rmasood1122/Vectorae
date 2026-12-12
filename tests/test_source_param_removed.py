"""`POST /strategies/{id}/leads/source` no longer takes a `source` field.

Spec: docs/features/source-param-removal.md.

Sourcing went dataset-only on 2026-12-07 (PR #399): `business_dataset.choose_source`
stopped reading its `requested` argument and returns the dataset for every call.
The request model kept the field, and its description still promised
`'provider' = the configured data provider (Apollo)` and a fallback to the
provider "when nothing in it matches". Neither existed. A caller could ask for
Apollo and be given the dataset with no error -- an API contract that lied.

Offline: SQLite, FakeClaude, the lead chain stubbed by `leads_client`.
"""

from __future__ import annotations

import inspect
import uuid

from app.db import models as m
from app.services import business_dataset as bd
from tests.test_business_dataset import _ready_dataset

MATCHING = {"titles": [], "industries": ["a/c"], "locations": [],
            "company_size_ranges": [], "keywords": []}


class TestTheFieldIsGone:
    def test_the_request_model_has_no_source_field(self):
        from app.api.schemas import SourceLeadsRequest

        assert "source" not in SourceLeadsRequest.model_fields

    def test_choose_source_no_longer_takes_a_requested_argument(self):
        """The parameter the route passed was never read (dead since PR #399)."""
        assert "requested" not in inspect.signature(bd.choose_source).parameters


class TestACallerWhoStillSendsItIsTold:
    """Silently ignoring a caller's explicit choice is the defect being fixed,
    so the removal must not reintroduce the silence: pydantic refuses the body
    and names the field, rather than dropping it and sourcing from the dataset.
    """

    def test_source_provider_is_refused_and_names_the_field(
            self, leads_client, db_session, verified_strategy, chain_calls):
        _ready_dataset(db_session)
        r = leads_client.post(f"/strategies/{verified_strategy.id}/leads/source",
                              json={"icp_criteria": MATCHING, "source": "provider"})
        assert r.status_code == 422, r.text
        assert "source" in r.text
        assert chain_calls == [] and db_session.query(m.LeadBatch).count() == 0

    def test_source_dataset_is_refused_too(
            self, leads_client, db_session, verified_strategy, chain_calls):
        """The field is removed, not narrowed to its one surviving value."""
        _ready_dataset(db_session)
        r = leads_client.post(f"/strategies/{verified_strategy.id}/leads/source",
                              json={"icp_criteria": MATCHING, "source": "dataset"})
        assert r.status_code == 422, r.text
        assert chain_calls == [] and db_session.query(m.LeadBatch).count() == 0

    def test_a_misspelt_field_is_refused_rather_than_ignored(
            self, leads_client, db_session, verified_strategy, chain_calls):
        """Deliberate consequence of forbidding extras: `max_lead` used to be
        dropped in silence, so the batch quietly took the server-wide cap."""
        _ready_dataset(db_session)
        r = leads_client.post(f"/strategies/{verified_strategy.id}/leads/source",
                              json={"icp_criteria": MATCHING, "max_lead": 3})
        assert r.status_code == 422, r.text
        assert chain_calls == [] and db_session.query(m.LeadBatch).count() == 0


class TestEveryShippedClientIsUnaffected:
    """The web app, the Android build and the Python SDK all post `max_leads`
    and `icp_criteria` only (`frontend/src/lib/api/outreach.ts` (sourceLeads),
    `sdk/src/clienthunter/client.py` (_LeadsResource.source)), so none of them
    is on the wire with `source` and none sees a behaviour change."""

    def test_omitting_it_still_sources_from_the_dataset(
            self, leads_client, db_session, verified_strategy, chain_calls):
        _ready_dataset(db_session)
        r = leads_client.post(f"/strategies/{verified_strategy.id}/leads/source",
                              json={"icp_criteria": MATCHING})
        assert r.status_code == 202, r.text
        batch = db_session.get(m.LeadBatch, uuid.UUID(r.json()["id"]))
        assert batch.source_provider == "dataset"
        assert chain_calls == [r.json()["id"]]

    def test_the_body_the_sdk_sends_is_accepted(
            self, leads_client, db_session, verified_strategy):
        _ready_dataset(db_session)
        r = leads_client.post(f"/strategies/{verified_strategy.id}/leads/source",
                              json={"max_leads": 5, "icp_criteria": MATCHING})
        assert r.status_code == 202, r.text


class TestTheEmptyMatchGuardNowRunsForEveryCaller:
    """The guard was keyed on `body.source == "dataset"`, and no shipped client
    ever sent it -- so the only callers it protected were ones that do not
    exist. Criteria the dataset CAN filter but that match nothing queued a
    batch that could only come back empty (`lead_search_found_none`).

    `source_dataset_leads` already ran this check unconditionally
    (`app/mcp/tools/campaigns.py`), so the route and the connector tool
    disagreed about the same rule -- the M-93 shape. Removing `body.source`
    forces the branch to resolve one way or the other; keeping the guard for
    everybody is the conservative half, and it matches the tool.
    """

    def test_filterable_criteria_that_match_nothing_are_refused(
            self, leads_client, db_session, verified_strategy, chain_calls):
        _ready_dataset(db_session)
        criteria = {"titles": [], "industries": ["dentist"], "locations": [],
                    "company_size_ranges": [], "keywords": []}
        # The shape is filterable, so choose_source does not raise ...
        assert bd.can_filter(criteria) is True
        # ... and nothing in the dataset matches it.
        assert bd.count(db_session, criteria) == 0

        r = leads_client.post(f"/strategies/{verified_strategy.id}/leads/source",
                              json={"icp_criteria": criteria})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == "DATASET_NO_MATCH"
        assert chain_calls == [] and db_session.query(m.LeadBatch).count() == 0

    def test_unfilterable_criteria_are_still_refused(
            self, leads_client, db_session, verified_strategy, chain_calls):
        """Unchanged: choose_source raises for criteria naming only titles."""
        _ready_dataset(db_session)
        r = leads_client.post(f"/strategies/{verified_strategy.id}/leads/source",
                              json={"icp_criteria": {"titles": ["CTO"]}})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == "DATASET_NO_MATCH"
        assert chain_calls == [] and db_session.query(m.LeadBatch).count() == 0
