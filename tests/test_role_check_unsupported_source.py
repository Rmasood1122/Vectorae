"""A role check is not spent on a source that cannot answer it.

`champion_tracker.reverify` reads the person a lead source returns and compares
it with what we hold. `read_person` requires `enrichment["person"]`, and
`DatasetLeadSource.enrich` returns an `organization` block and nothing else --
there is no person in a business registry row. So `compare(lead, None)` gave
`not_found` for EVERY dataset lead, and since #399 made sourcing dataset-only
that is every lead: a budget unit and a ledger row spent per lead, retried
every 7 days for ever, for an answer that is structurally impossible. (The
field mapping `read_person` uses is Apollo's, and its own docstring marks it
UNVERIFIED -- it was written for a provider this product no longer sources
from.)

`not_found` is also a false signal, not merely waste: it is indistinguishable
from "we looked and this person is gone", which is what the outcome means for a
source that CAN answer.

So a source that cannot return a person is asked nothing. The properties:
  * nothing is spent and no ledger row is written,
  * the outcome is its own value, not `not_found`,
  * it is not retried on the 7-day `not_found` schedule, because the reason is
    structural rather than transient,
  * a person-capable source is completely unaffected.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.db import models as m
from app.services import champion_tracker

NOW = datetime(2026, 9, 16, 12, 0, tzinfo=timezone.utc)


class _PersonlessSource:
    """What DatasetLeadSource.enrich really returns: an organization, no person."""

    provider = "dataset"
    provides_person = False

    def __init__(self):
        self.calls = 0

    def enrich(self, raw):
        self.calls += 1
        from app.integrations.base import EnrichedLead

        return EnrichedLead.from_raw(raw, {"organization": {"industry": "HVAC"}})


class _PersonSource(_PersonlessSource):
    """A source that does carry a person record."""

    provider = "apollo"
    provides_person = True

    def enrich(self, raw):
        self.calls += 1
        from app.integrations.base import EnrichedLead

        return EnrichedLead.from_raw(raw, {"person": {
            "title": "Operations Manager", "name": raw.full_name,
            "organization": {"name": raw.company, "primary_domain": "blaze.test"}}})


@pytest.fixture()
def lead(db_session, verified_strategy):
    row = m.Lead(strategy_id=verified_strategy.id, source="dataset", external_id="RC1",
                 full_name="Sara Khan", title="Operations Manager",
                 company="Blaze Safety", email="sara@blaze.test",
                 enrichment_json={"company_domain": "blaze.test"},
                 status=m.LeadStatus.VERIFIED)
    db_session.add(row)
    db_session.commit()
    return row


class TestAPersonlessSourceIsNotAsked:
    def test_the_source_is_never_called(self, db_session, lead):
        source = _PersonlessSource()
        champion_tracker.reverify(db_session, lead, source, trigger="test", now=NOW)
        assert source.calls == 0, "nothing may be spent on a source with no person data"

    def test_the_outcome_is_not_not_found(self, db_session, lead):
        result = champion_tracker.reverify(db_session, lead, _PersonlessSource(),
                                           trigger="test", now=NOW)
        assert result["outcome"] != champion_tracker.NOT_FOUND
        assert result["outcome"] == champion_tracker.UNSUPPORTED_SOURCE

    def test_no_ledger_row_is_written(self, db_session, lead):
        before = db_session.query(m.EnrichmentAttempt).count()
        champion_tracker.reverify(db_session, lead, _PersonlessSource(),
                                  trigger="test", now=NOW)
        assert db_session.query(m.EnrichmentAttempt).count() == before

    def test_it_is_not_retried_on_the_seven_day_schedule(self, db_session, lead):
        champion_tracker.reverify(db_session, lead, _PersonlessSource(),
                                  trigger="test", now=NOW)
        db_session.refresh(lead)
        state = champion_tracker.role_check(lead)
        assert state.get("retry_after") is None, (
            "a structural limit is not a transient miss; re-asking weekly for ever "
            "is exactly the waste this fixes")


class TestAPersonCapableSourceIsUnaffected:
    def test_it_is_still_called_and_compared(self, db_session, lead):
        source = _PersonSource()
        result = champion_tracker.reverify(db_session, lead, source,
                                           trigger="test", now=NOW)
        assert source.calls == 1
        assert result["outcome"] != champion_tracker.UNSUPPORTED_SOURCE

    def test_a_source_that_does_not_declare_itself_is_still_called(self, db_session, lead):
        """Default True: every existing adapter keeps working untouched, since
        none of them declares the attribute."""
        class _Undeclared:
            provider = "apollo"

            def __init__(self):
                self.calls = 0

            def enrich(self, raw):
                self.calls += 1
                from app.integrations.base import EnrichedLead

                return EnrichedLead.from_raw(raw, {"person": {
                    "title": "Operations Manager", "name": raw.full_name,
                    "organization": {"name": raw.company,
                                     "primary_domain": "blaze.test"}}})

        source = _Undeclared()
        assert not hasattr(source, "provides_person")
        champion_tracker.reverify(db_session, lead, source, trigger="test", now=NOW)
        assert source.calls == 1
