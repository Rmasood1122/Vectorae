"""Shared business dataset: import once, every strategy filters it.

Spec: docs/features/business-dataset.md. Offline: the Socrata fetch is a fake,
the lead chain runs against SQLite.
"""

from __future__ import annotations

import io
import json
import uuid
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from app.db import models as m
from app.db.base import get_db
from app.integrations.base import get_lead_source, registered_lead_sources
from app.services import business_dataset as bd
from app.workers import dataset_tasks, lead_tasks
from tests.conftest import auth_headers

# Shaped like Texas TDLR "All Licenses" (data.texas.gov 7358-krk7) rows.
TDLR_ROWS = [
    {"license_type": "A/C Contractor", "license_number": "TACLA1001",
     "name": "SMITH, JOHN", "business_name": "Cool Air Services LLC",
     "business_address_city_state_zip": "AUSTIN TX 78701-1234",
     "business_county": "TRAVIS", "business_phone_number": "(512) 555-0101"},
    {"license_type": "Electrical Contractor", "license_number": "ECL2002",
     "name": "DOE, JANE", "business_name": "Bright Spark Electric",
     "business_address_city_state_zip": "DALLAS TX 75201",
     "business_county": "DALLAS", "business_phone_number": "(214) 555-0102"},
    {"license_type": "A/C Contractor", "license_number": "TACLA1003",
     "name": "LEE, SAM", "business_name": "Arctic Comfort HVAC",
     "business_address_city_state_zip": "DALLAS TX 75202",
     "business_county": "DALLAS", "business_phone_number": "(214) 555-0103"},
    # An individual licence: no business name -> not a B2B target by default.
    {"license_type": "Barber", "license_number": "BAR3004", "name": "ROE, RICK",
     "business_name": "", "business_address_city_state_zip": "AUSTIN TX 78702"},
    # No name at all: skipped at import.
    {"license_type": "Barber", "license_number": "BAR3005"},
]


def _ready_dataset(db, rows=TDLR_ROWS, name="TDLR", **kw) -> m.BusinessDataset:
    dataset = m.BusinessDataset(name=name, source_url="https://data.texas.gov/resource/x.json")
    db.add(dataset)
    db.commit()
    return bd.import_rows(db, dataset, iter(rows), **kw)


# --------------------------------------------------------------------------
# Mapping and normalisation
# --------------------------------------------------------------------------


class TestMapping:
    def test_tdlr_columns_are_auto_detected(self):
        mapping = bd.map_columns(TDLR_ROWS[0].keys())
        assert mapping["business_name"] == "business_name"
        assert mapping["contact_name"] == "name"
        assert mapping["industry"] == "license_type"
        assert mapping["external_key"] == "license_number"
        assert mapping["city_state_zip"] == "business_address_city_state_zip"
        assert mapping["phone"] == "business_phone_number"

    def test_override_wins_and_unknown_field_is_refused(self):
        mapping = bd.map_columns(["Org", "Kind"], {"business_name": "Org", "industry": "Kind"})
        assert mapping == {"business_name": "Org", "industry": "Kind"}
        with pytest.raises(bd.DatasetError):
            bd.map_columns(["Org"], {"nonsense": "Org"})

    def test_no_name_column_is_refused(self):
        with pytest.raises(bd.DatasetError, match="no business or contact name"):
            bd.map_columns(["license_type", "zip"])

    @pytest.mark.parametrize("value,expected", [
        ("AUSTIN TX 78701-1234", ("AUSTIN", "tx", "78701")),
        ("San Antonio, TX 78205", ("San Antonio", "tx", "78205")),
        ("nowhere", (None, None, None)),
        (None, (None, None, None)),
    ])
    def test_city_state_zip(self, value, expected):
        assert bd.split_city_state_zip(value) == expected

    @pytest.mark.parametrize("phone,country,expected", [
        ("(512) 555-0101", "US", "+15125550101"),
        ("1-512-555-0101", "US", "+15125550101"),
        ("+44 20 7946 0000", "US", "+44 20 7946 0000"),
        ("555-0101", "US", "555-0101"),
        ("(512) 555-0101", None, "(512) 555-0101"),
    ])
    def test_us_phones_become_e164(self, phone, country, expected):
        assert bd.normalise_phone(phone, country) == expected

    def test_normalise(self):
        mapping = bd.map_columns(["company", "state", "website", "email", "city"])
        row = {"company": " Acme  Corp ", "state": "Texas", "website": "https://www.acme.com/x",
               "email": "Info@Acme.com", "city": "Houston"}
        values = bd.normalise(row, mapping)
        assert values["business_name"] == "Acme Corp"
        assert values["state"] == "tx" and values["country"] == "US"
        assert values["domain"] == "acme.com"
        assert values["email"] == "info@acme.com"
        assert values["city"] == "houston"
        assert len(values["external_key"]) == 64  # hashed: no key column


# --------------------------------------------------------------------------
# Import
# --------------------------------------------------------------------------


class TestImport:
    def test_import_counts_and_skips_nameless_rows(self, db_session):
        dataset = _ready_dataset(db_session)
        assert dataset.status == "ready"
        assert (dataset.rows_seen, dataset.rows_imported, dataset.rows_skipped) == (5, 4, 1)
        rec = db_session.query(m.BusinessRecord).filter_by(external_key="TACLA1001").one()
        assert (rec.city, rec.state, rec.postal_code, rec.county) == ("austin", "tx", "78701",
                                                                      "travis")
        assert rec.industry == "a/c contractor"

    def test_reimport_updates_never_duplicates(self, db_session):
        dataset = _ready_dataset(db_session, chunk_size=2)
        changed = [dict(TDLR_ROWS[0], business_phone_number="(512) 555-9999")]
        bd.import_rows(db_session, dataset, iter(TDLR_ROWS + changed), chunk_size=2)
        rows = db_session.query(m.BusinessRecord).filter_by(dataset_id=dataset.id).all()
        assert len(rows) == 4
        assert {r.phone for r in rows if r.external_key == "TACLA1001"} == {"+15125559999"}

    def test_failure_is_recorded_on_the_dataset(self, db_session):
        dataset = m.BusinessDataset(name="bad", source_url="upload:x.csv")
        db_session.add(dataset)
        db_session.commit()
        with pytest.raises(bd.DatasetError):
            bd.import_rows(db_session, dataset, iter([{"zip": "1"}]))
        assert dataset.status == "failed" and "no business or contact name" in dataset.error

    def test_empty_source_fails(self, db_session):
        dataset = m.BusinessDataset(name="empty", source_url="upload:x.csv")
        db_session.add(dataset)
        db_session.commit()
        with pytest.raises(bd.DatasetError, match="no rows"):
            bd.import_rows(db_session, dataset, iter([]))

    def test_socrata_pages_past_the_default_limit(self):
        pages = {0: [{"business_name": f"B{i}"} for i in range(3)],
                 3: [{"business_name": f"B{i}"} for i in range(3, 6)],
                 6: [{"business_name": "B6"}]}
        seen = []

        def fetch(url):
            q = parse_qs(urlparse(url).query)
            seen.append(q)
            return pages[int(q["$offset"][0])]

        rows = list(bd.iter_socrata("https://data.texas.gov/resource/7358-krk7.json",
                                    page_size=3, fetch=fetch))
        assert [r["business_name"] for r in rows] == [f"B{i}" for i in range(7)]
        assert [q["$offset"][0] for q in seen] == ["0", "3", "6"]
        assert all(q["$limit"] == ["3"] and q["$order"] == [":id"] for q in seen)

    def test_worker_imports_from_url(self, db_session):
        dataset = m.BusinessDataset(name="t", source_url="https://data.texas.gov/resource/x.json")
        db_session.add(dataset)
        db_session.commit()
        dataset_tasks.import_from_url_impl(db_session, dataset.id,
                                           fetch=lambda url: TDLR_ROWS)
        assert dataset.status == "ready" and dataset.rows_imported == 4

    def test_json_array_and_json_lines(self):
        rows = [{"business_name": "A"}, {"business_name": "B"}]
        assert list(bd.iter_json(json.dumps(rows).encode())) == rows
        lines = "\n".join(json.dumps(r) for r in rows).encode()
        assert list(bd.iter_json(lines)) == rows
        with pytest.raises(bd.DatasetError):
            list(bd.iter_json(b"{nope"))

    @pytest.mark.parametrize("url", ["http://localhost/x.json", "https://127.0.0.1/x",
                                     "https://user:pw@data.texas.gov/x", "file:///etc/passwd"])
    def test_unsafe_source_urls_are_refused(self, url):
        with pytest.raises(bd.DatasetError):
            bd.validate_source_url(url)


# --------------------------------------------------------------------------
# Filtering
# --------------------------------------------------------------------------


class TestSearch:
    def test_industry_and_location(self, db_session):
        _ready_dataset(db_session)
        names = lambda c: sorted(r.business_name for r in bd.search(db_session, c, 50))  # noqa: E731
        assert names({"industries": ["A/C Contractor"]}) == ["Arctic Comfort HVAC",
                                                             "Cool Air Services LLC"]
        assert names({"industries": ["a/c"], "locations": ["Dallas, Texas, United States"]}) \
            == ["Arctic Comfort HVAC"]
        assert names({"keywords": ["electric"], "locations": ["TX"]}) == ["Bright Spark Electric"]
        assert names({"locations": ["Travis County"]}) == ["Cool Air Services LLC"]
        assert names({"locations": ["75201"]}) == ["Bright Spark Electric"]

    def test_individuals_are_excluded_by_default(self, db_session):
        _ready_dataset(db_session)
        assert bd.count(db_session, {"industries": ["barber"]}) == 0
        assert bd.count(db_session, {"industries": ["barber"]}, require_business=False) == 1

    def test_inactive_or_unfinished_datasets_are_not_searched(self, db_session):
        dataset = _ready_dataset(db_session)
        dataset.active = False
        db_session.commit()
        assert bd.count(db_session, {}) == 0
        dataset.active, dataset.status = True, "importing"
        db_session.commit()
        assert bd.count(db_session, {}) == 0

    def test_facets(self, db_session):
        _ready_dataset(db_session)
        facets = bd.facets(db_session)
        assert facets["industry"][0] == {"value": "a/c contractor", "count": 2}
        assert {"value": "tx", "count": 4} in facets["state"]


# --------------------------------------------------------------------------
# The lead chain, with source "dataset"
# --------------------------------------------------------------------------


def _dataset_batch(db, strategy, criteria, n=50):
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=n,
                        icp_criteria_json=criteria, source_provider="dataset",
                        verifier_provider="fakeverifier")
    db.add(batch)
    db.commit()
    return batch


class TestLeadSource:
    def test_registered(self):
        assert "dataset" in registered_lead_sources()
        assert get_lead_source("dataset").provider == "dataset"

    def test_each_strategy_gets_its_own_matches_and_never_a_repeat(
            self, db_session, verified_strategy, product_with_strategy):
        _ready_dataset(db_session)
        first = _dataset_batch(db_session, verified_strategy, {"industries": ["a/c"]}, n=1)
        assert lead_tasks.source_leads_impl(db_session, first.id)["added"] == 1
        second = _dataset_batch(db_session, verified_strategy, {"industries": ["a/c"]}, n=5)
        assert lead_tasks.source_leads_impl(db_session, second.id)["added"] == 1
        third = _dataset_batch(db_session, verified_strategy, {"industries": ["a/c"]})
        assert lead_tasks.source_leads_impl(db_session, third.id)["added"] == 0

        leads = db_session.query(m.Lead).filter_by(strategy_id=verified_strategy.id).all()
        assert sorted(lead.company for lead in leads) == ["Arctic Comfort HVAC",
                                                          "Cool Air Services LLC"]
        assert {lead.source for lead in leads} == {"dataset"}
        assert all(lead.title is None for lead in leads), "a title must never be invented"

        # A different strategy (another pipeline) filters the same data afresh.
        _, other = product_with_strategy(m.FlowType.WITH_CLIENTS)
        other.status = m.StrategyStatus.VERIFIED
        db_session.commit()
        batch = _dataset_batch(db_session, other, {"keywords": ["electric"]})
        assert lead_tasks.source_leads_impl(db_session, batch.id)["added"] == 1

    def test_suppressed_phone_is_never_sourced(self, db_session, verified_strategy):
        _ready_dataset(db_session)
        db_session.add(m.SuppressionEntry(phone="+12145550102", reason="unsubscribed"))
        db_session.commit()
        batch = _dataset_batch(db_session, verified_strategy, {"keywords": ["electric"]})
        counts = lead_tasks.source_leads_impl(db_session, batch.id)
        assert counts["added"] == 0 and counts["suppressed"] == 1

    def test_enrich_keeps_location_and_tags_provenance(self, db_session, verified_strategy):
        _ready_dataset(db_session)
        batch = _dataset_batch(db_session, verified_strategy, {"keywords": ["electric"]})
        lead_tasks.source_leads_impl(db_session, batch.id)
        lead_tasks.enrich_leads_impl(db_session, batch.id)
        lead = db_session.query(m.Lead).filter_by(batch_id=batch.id).one()
        assert lead.status is m.LeadStatus.ENRICHED
        assert lead.enrichment_json["raw"]["state"] == "tx"
        assert (lead.provenance_json or {}).get("company", {}).get("source") == "dataset"


# --------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------


@pytest.fixture()
def admin(db_session):
    user = m.User(email="admin@vectorae.test", is_admin=True, email_verified=True)
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def queued(monkeypatch):
    calls = []
    monkeypatch.setattr(dataset_tasks, "enqueue_url_import",
                        lambda dataset_id, override=None, resume=False:
                        calls.append(str(dataset_id) + (":resume" if resume else "")) or True)
    return calls


@pytest.fixture()
def admin_client(db_session, admin, queued):
    from app.main import app

    app.dependency_overrides[get_db] = lambda: db_session
    try:
        with TestClient(app) as c:
            c.headers.update(auth_headers(admin))
            yield c
    finally:
        app.dependency_overrides.clear()


class TestAdminApi:
    def test_url_import_is_queued(self, admin_client, queued):
        r = admin_client.post("/admin/datasets", json={
            "name": "TDLR", "url": "https://data.texas.gov/resource/7358-krk7.json"})
        assert r.status_code == 202, r.text
        assert r.json()["status"] == "importing" and queued == [r.json()["id"]]

    def test_unsafe_url_is_refused(self, admin_client, queued):
        r = admin_client.post("/admin/datasets", json={"name": "x",
                                                       "url": "http://169.254.169.254/x"})
        assert r.status_code == 422 and queued == []

    def test_csv_upload_list_patch_delete(self, admin_client, db_session):
        csv_text = "business_name,license_type,city,state\nAcme HVAC,A/C Contractor,Austin,TX\n"
        r = admin_client.post("/admin/datasets/upload", data={"name": "mine"},
                              files={"file": ("b.csv", io.BytesIO(csv_text.encode()), "text/csv")})
        assert r.status_code == 201, r.text
        dataset_id = r.json()["id"]
        assert r.json()["rows_imported"] == 1
        assert [d["id"] for d in admin_client.get("/admin/datasets").json()["items"]] \
            == [dataset_id]
        detail = admin_client.get(f"/admin/datasets/{dataset_id}").json()
        assert detail["facets"]["industry"] == [{"value": "a/c contractor", "count": 1}]
        assert admin_client.patch(f"/admin/datasets/{dataset_id}",
                                  json={"active": False}).json()["active"] is False
        assert admin_client.delete(f"/admin/datasets/{dataset_id}").status_code == 204
        assert db_session.query(m.BusinessRecord).count() == 0

    def test_bad_upload_is_422(self, admin_client):
        r = admin_client.post("/admin/datasets/upload", data={"name": "bad"},
                              files={"file": ("b.csv", io.BytesIO(b"zip\n1\n"), "text/csv")})
        assert r.status_code == 422
        assert r.json()["detail"]["dataset"]["status"] == "failed"

    def test_non_admin_cannot_import(self, client):
        assert client.post("/admin/datasets", json={
            "name": "x", "url": "https://data.texas.gov/x.json"}).status_code == 403
        assert client.get("/admin/datasets").status_code == 403


class TestUserApi:
    def test_facets_and_preview(self, client, db_session, verified_strategy):
        _ready_dataset(db_session)
        assert client.get("/datasets/facets").json()["state"] == [{"value": "tx", "count": 4}]
        r = client.post(f"/strategies/{verified_strategy.id}/leads/dataset-preview",
                        json={"icp_criteria": {"industries": ["a/c"]}})
        assert r.json()["matching"] == 2 and r.json()["available"] == 2

    def test_preview_of_another_accounts_strategy_is_404(self, client, db_session):
        other = m.User(email="other@x.test", email_verified=True)
        product = m.Product(user=other, name="p", description="d", type=m.ProductType.SKILL)
        db_session.add(product)
        db_session.flush()
        strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
        db_session.add(strategy)
        db_session.commit()
        r = client.post(f"/strategies/{strategy.id}/leads/dataset-preview",
                        json={"icp_criteria": {}})
        assert r.status_code == 404

    def test_source_from_dataset(self, leads_client, db_session, verified_strategy, chain_calls):
        _ready_dataset(db_session)
        criteria = {"titles": [], "industries": ["a/c"], "locations": ["Dallas, TX"],
                    "company_size_ranges": [], "keywords": []}
        # CHANGED REQUIREMENT: `source` was removed from SourceLeadsRequest on
        # 2026-12-12 and the model now forbids extras, so sending it is a 422.
        # The dataset is the only source, so omitting it proves the same thing
        # (docs/features/source-param-removal.md).
        r = leads_client.post(f"/strategies/{verified_strategy.id}/leads/source",
                              json={"icp_criteria": criteria})
        assert r.status_code == 202, r.text
        batch = db_session.get(m.LeadBatch, uuid.UUID(r.json()["id"]))
        assert batch.source_provider == "dataset" and chain_calls == [r.json()["id"]]

    def test_source_from_dataset_with_no_match_is_409(self, leads_client, db_session,
                                                      verified_strategy, chain_calls):
        _ready_dataset(db_session)
        # CHANGED REQUIREMENT: `source` is gone (2026-12-12), and the
        # empty-match guard that used to need source="dataset" now runs for
        # every caller -- which is what made this refusal reachable at all.
        r = leads_client.post(f"/strategies/{verified_strategy.id}/leads/source",
                              json={"icp_criteria": {"industries": ["dentist"]}})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "DATASET_NO_MATCH"
        assert chain_calls == [] and db_session.query(m.LeadBatch).count() == 0

    def _source(self, leads_client, db_session, strategy, **body):
        r = leads_client.post(f"/strategies/{strategy.id}/leads/source", json=body)
        assert r.status_code == 202, r.text
        return db_session.get(m.LeadBatch, uuid.UUID(r.json()["id"])).source_provider

    def test_dataset_is_the_default(self, leads_client, db_session, verified_strategy):
        _ready_dataset(db_session)
        assert self._source(leads_client, db_session, verified_strategy,
                            icp_criteria={"industries": ["a/c"]}) == "dataset"

    def test_default_falls_back_to_the_provider_when_nothing_matches(
            self, leads_client, db_session, verified_strategy):
        # Dataset-only sourcing: criteria the dataset cannot filter are refused.
        r = leads_client.post(f"/strategies/{verified_strategy.id}/leads/source",
                              json={"icp_criteria": {"titles": ["CTO"]}})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == "DATASET_NO_MATCH"

        # Even with dataset ready, criteria it cannot filter are still refused.
        # (titles are not a filterable field in the dataset)
        _ready_dataset(db_session)
        r = leads_client.post(f"/strategies/{verified_strategy.id}/leads/source",
                              json={"icp_criteria": {"titles": ["CTO"]}})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == "DATASET_NO_MATCH"

    def test_provider_source_is_no_longer_valid(self, leads_client, db_session,
                                                 verified_strategy, chain_calls):
        """CHANGED REQUIREMENT: `source` removed 2026-12-12.

        This asserted `status_code in (202, 400)`, which passed whether the
        field was honoured, ignored or refused -- so it could not tell that
        "provider" was being silently swallowed. The requirement is now
        definite: the field is gone and the body is refused
        (docs/features/source-param-removal.md).
        """
        _ready_dataset(db_session)
        r = leads_client.post(f"/strategies/{verified_strategy.id}/leads/source",
                              json={"icp_criteria": {"industries": ["a/c"]}, "source": "provider"})
        assert r.status_code == 422, r.text
        assert "source" in r.text
        assert chain_calls == [] and db_session.query(m.LeadBatch).count() == 0

    def test_default_lead_source_config_has_no_effect(self, leads_client, db_session,
                                                       verified_strategy, monkeypatch):
        """Default lead source config is no longer used; dataset is always used."""
        from app.config import settings

        monkeypatch.setattr(settings, "default_lead_source", "provider")
        _ready_dataset(db_session)
        # Still uses dataset
        assert self._source(leads_client, db_session, verified_strategy,
                            icp_criteria={"industries": ["a/c"]}) == "dataset"


class TestChooseSource:
    def test_every_pipeline_entry_point_uses_the_resolver(self):
        # Leads API, Quickstart and Autopilot are the three ICP sourcing paths.
        import inspect

        from app.api import leads
        from app.services import autopilot, quickstart

        for module in (leads, autopilot, quickstart):
            assert "business_dataset.choose_source(" in inspect.getsource(module), module

    def test_resolver(self, db_session):
        # Dataset-only sourcing: if criteria cannot be filtered, error is raised
        with pytest.raises(ValueError):
            bd.choose_source(db_session, {"titles": ["CTO"]})

        # Criteria that can be filtered returns "dataset" even if no dataset exists yet
        # (the actual check for dataset existence happens later when searching)
        assert bd.choose_source(db_session, {"industries": ["a/c"]}) == "dataset"

        _ready_dataset(db_session)
        assert bd.choose_source(db_session, {"industries": ["a/c"]}) == "dataset"
        # Criteria the dataset cannot filter raise error (GAP-OUT-17)
        with pytest.raises(ValueError):
            bd.choose_source(db_session, {})
        with pytest.raises(ValueError):
            bd.choose_source(db_session, {"titles": ["Owner"]})

        # CHANGED REQUIREMENT: the `requested` parameter was removed on
        # 2026-12-12 -- it had not been read since sourcing went dataset-only,
        # so these two lines were asserting that a dead argument was ignored.
        # What survives is the rule itself: filterable criteria resolve to the
        # dataset whether or not anything in it matches (count() decides that).
        assert bd.choose_source(db_session, {"industries": ["zzz"]}) == "dataset"
        assert bd.count(db_session, {"industries": ["zzz"]}) == 0


#: Criteria that say something (the provider filters on them) but nothing
#: the dataset has a column for.
UNFILTERABLE = [
    {"titles": ["Owner"]},
    {"company_size_ranges": ["11,50"]},
    {"titles": ["Owner"], "industries": [], "locations": [], "keywords": [],
     "company_size_ranges": ["11,50"]},
    {"titles": ["Owner"], "locations": ["United States"]},   # a country word is no clause
    {"titles": ["Owner"], "industries": ["  "], "keywords": [""]},
]


class TestCriteriaTheDatasetCannotFilterOn:
    """GAP-OUT-17 (compliance). `filter_clauses` reads industries, keywords
    and locations only. Criteria holding only titles or company sizes built a
    query with NO criteria clause, `count` was the whole dataset, so
    `choose_source` picked the dataset and the batch sourced arbitrary
    businesses -- which a standing sequence then enrols and emails."""

    @pytest.mark.parametrize("criteria", UNFILTERABLE + [{}])
    def test_the_search_returns_nothing_and_says_so(self, db_session, caplog, criteria):
        _ready_dataset(db_session)
        with caplog.at_level("WARNING", logger="app.services.business_dataset"):
            assert bd.search(db_session, criteria, 50) == []
            assert bd.search(db_session, criteria, 50, require_business=False) == []
        warned = [r.getMessage() for r in caplog.records
                  if "unfiltered_refused" in r.getMessage()]
        assert len(warned) == 2
        assert "Owner" not in warned[0], "key names only, never the values"

    @pytest.mark.parametrize("criteria", UNFILTERABLE)
    def test_unfilterable_criteria_raise_error(self, db_session, criteria):
        _ready_dataset(db_session)
        assert bd.can_filter(criteria) is False
        with pytest.raises(ValueError, match="No business in the shared dataset"):
            bd.choose_source(db_session, criteria)

    @pytest.mark.parametrize("criteria", [
        {"industries": ["a/c"]}, {"keywords": ["electric"]}, {"locations": ["Dallas, TX"]},
        {"titles": ["Owner"], "locations": ["75201"]}])
    def test_criteria_it_can_filter_on_still_use_it(self, db_session, criteria):
        _ready_dataset(db_session)
        assert bd.can_filter(criteria) is True
        assert bd.choose_source(db_session, criteria) == "dataset"
        found = bd.search(db_session, criteria, 50)
        assert 0 < len(found) < 3, "filtered: never all three businesses"

    def test_a_dataset_batch_with_such_criteria_sources_nobody(
            self, db_session, verified_strategy):
        """The backstop, through the chain: even a batch already stamped
        `dataset` (written before this fix, or by a caller that skipped the
        resolver) adds no lead."""
        _ready_dataset(db_session)
        batch = _dataset_batch(db_session, verified_strategy, {"titles": ["Owner"]})
        assert lead_tasks.source_leads_impl(db_session, batch.id)["added"] == 0
        assert db_session.query(m.Lead).count() == 0

    def test_find_leads_with_unfilterable_criteria_is_refused(self, leads_client, db_session,
                                                             verified_strategy):
        """Dataset-only: criteria the dataset cannot filter are refused."""
        _ready_dataset(db_session)
        r = leads_client.post(f"/strategies/{verified_strategy.id}/leads/source",
                              json={"icp_criteria": {"titles": ["Owner"]}})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == "DATASET_NO_MATCH"

    def test_find_leads_explicit_dataset_with_unfilterable_criteria_is_refused(
            self, leads_client, db_session, verified_strategy, chain_calls):
        """Unfilterable criteria are refused.

        CHANGED REQUIREMENT: there is no "explicit dataset request" to make any
        more -- `source` was removed on 2026-12-12 and the dataset is the only
        source, so the refusal is asserted without it.
        """
        _ready_dataset(db_session)
        r = leads_client.post(f"/strategies/{verified_strategy.id}/leads/source",
                              json={"icp_criteria": {"titles": ["Owner"]}})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "DATASET_NO_MATCH"
        assert chain_calls == [] and db_session.query(m.LeadBatch).count() == 0

    def test_the_preview_does_not_call_the_whole_dataset_a_match(
            self, client, db_session, verified_strategy):
        _ready_dataset(db_session)
        r = client.post(f"/strategies/{verified_strategy.id}/leads/dataset-preview",
                        json={"icp_criteria": {"titles": ["Owner"]}})
        assert r.json()["matching"] == 0 and r.json()["available"] == 0


class TestResume:
    def test_an_interrupted_url_import_resumes_from_its_page(self, db_session):
        rows = [{"business_name": f"B{i}", "license_number": f"L{i}"} for i in range(8)]
        dataset = m.BusinessDataset(name="t", source_url="https://data.texas.gov/x.json")
        db_session.add(dataset)
        db_session.commit()
        pages = {0: rows[0:3], 3: rows[3:6], 6: rows[6:]}

        def dies_on_the_third_page(url):
            offset = int(parse_qs(urlparse(url).query)["$offset"][0])
            if offset == 6:
                raise ConnectionError("worker restarted")
            return pages[offset]

        with pytest.raises(ConnectionError):
            bd.import_rows(db_session, dataset,
                           bd.iter_socrata(dataset.source_url, page_size=3,
                                           fetch=dies_on_the_third_page), chunk_size=3)
        # rows_seen only counts rows that were committed.
        assert dataset.status == "failed" and dataset.rows_seen == 6
        assert db_session.query(m.BusinessRecord).count() == 6
        fetched = []

        def fetch(url):
            offset = int(parse_qs(urlparse(url).query)["$offset"][0])
            fetched.append(offset)
            return pages[offset]

        start = bd.resume_offset(dataset, page_size=3)
        assert start == 6
        bd.import_rows(db_session, dataset,
                       bd.iter_socrata(dataset.source_url, page_size=3, fetch=fetch,
                                       start_offset=start), start_seen=start, chunk_size=3)
        assert fetched == [6], "pages already imported are not fetched again"
        assert dataset.status == "ready"
        assert (dataset.rows_seen, dataset.rows_imported) == (8, 8)
        assert db_session.query(m.BusinessRecord).count() == 8

    def test_a_partly_written_page_is_read_again_without_duplicates(self, db_session):
        rows = [{"business_name": f"B{i}", "license_number": f"L{i}"} for i in range(5)]
        dataset = m.BusinessDataset(name="t", source_url="https://data.texas.gov/x.json")
        db_session.add(dataset)
        db_session.commit()
        bd.import_rows(db_session, dataset, iter(rows[:2]), chunk_size=2)  # 2 of page 0
        dataset.status = "failed"
        dataset.rows_seen = 2
        db_session.commit()
        start = bd.resume_offset(dataset, page_size=3)
        assert start == 0  # inside page 0: page 0 is read again
        bd.import_rows(db_session, dataset,
                       bd.iter_socrata(dataset.source_url, page_size=3,
                                       fetch=lambda url: rows[int(parse_qs(urlparse(url)
                                                         .query)["$offset"][0]):][:3],
                                       start_offset=start), start_seen=start)
        assert db_session.query(m.BusinessRecord).count() == 5
        assert dataset.rows_imported == 5

    def test_resume_endpoint(self, admin_client, db_session, queued):
        url_ds = m.BusinessDataset(name="u", source_url="https://data.texas.gov/x.json",
                                   status="failed", error="boom")
        upload = m.BusinessDataset(name="f", source_url="upload:a.csv", status="failed")
        ready = m.BusinessDataset(name="r", source_url="https://data.texas.gov/y.json",
                                  status="ready")
        db_session.add_all([url_ds, upload, ready])
        db_session.commit()
        r = admin_client.post(f"/admin/datasets/{url_ds.id}/resume")
        assert r.status_code == 202 and r.json()["status"] == "importing"
        assert r.json()["error"] is None and queued == [f"{url_ds.id}:resume"]
        assert admin_client.post(f"/admin/datasets/{upload.id}/resume").status_code == 409
        assert admin_client.post(f"/admin/datasets/{ready.id}/resume").status_code == 409
        listed = {d["name"]: d for d in admin_client.get("/admin/datasets").json()["items"]}
        assert listed["u"]["resumable"] is True and listed["r"]["resumable"] is False
        assert listed["u"]["updated_at"]

    def test_resume_is_admin_only(self, client, db_session):
        ds = m.BusinessDataset(name="u", source_url="https://data.texas.gov/x.json",
                               status="failed")
        db_session.add(ds)
        db_session.commit()
        assert client.post(f"/admin/datasets/{ds.id}/resume").status_code == 403


# --------------------------------------------------------------------------
# Sliced background import (2026-11-09: the first TDLR import was OOM-killed
# reading one 50,000-row page inside one task; tasks also have a 360 s limit)
# --------------------------------------------------------------------------


def _pages(total: int):
    """A fake Socrata endpoint with `total` rows, served by $offset/$limit."""
    calls: list[int] = []

    def fetch(url):
        q = parse_qs(urlparse(url).query)
        offset, limit = int(q["$offset"][0]), int(q["$limit"][0])
        calls.append(offset)
        return [{"business_name": f"B{i}", "license_number": f"L{i}"}
                for i in range(offset, min(offset + limit, total))]
    return fetch, calls


class TestSlicedImport:
    def _dataset(self, db):
        ds = m.BusinessDataset(name="TDLR", source_url="https://data.texas.gov/x.json")
        db.add(ds)
        db.commit()
        return ds

    def test_pages_are_small(self):
        assert bd.SOCRATA_PAGE_SIZE <= 5_000

    def test_each_task_reads_one_slice_and_queues_the_next(self, db_session):
        ds = self._dataset(db_session)
        fetch, calls = _pages(bd.SOCRATA_PAGE_SIZE * 2 + 500)
        queued = []
        enqueue = lambda dataset_id, override=None, resume=False: queued.append(resume) or True  # noqa: E731

        dataset_tasks.import_from_url_impl(db_session, ds.id, fetch=fetch, slice_pages=1,
                                           enqueue=enqueue)
        assert ds.status == "importing" and ds.rows_seen == bd.SOCRATA_PAGE_SIZE
        assert queued == [True]
        dataset_tasks.import_from_url_impl(db_session, ds.id, fetch=fetch, resume=True,
                                           slice_pages=1, enqueue=enqueue)
        dataset_tasks.import_from_url_impl(db_session, ds.id, fetch=fetch, resume=True,
                                           slice_pages=1, enqueue=enqueue)
        assert ds.status == "ready" and ds.finished_at is not None
        assert ds.rows_imported == bd.SOCRATA_PAGE_SIZE * 2 + 500
        assert queued == [True, True], "no slice is queued after the last one"
        assert calls == [0, bd.SOCRATA_PAGE_SIZE, bd.SOCRATA_PAGE_SIZE * 2]

    def test_a_redelivered_message_continues_instead_of_restarting(self, db_session):
        ds = self._dataset(db_session)
        fetch, calls = _pages(bd.SOCRATA_PAGE_SIZE * 2 + 1)
        enqueue = lambda *a, **k: True  # noqa: E731
        dataset_tasks.import_from_url_impl(db_session, ds.id, fetch=fetch, slice_pages=1,
                                           enqueue=enqueue)
        calls.clear()
        # The original message comes back (acks_late after a crash): resume=False.
        dataset_tasks.import_from_url_impl(db_session, ds.id, fetch=fetch, resume=False,
                                           slice_pages=1, enqueue=enqueue)
        assert calls == [bd.SOCRATA_PAGE_SIZE]

    def test_a_message_for_a_ready_dataset_does_nothing(self, db_session):
        ds = self._dataset(db_session)
        ds.status = "ready"
        db_session.commit()
        fetch, calls = _pages(10)
        dataset_tasks.import_from_url_impl(db_session, ds.id, fetch=fetch,
                                           enqueue=lambda *a, **k: True)
        assert calls == []

    def test_the_time_budget_stops_a_slice_after_its_first_page(self, db_session):
        ds = self._dataset(db_session)
        fetch, calls = _pages(bd.SOCRATA_PAGE_SIZE * 3)
        dataset_tasks.import_from_url_impl(db_session, ds.id, fetch=fetch, slice_pages=50,
                                           slice_seconds=0, enqueue=lambda *a, **k: True)
        assert calls == [0]  # one page always; none after the deadline

    def test_a_source_that_ends_exactly_on_a_page_boundary(self, db_session):
        ds = self._dataset(db_session)
        fetch, calls = _pages(bd.SOCRATA_PAGE_SIZE)
        enqueue = lambda *a, **k: True  # noqa: E731
        dataset_tasks.import_from_url_impl(db_session, ds.id, fetch=fetch, slice_pages=1,
                                           enqueue=enqueue)
        assert ds.status == "importing"  # a full page: there may be more
        dataset_tasks.import_from_url_impl(db_session, ds.id, fetch=fetch, resume=True,
                                           slice_pages=1, enqueue=enqueue)
        assert ds.status == "ready" and ds.rows_imported == bd.SOCRATA_PAGE_SIZE


class TestUploadLimits:
    def test_too_large_is_refused_before_anything_is_imported(self, admin_client, db_session,
                                                              monkeypatch):
        from app.api import business_datasets as api

        monkeypatch.setattr(api, "MAX_UPLOAD_BYTES", 40)
        body = b"business_name\n" + b"Acme Heating LLC\n" * 10
        r = admin_client.post("/admin/datasets/upload", data={"name": "big"},
                              files={"file": ("b.csv", io.BytesIO(body), "text/csv")})
        assert r.status_code == 413
        assert db_session.query(m.BusinessDataset).count() == 0

    def test_json_lines_upload_streams(self, admin_client, db_session):
        lines = b"\n".join(json.dumps({"business_name": f"Shop {i}"}).encode()
                           for i in range(5))
        r = admin_client.post("/admin/datasets/upload", data={"name": "jl"},
                              files={"file": ("b.jsonl", io.BytesIO(lines),
                                              "application/x-ndjson")})
        assert r.status_code == 201, r.text
        assert r.json()["rows_imported"] == 5
