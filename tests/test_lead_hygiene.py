"""Who gets no cold first email: a lead with no company, a shared inbox, an
address that is only the company's name (app/services/lead_hygiene.py,
docs/features/lead-hygiene.md)."""

from __future__ import annotations

from datetime import timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import (
    autopilot,
    lead_hygiene,
    send_queue_state,
    standing_enrollment,
    system_settings,
    why_reasons,
)
from app.services import sequence_engine as engine
from app.workers import outreach_tasks as tasks
from tests.conftest import NOW, auth_headers
from tests.test_send_country import _locations


def _problem(email, company="Example Plumbing LLC", name="Pat Example", source="dataset"):
    return lead_hygiene.problem(m.Lead(email=email, company=company, full_name=name,
                                       source=source))


class TestTheRule:
    @pytest.mark.parametrize("company", [None, "", "   "])
    def test_no_company(self, company):
        assert _problem("pat@example.com", company) == "no_company"

    @pytest.mark.parametrize("local", [
        "press", "media", "info", "sales", "Info", "info1", "hello", "office", "pr",
        "customer-service", "sales-team", "press+x", "newsroom", "editorial", "mediarelations",
        "press.office"])
    def test_a_shared_inbox(self, local):
        assert _problem(f"{local}@example.com") == "role_inbox"

    @pytest.mark.parametrize("email,company,name", [
        ("hajoca.corporation@hajoca.com", "Hajoca Corporation", "Hajoca Corporation"),
        ("hajoca.corporation@hajoca.com", "Hajoca", None),
        ("hajocacorporation@hajoca.com", "Hajoca Corporation", "Pat Example"),
        ("hajoca-inc@hajoca.com", "Hajoca, Inc.", None),
        ("smithplumbing@gmail.com", "Smith Plumbing LLC", "John Smith"),
        ("smith.plumbing@smithplumbing.com", "Smith Plumbing", "John Smith"),
        ("smithandsons@example.com", "Smith & Sons, Inc.", "John Smith"),
    ])
    def test_the_companys_own_name(self, email, company, name):
        assert _problem(email, company, name) == "company_address"

    @pytest.mark.parametrize("email,company,name", [
        ("smith@smithplumbing.com", "Smith Plumbing LLC", "John Smith"),
        ("john.smith@smithplumbing.com", "Smith Plumbing LLC", "John Smith"),
        ("john.smith@example.com", "John Smith LLC", "John A Smith"),      # named after them
        ("smithjohn@example.com", "John Smith", "John Smith"),
        ("mccarthy@example.com", "Mc Carthy Inc", "Ann McCarthy"),
        ("smith@example.com", "Smith LLC", None),                          # one word of a name
        ("hajoca@hajoca.com", "Hajoca", None),
        ("marco@example.com", "Mar Co", None),                             # not "Mar" + "Co"
        ("pressley@example.com", "Example Plumbing", None),
        ("plumbing@example.com", "Smith Plumbing", None),
        ("john.smithplumbing@example.com", "Smith Plumbing", None),
    ])
    def test_a_persons_address_passes(self, email, company, name):
        assert _problem(email, company, name) is None

    def test_customers_and_picked_contacts_are_not_judged(self):
        assert _problem("info@example.com", None, source="customer_import") is None
        assert _problem("info@example.com", None, source="email_network") is None


class TestEnrolment:
    def _break(self, db, leads):
        leads[0].company = " "
        leads[1].email = "press@co1.com"
        db.commit()

    def test_it_skips_counts_and_takes_a_corrected_lead_later(
            self, db_session, fake_claude, email_sequence, verified_leads):
        self._break(db_session, verified_leads)
        skipped = {}
        assert engine.enroll_leads(db_session, email_sequence, now=NOW, skipped=skipped) == 1
        assert skipped == {"no_company": 1, "role_inbox": 1}
        assert {lead.status for lead in verified_leads} == {m.LeadStatus.VERIFIED}
        assert db_session.query(m.SuppressionEntry).count() == 0
        verified_leads[0].company = "Co 0"
        verified_leads[1].email = "pat@co1.com"
        db_session.commit()
        assert engine.enroll_leads(db_session, email_sequence, now=NOW) == 2

    def test_the_setting_switches_it_off(self, db_session, fake_claude, email_sequence,
                                         verified_leads):
        assert system_settings.get(db_session, "lead_hygiene_enabled") is True
        self._break(db_session, verified_leads)
        system_settings.set(db_session, "lead_hygiene_enabled", False)
        assert engine.enroll_leads(db_session, email_sequence, now=NOW) == 3

    def test_a_sequence_that_opens_elsewhere_is_not_judged(
            self, db_session, fake_claude, email_sequence, verified_leads):
        self._break(db_session, verified_leads)
        for lead in verified_leads:
            lead.linkedin_url = "https://www.linkedin.com/in/example"
        min(email_sequence.steps, key=lambda s: s.step_no).channel = m.ChannelType.LINKEDIN
        db_session.commit()
        assert engine.enroll_leads(db_session, email_sequence, now=NOW) == 3

    def test_the_route_says_how_many(self, client, db_session, fake_claude, email_sequence,
                                     verified_leads, gmail_account, test_user):
        from app.services import launch_consent

        self._break(db_session, verified_leads)
        r = client.post(f"/sequences/{email_sequence.id}/enroll", headers=auth_headers(test_user),
                        json={"lawful_basis_confirmed": True,
                              "lawful_basis_text_version": launch_consent.VERSION})
        assert r.status_code == 202, r.text
        assert r.json()["enrolled"] == 1
        assert r.json()["skipped"] == {"no_company": 1, "role_inbox": 1}

    def test_they_hold_no_place_in_a_standing_or_autopilot_segment(
            self, db_session, verified_leads, verified_strategy, email_sequence):
        """A lead enrolment skips must not count as waiting, or it takes a capped
        place on every run and holds off each new lead search."""
        self._break(db_session, verified_leads)
        waiting = standing_enrollment.unenrolled_verified_leads(db_session, verified_strategy)
        assert [lead.id for lead in waiting] == [verified_leads[2].id]
        everyone = standing_enrollment._candidates(db_session, verified_strategy)
        assert [c.id for c in standing_enrollment._reachable(
            db_session, verified_strategy, email_sequence, everyone)] == [verified_leads[2].id]
        no_email = lead_hygiene.unfit_ids(db_session, verified_leads)
        verified_leads[0].linkedin_url = "https://www.linkedin.com/in/example"
        groups = autopilot.assign(db_session, verified_leads, ["email", "linkedin"], no_email)
        assert groups == {"email": [verified_leads[2].id], "linkedin": [verified_leads[0].id]}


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

    @pytest.mark.parametrize("change,code", [
        ({"company": None}, "lead_no_company"),
        ({"email": "press@co0.com"}, "lead_shared_inbox"),
        ({"company": "Hajoca Corporation", "email": "hajoca.corporation@hajoca.com"},
         "lead_company_address")])
    def test_a_queued_first_email_waits_and_a_corrected_lead_goes_out(
            self, db_session, message, verified_leads, fake_channel, change, code):
        lead = verified_leads[0]
        for field, value in change.items():
            setattr(lead, field, value)
        db_session.commit()
        assert self._go(db_session, message, fake_channel) == "held_unfit_lead"
        assert fake_channel.sent == [] and message.status is m.MessageStatus.SCHEDULED
        assert message.scheduled_at.replace(tzinfo=timezone.utc) == NOW + timedelta(days=1)
        assert why_reasons.message_reason(message.error, "scheduled") == code
        assert code in send_queue_state.HELD_REASONS and "@" not in message.error
        assert db_session.execute(select(m.ComplianceAuditLog.decision).where(
            m.ComplianceAuditLog.message_id == message.id)).scalars().all() == ["held_unfit_lead"]
        assert lead.status is m.LeadStatus.VERIFIED
        assert db_session.query(m.SuppressionEntry).count() == 0
        lead.company, lead.email = "Co 0", "lead0@co0.com"
        db_session.commit()
        assert self._go(db_session, message, fake_channel, NOW + timedelta(days=1)) == "sent"
        assert message.error is None

    @pytest.mark.parametrize("values", [{"step_no": 2}, {"origin": "reply_copilot"},
                                        {"origin": "reengagement"}])
    def test_replies_and_later_steps_are_not_judged(self, db_session, message, verified_leads,
                                                    verified_strategy, values):
        verified_leads[0].company = None
        for field, value in values.items():
            setattr(message, field, value)
        assert tasks._hold_unfit_lead(db_session, verified_strategy, verified_leads[0], message,
                                      NOW) is None

    def test_text_a_person_approved_is_their_decision(self, db_session, message, verified_leads,
                                                      verified_strategy, monkeypatch):
        verified_leads[0].company = None
        monkeypatch.setattr(tasks, "_approved_text", lambda *_a: "Hello Pat")
        assert tasks._hold_unfit_lead(db_session, verified_strategy, verified_leads[0], message,
                                      NOW) is None

    def test_the_setting_switches_it_off(self, db_session, message, verified_leads, fake_channel):
        verified_leads[0].email = "press@co0.com"
        system_settings.set(db_session, "lead_hygiene_enabled", False)
        assert self._go(db_session, message, fake_channel) == "sent"

    def test_a_check_that_cannot_run_sends_nothing(self, db_session, message, fake_channel,
                                                   monkeypatch):
        def broken(*_a, **_k):
            raise RuntimeError("down")

        monkeypatch.setattr(lead_hygiene, "problem", broken)
        assert self._go(db_session, message, fake_channel) == "deferred_lead_check_unavailable"
        assert fake_channel.sent == []
        assert why_reasons.message_reason(message.error, "scheduled") == "check_unavailable"


class TestForeignAddressesOfAUsStrategy:
    """The existing country rule (GAP-OUT-39), confirmed here and not changed."""

    def _send(self, db, enrolled, lead, channel, email, raw=None):
        lead.email = email
        lead.enrichment_json = {"raw": raw or {}}
        db.commit()
        message = db.execute(select(m.Message).where(
            m.Message.sequence_id == enrolled.id, m.Message.lead_id == lead.id)).scalar_one()
        # Late enough for the sending hours of every country used here.
        return tasks.send_message_impl(db, message.id, channel=channel,
                                       now=NOW + timedelta(hours=4))

    @pytest.mark.parametrize("domain", ["example.co.uk", "example.uk", "example.ca",
                                        "example.co.za", "example.fr"])
    @pytest.mark.parametrize("location", ["United States", "Dallas, TX"])
    def test_it_is_held(self, db_session, enrolled, verified_leads, verified_strategy,
                        fake_channel, domain, location):
        _locations(db_session, verified_strategy, location)
        assert self._send(db_session, enrolled, verified_leads[0], fake_channel,
                          f"pat@{domain}") == "held_other_country"
        assert fake_channel.sent == []

    @pytest.mark.parametrize("locations,email,raw", [
        ([], "pat@example.co.uk", None),                        # no location at all
        (["Houston", "Dallas"], "pat@example.ca", None),        # cities name no country
        (["United States"], "pat@example.io", None),            # sold to everybody
        (["United States"], "pat@example.fr", {"country": "France"})])   # the lead says so
    def test_when_it_does_not_stop_one(self, db_session, enrolled, verified_leads,
                                       verified_strategy, fake_channel, locations, email, raw):
        _locations(db_session, verified_strategy, *locations)
        assert self._send(db_session, enrolled, verified_leads[0], fake_channel, email,
                          raw) == "sent"
