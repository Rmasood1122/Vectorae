"""Search a domain for the leads that have no website, inside a hard budget.

Spec: docs/features/run-pipeline-v2-domain-search.md (step P6.3 of
docs/program/run-pipeline-v2/STEPS.yaml).

The owner's sentence: "Then open every Website of those who have leads and
search domain for those who don't have websites". His cap for lead data is
$50 a month, "cannot spent 0.1 more".

What these pin:

* a domain is first looked for in what the row ALREADY holds, at no cost;
* every candidate, free or paid, passes the EXISTING acceptance rules
  (`domain_lookup.names_match`, `domain_lookup.geography_allows`) -- called,
  not copied (M-52, M-57);
* the paid lookup is a callable the caller hands in, invoked at most as often
  as the budget arithmetic allows, and never by default (budget 0.00);
* nothing is written, and another account's leads are never returned (R-C4).

Offline and deterministic (R-G6, R-S6): SQLite, a counting stub for the paid
lookup, synthetic example.com-style data only (R-S5).
"""

from __future__ import annotations

import ast
from decimal import Decimal
from pathlib import Path

import pytest

from app.db import models as m
from app.db.models import LeadStatus
from app.integrations.base import DomainMatch
from app.services import domain_lookup as dl
from app.services import lead_domain_search as lds

MODULE = Path(lds.__file__)


# --------------------------------------------------------------------------
# Builders
# --------------------------------------------------------------------------


def _lead(company="Cool Air Services LLC", **kw):
    kw.setdefault("enrichment_json", {"raw": {"state": "tx"}})
    return m.Lead(company=company, source="dataset", status=LeadStatus.ENRICHED, **kw)


def _batch(db, strategy, n=0, **lead_kw):
    batch = m.LeadBatch(strategy_id=strategy.id, source_provider="dataset",
                        requested_leads=max(n, 1), stage=m.BatchStage.FINDING_EMAILS)
    db.add(batch)
    db.commit()
    leads = []
    for i in range(n):
        lead = m.Lead(strategy_id=strategy.id, batch_id=batch.id, source="dataset",
                      external_id=f"D{i}", full_name=f"Pat Example{i}",
                      company=f"Northside Plumbing{i} LLC", status=LeadStatus.ENRICHED,
                      enrichment_json={"raw": {"state": "tx"}}, **lead_kw)
        db.add(lead)
        leads.append(lead)
    db.commit()
    return batch, leads


def _owner(db, strategy):
    return db.get(m.Product, strategy.product_id).user_id


@pytest.fixture()
def other_tenant(db_session):
    """A second account with its own strategy, batch and domain-less leads."""
    user = m.User(email="other@leadpilot.dev", email_verified=True)
    db_session.add(user)
    db_session.flush()
    product = m.Product(user=user, name="Other product", description="Synthetic",
                        type=m.ProductType.SKILL)
    db_session.add(product)
    db_session.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db_session.add(strategy)
    db_session.commit()
    batch, leads = _batch(db_session, strategy, 2)
    return user, strategy, batch, leads


class Lookup:
    """The paid lookup, as a counting stub. Never a provider."""

    def __init__(self, answers=None, fail_on=None):
        self.answers = answers or {}
        self.fail_on = fail_on
        self.calls: list[str] = []

    def __call__(self, company):
        self.calls.append(company)
        if self.fail_on is not None and company == self.fail_on:
            raise RuntimeError("provider text that must never be stored")
        return self.answers.get(company, (None, None))


@pytest.fixture()
def on(monkeypatch):
    monkeypatch.setattr(lds, "enabled", lambda db: True)


def _spell(company):
    """The reserved `.example` name that spells a synthetic company's name (R-S5:
    a `.com` built from a company name can be somebody's real domain), and its
    organisation."""
    label = "".join(ch for ch in company.lower().replace(" llc", "") if ch.isalnum())
    return f"{label}.example", company


# --------------------------------------------------------------------------
# 1. Which leads need a domain
# --------------------------------------------------------------------------


class TestNeedsDomain:
    def test_a_lead_with_no_domain_on_record_needs_one(self):
        assert lds.needs_domain(_lead()) is True
        assert lds.needs_domain(_lead(enrichment_json=None)) is True
        assert lds.needs_domain(_lead(enrichment_json={"company_domain": "  "})) is True
        assert lds.needs_domain(_lead(enrichment_json={"company_domain": 7})) is True

    def test_a_lead_with_a_domain_does_not(self):
        assert lds.needs_domain(
            _lead(enrichment_json={"company_domain": "coolair.example.com"})) is False

    def test_a_dropped_lead_is_never_searched(self):
        """A drop can be a DECISION about a person (suppression, an
        objection). Failure-drops come back through lead_recovery, as
        ENRICHED, and are searched then."""
        lead = _lead()
        lead.status = LeadStatus.DROPPED
        assert lds.needs_domain(lead) is False

    def test_the_batch_query_returns_only_this_batches_domainless_leads(
            self, db_session, verified_strategy):
        batch, leads = _batch(db_session, verified_strategy, 4)
        leads[0].enrichment_json = {"company_domain": "northside.example.com"}
        leads[1].status = LeadStatus.DROPPED
        db_session.commit()
        owner = _owner(db_session, verified_strategy)

        ids = lds.batch_lead_ids_needing_domain(db_session, batch.id, owner_id=owner,
                                                limit=50)

        assert sorted(ids) == sorted([leads[2].id, leads[3].id])
        assert lds.count_needing_domain(db_session, batch.id, owner_id=owner) == 2
        assert len(lds.batch_lead_ids_needing_domain(db_session, batch.id, owner_id=owner,
                                                     limit=1)) == 1


# --------------------------------------------------------------------------
# 2. Two tenants (R-C4)
# --------------------------------------------------------------------------


class TestTenantIsolation:
    def test_another_accounts_batch_returns_nothing(self, db_session, verified_strategy,
                                                    other_tenant):
        mine = _owner(db_session, verified_strategy)
        other_user, _, other_batch, other_leads = other_tenant
        assert len(other_leads) == 2

        assert lds.batch_lead_ids_needing_domain(
            db_session, other_batch.id, owner_id=mine, limit=50) == []
        assert lds.count_needing_domain(db_session, other_batch.id, owner_id=mine) == 0
        # ... and it is really there for its own owner, so the empty answer
        # above is the filter and not an empty table.
        assert len(lds.batch_lead_ids_needing_domain(
            db_session, other_batch.id, owner_id=other_user.id, limit=50)) == 2

    def test_a_run_over_another_accounts_batch_looks_nothing_up(
            self, db_session, verified_strategy, other_tenant, on):
        mine = _owner(db_session, verified_strategy)
        _, _, other_batch, _ = other_tenant
        lookup = Lookup()

        result = lds.run(db_session, other_batch, after_id=None, owner_id=mine,
                         monthly_budget_usd="50.00", spent_this_month_usd="0",
                         price_per_lookup_usd="0.01", lookup=lookup)

        assert lookup.calls == []
        assert result["leads"] == []
        assert result["plan"]["lookups"] == 0


# --------------------------------------------------------------------------
# 3. The budget, at the cent
# --------------------------------------------------------------------------


class TestAllowance:
    def test_the_default_budget_is_zero_so_nothing_is_looked_up(self):
        assert lds.DEFAULT_MONTHLY_BUDGET_USD == Decimal("0.00")
        assert lds.allowance(spent_this_month_usd="0", price_per_lookup_usd="0.01") == 0

    @pytest.mark.parametrize("budget,spent,price,expected", [
        ("50.00", "0.00", "0.01", 5000),
        ("50.00", "49.99", "0.01", 1),       # one cent left buys one one-cent lookup
        ("50.00", "50.00", "0.01", 0),       # the cap exactly reached: nothing more
        ("50.00", "50.01", "0.01", 0),       # already over: never negative
        ("50.00", "49.98", "0.0245", 0),     # two cents do not buy a 2.45-cent lookup
        ("50.00", "49.97", "0.0245", 1),     # three cents buy exactly one
        ("50.00", "0.00", "0.0245", 2040),   # floor(50 / 0.0245), not 2041
        ("0.01", "0.00", "0.01", 1),
        ("0.01", "0.00", "0.02", 0),
        ("10.00", "9.995", "0.01", 0),       # half a cent is not a cent
    ])
    def test_the_boundary(self, budget, spent, price, expected):
        assert lds.allowance(monthly_budget_usd=budget, spent_this_month_usd=spent,
                             price_per_lookup_usd=price) == expected

    def test_what_is_allowed_never_costs_more_than_what_is_left(self):
        for spent_cents in range(4990, 5001):
            spent = Decimal(spent_cents) / 100
            n = lds.allowance(monthly_budget_usd="50.00", spent_this_month_usd=spent,
                              price_per_lookup_usd="0.0245")
            assert spent + n * Decimal("0.0245") <= Decimal("50.00")

    def test_a_float_is_read_as_written_not_as_binary(self):
        # 0.1 + 0.2 is 0.30000000000000004 in binary; three ten-cent lookups
        # must still fit thirty cents.
        assert lds.allowance(monthly_budget_usd=0.3, spent_this_month_usd=0.0,
                             price_per_lookup_usd=0.1) == 3

    @pytest.mark.parametrize("budget", ["50.01", "50.001", "51", 100, "1e9"])
    def test_a_budget_above_fifty_dollars_is_refused(self, budget):
        with pytest.raises(lds.BudgetRefused):
            lds.allowance(monthly_budget_usd=budget, spent_this_month_usd="0",
                          price_per_lookup_usd="0.01")

    def test_fifty_dollars_exactly_is_accepted(self):
        assert lds.MONTHLY_CAP_USD == Decimal("50.00")
        assert lds.allowance(monthly_budget_usd="50", spent_this_month_usd="0",
                             price_per_lookup_usd="50") == 1

    @pytest.mark.parametrize("field", ["monthly_budget_usd", "spent_this_month_usd",
                                       "price_per_lookup_usd"])
    @pytest.mark.parametrize("bad", ["-0.01", "nan", "inf", True, None, "ten"])
    def test_an_unreadable_or_negative_amount_is_refused_not_guessed(self, field, bad):
        amounts = {"monthly_budget_usd": "10", "spent_this_month_usd": "0",
                   "price_per_lookup_usd": "0.01", field: bad}
        with pytest.raises(lds.BudgetRefused):
            lds.allowance(**amounts)

    def test_an_unpriced_lookup_is_never_free(self):
        """`spend_guard_hunter_usd_per_credit` defaults to 0 ("counted, not
        priced"). A price of 0 must not read as an unlimited allowance."""
        assert lds.allowance(monthly_budget_usd="50", spent_this_month_usd="0",
                             price_per_lookup_usd="0") == 0


class TestPlan:
    def test_the_plan_is_the_smaller_of_what_is_affordable_and_what_is_needed(
            self, db_session, verified_strategy):
        batch, _ = _batch(db_session, verified_strategy, 3)
        owner = _owner(db_session, verified_strategy)

        plenty = lds.plan(db_session, batch, owner_id=owner, monthly_budget_usd="50",
                          spent_this_month_usd="0", price_per_lookup_usd="0.01")
        tight = lds.plan(db_session, batch, owner_id=owner, monthly_budget_usd="50",
                         spent_this_month_usd="49.98", price_per_lookup_usd="0.01")
        default = lds.plan(db_session, batch, owner_id=owner,
                           spent_this_month_usd="0", price_per_lookup_usd="0.01")

        assert (plenty["needing"], plenty["affordable"], plenty["lookups"]) == (3, 5000, 3)
        assert (tight["needing"], tight["affordable"], tight["lookups"]) == (3, 2, 2)
        assert tight["max_spend_usd"] == "0.02"
        assert default["lookups"] == 0


# --------------------------------------------------------------------------
# 4. Free candidates: what the row already holds
# --------------------------------------------------------------------------


class TestFreeCandidates:
    @pytest.mark.parametrize("address", [
        "pat@gmail.com", "pat@GMAIL.com", "pat@yahoo.com", "pat@outlook.com",
        "pat@hotmail.com", "pat@aol.com", "pat@icloud.com", "pat@comcast.net",
        "pat@sbcglobal.net", "pat@att.net", "pat@verizon.net", "pat@proton.me",
    ])
    def test_a_free_mail_domain_never_becomes_a_candidate(self, address):
        assert lds.free_candidates(_lead(email=address)) == []

    def test_a_business_email_gives_its_domain(self):
        assert lds.free_candidates(_lead(email="Office@CoolAir.Example.com")) == [
            ("coolair.example.com", "email")]

    def test_a_website_the_import_did_not_carry_is_read_from_the_raw_row(self):
        lead = _lead(enrichment_json={"raw": {"state": "tx",
                                              "Website": "https://www.coolair.example.com/contact"}})
        assert lds.free_candidates(lead) == [("coolair.example.com", "raw")]

    def test_the_source_record_can_be_handed_in(self):
        """A dataset lead's `raw` holds eight fixed keys; the source's other
        columns live on the shared record, which the caller may pass."""
        got = lds.free_candidates(_lead(), record_raw={"web_site": "coolair.example.com",
                                                       "contact_email": "pat@gmail.com"})
        assert got == [("coolair.example.com", "raw")]

    def test_a_platform_page_is_not_a_domain(self):
        lead = _lead(enrichment_json={"raw": {"website": "https://facebook.com/coolair"}})
        assert lds.free_candidates(lead) == []

    def test_a_stated_website_comes_before_an_email_domain_and_nothing_repeats(self):
        lead = _lead(email="pat@coolair.example.com",
                     enrichment_json={"raw": {"url": "coolair.example.org",
                                              "email": "info@coolair.example.com"}})
        assert lds.free_candidates(lead) == [("coolair.example.org", "raw"),
                                             ("coolair.example.com", "email")]

    def test_junk_is_ignored(self):
        lead = _lead(email="not-an-address",
                     enrichment_json={"raw": {"website": 12, "url": "", "domain": "nodot"}})
        assert lds.free_candidates(lead) == []
        assert lds.free_candidates(_lead(enrichment_json={"raw": "text"})) == []


# --------------------------------------------------------------------------
# 5. One lead: the existing acceptance rules decide
# --------------------------------------------------------------------------


class TestSettle:
    def test_a_lead_that_has_a_domain_is_left_alone(self):
        lookup = Lookup()
        got = lds.settle(_lead(enrichment_json={"company_domain": "coolair.example"}),
                         lookup=lookup, may_look_up=True)
        assert got["outcome"] == lds.ALREADY_HAD
        assert lookup.calls == []

    def test_a_free_candidate_that_spells_the_name_is_found_without_a_lookup(self):
        lookup = Lookup()
        got = lds.settle(_lead(email="office@coolair.example"), lookup=lookup, may_look_up=True)
        assert (got["outcome"], got["domain"], got["source"]) == (
            lds.FOUND_FREE, "coolair.example", "email")
        assert got["geography"] == {"basis": "lead", "country": "us"}
        assert lookup.calls == []

    def test_a_candidate_failing_names_match_is_rejected_with_that_rules_reason(self):
        got = lds.settle(_lead(email="office@brightelectric.example"))
        assert (got["outcome"], got["reason"]) == (lds.REJECTED, "rejected")
        assert got["domain"] is None
        assert got["free_rejected"] == [{"domain": "brightelectric.example", "source": "email",
                                         "reason": "rejected"}]

    def test_a_candidate_failing_geography_allows_is_rejected_with_that_rules_reason(self):
        got = lds.settle(_lead(email="office@coolair.example.co.uk"))
        assert (got["outcome"], got["reason"]) == (lds.REJECTED, "geography_mismatch")
        assert got["domain"] is None

    def test_the_strategys_countries_decide_for_an_unplaceable_lead(self):
        """M-57: the lead, then the strategy, then nothing -- and nothing allows."""
        lead = _lead(email="office@coolair.example.co.uk", enrichment_json={"raw": {}})
        refused = lds.settle(lead, allowed={"us"})
        allowed = lds.settle(lead, allowed=set())
        assert (refused["outcome"], refused["reason"]) == (lds.REJECTED, "geography_mismatch")
        assert refused["geography"]["basis"] == "strategy"
        assert allowed["outcome"] == lds.FOUND_FREE
        assert allowed["geography"] == {"basis": "none", "country": None}

    def test_the_rules_are_called_not_copied(self, monkeypatch):
        seen = []
        monkeypatch.setattr(dl, "names_match",
                            lambda b, o, d: seen.append(("names", d)) or True)
        monkeypatch.setattr(dl, "geography_allows",
                            lambda lead, d, allowed=None: (seen.append(("geo", d)) or True,
                                                           None))
        got = lds.settle(_lead(email="office@anything.example.com"))
        assert got["outcome"] == lds.FOUND_FREE
        assert seen == [("names", "anything.example.com"), ("geo", "anything.example.com")]

    def test_nothing_on_the_row_and_no_lookup_offered_is_no_candidate(self):
        assert lds.settle(_lead())["outcome"] == lds.NO_CANDIDATE

    def test_no_lookup_within_budget_is_reported_as_such(self):
        lookup = Lookup()
        got = lds.settle(_lead(), lookup=lookup, may_look_up=False)
        assert got["outcome"] == lds.NOT_LOOKED_UP_BUDGET
        assert lookup.calls == []

    def test_a_paid_answer_passes_the_same_rules(self):
        good = Lookup({"Cool Air Services LLC": ("coolair.example", "Cool Air Inc.")})
        wrong_name = Lookup({"Cool Air Services LLC": ("texasair.example", "Texas Air")})
        wrong_place = Lookup({"Cool Air Services LLC": ("coolair.example.co.uk", "Cool Air")})
        nothing = Lookup()

        found = lds.settle(_lead(), lookup=good, may_look_up=True)
        assert (found["outcome"], found["domain"], found["source"]) == (
            lds.FOUND_PAID, "coolair.example", "paid")
        assert found["organization"] == "Cool Air Inc."
        assert isinstance(found["match"], DomainMatch)
        got = lds.settle(_lead(), lookup=wrong_name, may_look_up=True)
        assert (got["outcome"], got["reason"], got["domain"]) == (lds.REJECTED, "rejected", None)
        got = lds.settle(_lead(), lookup=wrong_place, may_look_up=True)
        assert (got["outcome"], got["reason"]) == (lds.REJECTED, "geography_mismatch")
        got = lds.settle(_lead(), lookup=nothing, may_look_up=True)
        assert (got["outcome"], got["reason"]) == (lds.NO_CANDIDATE, "not_found")
        assert [len(x.calls) for x in (good, wrong_name, wrong_place, nothing)] == [1, 1, 1, 1]

    def test_a_lookup_already_answered_is_not_paid_for_again(self):
        """GAP-LV-19: a lookup that found nothing was repeated, and paid for,
        on every retry."""
        lookup = Lookup({"Cool Air Services LLC": ("coolair.example", "Cool Air")})
        lead = _lead(enrichment_json={"raw": {"state": "tx"},
                                      "domain_lookup": {"result": "not_found"}})
        got = lds.settle(lead, lookup=lookup, may_look_up=True)
        assert got["outcome"] == lds.PREVIOUSLY_LOOKED_UP
        assert lookup.calls == []
        # A lookup that FAILED decided nothing, so it may be asked again.
        lead = _lead(enrichment_json={"raw": {"state": "tx"},
                                      "domain_lookup": {"result": "error"}})
        assert lds.settle(lead, lookup=lookup, may_look_up=True)["outcome"] == lds.FOUND_PAID

    def test_a_failing_lookup_is_an_outcome_and_its_text_is_not_kept(self):
        lookup = Lookup(fail_on="Cool Air Services LLC")
        got = lds.settle(_lead(), lookup=lookup, may_look_up=True)
        assert got["outcome"] == lds.LOOKUP_ERROR
        assert "provider text" not in repr(got)

    def test_a_lead_with_no_company_is_never_sent_to_the_paid_lookup(self):
        lookup = Lookup()
        got = lds.settle(_lead(company=None), lookup=lookup, may_look_up=True)
        assert got["outcome"] == lds.NO_CANDIDATE
        assert lookup.calls == []


# --------------------------------------------------------------------------
# 6. The run: the allowance bounds the paid lookup
# --------------------------------------------------------------------------


class TestRun:
    def test_off_by_default_and_read_defensively(self, db_session, verified_strategy,
                                                 monkeypatch):
        from app.services import system_settings

        batch, _ = _batch(db_session, verified_strategy, 2)
        owner = _owner(db_session, verified_strategy)
        lookup = Lookup()
        assert lds.enabled(db_session) is False
        result = lds.run(db_session, batch, after_id=None, owner_id=owner,
                         monthly_budget_usd="50",
                         spent_this_month_usd="0", price_per_lookup_usd="0.01",
                         lookup=lookup)
        assert result == {"skipped": "disabled"}
        assert lookup.calls == []
        # Only the boolean True switches it on: a junk row never does.
        for stored, expected in ((True, True), (1, False), ("true", False), (None, False)):
            monkeypatch.setattr(system_settings, "get", lambda db, key, v=stored: v)
            assert lds.enabled(db_session) is expected

    def test_budget_zero_means_zero_lookups(self, db_session, verified_strategy, on):
        batch, _ = _batch(db_session, verified_strategy, 3)
        owner = _owner(db_session, verified_strategy)
        lookup = Lookup()

        result = lds.run(db_session, batch, after_id=None, owner_id=owner, spent_this_month_usd="0",
                         price_per_lookup_usd="0.01", lookup=lookup)

        assert lookup.calls == []
        assert result["counts"][lds.NOT_LOOKED_UP_BUDGET] == 3
        assert result["paid_lookups"] == 0

    def test_the_lookup_is_never_invoked_beyond_the_allowance(
            self, db_session, verified_strategy, on):
        batch, leads = _batch(db_session, verified_strategy, 5)
        owner = _owner(db_session, verified_strategy)
        lookup = Lookup({lead.company: _spell(lead.company) for lead in leads})

        # Two cents left, one cent a lookup: exactly two calls, whatever is found.
        result = lds.run(db_session, batch, after_id=None, owner_id=owner,
                         monthly_budget_usd="50.00",
                         spent_this_month_usd="49.98", price_per_lookup_usd="0.01",
                         lookup=lookup)

        assert len(lookup.calls) == 2
        assert result["paid_lookups"] == 2
        assert result["counts"][lds.FOUND_PAID] == 2
        assert result["counts"][lds.NOT_LOOKED_UP_BUDGET] == 3
        assert sum(result["counts"].values()) == 5

    def test_a_lookup_that_finds_nothing_still_spends_allowance(
            self, db_session, verified_strategy, on):
        """The provider bills a resolving domain only; the plan counts every
        call, so the real spend can only be at or below the plan."""
        batch, _ = _batch(db_session, verified_strategy, 4)
        owner = _owner(db_session, verified_strategy)
        lookup = Lookup()

        result = lds.run(db_session, batch, after_id=None, owner_id=owner,
                         monthly_budget_usd="0.03",
                         spent_this_month_usd="0", price_per_lookup_usd="0.01",
                         lookup=lookup)

        assert len(lookup.calls) == 3
        assert result["counts"][lds.NO_CANDIDATE] == 3
        assert result["counts"][lds.NOT_LOOKED_UP_BUDGET] == 1

    def test_a_free_find_spends_nothing(self, db_session, verified_strategy, on):
        batch, leads = _batch(db_session, verified_strategy, 3)
        for lead in leads:
            lead.email = f"office@{_spell(lead.company)[0]}"
        db_session.commit()
        owner = _owner(db_session, verified_strategy)
        lookup = Lookup()

        result = lds.run(db_session, batch, after_id=None, owner_id=owner,
                         monthly_budget_usd="50",
                         spent_this_month_usd="0", price_per_lookup_usd="0.01",
                         lookup=lookup)

        assert lookup.calls == []
        assert result["counts"][lds.FOUND_FREE] == 3
        assert result["paid_lookups"] == 0

    def test_already_had_is_counted_for_the_batch(self, db_session, verified_strategy, on):
        batch, leads = _batch(db_session, verified_strategy, 3)
        leads[0].enrichment_json = {"company_domain": "northside.example.com"}
        db_session.commit()
        result = lds.run(db_session, batch, after_id=None,
                         owner_id=_owner(db_session, verified_strategy),
                         spent_this_month_usd="0", price_per_lookup_usd="0.01")
        assert result["counts"][lds.ALREADY_HAD] == 1
        assert result["counts"][lds.NO_CANDIDATE] == 2

    def test_one_lead_is_settled_completely_before_the_next(
            self, db_session, verified_strategy, on):
        """M-92: the caller persists lead N before lead N+1 is paid for."""
        batch, leads = _batch(db_session, verified_strategy, 3)
        owner = _owner(db_session, verified_strategy)
        events: list[tuple[str, str]] = []
        lookup = Lookup()
        original = lookup.__call__

        def counted(company):
            events.append(("lookup", company))
            return original(company)

        result = lds.run(db_session, batch, after_id=None, owner_id=owner,
                         monthly_budget_usd="50",
                         spent_this_month_usd="0", price_per_lookup_usd="0.01",
                         lookup=counted,
                         on_settled=lambda lead, outcome: events.append(
                             ("settled", lead.company)))

        ordered = [lead.company for lead in sorted(leads, key=lambda x: (x.created_at, x.id))]
        assert [kind for kind, _ in events] == ["lookup", "settled"] * 3
        assert [c for kind, c in events if kind == "settled"] == ordered
        assert len(result["leads"]) == 3

    def test_a_failing_provider_is_not_asked_again_in_the_same_run(
            self, db_session, verified_strategy, on):
        """M-90: a paused provider is not hammered through the allowance."""
        batch, leads = _batch(db_session, verified_strategy, 4)
        owner = _owner(db_session, verified_strategy)
        first = min(leads, key=lambda x: (x.created_at, x.id))
        lookup = Lookup(fail_on=first.company)

        result = lds.run(db_session, batch, after_id=None, owner_id=owner,
                         monthly_budget_usd="50",
                         spent_this_month_usd="0", price_per_lookup_usd="0.01",
                         lookup=lookup)

        assert len(lookup.calls) == 1
        assert result["counts"][lds.LOOKUP_ERROR] == 1
        assert result["counts"][lds.NOT_LOOKED_UP_PAUSED] == 3

    def test_the_chunk_bounds_one_run_and_says_what_it_left(
            self, db_session, verified_strategy, on):
        batch, _ = _batch(db_session, verified_strategy, 5)
        result = lds.run(db_session, batch, after_id=None,
                         owner_id=_owner(db_session, verified_strategy),
                         spent_this_month_usd="0", price_per_lookup_usd="0.01", limit=2)
        assert len(result["leads"]) == 2
        assert result["more"] is True

    def test_a_refused_budget_stops_the_run_before_any_lookup(
            self, db_session, verified_strategy, on):
        batch, _ = _batch(db_session, verified_strategy, 2)
        lookup = Lookup()
        with pytest.raises(lds.BudgetRefused):
            lds.run(db_session, batch, after_id=None,
                    owner_id=_owner(db_session, verified_strategy),
                    monthly_budget_usd="50.01", spent_this_month_usd="0",
                    price_per_lookup_usd="0.01", lookup=lookup)
        assert lookup.calls == []


# --------------------------------------------------------------------------
# 6b. Review fix 6: progress is the CALLER'S explicit cursor
# --------------------------------------------------------------------------


class TestCursor:
    """`run` writes nothing, so before this fix two runs returned the same
    oldest 100 leads for ever and lead 101 was never reached (M-92)."""

    KW = dict(spent_this_month_usd="0", price_per_lookup_usd="0.01")

    def test_a_run_without_a_stated_cursor_is_refused(self, db_session, verified_strategy, on):
        batch, _ = _batch(db_session, verified_strategy, 2)
        with pytest.raises(TypeError):
            lds.run(db_session, batch, owner_id=_owner(db_session, verified_strategy),
                    **self.KW)

    def test_the_cursor_reaches_lead_101_and_every_lead_exactly_once(
            self, db_session, verified_strategy, on):
        batch, leads = _batch(db_session, verified_strategy, 205)
        owner = _owner(db_session, verified_strategy)
        assert lds.CHUNK == 100
        seen: list = []
        cursor, runs = None, 0
        while True:
            result = lds.run(db_session, batch, owner_id=owner, after_id=cursor, **self.KW)
            runs += 1
            page = [record["lead_id"] for record in result["leads"]]
            assert page, "a run that reports more must hand some back"
            seen.extend(page)
            assert result["next_after_id"] == page[-1]
            cursor = result["next_after_id"]
            if not result["more"]:
                break
            assert runs < 10
        assert runs == 3
        assert len(seen) == 205 == len(set(seen))
        assert set(seen) == {lead.id for lead in leads}
        ordered = [lead.id for lead in sorted(leads, key=lambda x: (x.created_at, x.id))]
        assert sorted(seen[100:], key=str) == sorted(ordered[100:], key=str)   # lead 101+
        # Past the end: nothing, the cursor stays put, and it says so.
        done = lds.run(db_session, batch, owner_id=owner, after_id=cursor, **self.KW)
        assert (done["leads"], done["more"], done["next_after_id"]) == ([], False, cursor)

    def test_the_paid_allowance_moves_on_with_the_cursor(self, db_session, verified_strategy,
                                                        on):
        """Each run pays for leads it has not looked at before, not the same
        first few again."""
        batch, _ = _batch(db_session, verified_strategy, 6)
        owner = _owner(db_session, verified_strategy)
        lookup = Lookup()
        kw = dict(owner_id=owner, monthly_budget_usd="50", spent_this_month_usd="0",
                  price_per_lookup_usd="0.01", lookup=lookup, limit=3)
        first = lds.run(db_session, batch, after_id=None, **kw)
        second = lds.run(db_session, batch, after_id=first["next_after_id"], **kw)
        assert len(lookup.calls) == 6 == len(set(lookup.calls))
        assert second["more"] is False

    def test_a_cursor_that_is_not_a_lead_of_this_batch_is_refused(
            self, db_session, verified_strategy, other_tenant, on):
        import uuid

        batch, _ = _batch(db_session, verified_strategy, 2)
        owner = _owner(db_session, verified_strategy)
        _, _, _, other_leads = other_tenant
        for bad in (uuid.uuid4(), other_leads[0].id):           # unknown; another account's
            with pytest.raises(lds.CursorNotFound):
                lds.run(db_session, batch, owner_id=owner, after_id=bad, **self.KW)

    def test_a_cursor_lead_that_was_since_dropped_or_given_a_domain_still_works(
            self, db_session, verified_strategy, on):
        batch, leads = _batch(db_session, verified_strategy, 4)
        owner = _owner(db_session, verified_strategy)
        first = lds.run(db_session, batch, owner_id=owner, after_id=None, limit=2, **self.KW)
        cursor = first["next_after_id"]
        ordered = sorted(leads, key=lambda x: (x.created_at, x.id))
        ordered[1].status = LeadStatus.DROPPED
        ordered[0].enrichment_json = {"company_domain": "northside.example.com"}
        db_session.commit()
        rest = lds.run(db_session, batch, owner_id=owner, after_id=cursor, **self.KW)
        assert [r["lead_id"] for r in rest["leads"]] == [ordered[2].id, ordered[3].id]

    def test_already_settled_ids_are_left_out(self, db_session, verified_strategy, on):
        batch, leads = _batch(db_session, verified_strategy, 4)
        owner = _owner(db_session, verified_strategy)
        done = {leads[0].id, leads[2].id}
        result = lds.run(db_session, batch, owner_id=owner, after_id=None,
                         already_settled=done, **self.KW)
        assert {r["lead_id"] for r in result["leads"]} == {leads[1].id, leads[3].id}
        with pytest.raises(ValueError):
            lds.run(db_session, batch, owner_id=owner, after_id=None,
                    already_settled=set(range(lds.MAX_ALREADY_SETTLED + 1)), **self.KW)

    def test_a_lead_carrying_an_answered_lookup_mark_is_not_returned_again(
            self, db_session, verified_strategy, on):
        """The mark `domain_lookup.resolve_domains` already writes is the one
        durable record there is. "error" is not an answer and comes back."""
        batch, leads = _batch(db_session, verified_strategy, 5)
        owner = _owner(db_session, verified_strategy)
        for lead, result in zip(leads, ("not_found", "rejected", "geography_mismatch",
                                        "error", None)):
            if result:
                lead.enrichment_json = {"raw": {"state": "tx"},
                                        "domain_lookup": {"result": result}}
        db_session.commit()
        ids = lds.batch_lead_ids_needing_domain(db_session, batch.id, owner_id=owner)
        assert set(ids) == {leads[3].id, leads[4].id}
        everything = lds.batch_lead_ids_needing_domain(db_session, batch.id, owner_id=owner,
                                                       include_answered=True)
        assert len(everything) == 5
        result = lds.run(db_session, batch, owner_id=owner, after_id=None, **self.KW)
        assert {r["lead_id"] for r in result["leads"]} == {leads[3].id, leads[4].id}


# --------------------------------------------------------------------------
# 7. It writes nothing
# --------------------------------------------------------------------------


class TestNoWrites:
    def test_a_run_changes_no_row(self, db_session, verified_strategy, on, monkeypatch):
        batch, leads = _batch(db_session, verified_strategy, 3)
        leads[0].email = f"office@{_spell(leads[0].company)[0]}"
        db_session.commit()
        owner = _owner(db_session, verified_strategy)
        before = {lead.id: (lead.status, dict(lead.enrichment_json), lead.email, lead.title,
                            lead.full_name) for lead in leads}
        writes: list[str] = []
        for name in ("commit", "add", "delete"):
            monkeypatch.setattr(db_session, name,
                                lambda *a, _n=name, **k: writes.append(_n))
        # Autoflush calls flush() on a clean session, so the statements
        # themselves are what is watched: nothing but SELECT may be sent.
        from sqlalchemy import event

        @event.listens_for(db_session.get_bind(), "before_cursor_execute")
        def _watch(conn, cursor, statement, *_):
            if not statement.lstrip().upper().startswith("SELECT"):
                writes.append(statement.split()[0])
        lookup = Lookup({lead.company: _spell(lead.company) for lead in leads})

        result = lds.run(db_session, batch, after_id=None, owner_id=owner,
                         monthly_budget_usd="50",
                         spent_this_month_usd="0", price_per_lookup_usd="0.01",
                         lookup=lookup)

        assert result["counts"][lds.FOUND_FREE] == 1
        assert result["counts"][lds.FOUND_PAID] == 2
        assert writes == []
        assert not db_session.dirty and not db_session.new and not db_session.deleted
        for lead in leads:
            assert before[lead.id] == (lead.status, dict(lead.enrichment_json), lead.email,
                                       lead.title, lead.full_name)

    def test_the_module_calls_no_session_write(self):
        tree = ast.parse(MODULE.read_text(encoding="utf-8"))
        written = [node.func.attr for node in ast.walk(tree)
                   if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                   and node.func.attr in {"commit", "flush", "add", "add_all", "delete",
                                          "merge", "bulk_save_objects"}]
        assert written == []


# --------------------------------------------------------------------------
# 8. No network, no provider, no model
# --------------------------------------------------------------------------


class TestNoNetwork:
    FORBIDDEN = ("requests", "httpx", "aiohttp", "urllib.request", "urllib3", "socket",
                 "http.client", "smtplib", "anthropic", "app.integrations.hunter",
                 "app.integrations.apollo", "app.integrations.plumbing",
                 "app.services.safe_fetch", "app.services.anthropic_client")

    def _imports(self) -> set[str]:
        names: set[str] = set()
        for node in ast.walk(ast.parse(MODULE.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                names.add(base)
                names.update(f"{base}.{alias.name}" for alias in node.names)
        return names

    def test_the_module_imports_nothing_that_can_reach_a_network(self):
        imported = self._imports()
        hits = sorted(name for name in imported
                      if any(name == bad or name.startswith(bad + ".")
                             for bad in self.FORBIDDEN))
        assert hits == []
        # The scan is real: the module does import the rules it must call.
        assert "app.services.domain_lookup" in imported

    def test_nothing_calls_it_yet(self):
        root = MODULE.resolve().parents[1]
        users = [str(p.relative_to(root)) for p in root.rglob("*.py")
                 if "lead_domain_search" in p.read_text(encoding="utf-8")
                 and p.name != "lead_domain_search.py"]
        assert users == []

    def test_the_free_mail_list_covers_the_accounts_own_consumer_list(self):
        from app.services import guardrails

        assert guardrails.CONSUMER_DOMAINS <= lds.FREE_MAIL_DOMAINS
