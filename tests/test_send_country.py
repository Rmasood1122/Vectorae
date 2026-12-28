"""An address on another country's suffix is held at send time and flagged at
verification (app/services/domain_lookup.py, docs/features/contact-gap-and-queue.md).
Findings 22, 23 and 24."""

from __future__ import annotations

from datetime import timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import domain_lookup, lead_status, why_reasons
from app.workers import outreach_tasks as tasks
from tests.conftest import NOW


def _countries(*locations):
    return domain_lookup.strategy_countries({"locations": list(locations)})


def _lead(raw=None, **values):
    return m.Lead(company="Example", full_name="Pat Example", title="Owner", source="dataset",
                  enrichment_json={"raw": raw or {}}, **values)


class TestReadingLocations:
    @pytest.mark.parametrize("locations,countries", [
        (["USA"], {"us"}), (["U.S."], {"us"}), (["United States of America"], {"us"}),
        (["Dallas, TX, USA"], {"us"}), (["Dallas, TX 75001"], {"us"}), (["Chicago, IL"], {"us"}),
        (["Los Angeles, CA"], {"us"}), (["New York City"], {"us"}), (["Paris, Texas"], {"us"}),
        (["Atlanta, Georgia"], {"us"}), (["Lebanon, Ohio"], {"us"}),
        (["Montréal, QC"], {"ca"}), (["Toronto, Ontario"], {"ca"}), (["Canada"], {"ca"}),
        (["Hamburg, Germany"], {"de"}), (["Paris, France"], {"fr"}), (["London, UK"], {"gb"}),
        (["England"], {"gb"}), (["Sydney, NSW"], {"au"}), (["Mexico"], {"mx"}),
        (["USA", "Toronto, ON"], {"us", "ca"}),
        # One entry that names more than one (review of release 2A, item 2).
        (["United States / Canada"], {"us", "ca"}), (["US and Canada"], {"us", "ca"}),
        (["USA or UK"], {"us", "gb"}), (["U.S.A. & Mexico"], {"us", "mx"}),
        (["US, Canada"], {"us", "ca"}), (["US/CA"], {"us", "ca"}),
        (["Germany, Austria and Switzerland"], {"de", "at", "ch"}),
        (["Dallas / Fort Worth, TX"], {"us"}), (["Texas and Oklahoma"], {"us"}),
        (["Portland OR 97201"], {"us"}), (["Portland, OR"], {"us"}),
        (["Trinidad and Tobago"], {"tt"}), (["Bosnia & Herzegovina"], {"ba"}),
        (["Newfoundland and Labrador"], {"ca"}),
        # Second review of release 2A, item 4.
        (["DE and MD"], {"us"}), (["LA and MS"], {"us"}), (["ID or MT"], {"us"}),
        (["DE, MD"], {"us"}), (["DE / MD / VA"], {"us"}), (["OR and WA"], {"us"}),
        (["US + Canada"], {"us", "ca"}), (["US-Canada"], {"us", "ca"}),
        (["USA - Canada"], {"us", "ca"}), (["USA – Canada"], {"us", "ca"}),
        (["Winston-Salem, NC"], {"us"}), (["Guinea-Bissau"], {"gw"}),
        (["Remote - US"], {"us"}), (["Georgia - USA"], {"us"}),
        (["Baden-Württemberg, Germany"], {"de"}),
    ])
    def test_the_country_is_read(self, locations, countries):
        assert _countries(*locations) == countries

    @pytest.mark.parametrize("locations", [
        ["Houston"], ["Dallas", "Fort Worth"], ["Rio de Janeiro"], ["Jersey City"], ["Europe"],
        ["North America"], ["Latin America"], ["Houston and Dallas"],
        ["Mars"], [""], [None], []])
    def test_cities_alone_declare_no_country(self, locations):
        """The founder's rule (M-57): undeclared means allowed."""
        assert _countries(*locations) == set()
        assert domain_lookup.geography_allows(_lead(), "example.fr", _countries(*locations))[0]

    def test_a_code_that_is_two_things_allows_both_until_the_list_settles_it(self):
        assert _countries("Hamburg, DE") == {"de", "us"}
        assert _countries("Hamburg, DE", "Munich, Germany") == {"de"}
        assert _countries("Wilmington, DE", "Texas") == {"us"}
        assert _countries("Georgia") == {"ge", "us"}


class TestReadingALead:
    @pytest.mark.parametrize("raw,country", [
        ({"state": "Texas"}, "us"), ({"state": "TX"}, "us"), ({"country": "U.S."}, "us"),
        ({"country": "France"}, "fr"), ({"country": "United Kingdom"}, "gb"),
        ({"state": "Québec"}, "ca"), ({"country": "Canada", "state": "ON"}, "ca"),
        ({"state": "zz"}, None), ({"country": "Nowhere"}, None), ({}, None)])
    def test_full_names_are_read_too(self, raw, country):
        assert domain_lookup.lead_country(_lead(raw)) == country

    @pytest.mark.parametrize("domain", ["example.io", "example.ai", "example.co", "example.me",
                                        "example.com", "example.plumbing"])
    def test_generic_suffixes_belong_to_nobody(self, domain):
        assert domain_lookup.other_country(_lead({"state": "TX"}, email=f"a@{domain}"),
                                           {"us"}) is None

    def test_eu_is_not_foreign_inside_the_eu(self):
        lead = _lead({"country": "France"}, email="a@example.eu")
        assert domain_lookup.other_country(lead, None) is None
        lead = _lead({"country": "US"}, email="a@example.eu")
        assert domain_lookup.other_country(lead, None) is not None


class TestAtVerification:
    @pytest.mark.parametrize("values", [
        {"email": "pat@example.co.uk"},
        {"email": "pat@example.com", "company_domain": "example.co.uk"}])
    def test_another_countrys_address_is_flagged_with_its_reason(self, values):
        lead = _lead({"state": "Texas"}, email=values["email"])
        lead.enrichment_json["company_domain"] = values.get("company_domain")
        verdict = m.LeadStatus.VERIFIED
        gated = lead_status.gate_automatic_verification(verdict, lead)
        assert gated is m.LeadStatus.FLAGGED
        held = lead_status.with_hold(lead.enrichment_json, verdict, gated, lead)
        assert held["status_hold"] == "other_country"

    def test_the_strategys_locations_count_for_a_lead_without_a_country(
            self, db_session, verified_strategy):
        lead = _lead(email="pat@example.fr", strategy_id=verified_strategy.id, external_id="1")
        db_session.add(lead)
        db_session.commit()
        verdict = m.LeadStatus.VERIFIED
        assert lead_status.gate_automatic_verification(verdict, lead) is verdict
        _locations(db_session, verified_strategy, "Dallas, TX")
        assert lead_status.gate_automatic_verification(verdict, lead) is m.LeadStatus.FLAGGED

    def test_an_ordinary_lead_is_unchanged(self):
        lead = _lead({"state": "TX"}, email="pat@example.com")
        verdict = m.LeadStatus.VERIFIED
        assert lead_status.gate_automatic_verification(verdict, lead) is verdict
        assert "status_hold" not in lead_status.with_hold(lead.enrichment_json, verdict, verdict,
                                                          lead)


def _locations(db, strategy, *locations):
    strategy.pattern_inputs_json = {**(strategy.pattern_inputs_json or {}),
                                    "icp_override": {"locations": list(locations)}}
    db.commit()


class TestAtSendTime:
    @pytest.fixture()
    def message(self, db_session, enrolled, verified_leads):
        return db_session.execute(select(m.Message).where(
            m.Message.sequence_id == enrolled.id,
            m.Message.lead_id == verified_leads[0].id)).scalar_one()

    def _go(self, db, message, channel, now=NOW):
        result = tasks.send_message_impl(db, message.id, channel=channel, now=now)
        db.refresh(message)
        return result

    def _address(self, db, lead, email, raw=None):
        lead.email = email
        lead.enrichment_json = {**lead.enrichment_json, "company_domain": None, "raw": raw or {}}
        db.commit()

    def test_it_is_held_not_sent_and_not_dropped(self, db_session, message, verified_leads,
                                                 fake_channel):
        self._address(db_session, verified_leads[0], "lead0@example.co.uk", {"state": "Texas"})
        assert self._go(db_session, message, fake_channel) == "held_other_country"
        assert fake_channel.sent == [] and message.status is m.MessageStatus.SCHEDULED
        assert message.scheduled_at.replace(tzinfo=timezone.utc) == NOW + timedelta(days=1)
        assert why_reasons.message_reason(message.error, "scheduled") == "other_country"
        assert "example.co.uk" in message.error and "lead0@" not in message.error
        decisions = db_session.execute(select(m.ComplianceAuditLog.decision).where(
            m.ComplianceAuditLog.message_id == message.id)).scalars().all()
        assert decisions == ["held_other_country"]

    def test_only_the_address_that_is_written_to_counts(
            self, db_session, message, verified_leads, fake_channel):
        """Review of release 2A, item 3: a US person with a .com address was held
        because the company site on file is a foreign one."""
        lead = verified_leads[0]
        self._address(db_session, lead, "lead0@example.com", {"state": "Texas"})
        lead.enrichment_json = {**lead.enrichment_json, "company_domain": "example.co.uk"}
        db_session.commit()
        morning = NOW + timedelta(hours=6)         # the sending hours in Texas
        assert self._go(db_session, message, fake_channel, now=morning) == "sent"

    def test_adding_the_country_to_the_strategy_releases_it(
            self, db_session, message, verified_leads, verified_strategy, fake_channel):
        """The way out the message names must work (M-76), also for a lead whose
        batch was sourced for the old locations."""
        batch = m.LeadBatch(strategy_id=verified_strategy.id, requested_leads=1,
                            icp_criteria_json={"locations": ["Dallas, TX"]})
        db_session.add(batch)
        db_session.flush()
        verified_leads[0].batch_id = batch.id
        self._address(db_session, verified_leads[0], "lead0@example.fr")
        assert self._go(db_session, message, fake_channel) == "held_other_country"
        assert "Add that country to the strategy's locations" in message.error
        _locations(db_session, verified_strategy, "Dallas, TX", "Paris, France")
        assert self._go(db_session, message, fake_channel, now=NOW + timedelta(days=1)) == "sent"
        assert message.error is None

    def test_a_strategy_with_cities_only_sends(self, db_session, message, verified_leads,
                                               verified_strategy, fake_channel):
        _locations(db_session, verified_strategy, "Houston", "Fort Worth")
        self._address(db_session, verified_leads[0], "lead0@example.fr")
        assert self._go(db_session, message, fake_channel) == "sent"

    def test_a_held_one_takes_no_slot_from_the_others(self, db_session, enrolled, message,
                                                      verified_leads, fake_channel, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "send_stagger_seconds", 3600)
        self._address(db_session, verified_leads[0], "lead0@example.co.uk", {"state": "TX"})
        assert self._go(db_session, message, fake_channel) == "held_other_country"
        message.scheduled_at = NOW - timedelta(days=1)
        db_session.commit()
        out = []
        tasks.dispatch_due_messages_impl(db_session, now=NOW.replace(minute=4),
                                         enqueue=lambda mid, _wait: out.append(mid))
        assert out and str(message.id) not in out

    def test_a_check_that_cannot_run_sends_nothing(self, db_session, message, fake_channel,
                                                   monkeypatch):
        def broken(*_a, **_k):
            raise RuntimeError("lookup down")

        monkeypatch.setattr(domain_lookup, "other_country", broken)
        assert self._go(db_session, message, fake_channel) == "deferred_country_check_unavailable"
        assert fake_channel.sent == []
