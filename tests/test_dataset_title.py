"""The shared dataset carries a contact's title through to the lead.

Spec: docs/features/dataset-title.md.

WHY THIS EXISTS. #282 made a non-empty `Lead.title` a precondition of an
automatic VERIFIED (`app/services/lead_status.py` gate_automatic_verification),
and VERIFIED is the send gate -- `sequence_engine.ENROLLABLE_STATUSES` is
exactly {VERIFIED}. The dataset path could not satisfy it: there was no
`title` in `COLUMN_ALIASES`, no `title` column on `business_records`, and
`dataset_lead_source.record_to_raw` hard-coded `title=None`. So every
dataset lead held at FLAGGED for ever and nothing from the only live lead
source could be mailed -- while `scripts/tdlr_to_vectorae.py` was already
writing a title ("Owner") into the CSV that the dataset layer then dropped.

These tests pin BOTH directions: a titled record becomes a mailable lead,
and a record with no title still holds at FLAGGED (#282 is not weakened).

Offline and deterministic (R-G6): SQLite, FakeVerifier, no network.
"""

from __future__ import annotations

import uuid

import pytest

from app.db import models as m
from app.db.models import LeadStatus
from app.services import business_dataset as bd
from app.services.dataset_lead_source import record_to_raw
from app.workers import lead_tasks

TITLED_ROW = {
    "license_type": "A/C Contractor", "license_number": "TACLA9001",
    "name": "SMITH, JOHN", "business_name": "Cool Air Services LLC",
    "title": "Owner", "business_city": "Austin", "business_state": "TX",
}


def _record(db_session, **kw) -> m.BusinessRecord:
    """One business_records row, straight in -- no import machinery."""
    dataset = m.BusinessDataset(name="T", source_url="https://x.test/r.json",
                                active=True, status="ready")
    db_session.add(dataset)
    db_session.commit()
    values = {"external_key": uuid.uuid4().hex, "business_name": "Cool Air Services LLC",
              "contact_name": "John Smith"}
    values.update(kw)
    record = m.BusinessRecord(dataset_id=dataset.id, **values)
    db_session.add(record)
    db_session.commit()
    return record


# --------------------------------------------------------------------------
# 1. The column mapping
# --------------------------------------------------------------------------


class TestTheColumnMapping:
    def test_a_title_column_is_detected(self):
        assert bd.map_columns(TITLED_ROW.keys()).get("title") == "title"

    @pytest.mark.parametrize("header", [
        "title", "job_title", "contact_title", "owner_title", "position"])
    def test_every_alias_is_detected(self, header):
        assert bd.map_columns(["business_name", header]).get("title") == header

    def test_a_source_with_no_title_column_leaves_it_unmapped(self):
        assert "title" not in bd.map_columns(["business_name", "name", "city"])


# --------------------------------------------------------------------------
# 2. Normalisation
# --------------------------------------------------------------------------


class TestNormalise:
    def test_the_title_is_kept(self):
        values = bd.normalise(TITLED_ROW, bd.map_columns(TITLED_ROW.keys()))
        assert values["title"] == "Owner"

    def test_it_is_truncated_to_the_column_width(self):
        """Lead.title and business_records.title are both String(200)."""
        row = {**TITLED_ROW, "title": "O" * 400}
        values = bd.normalise(row, bd.map_columns(row.keys()))
        assert len(values["title"]) == 200

    def test_an_absent_title_is_none_not_missing(self):
        """_upsert_chunk does BusinessRecord(**values), so the key must exist."""
        row = {k: v for k, v in TITLED_ROW.items() if k != "title"}
        values = bd.normalise(row, bd.map_columns(row.keys()))
        assert values["title"] is None


# --------------------------------------------------------------------------
# 3. The import writes it
# --------------------------------------------------------------------------


class TestTheImport:
    def test_the_record_stores_the_title(self, db_session):
        dataset = m.BusinessDataset(name="TDLR", source_url="https://x.test/r.json")
        db_session.add(dataset)
        db_session.commit()
        bd.import_rows(db_session, dataset, iter([TITLED_ROW]))

        record = db_session.query(m.BusinessRecord).one()
        assert record.title == "Owner"


# --------------------------------------------------------------------------
# 4. The lead conversion -- the line that was hard-coded to None
# --------------------------------------------------------------------------


class TestTheLeadConversion:
    def test_record_to_raw_carries_the_title(self, db_session):
        record = _record(db_session, title="Owner")
        assert record_to_raw(record).title == "Owner"

    def test_a_record_without_a_title_still_gives_none(self, db_session):
        """Never guessed: no title in the registry row means no title."""
        record = _record(db_session, title=None)
        assert record_to_raw(record).title is None


# --------------------------------------------------------------------------
# 5. The send gate is reachable again -- and still closed without a title
# --------------------------------------------------------------------------


def _dataset_lead(db_session, strategy, batch, *, title, ext):
    lead = m.Lead(
        strategy_id=strategy.id, batch_id=batch.id, source=bd.SOURCE,
        external_id=ext, full_name="John Smith", title=title,
        company="Cool Air Services LLC", email=f"{ext.lower()}@coolair.test",
        status=LeadStatus.EMAIL_FOUND,
    )
    db_session.add(lead)
    db_session.commit()
    return lead


class TestTheSendGate:
    def test_a_titled_dataset_lead_reaches_verified(
            self, db_session, verified_strategy, lead_batch, fake_verifier):
        """The whole point: a dataset lead can be mailed again."""
        _dataset_lead(db_session, verified_strategy, lead_batch,
                      title="Owner", ext="DT1")

        lead_tasks.verify_emails_impl(db_session, lead_batch.id, verifier=fake_verifier)

        lead = db_session.query(m.Lead).filter(m.Lead.external_id == "DT1").one()
        assert lead.status is LeadStatus.VERIFIED

    def test_an_untitled_dataset_lead_still_holds_at_flagged(
            self, db_session, verified_strategy, lead_batch, fake_verifier):
        """#282 is not weakened by this change (R-G2)."""
        _dataset_lead(db_session, verified_strategy, lead_batch,
                      title=None, ext="DT2")

        lead_tasks.verify_emails_impl(db_session, lead_batch.id, verifier=fake_verifier)

        lead = db_session.query(m.Lead).filter(m.Lead.external_id == "DT2").one()
        assert lead.status is LeadStatus.FLAGGED


# --------------------------------------------------------------------------
# 6. The backfill rule for rows imported before the column existed
# --------------------------------------------------------------------------


class TestTitleFromRaw:
    """`raw_json` keeps every non-empty source column, so a title imported
    before this change is still there to recover -- see
    scripts/backfill_business_record_title.py."""

    @pytest.mark.parametrize("key", [
        "title", "job_title", "contact_title", "owner_title", "position"])
    def test_it_finds_the_title_under_any_alias(self, key):
        assert bd.title_from_raw({"business_name": "X", key: "Owner"}) == "Owner"

    def test_it_does_not_invent_one(self):
        assert bd.title_from_raw({"business_name": "X", "city": "Austin"}) is None

    def test_it_tolerates_a_missing_or_odd_payload(self):
        assert bd.title_from_raw(None) is None
        assert bd.title_from_raw({}) is None
        assert bd.title_from_raw({"title": "   "}) is None

    def test_it_is_truncated_like_the_column(self):
        assert len(bd.title_from_raw({"title": "O" * 400})) == 200


class TestTheBackfill:
    """business_dataset.backfill_titles, driven by
    scripts/backfill_business_record_title.py."""

    def test_a_dry_run_changes_nothing(self, db_session):
        record = _record(db_session, title=None, raw_json={"title": "Owner"})

        assert bd.backfill_titles(db_session, dry_run=True) == 1

        db_session.expire_all()
        assert db_session.get(m.BusinessRecord, record.id).title is None

    def test_apply_fills_the_title(self, db_session):
        record = _record(db_session, title=None, raw_json={"job_title": "Co-owner"})

        assert bd.backfill_titles(db_session, dry_run=False) == 1

        db_session.expire_all()
        assert db_session.get(m.BusinessRecord, record.id).title == "Co-owner"

    def test_it_never_overwrites_a_title_already_there(self, db_session):
        record = _record(db_session, title="President", raw_json={"title": "Owner"})

        assert bd.backfill_titles(db_session, dry_run=False) == 0

        db_session.expire_all()
        assert db_session.get(m.BusinessRecord, record.id).title == "President"

    def test_a_row_whose_source_gave_no_title_is_left_alone(self, db_session):
        """No guessing: that lead keeps holding at FLAGGED, which is #282
        working as intended, not a bug to paper over."""
        record = _record(db_session, title=None, raw_json={"city": "Austin"})

        assert bd.backfill_titles(db_session, dry_run=False) == 0

        db_session.expire_all()
        assert db_session.get(m.BusinessRecord, record.id).title is None

    def test_it_pages_past_the_batch_size_without_looping(self, db_session):
        """A batch of rows that are all skipped must still advance the cursor,
        or the loop never terminates."""
        for _ in range(5):
            _record(db_session, title=None, raw_json={"city": "Austin"})
        for _ in range(3):
            _record(db_session, title=None, raw_json={"title": "Owner"})

        assert bd.backfill_titles(db_session, dry_run=False, batch_size=2) == 3
