"""Hunter domain-search people: keep the `emails[]` array instead of throwing it away.

Spec: docs/features/hunter-domain-people.md.

WHY. `Lead.title` must be non-empty for a lead to reach an automatic
VERIFIED (`lead_status.gate_automatic_verification` / `has_named_role`,
GAP-LV-16, MEMORY M-52), and registry rows almost never carry one.
`find_domain` was already paying for a Hunter domain search per dataset lead
and reading two fields off the response (`domain`, `organization`) while
discarding `emails[]`, which carries each person's name, position, seniority
and decision-maker flag. Measured on this account 2026-12-06: Hunter bills
**one credit per domain that resolves, whatever `limit` is**, so raising
`limit` from 1 to 10 costs nothing.

WHAT THESE TESTS PIN. The thing that would re-open GAP-LV-16 is a title the
gate accepts but nobody can stand behind, so the filter is the subject here:
generic mailboxes refused, a person with no first name or no position
refused, and a position NEVER attached to a different person's name. M-52's
rule is "supply the evidence, never relax the gate" -- a fabricated or
generic title satisfies the gate while defeating its purpose, which is the
defect, not the fix.

Offline: the provider is a fake, and the one adapter-level test monkeypatches
`HunterAdapter._get` (the pattern the existing Hunter tests use; a
respx-style HTTP mock does not intercept these SDKs -- MEMORY M-26).
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db import models as m
from app.db.models import LeadStatus
from app.integrations.base import DomainMatch, PersonCandidate
from app.services import business_dataset as bd
from app.services import domain_lookup as dl

DOMAIN = "jandmelectrical.com"
COMPANY = "J & M Electrical Services LLC"


def person(**kw) -> PersonCandidate:
    """A usable candidate; each test spoils exactly the field it is about."""
    base = dict(email="dana@jandmelectrical.com", first_name="Dana", last_name="Reyes",
                position="Operations Manager", seniority="senior", department="management",
                decision_maker=True, confidence=94, type="personal")
    base.update(kw)
    return PersonCandidate(**base)


class FakeFinder:
    """Only find_domain -- resolve_domains needs nothing else."""

    def __init__(self, answers):
        self.answers = answers
        self.calls: list[str] = []

    def find_domain(self, company):
        self.calls.append(company)
        return self.answers.get(company, DomainMatch())


def _batch_with(db_session, strategy, *, raw=None, full_name="John A Smith",
                title=None, company=COMPANY):
    batch = m.LeadBatch(strategy_id=strategy.id, source_provider=bd.SOURCE,
                        requested_leads=1, stage=m.BatchStage.ENRICHING)
    db_session.add(batch)
    db_session.commit()
    lead = m.Lead(strategy_id=strategy.id, batch_id=batch.id, source=bd.SOURCE,
                  external_id="P1", full_name=full_name, title=title, company=company,
                  status=LeadStatus.ENRICHED,
                  enrichment_json={"raw": raw if raw is not None else {"state": "tx"}})
    db_session.add(lead)
    db_session.commit()
    return batch, lead


def _match(*candidates, domain=DOMAIN, organization="J and M Electrical"):
    return {COMPANY: DomainMatch(domain, organization, tuple(candidates))}


# --------------------------------------------------------------------------
# 1. The adapter: ask for the people, and parse them
# --------------------------------------------------------------------------


class TestTheAdapter:
    def _hunter(self, monkeypatch, payload):
        from app.integrations.hunter import HunterAdapter

        hunter = HunterAdapter(api_key="k")
        calls: list[tuple] = []
        monkeypatch.setattr(hunter, "_get", lambda endpoint, params: calls.append(
            (endpoint, params)) or payload)
        return hunter, calls

    def test_it_asks_for_ten_people_because_the_credit_is_per_domain(self, monkeypatch):
        """MEASURED 2026-12-06 on this account: 50 domains attempted, 29
        resolved, 136 emails returned, the credit counter moved exactly 29.
        The unit is one credit per RESOLVING domain, not per email and not
        per request, so `limit: 10` costs the same as the old `limit: 1`."""
        hunter, calls = self._hunter(monkeypatch, {"data": {"domain": "CoolAir.com",
                                                            "organization": "Cool Air",
                                                            "emails": []}})
        hunter.find_domain(" Cool Air Services LLC ")
        assert calls == [("/domain-search", {"company": "Cool Air Services LLC",
                                             "limit": dl.PEOPLE_LIMIT})]
        assert dl.PEOPLE_LIMIT == 10

    def test_it_still_returns_the_domain_and_organisation(self, monkeypatch):
        hunter, _ = self._hunter(monkeypatch, {"data": {"domain": "CoolAir.com",
                                                        "organization": "Cool Air"}})
        match = hunter.find_domain("Cool Air Services LLC")
        assert (match.domain, match.organization) == ("coolair.com", "Cool Air")
        assert match.candidates == ()

    def test_an_empty_company_makes_no_call(self, monkeypatch):
        hunter, calls = self._hunter(monkeypatch, {"data": {}})
        assert hunter.find_domain("") == DomainMatch(None, None, ())
        assert calls == []

    def test_each_person_is_parsed_with_the_fields_the_filter_needs(self, monkeypatch):
        hunter, _ = self._hunter(monkeypatch, {"data": {
            "domain": "coolair.com", "organization": "Cool Air",
            "emails": [
                {"value": "info@coolair.com", "type": "generic", "confidence": 98,
                 "first_name": None, "last_name": None, "position": None},
                {"value": "dana@coolair.com", "type": "personal", "confidence": 94,
                 "first_name": "Dana", "last_name": "Reyes",
                 "position": "Operations Manager", "position_raw": "Ops Mgr",
                 "seniority": "senior", "department": "management",
                 "decision_maker": True, "linkedin": "https://x.invalid/dana"},
            ]}})
        match = hunter.find_domain("Cool Air Services LLC")
        assert [c.type for c in match.candidates] == ["generic", "personal"]
        dana = match.candidates[1]
        assert (dana.first_name, dana.last_name, dana.position) == (
            "Dana", "Reyes", "Operations Manager")
        assert (dana.seniority, dana.decision_maker, dana.confidence) == ("senior", True, 94)
        assert dana.full_name == "Dana Reyes"

    def test_a_malformed_people_array_is_ignored_not_raised(self, monkeypatch):
        """A provider shape change must cost the people, never the domain."""
        hunter, _ = self._hunter(monkeypatch, {"data": {
            "domain": "coolair.com", "emails": ["not-a-dict", None, 7]}})
        match = hunter.find_domain("Cool Air Services LLC")
        assert match.domain == "coolair.com"
        assert match.candidates == ()


# --------------------------------------------------------------------------
# 2. The filter -- the whole job. A title nobody can stand behind is worse
#    than no title at all, because the gate then passes on it.
# --------------------------------------------------------------------------


class TestTheFilter:
    def test_a_generic_mailbox_is_refused(self):
        """info@ / sales@ has no human behind it, so there is no role to
        address and no title that is true of anyone."""
        assert dl.candidate_usable(person(type="generic", first_name=None,
                                         last_name=None, position=None)) is False
        assert dl.candidate_usable(person(type="generic")) is False

    def test_a_person_with_no_first_name_is_refused(self):
        """`lead.first_name` is derived as full_name.split()[0] (M-55), so a
        nameless person renders "Hi ,"."""
        assert dl.candidate_usable(person(first_name=None)) is False
        assert dl.candidate_usable(person(first_name="   ")) is False

    def test_a_person_with_no_position_is_refused(self):
        """The position IS the evidence being supplied. Without it there is
        nothing to write, and inventing one is the defect (M-52)."""
        assert dl.candidate_usable(person(position=None)) is False
        assert dl.candidate_usable(person(position=" ")) is False

    def test_a_complete_personal_candidate_is_usable(self):
        assert dl.candidate_usable(person()) is True

    @pytest.mark.parametrize("ranked,expected", [
        # decision_maker beats everything below it.
        ([person(email="a", decision_maker=False, seniority="executive", confidence=99),
          person(email="b", decision_maker=True, seniority="junior", confidence=10)], "b"),
        # then seniority.
        ([person(email="a", seniority="junior", confidence=99),
          person(email="b", seniority="executive", confidence=10)], "b"),
        # then confidence.
        ([person(email="a", seniority="senior", confidence=50),
          person(email="b", seniority="senior", confidence=80)], "b"),
        # an unknown seniority ranks below a known one, never above it.
        ([person(email="a", seniority=None, confidence=99),
          person(email="b", seniority="junior", confidence=1)], "b"),
    ])
    def test_candidates_rank_decision_maker_then_seniority_then_confidence(
            self, ranked, expected):
        assert dl.rank_candidates(ranked)[0].email == expected

    def test_ranking_keeps_only_usable_candidates(self):
        keep = person(email="keep", decision_maker=False, seniority="junior", confidence=1)
        assert [c.email for c in dl.rank_candidates(
            [person(type="generic", email="drop"), person(position=None, email="drop2"),
             keep])] == ["keep"]


class TestWhoseTitleItIs:
    """MEASURED 2026-12-06: only 26% (13/50) of resolving domains returned the
    person we already knew to be the owner. So for ~3 of 4 leads Hunter names
    SOMEBODY ELSE at that company -- and writing their position onto the
    lead's existing name is a fabricated attribution, not evidence."""

    def test_a_matching_name_is_accepted_for_a_lead_that_has_one(self, db_session,
                                                                 verified_strategy):
        batch, lead = _batch_with(db_session, verified_strategy, full_name="John A Smith")
        finder = FakeFinder(_match(person(first_name="John", last_name="Smith",
                                          position="Owner")))

        dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert lead.title == "Owner"
        assert lead.full_name == "John A Smith"       # not rewritten
        assert lead.provenance_json["title"]["source"] == "inferred"

    def test_a_different_persons_position_is_never_written_to_this_lead(
            self, db_session, verified_strategy):
        batch, lead = _batch_with(db_session, verified_strategy, full_name="John A Smith")
        finder = FakeFinder(_match(person(first_name="Dana", last_name="Reyes",
                                          position="Operations Manager")))

        dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert lead.title is None
        assert lead.full_name == "John A Smith"
        people = lead.enrichment_json["domain_lookup"]["people"]
        assert people["chosen"] is None
        assert people["refused"] == "another_person"
        # The domain itself is still accepted: the people are a bonus, never
        # a precondition.
        assert lead.enrichment_json["company_domain"] == DOMAIN

    def test_a_nameless_lead_adopts_the_name_and_the_position_together(
            self, db_session, verified_strategy):
        """One source, one atomic claim: this named person holds this position
        at this company. Splitting them is what produces a title on the wrong
        person."""
        batch, lead = _batch_with(db_session, verified_strategy, full_name=None)
        finder = FakeFinder(_match(person(first_name="Dana", last_name="Reyes",
                                          position="Operations Manager")))

        dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert (lead.full_name, lead.title) == ("Dana Reyes", "Operations Manager")
        assert lead.provenance_json["full_name"]["source"] == "inferred"
        assert lead.provenance_json["title"]["source"] == "inferred"

    def test_a_company_name_in_full_name_counts_as_no_person(self, db_session,
                                                             verified_strategy):
        """A registry row whose licence holder is the firm itself ("Texadia
        Home Technologies LLC", M-55) has no person on file -- greeting_name
        already returns "" for it -- so adopting one is not an overwrite of
        anybody."""
        batch, lead = _batch_with(db_session, verified_strategy,
                                  full_name="Texadia Home Technologies LLC")
        finder = FakeFinder(_match(person(first_name="Dana", last_name="Reyes",
                                          position="Operations Manager")))

        dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert (lead.full_name, lead.title) == ("Dana Reyes", "Operations Manager")
        record = lead.enrichment_json["domain_lookup"]["people"]
        assert record["replaced_name"] == "Texadia Home Technologies LLC"

    def test_a_first_name_only_candidate_cannot_be_matched_to_a_named_lead(self):
        """No surname means no identity to compare, so it can never be said to
        be THIS lead's person -- only a lead with nobody on file may adopt
        it (the greeting and the title both work off a first name)."""
        only_first = person(last_name=None)
        assert dl.candidate_usable(only_first) is True

        class Named:
            full_name, title, company = "John A Smith", None, COMPANY

        class Nameless:
            full_name, title, company = None, None, COMPANY

        assert dl.choose_person(Named, [only_first])[:2] == (None, "another_person")
        assert dl.choose_person(Nameless, [only_first])[0] is only_first

    def test_an_existing_title_is_never_overwritten(self, db_session, verified_strategy):
        batch, lead = _batch_with(db_session, verified_strategy, full_name="John A Smith",
                                  title="Owner")
        finder = FakeFinder(_match(person(first_name="John", last_name="Smith",
                                          position="Janitor")))

        dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert lead.title == "Owner"
        assert lead.enrichment_json["domain_lookup"]["people"]["refused"] == "title_on_file"

    def test_a_title_is_truncated_to_the_column(self, db_session, verified_strategy):
        """Lead.title is String(200); SQLite does not enforce it and
        PostgreSQL does (the M-100 shape)."""
        batch, lead = _batch_with(db_session, verified_strategy, full_name="John A Smith")
        finder = FakeFinder(_match(person(first_name="John", last_name="Smith",
                                          position="Director of " + "Very " * 100)))

        dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert len(lead.title) == 200


class TestTheGatesStillRunFirst:
    """names_match and geography_allows (M-57) decide whether this domain is
    this business at all. A person behind a domain we refused is a person at
    somebody else's company."""

    def test_a_name_mismatch_yields_no_person(self, db_session, verified_strategy):
        batch, lead = _batch_with(db_session, verified_strategy, full_name="John A Smith")
        finder = FakeFinder({COMPANY: DomainMatch(
            "brightelectric.com", "Bright Electric",
            (person(first_name="John", last_name="Smith", position="Owner"),))})

        dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert lead.title is None
        assert "people" not in lead.enrichment_json["domain_lookup"]
        assert lead.enrichment_json["domain_lookup"]["result"] == "rejected"

    def test_a_geography_mismatch_yields_no_person(self, db_session, verified_strategy):
        batch, lead = _batch_with(db_session, verified_strategy, raw={"state": "tx"},
                                  full_name="John A Smith")
        finder = FakeFinder({COMPANY: DomainMatch(
            "jandmelectrical.co.uk", "J and M Electrical",
            (person(first_name="John", last_name="Smith", position="Owner"),))})

        dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert lead.title is None
        assert lead.enrichment_json["domain_lookup"]["result"] == "geography_mismatch"


class TestWhatItMustNotTouch:
    def test_the_shared_business_record_keeps_its_own_title(self, db_session,
                                                            verified_strategy):
        """business_records is shared by every strategy that sources it. A
        Hunter guess written there would be attributed to the registry row
        for everybody, for ever."""
        dataset = m.BusinessDataset(name="TDLR", source_url="https://data.texas.gov/x.json")
        db_session.add(dataset)
        db_session.commit()
        bd.import_rows(db_session, dataset, iter([
            {"license_type": "A/C Contractor", "license_number": "AC1",
             "name": "SMITH, JOHN A", "business_name": COMPANY,
             "business_address_city_state_zip": "AUSTIN TX 78701"}]))
        record = db_session.execute(select(m.BusinessRecord)).scalar_one()
        before = record.title

        batch, lead = _batch_with(db_session, verified_strategy, full_name="John A Smith")
        finder = FakeFinder(_match(person(first_name="John", last_name="Smith",
                                          position="Chief Operating Officer")))
        dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(record)
        db_session.refresh(lead)
        assert record.title == before
        assert lead.title == "Chief Operating Officer"

    def test_no_email_is_ever_set_from_a_candidate(self, db_session, verified_strategy):
        """resolve_domains has never set an email and still does not: an
        address must come through the finder chain and the verifier (R-L1 is
        not touched here)."""
        batch, lead = _batch_with(db_session, verified_strategy, full_name="John A Smith")
        finder = FakeFinder(_match(person(first_name="John", last_name="Smith",
                                          position="Owner",
                                          email="john@jandmelectrical.com")))

        dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert lead.email is None
        assert lead.status is LeadStatus.ENRICHED

    def test_a_broken_candidate_costs_the_title_not_the_domain(self, db_session,
                                                               verified_strategy):
        """resolve_domains has never let one lead's provider trouble end the
        stage. A title is a bonus, so a candidate shape it cannot read must
        leave the accepted domain standing."""
        batch, lead = _batch_with(db_session, verified_strategy, full_name="John A Smith")
        finder = FakeFinder({COMPANY: DomainMatch(DOMAIN, "J and M Electrical",
                                                  ({"not": "a candidate"},))})

        counts = dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert counts["found"] == 1 and counts["titled"] == 0
        assert lead.enrichment_json["company_domain"] == DOMAIN
        assert lead.title is None

    def test_an_adapter_that_returns_the_old_pair_still_works(self, db_session,
                                                              verified_strategy):
        """Another caller and several fakes return a bare (domain,
        organization). The domain path must not depend on the people."""
        batch, lead = _batch_with(db_session, verified_strategy, full_name="John A Smith")

        class OldFinder:
            def find_domain(self, company):
                return DOMAIN, "J and M Electrical"

        counts = dl.resolve_domains(db_session, batch, OldFinder())

        db_session.refresh(lead)
        assert counts["found"] == 1
        assert lead.enrichment_json["company_domain"] == DOMAIN
        assert lead.title is None


class TestTheTitleGateIsSatisfiedHonestly:
    def test_the_lead_can_now_reach_an_automatic_verified(self, db_session,
                                                          verified_strategy):
        """The point of the change: GAP-LV-16's gate held every titleless
        dataset lead at FLAGGED for ever. It is NOT relaxed -- the evidence is
        supplied (M-52)."""
        from app.services import lead_status

        batch, lead = _batch_with(db_session, verified_strategy, full_name="John A Smith")
        assert lead_status.gate_automatic_verification(
            LeadStatus.VERIFIED, lead) is LeadStatus.FLAGGED

        dl.resolve_domains(db_session, batch, FakeFinder(_match(
            person(first_name="John", last_name="Smith", position="Owner"))))

        db_session.refresh(lead)
        assert lead_status.gate_automatic_verification(
            LeadStatus.VERIFIED, lead) is LeadStatus.VERIFIED

    def test_a_generic_only_domain_leaves_the_gate_holding(self, db_session,
                                                           verified_strategy):
        batch, lead = _batch_with(db_session, verified_strategy, full_name="John A Smith")

        dl.resolve_domains(db_session, batch, FakeFinder(_match(
            person(type="generic", first_name=None, last_name=None, position=None))))

        db_session.refresh(lead)
        from app.services import lead_status

        assert lead.title is None
        assert lead_status.gate_automatic_verification(
            LeadStatus.VERIFIED, lead) is LeadStatus.FLAGGED
        assert lead.enrichment_json["domain_lookup"]["people"]["returned"] == 1
        assert lead.enrichment_json["domain_lookup"]["people"]["usable"] == 0
