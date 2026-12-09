"""The daily Apollo search continues where the last one stopped
(docs/features/run-pipeline.md).

DEPRECATED: Apollo has been removed (open sources only). This test file tests
Apollo-specific functionality and is no longer relevant. The system now uses
only the dataset for sourcing and Hunter for email verification.

`ApolloAdapter.search` always read page 1 with the same filters, so from the
second day the daily job read the same people, skipped every one as a
duplicate and sourced almost nothing new. A search now starts at the record
where the last search of the SAME criteria for the same strategy stopped;
that position lives in the batch's own `summary_json` (no schema change).

Offline (R-G6): a fake Apollo behind httpx.MockTransport, fakeredis, SQLite.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.config import settings
from app.db import models as m
from app.integrations import apollo as apollo_module
from app.integrations.apollo import ApolloAdapter
from app.services import lead_search_cursor
from app.workers import lead_tasks

# Mark all tests in this file as deprecated since Apollo is no longer used
pytestmark = pytest.mark.skip(reason="Apollo has been removed — using dataset and Hunter only")

ICP = {"titles": ["Owner"], "industries": [], "locations": ["Texas, US"],
       "company_size_ranges": [], "keywords": []}
OTHER_ICP = {**ICP, "locations": ["Georgia, US"]}
DAY_1 = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)


def _person(i: int) -> dict:
    return {"id": f"ap_{i}", "name": f"Person {i}", "first_name": "Person",
            "last_name": str(i), "title": "Owner",
            "organization": {"name": f"Acme {i}", "primary_domain": f"acme{i}.example.com"}}


class FakeApollo:
    """A result list of `total` people per location, served in pages. Every
    request is recorded as (location, page, per_page)."""

    def __init__(self, total: int):
        self.total = total
        self.requests: list[tuple[str, int, int]] = []

    def handler(self, request):
        params = request.url.params
        page, per_page = int(params["page"]), int(params["per_page"])
        location = params.get("person_locations[]") or ""
        self.requests.append((location, page, per_page))
        first = (page - 1) * per_page
        base = 0 if location.startswith("Texas") else 10_000
        people = [_person(base + i) for i in range(first, min(first + per_page, self.total))]
        return httpx.Response(200, json={"people": people, "total_entries": self.total})

    def pages(self) -> list[int]:
        return [page for _location, page, _size in self.requests]


@pytest.fixture
def apollo_of(fake_redis, monkeypatch):
    monkeypatch.setattr(settings, "apollo_page_size", 25)

    def build(fake: FakeApollo) -> ApolloAdapter:
        return ApolloAdapter(
            api_key="test-apollo-key", redis=fake_redis, sleep=lambda s: None,
            http=httpx.Client(base_url="https://api.apollo.io/api/v1",
                              transport=httpx.MockTransport(fake.handler)))
    return build


def _batch(db, strategy, *, day: int, icp=ICP, requested=50) -> m.LeadBatch:
    stamp = DAY_1 + timedelta(days=day - 1)
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=requested,
                        icp_criteria_json=icp, source_provider="apollo",
                        verifier_provider="hunter", created_at=stamp, updated_at=stamp)
    db.add(batch)
    db.commit()
    return batch


def _source(db, strategy, adapter, **kwargs) -> tuple[m.LeadBatch, dict]:
    batch = _batch(db, strategy, **kwargs)
    return batch, lead_tasks.source_leads_impl(db, batch.id, source=adapter)


def _external_ids(db, batch) -> list[int]:
    return sorted(int(lead.external_id.split("_")[1])
                  for lead in db.query(m.Lead).filter_by(batch_id=batch.id))


class TestTheNextSearchContinues:
    def test_day_two_asks_for_the_next_pages_and_adds_new_people(
            self, db_session, verified_strategy, apollo_of):
        fake = FakeApollo(total=500)
        adapter = apollo_of(fake)

        first, counts_1 = _source(db_session, verified_strategy, adapter, day=1)
        second, counts_2 = _source(db_session, verified_strategy, adapter, day=2)

        assert fake.pages() == [1, 2, 3, 4]
        assert counts_1["added"] == 50 and counts_1["duplicates"] == 0
        assert counts_2["added"] == 50 and counts_2["duplicates"] == 0, (
            "day two must not re-read day one's people")
        assert _external_ids(db_session, first) == list(range(0, 50))
        assert _external_ids(db_session, second) == list(range(50, 100))
        assert (counts_2["search_start"], counts_2["search_next"]) == (50, 100)
        assert counts_2["search_exhausted"] is False

    def test_a_search_that_stops_inside_a_page_resumes_inside_it(
            self, db_session, verified_strategy, apollo_of):
        """60 leads at 25 a page stops ten records into page 3. The page size
        is never shrunk (a page number means the same records only at the
        same size), and the next search skips the ten already read."""
        fake = FakeApollo(total=500)
        adapter = apollo_of(fake)

        first, _ = _source(db_session, verified_strategy, adapter, day=1, requested=60)
        second, counts = _source(db_session, verified_strategy, adapter, day=2, requested=20)

        assert {size for _l, _p, size in fake.requests} == {25}
        # Page 3 is needed again for its last fifteen records; within the
        # cache's lifetime it is the cached copy, so only page 4 is requested.
        assert fake.pages() == [1, 2, 3, 4]
        assert _external_ids(db_session, first) == list(range(0, 60))
        assert _external_ids(db_session, second) == list(range(60, 80))
        assert counts["duplicates"] == 0

    def test_the_position_survives_the_finalize_stage(self, db_session, verified_strategy,
                                                      apollo_of, monkeypatch):
        """finalize rewrites summary_json; the cursor must still be there."""
        fake = FakeApollo(total=500)
        adapter = apollo_of(fake)
        monkeypatch.setattr(lead_tasks, "_score_batch", lambda *a, **k: None, raising=False)
        first, _ = _source(db_session, verified_strategy, adapter, day=1)

        lead_tasks.finalize_lead_batch_impl(db_session, first.id)

        db_session.expire_all()
        summary = db_session.get(m.LeadBatch, first.id).summary_json
        assert summary["total"] == 50 and summary["counts"]["sourced"] == 50
        assert summary[lead_search_cursor.KEY]["next"] == 50
        _second, counts = _source(db_session, verified_strategy, adapter, day=2)
        assert counts["search_start"] == 50 and counts["added"] == 50

    def test_a_retried_source_stage_reads_the_same_records_again(
            self, db_session, verified_strategy, apollo_of):
        """The start comes from EARLIER batches only: a retry of the same
        batch must not skip ahead past records it never inserted."""
        fake = FakeApollo(total=500)
        adapter = apollo_of(fake)
        _source(db_session, verified_strategy, adapter, day=1)
        second = _batch(db_session, verified_strategy, day=2)

        once = lead_tasks.source_leads_impl(db_session, second.id, source=adapter)
        again = lead_tasks.source_leads_impl(db_session, second.id, source=adapter)

        assert once["search_start"] == again["search_start"] == 50
        assert once["added"] == 50 and again["added"] == 0, "nothing past record 100"
        assert _external_ids(db_session, second) == list(range(50, 100))
        # The retry's pages came from the cache: no further request was made.
        assert fake.pages() == [1, 2, 3, 4]

    def test_another_strategy_starts_at_the_first_record(self, db_session, verified_strategy,
                                                         apollo_of):
        fake = FakeApollo(total=500)
        adapter = apollo_of(fake)
        _source(db_session, verified_strategy, adapter, day=1)
        other = m.Strategy(product_id=verified_strategy.product_id,
                           flow_type=m.FlowType.WITH_CLIENTS,
                           status=m.StrategyStatus.VERIFIED)
        db_session.add(other)
        db_session.commit()

        _batch_2, counts = _source(db_session, other, adapter, day=2)

        assert counts["search_start"] == 0 and counts["added"] == 50


class TestChangedCriteriaRestart:
    def test_new_criteria_start_at_the_first_record(self, db_session, verified_strategy,
                                                    apollo_of):
        fake = FakeApollo(total=500)
        adapter = apollo_of(fake)
        _source(db_session, verified_strategy, adapter, day=1)

        _second, counts = _source(db_session, verified_strategy, adapter, day=2,
                                  icp=OTHER_ICP)

        assert counts["search_start"] == 0 and counts["added"] == 50
        assert fake.requests[2:] == [("Georgia, US", 1, 25), ("Georgia, US", 2, 25)]

    def test_going_back_to_the_first_criteria_continues_them(
            self, db_session, verified_strategy, apollo_of):
        fake = FakeApollo(total=500)
        adapter = apollo_of(fake)
        _source(db_session, verified_strategy, adapter, day=1)
        _source(db_session, verified_strategy, adapter, day=2, icp=OTHER_ICP)

        _third, counts = _source(db_session, verified_strategy, adapter, day=3)

        assert counts["search_start"] == 50 and counts["duplicates"] == 0

    def test_the_fingerprint_ignores_key_order_only(self):
        key = lead_search_cursor.criteria_key
        assert key({"a": [1], "b": [2]}) == key({"b": [2], "a": [1]})
        assert key(ICP) != key(OTHER_ICP)
        assert key(None) == key({})


class TestExhaustion:
    def test_it_is_reported_in_the_batch_result_not_looped(
            self, db_session, verified_strategy, apollo_of):
        fake = FakeApollo(total=60)
        adapter = apollo_of(fake)
        _source(db_session, verified_strategy, adapter, day=1)

        second, counts = _source(db_session, verified_strategy, adapter, day=2)

        assert counts["added"] == 10 and counts["search_exhausted"] is True
        assert counts["search_next"] == 60
        # ONE pass over what was left: no wrap-around inside the search.
        assert fake.pages() == [1, 2, 3]
        db_session.expire_all()
        stored = db_session.get(m.LeadBatch, second.id).summary_json[lead_search_cursor.KEY]
        assert stored["exhausted"] is True

    def test_the_search_after_an_exhausted_one_starts_again_at_the_first_record(
            self, db_session, verified_strategy, apollo_of, fake_redis):
        fake = FakeApollo(total=60)
        adapter = apollo_of(fake)
        _source(db_session, verified_strategy, adapter, day=1)
        _source(db_session, verified_strategy, adapter, day=2)
        fake.total = 80                     # twenty new people have appeared
        fake_redis.flushall()               # the day-old cached pages have expired

        _third, counts_3 = _source(db_session, verified_strategy, adapter, day=3)
        _fourth, counts_4 = _source(db_session, verified_strategy, adapter, day=4)

        assert counts_3["search_start"] == 0 and counts_3["duplicates"] == 50
        assert counts_4["search_start"] == 50
        assert counts_4["added"] == 20 and counts_4["search_exhausted"] is True

    def test_a_position_past_the_end_reports_exhaustion_with_no_lead(
            self, db_session, verified_strategy, apollo_of):
        """The list shrank below the stored position."""
        fake = FakeApollo(total=500)
        adapter = apollo_of(fake)
        _source(db_session, verified_strategy, adapter, day=1)
        fake.total = 30

        _second, counts = _source(db_session, verified_strategy, adapter, day=2)

        assert counts["added"] == 0 and counts["search_exhausted"] is True

    def test_apollos_page_ceiling_is_respected(self, db_session, verified_strategy,
                                               apollo_of, monkeypatch):
        monkeypatch.setattr(apollo_module, "_SEARCH_PAGES_MAX", 3)
        fake = FakeApollo(total=500)
        adapter = apollo_of(fake)
        _source(db_session, verified_strategy, adapter, day=1)       # pages 1-2

        _second, counts = _source(db_session, verified_strategy, adapter, day=2)

        assert max(fake.pages()) == 3, "no page past the ceiling is ever requested"
        assert counts["added"] == 25 and counts["search_exhausted"] is True


class TestWhatDidNotChange:
    def test_a_source_that_cannot_continue_is_called_exactly_as_before(
            self, db_session, verified_strategy):
        class Plain:
            provider = "fakesource"

            def __init__(self):
                self.calls = []

            def search(self, criteria, limit):
                self.calls.append((criteria, limit))
                return []

        plain = Plain()
        batch = _batch(db_session, verified_strategy, day=1)

        counts = lead_tasks.source_leads_impl(db_session, batch.id, source=plain)

        assert plain.calls == [(ICP, 50)]
        assert counts == {"added": 0, "duplicates": 0, "suppressed": 0, "plan_limit": 0}
        assert db_session.get(m.LeadBatch, batch.id).summary_json is None

    def test_a_junk_cursor_row_starts_at_the_first_record(self, db_session,
                                                          verified_strategy, apollo_of):
        fake = FakeApollo(total=500)
        adapter = apollo_of(fake)
        junk = _batch(db_session, verified_strategy, day=1)
        junk.summary_json = {lead_search_cursor.KEY: {
            "provider": "apollo", "criteria": lead_search_cursor.criteria_key(ICP),
            "next": "fifty", "exhausted": False}}
        db_session.commit()

        _second, counts = _source(db_session, verified_strategy, adapter, day=2)

        assert counts["search_start"] == 0

    def test_first_search_with_no_exact_industry_match_keeps_using_keywords(
            self, db_session, verified_strategy, fake_redis, monkeypatch):
        """The keyword fallback is a different result list; day two must
        continue THAT list, not go back to the exact filter."""
        monkeypatch.setattr(settings, "apollo_page_size", 25)
        seen: list[tuple[bool, int]] = []

        def handler(request):
            params = request.url.params
            exact = "organization_industries[]" in params
            page = int(params["page"])
            seen.append((exact, page))
            if exact:
                return httpx.Response(200, json={"people": [], "total_entries": 0})
            first = (page - 1) * 25
            return httpx.Response(200, json={
                "people": [_person(i) for i in range(first, first + 25)],
                "total_entries": 500})

        adapter = ApolloAdapter(
            api_key="k", redis=fake_redis, sleep=lambda s: None,
            http=httpx.Client(base_url="https://api.apollo.io/api/v1",
                              transport=httpx.MockTransport(handler)))
        icp = {**ICP, "industries": ["fire protection"]}

        _source(db_session, verified_strategy, adapter, day=1, icp=icp)
        _second, counts = _source(db_session, verified_strategy, adapter, day=2, icp=icp)

        assert seen == [(True, 1), (False, 1), (False, 2), (False, 3), (False, 4)]
        assert counts["search_start"] == 50 and counts["added"] == 50
