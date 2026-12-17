"""LinkedIn connections -> mailable leads, with the address FOUND not imported.

The privacy invariant this feature must not break: the uploaded file's email
column is still discarded and `LinkedInConnection.email` is still NULL. Only
the new Lead carries an address, and only because Apollo or Hunter found it
from the name and company. Spec: docs/features/linkedin-connection-enrichment.md.

Offline (R-G6): both providers are injected fakes; nothing here can reach a
network or spend a credit.
"""

from __future__ import annotations

import pytest

from app.db import models as m
from app.integrations.base import EnrichedLead
from app.services import linkedin_connection_enrich as lce

# --------------------------------------------------------------------------
# fakes
# --------------------------------------------------------------------------


class FakeApollo:
    """`enrich` returns whatever `by_name` holds for the person's full name."""

    def __init__(self, by_name=None, raises=False):
        self.by_name, self.raises, self.calls = by_name or {}, raises, []

    def enrich(self, raw):
        self.calls.append(raw.full_name)
        if self.raises:
            raise RuntimeError("apollo is down")
        hit = self.by_name.get(raw.full_name) or {}
        raw.email = hit.get("email")
        raw.company_domain = hit.get("domain")
        return EnrichedLead.from_raw(raw, enrichment={})


class FakeHunter:
    def __init__(self, domains=None, emails=None, raises=False):
        self.domains, self.emails = domains or {}, emails or {}
        self.raises, self.calls = raises, []

    def find_domain(self, company):
        if self.raises:
            raise RuntimeError("hunter is down")
        return self.domains.get(company), None

    def find_email(self, full_name, domain):
        self.calls.append((full_name, domain))
        if self.raises:
            raise RuntimeError("hunter is down")
        return self.emails.get(full_name)


# --------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------


@pytest.fixture()
def setup(db_session, test_user):
    test_user.plan = m.PlanTier.GROWTH
    product = m.Product(user=test_user, name="Fire SEO", type=m.ProductType.SKILL,
                        description="Local SEO for fire protection companies")
    db_session.add(product)
    db_session.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                          status=m.StrategyStatus.VERIFIED)
    db_session.add(strategy)
    db_session.flush()
    return {"user": test_user, "product": product, "strategy": strategy}


def _connect(db, user, product, full_name, company, score=80, position="Owner"):
    conn = m.LinkedInConnection(user_id=user.id, dedupe_key=full_name.lower(),
                                full_name=full_name, company=company, position=position)
    db.add(conn)
    db.flush()
    db.add(m.LinkedInConnectionMatch(
        user_id=user.id, connection_id=conn.id, product_id=product.id,
        score=score, segment="owners", reasons_json=[],
        analyzed_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc)))
    db.commit()
    return conn


# --------------------------------------------------------------------------


class TestNameParts:
    @pytest.mark.parametrize("name,expected", [
        ("Dana Okafor", ("Dana", "Okafor")),
        ("Dana", ("Dana", None)),
        ("Maria del Carmen Ruiz", ("Maria", "Ruiz")),
        ("", (None, None)),
        (None, (None, None)),
    ])
    def test_splits(self, name, expected):
        assert lce._name_parts(name) == expected


class TestFindEmail:
    def _conn(self, company="Acme Fire"):
        return m.LinkedInConnection(user_id=None, dedupe_key="k",
                                    full_name="Dana Okafor", company=company,
                                    position="Owner")

    def test_apollo_hit_short_circuits_hunter(self):
        hunter = FakeHunter()
        out = lce.find_email(
            self._conn(),
            apollo=FakeApollo({"Dana Okafor": {"email": "d@acme.com", "domain": "acme.com"}}),
            hunter=hunter)
        assert out["email"] == "d@acme.com" and out["provider"] == "apollo"
        assert hunter.calls == []            # Hunter was never paid

    def test_hunter_fallback_when_apollo_has_no_unlocked_address(self):
        out = lce.find_email(
            self._conn(),
            apollo=FakeApollo({"Dana Okafor": {"domain": "acme.com"}}),
            hunter=FakeHunter(emails={"Dana Okafor": "dana@acme.com"}))
        assert out["email"] == "dana@acme.com" and out["provider"] == "hunter"

    def test_hunter_looks_up_the_domain_when_apollo_gave_none(self):
        hunter = FakeHunter(domains={"Acme Fire": "acmefire.com"},
                            emails={"Dana Okafor": "dana@acmefire.com"})
        out = lce.find_email(self._conn(), apollo=FakeApollo(), hunter=hunter)
        assert out["email"] == "dana@acmefire.com" and out["domain"] == "acmefire.com"

    def test_no_company_means_no_domain_and_no_provider_call(self):
        apollo = FakeApollo()
        out = lce.find_email(self._conn(company=None), apollo=apollo, hunter=FakeHunter())
        assert out["reason"] == lce.NO_DOMAIN and apollo.calls == []

    def test_both_miss(self):
        out = lce.find_email(self._conn(), apollo=FakeApollo(),
                             hunter=FakeHunter(domains={"Acme Fire": "acme.com"}))
        assert out["email"] is None and out["reason"] == lce.NO_EMAIL_FOUND

    def test_apollo_fault_falls_through_to_hunter_and_is_not_a_clean_negative(self):
        out = lce.find_email(
            self._conn(), apollo=FakeApollo(raises=True),
            hunter=FakeHunter(domains={"Acme Fire": "acme.com"},
                              emails={"Dana Okafor": "dana@acme.com"}))
        assert out["email"] == "dana@acme.com"      # recovered

    def test_both_providers_down_reports_an_error_not_no_email(self):
        out = lce.find_email(self._conn(), apollo=FakeApollo(raises=True),
                             hunter=FakeHunter(raises=True))
        assert out["reason"] == lce.PROVIDER_ERROR  # GAP-LV-01: never a clean negative


class TestConvert:
    def _run(self, db, setup, *, apollo, hunter, dry_run=False, **kw):
        return lce.convert(db, setup["user"], setup["strategy"], min_score=30,
                           dry_run=dry_run, apollo=apollo, hunter=hunter, **kw)

    def test_dry_run_counts_and_spends_nothing(self, db_session, setup):
        _connect(db_session, setup["user"], setup["product"], "Dana Okafor", "Acme Fire")
        apollo, hunter = FakeApollo(), FakeHunter()
        out = self._run(db_session, setup, apollo=apollo, hunter=hunter, dry_run=True)
        assert out["dry_run"] is True and out["would_enrich"] == 1 and out["created"] == 0
        assert apollo.calls == [] and hunter.calls == []     # nothing was paid for
        assert db_session.query(m.Lead).count() == 0

    def test_creates_a_lead_at_email_found_in_a_verifying_batch(self, db_session, setup):
        _connect(db_session, setup["user"], setup["product"], "Dana Okafor", "Acme Fire")
        out = self._run(db_session, setup,
                        apollo=FakeApollo({"Dana Okafor": {"email": "d@acme.com",
                                                           "domain": "acme.com"}}),
                        hunter=FakeHunter())
        assert out["created"] == 1
        lead = db_session.query(m.Lead).one()
        assert lead.email == "d@acme.com"
        assert lead.status == m.LeadStatus.EMAIL_FOUND      # NOT verified; the gate holds
        assert lead.source == lce.LEAD_SOURCE
        batch = db_session.get(m.LeadBatch, lead.batch_id)
        assert batch.stage == m.BatchStage.VERIFYING

    def test_the_lead_carries_the_profile_url_so_linkedin_steps_can_reach_it(
            self, db_session, setup):
        """GAP-LI-10: the profile URL was written ONLY to
        enrichment_json['linkedin_connection']['profile_url'], never to
        `Lead.linkedin_url` -- and `personalization_context.linkedin_url_for`
        looks for the key `linkedin_url`, so the backfill could not recover it
        either. `sequence_engine` gates a LinkedIn-first sequence on
        `Lead.linkedin_url.isnot(None)`, so every lead this path built was
        unreachable on the one channel it was built for, and
        `linkedin_tasks.create` would 422 on an empty profile URL."""
        conn = _connect(db_session, setup["user"], setup["product"],
                        "Dana Okafor", "Acme Fire")
        conn.profile_url = "https://linkedin.com/in/Dana-Okafor?trk=x"
        db_session.commit()
        self._run(db_session, setup,
                  apollo=FakeApollo({"Dana Okafor": {"email": "d@acme.com",
                                                     "domain": "acme.com"}}),
                  hunter=FakeHunter())
        lead = db_session.query(m.Lead).one()
        # Canonicalised through the one home of the slug rule, not stored raw:
        # the tracking query string is dropped and the host is normalised.
        assert lead.linkedin_url == "https://www.linkedin.com/in/Dana-Okafor/"

    def test_a_connection_with_no_profile_url_leaves_the_lead_url_null(
            self, db_session, setup):
        """Fails closed: a connection whose export row had no URL must not get a
        fabricated one. NULL is correct -- the LinkedIn step then skips it."""
        _connect(db_session, setup["user"], setup["product"], "Dana Okafor", "Acme Fire")
        self._run(db_session, setup,
                  apollo=FakeApollo({"Dana Okafor": {"email": "d@acme.com",
                                                     "domain": "acme.com"}}),
                  hunter=FakeHunter())
        assert db_session.query(m.Lead).one().linkedin_url is None

    def test_the_connection_row_never_gains_an_email(self, db_session, setup):
        """The privacy boundary the import promised. The address lives on the
        Lead; the stored connection stays exactly as it was imported."""
        conn = _connect(db_session, setup["user"], setup["product"],
                        "Dana Okafor", "Acme Fire")
        self._run(db_session, setup,
                  apollo=FakeApollo({"Dana Okafor": {"email": "d@acme.com",
                                                     "domain": "acme.com"}}),
                  hunter=FakeHunter())
        db_session.refresh(conn)
        assert conn.email is None

    def test_provenance_says_which_provider_found_the_address(self, db_session, setup):
        _connect(db_session, setup["user"], setup["product"], "Dana Okafor", "Acme Fire")
        self._run(db_session, setup, apollo=FakeApollo({"Dana Okafor": {"domain": "acme.com"}}),
                  hunter=FakeHunter(emails={"Dana Okafor": "dana@acme.com"}))
        lead = db_session.query(m.Lead).one()
        rows = lead.provenance_json or {}
        assert rows["email"]["source"] == "hunter_pattern"   # never hunter_verified
        assert rows["full_name"]["source"] == "linkedin"

    def test_canadian_address_is_refused_with_a_named_reason(self, db_session, setup):
        _connect(db_session, setup["user"], setup["product"], "Jean Roy", "Maple Fire")
        out = self._run(db_session, setup,
                        apollo=FakeApollo({"Jean Roy": {"email": "j@maple.ca",
                                                        "domain": "maple.ca"}}),
                        hunter=FakeHunter())
        assert out["created"] == 0
        assert out["skipped"] == {lce.CASL_NO_CONSENT: 1}
        assert db_session.query(m.Lead).count() == 0

    def test_a_person_already_a_lead_is_not_added_twice(self, db_session, setup):
        _connect(db_session, setup["user"], setup["product"], "Dana Okafor", "Acme Fire")
        db_session.add(m.Lead(strategy_id=setup["strategy"].id, email="d@acme.com",
                              source="dataset", status=m.LeadStatus.ENRICHED))
        db_session.commit()
        out = self._run(db_session, setup,
                        apollo=FakeApollo({"Dana Okafor": {"email": "d@acme.com",
                                                           "domain": "acme.com"}}),
                        hunter=FakeHunter())
        assert out["created"] == 0 and out["skipped"] == {lce.ALREADY_A_LEAD: 1}

    def test_no_mailable_lead_is_reported_not_silent(self, db_session, setup, caplog):
        _connect(db_session, setup["user"], setup["product"], "Dana Okafor", "Acme Fire")
        out = self._run(db_session, setup, apollo=FakeApollo(raises=True),
                        hunter=FakeHunter(raises=True))
        assert out["created"] == 0 and out["batch_id"] is None
        assert out["skipped"] == {lce.PROVIDER_ERROR: 1}

    def test_max_connections_bounds_what_is_paid_for(self, db_session, setup):
        for i in range(5):
            _connect(db_session, setup["user"], setup["product"], f"P{i} Q", "Acme Fire")
        apollo = FakeApollo()
        self._run(db_session, setup, apollo=apollo, hunter=FakeHunter(), max_connections=2)
        assert len(apollo.calls) == 2        # three people were never looked up

    def test_only_this_users_connections_are_seen(self, db_session, setup):
        other_user = m.User(email="someone-else@leadpilot.dev", email_verified=True)
        db_session.add(other_user)
        db_session.flush()
        theirs = m.LinkedInConnection(user_id=other_user.id, dedupe_key="x",
                                      full_name="Not Mine", company="Acme Fire")
        db_session.add(theirs)
        db_session.flush()
        db_session.add(m.LinkedInConnectionMatch(
            user_id=other_user.id, connection_id=theirs.id,
            product_id=setup["product"].id, score=99, segment="s", reasons_json=[],
            analyzed_at=__import__("datetime").datetime.now(
                __import__("datetime").timezone.utc)))
        db_session.commit()
        out = self._run(db_session, setup, apollo=FakeApollo(), hunter=FakeHunter(),
                        dry_run=True)
        assert out["total_matched"] == 0     # R-C4, both sides filtered


class TestRoute:
    """POST /linkedin-network/to-leads. The route no longer refuses."""

    def test_defaults_to_a_dry_run_so_a_bare_call_cannot_spend(
            self, client, db_session, setup):
        _connect(db_session, setup["user"], setup["product"], "Dana Okafor", "Acme Fire")
        r = client.post("/linkedin-network/to-leads",
                        json={"strategy_id": str(setup["strategy"].id)})
        assert r.status_code == 200
        body = r.json()
        assert body["dry_run"] is True and body["would_enrich"] == 1
        assert db_session.query(m.Lead).count() == 0

    def test_it_no_longer_answers_skipped_no_email(self, client, db_session, setup):
        _connect(db_session, setup["user"], setup["product"], "Dana Okafor", "Acme Fire")
        body = client.post("/linkedin-network/to-leads",
                           json={"strategy_id": str(setup["strategy"].id)}).json()
        assert "skipped_no_email" not in body     # the old dead end

    def test_another_users_strategy_is_404_with_the_registered_code(
            self, client, db_session, setup):
        other = m.User(email="elsewhere@leadpilot.dev", email_verified=True)
        db_session.add(other)
        db_session.flush()
        product = m.Product(user=other, name="Theirs", type=m.ProductType.SKILL,
                            description="not mine")
        db_session.add(product)
        db_session.flush()
        theirs = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                            status=m.StrategyStatus.VERIFIED)
        db_session.add(theirs)
        db_session.commit()
        r = client.post("/linkedin-network/to-leads",
                        json={"strategy_id": str(theirs.id)})
        assert r.status_code == 404
        assert r.json()["detail"]["error"] == "not_found"
