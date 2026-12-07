"""A lead with a phone and no email is kept for calling, and only for calling
(docs/features/call-only-leads.md).

Offline, SQLite, no network, no clock compared (R-G6). Names, numbers and
addresses are made up (R-S5).

What is asserted:

  1. the find-emails stage keeps such a lead instead of dropping it, on the
     legacy path and on the waterfall path;
  2. a lead with neither a phone nor an email is still dropped;
  3. a suppressed or excluded phone is still dropped, and for good;
  4. a provider FAULT is still a recoverable drop, not a call-only lead;
  5. a kept lead can never be enrolled, never gets a message, and cannot be
     moved to `verified` by any of the four routes that write that status;
  6. the call sheet selects it, for its own account only;
  7. lead recovery leaves it alone and a second run asks no provider about it.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.db import models as m
from app.db.models import LeadStatus
from app.services import business_dataset as bd
from app.services import (
    call_sheet,
    lead_approval,
    lead_recovery,
    lead_scoring,
    lead_status,
    system_settings,
)
from app.services import sequence_engine as engine
from app.workers import lead_tasks

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
PHONE = "512-555-0101"


class Finder:
    """Records every provider call. Finds nothing unless told to."""

    def __init__(self, domains=None, emails=None, fail_domain=False):
        self.domains = domains or {}
        self.emails = emails or {}
        self.fail_domain = fail_domain
        self.calls: list[tuple[str, str]] = []

    def find_domain(self, company):
        self.calls.append(("domain", company))
        if self.fail_domain:
            raise RuntimeError("provider down")
        return self.domains.get(company, (None, None))

    def find_email(self, full_name, domain):
        self.calls.append(("email", domain))
        return self.emails.get((full_name, domain))

    def verify(self, email):
        raise AssertionError("no address is found in these tests")


@pytest.fixture(params=[False, True], ids=["legacy", "waterfall"])
def path(request, db_session):
    system_settings.set(db_session, "waterfall_enrichment_enabled", request.param)
    return request.param


@pytest.fixture()
def strategy(verified_strategy):
    return verified_strategy


@pytest.fixture()
def batch(db_session, strategy):
    row = m.LeadBatch(strategy_id=strategy.id, source_provider=bd.SOURCE,
                      requested_leads=5, stage=m.BatchStage.ENRICHING,
                      verifier_provider="fakeverifier")
    db_session.add(row)
    db_session.commit()
    return row


def _lead(db, strategy, batch=None, *, phone=PHONE, email=None, key="A",
          status=LeadStatus.ENRICHED, company="Northside Cooling LLC",
          enrichment=None, score=None):
    lead = m.Lead(strategy_id=strategy.id, batch_id=batch.id if batch else None,
                  source=bd.SOURCE, external_id=f"CO-{key}", full_name="Dana Rivers",
                  company=company, phone=phone, email=email, status=status,
                  ai_booking_likelihood=score, created_at=T0,
                  enrichment_json=enrichment if enrichment is not None
                  else {"raw": {"state": "tx", "city": "Austin", "country": "US"}})
    db.add(lead)
    db.commit()
    return lead


TRADE = "Air conditioning contractor"


def _call_only(db, strategy, batch=None, *, industry=TRADE, **kwargs):
    """A lead already in the kept state, as the stage leaves it. With the
    default `industry` its record matches the strategy's (set here), so its
    call score is 86: industry 40, phone 25, place 15, no title 6."""
    if not strategy.pattern_inputs_json:
        strategy.pattern_inputs_json = {"icp": {"industries": [TRADE]}, "tactics": {}}
    kwargs.setdefault("status", LeadStatus.FLAGGED)
    kwargs.setdefault("enrichment", {
        "raw": {"state": "tx", "city": "Austin", "country": "US"},
        **({"enrichment": {"organization": {"industry": industry}}} if industry else {}),
        lead_status.STATUS_HOLD: lead_status.CALL_ONLY,
        "call_only_reason": "no_email_found"})
    return _lead(db, strategy, batch, **kwargs)


def _find(db, batch, finder=None):
    finder = finder or Finder()
    return lead_tasks.find_missing_emails_impl(db, batch.id, finder), finder


def _other_account(db):
    user = m.User(email="second@example.com", email_verified=True)
    db.add(user)
    db.flush()
    product = m.Product(user=user, name="Second Product", description="Something else",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    other = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db.add(other)
    db.commit()
    return user, other


def _sequence(db, strategy, channel=m.ChannelType.EMAIL):
    sequence = m.Sequence(strategy_id=strategy.id, channel=channel, name="Outreach",
                          status=m.SequenceStatus.ACTIVE)
    db.add(sequence)
    db.flush()
    db.add(m.SequenceStep(sequence_id=sequence.id, step_no=1, template="brief",
                          variant="A", delay_days=0))
    db.commit()
    return sequence


# -- 1. kept, not dropped ------------------------------------------------------

class TestKeptNotDropped:
    def test_a_phone_and_no_email_is_kept_for_calling(self, db_session, strategy, batch,
                                                      path):
        lead = _lead(db_session, strategy, batch)

        counts, _ = _find(db_session, batch)

        db_session.refresh(lead)
        assert lead.status is LeadStatus.FLAGGED
        assert lead.email is None
        data = lead.enrichment_json
        assert data[lead_status.STATUS_HOLD] == lead_status.CALL_ONLY
        # The waterfall path has always reported every miss as no_email_found.
        assert data["call_only_reason"] == ("no_email_found" if path else "no_domain")
        assert "dropped_reason" not in data
        assert lead_status.is_call_only(lead)
        assert counts["call_only"] == 1
        assert counts["dropped"] == 0

    def test_a_search_that_found_no_address_keeps_it_too(self, db_session, strategy,
                                                         batch, path):
        lead = _lead(db_session, strategy, batch)
        finder = Finder(domains={lead.company: ("northsidecooling.example.com",
                                                "Northside Cooling LLC")})

        _find(db_session, batch, finder)

        db_session.refresh(lead)
        assert lead.status is LeadStatus.FLAGGED
        assert lead_status.is_call_only(lead)
        assert lead.enrichment_json["call_only_reason"] in ("no_email_found",
                                                            "domain_rejected")

    def test_a_lead_that_gets_an_email_is_not_call_only(self, db_session, strategy, batch):
        """Both a phone and an email: the ordinary chain, so it can be emailed
        and called."""
        system_settings.set(db_session, "waterfall_enrichment_enabled", False)
        lead = _lead(db_session, strategy, batch, email="dana@example.com")

        counts, _ = _find(db_session, batch)

        db_session.refresh(lead)
        assert lead.status is LeadStatus.EMAIL_FOUND
        assert not lead_status.is_call_only(lead)
        assert counts.get("call_only", 0) == 0


# -- 2. nothing to reach it by -------------------------------------------------

@pytest.mark.parametrize("phone", [None, "", "   "])
def test_neither_a_phone_nor_an_email_is_still_dropped(db_session, strategy, batch, path,
                                                       phone):
    lead = _lead(db_session, strategy, batch, phone=phone)

    counts, _ = _find(db_session, batch)

    db_session.refresh(lead)
    assert lead.status is LeadStatus.DROPPED
    assert lead.enrichment_json["dropped_reason"] in ("no_domain", "no_email_found")
    assert lead_status.STATUS_HOLD not in lead.enrichment_json
    assert counts.get("call_only", 0) == 0
    assert counts["dropped"] == 1


# -- 3. a decision about the person still wins ---------------------------------

class TestSuppressionStillDrops:
    @pytest.mark.parametrize("stored", ["+15125550101", "+5125550101"])
    def test_a_suppressed_phone_is_dropped_for_good(self, db_session, strategy, batch,
                                                    path, stored):
        db_session.add(m.SuppressionEntry(phone=stored, reason="do_not_call_request"))
        db_session.commit()
        lead = _lead(db_session, strategy, batch)

        counts, _ = _find(db_session, batch)

        db_session.refresh(lead)
        assert lead.status is LeadStatus.DROPPED
        reason = lead.enrichment_json["dropped_reason"]
        assert reason == "suppressed"
        assert lead_recovery.classify(reason) == "terminal"
        assert counts.get("call_only", 0) == 0

    def test_an_excluded_company_is_dropped_for_good(self, db_session, strategy, batch,
                                                     path, test_user, monkeypatch):
        from app.services import guardrails

        lead = _lead(db_session, strategy, batch)
        seen = {}

        class Hit:
            id = "11111111-1111-1111-1111-111111111111"

        def find_match(session, owner, **kwargs):
            seen.update(kwargs, owner=owner)
            return Hit()

        monkeypatch.setattr(guardrails, "active_owner", lambda s, sid: test_user.id)
        monkeypatch.setattr(guardrails, "find_match", find_match)

        _find(db_session, batch)

        db_session.refresh(lead)
        assert lead.status is LeadStatus.DROPPED
        assert lead.enrichment_json["dropped_reason"] == "excluded"
        assert lead_recovery.classify("excluded") == "terminal"
        assert seen["owner"] == test_user.id
        assert seen["phone"] == PHONE and seen["company"] == lead.company


# -- 4. a provider fault is not a verdict --------------------------------------

def test_a_failed_domain_lookup_stays_a_recoverable_drop(db_session, strategy, batch, path):
    lead = _lead(db_session, strategy, batch)

    _find(db_session, batch, Finder(fail_domain=True))

    db_session.refresh(lead)
    assert lead.status is LeadStatus.DROPPED
    reason = lead.enrichment_json["dropped_reason"]
    assert lead_recovery.classify(reason) == "recoverable"
    assert not lead_status.is_call_only(lead)


# -- 5. never enrolled, never sent, never verified -----------------------------

class TestNeverEmailed:
    def test_the_send_gate_is_unchanged(self):
        assert engine.ENROLLABLE_STATUSES == frozenset({LeadStatus.VERIFIED})

    @pytest.mark.parametrize("channel", [m.ChannelType.EMAIL, m.ChannelType.WHATSAPP])
    def test_it_is_never_enrolled_and_gets_no_message(self, db_session, strategy, channel):
        lead = _call_only(db_session, strategy)
        sequence = _sequence(db_session, strategy, channel)

        assert engine.enroll_leads(db_session, sequence, now=T0) == 0
        assert engine.enroll_leads(db_session, sequence, now=T0, lead_ids=[lead.id]) == 0

        assert db_session.execute(select(m.SequenceEnrollment).where(
            m.SequenceEnrollment.lead_id == lead.id)).first() is None
        assert db_session.execute(select(m.Message).where(
            m.Message.lead_id == lead.id)).first() is None

    def test_asking_to_enroll_flagged_leads_is_refused(self, db_session, strategy):
        _call_only(db_session, strategy)
        sequence = _sequence(db_session, strategy)
        with pytest.raises(ValueError):
            engine.enroll_leads(db_session, sequence, lead_statuses=[LeadStatus.FLAGGED],
                                now=T0)

    def test_set_status_refuses_verified(self, db_session, strategy):
        lead = _call_only(db_session, strategy)
        with pytest.raises(lead_status.InvalidTransition):
            lead_status.set_status(db_session, lead, LeadStatus.VERIFIED)
        db_session.refresh(lead)
        assert lead.status is LeadStatus.FLAGGED

    def test_it_can_still_be_dropped(self, db_session, strategy):
        lead = _call_only(db_session, strategy)
        assert lead_status.set_status(db_session, lead, LeadStatus.DROPPED) is True

    def test_manual_approval_refuses_it(self, db_session, strategy):
        lead = _call_only(db_session, strategy)
        with pytest.raises(HTTPException) as caught:
            lead_approval.approve_lead(db_session, lead.id, strategy.id, "looks fine")
        assert caught.value.status_code == 409
        assert caught.value.detail["error"] == "lead_is_call_only"
        db_session.refresh(lead)
        assert lead.status is LeadStatus.FLAGGED

    def test_the_kanban_route_refuses_it(self, client, db_session, strategy):
        lead = _call_only(db_session, strategy)
        response = client.patch(f"/leads/{lead.id}", json={"status": "verified"})
        assert response.status_code == 422, response.text
        db_session.refresh(lead)
        assert lead.status is LeadStatus.FLAGGED

    def test_the_crm_grid_route_refuses_it(self, client, db_session, strategy):
        lead = _call_only(db_session, strategy)
        response = client.patch(f"/crm/leads/{lead.id}", json={"status": "verified"})
        assert response.status_code == 422, response.text
        db_session.refresh(lead)
        assert lead.status is LeadStatus.FLAGGED

    def test_the_crm_bulk_route_skips_it(self, client, db_session, strategy):
        lead = _call_only(db_session, strategy)
        response = client.post("/crm/leads/bulk", json={"lead_ids": [str(lead.id)],
                                                        "status": "verified"})
        assert response.status_code == 200, response.text
        db_session.refresh(lead)
        assert lead.status is LeadStatus.FLAGGED

    def test_an_ordinary_flagged_lead_can_still_be_approved(self, db_session, strategy):
        """The manual escape hatch for a risky ADDRESS is not narrowed."""
        lead = _lead(db_session, strategy, email="dana@example.com",
                     status=LeadStatus.FLAGGED)
        assert lead_status.set_status(db_session, lead, LeadStatus.VERIFIED) is True

    def test_a_person_who_adds_an_address_makes_it_an_ordinary_flagged_lead(
            self, db_session, strategy):
        lead = _call_only(db_session, strategy)
        lead.email = "dana@example.com"
        db_session.commit()
        assert not lead_status.is_call_only(lead)


# -- 6. the call sheet ---------------------------------------------------------

class TestCallSheetSelection:
    # Founder decision 2026-12-06: the sheet is chosen by the call score
    # (app/services/call_score.py), at the bar or above (default 77), and no
    # longer by `ai_booking_likelihood` strictly above 80. `BAR` is that 77.
    BAR = 77

    def test_a_call_only_lead_is_selected_without_a_title_an_email_or_the_old_score(
            self, db_session, strategy, test_user):
        lead = _call_only(db_session, strategy)
        assert (lead.title, lead.email, lead.ai_booking_likelihood) == (None, None, None)
        assert [x.id for x in call_sheet.select_leads(db_session, test_user.id, self.BAR)] \
            == [lead.id]
        leads, _, _ = call_sheet.sheet_candidates(db_session, test_user.id, self.BAR,
                                                  frozenset())
        assert [x.id for x in leads] == [lead.id]

    def test_another_account_never_gets_it(self, db_session, strategy, test_user):
        mine = _call_only(db_session, strategy)
        other_user, other_strategy = _other_account(db_session)
        theirs = _call_only(db_session, other_strategy, phone="512-555-0102", key="B")
        assert [x.id for x in call_sheet.select_leads(db_session, test_user.id, self.BAR)] \
            == [mine.id]
        assert [x.id for x in call_sheet.select_leads(db_session, other_user.id, self.BAR)] \
            == [theirs.id]

    def test_the_bar_applies_to_it(self, db_session, strategy, test_user):
        # no industry on record: 6 (floor) + 25 + 15 + 6 (floor) = 52
        low = _call_only(db_session, strategy, industry=None)
        assert call_sheet.select_leads(db_session, test_user.id, self.BAR) == []
        assert call_sheet.near_miss_count(db_session, test_user.id, 60) == 1
        assert [x.id for x in call_sheet.select_leads(db_session, test_user.id, 52)] \
            == [low.id]
        assert call_sheet.select_leads(db_session, test_user.id, 53) == []

    def test_a_flagged_lead_held_for_another_reason_is_not_selected(
            self, db_session, strategy, test_user):
        _lead(db_session, strategy, status=LeadStatus.FLAGGED, score=90,
              enrichment={"raw": {"state": "tx"},
                          lead_status.STATUS_HOLD: lead_status.NO_NAMED_ROLE})
        _lead(db_session, strategy, status=LeadStatus.FLAGGED, score=90, key="B",
              email="risky@example.com", phone="512-555-0102",
              enrichment={"raw": {"state": "tx"},
                          lead_status.STATUS_HOLD: lead_status.CALL_ONLY})
        # bar 0: neither may be selected whatever it scores
        assert call_sheet.select_leads(db_session, test_user.id, 0) == []

    def test_a_number_suppressed_later_takes_it_off(self, db_session, strategy, test_user):
        _call_only(db_session, strategy)
        assert len(call_sheet.select_leads(db_session, test_user.id, self.BAR)) == 1
        db_session.add(m.SuppressionEntry(phone="+15125550101",
                                          reason="do_not_call_request"))
        db_session.commit()
        assert call_sheet.select_leads(db_session, test_user.id, self.BAR) == []

    def test_the_stage_output_is_scored_and_then_selected(self, db_session, strategy,
                                                          batch, test_user, path):
        """End to end: find-emails keeps it, scoring gives it a number, and the
        selection reads what those two wrote -- nothing set by hand."""
        lead = _lead(db_session, strategy, batch)
        _find(db_session, batch)
        db_session.refresh(lead)

        assert lead.status in lead_scoring.SCORABLE
        assert lead_scoring.score_leads(db_session, strategy, [lead], now=T0,
                                        use_model=False) == 1
        db_session.commit()
        assert lead.ai_booking_likelihood is not None
        assert [x.id for x in call_sheet.select_leads(db_session, test_user.id, 0)] \
            == [lead.id]

    def test_the_selection_filter_compiles_for_postgresql(self, test_user):
        from sqlalchemy.dialects import postgresql

        sql = str(call_sheet._candidates(test_user.id).compile(
            dialect=postgresql.dialect()))
        assert "->>" in sql and "status_hold" not in sql  # the key is a bound value
        assert "products.user_id" in sql


# -- 7. settled once -----------------------------------------------------------

class TestSettledOnce:
    def test_recovery_does_not_see_it(self, db_session, strategy, batch, path):
        lead = _lead(db_session, strategy, batch)
        _find(db_session, batch)
        batch.stage = m.BatchStage.FINALIZED
        db_session.commit()

        survey = lead_recovery.survey(db_session, strategy, now=T0)
        assert survey["dropped_total"] == 0
        assert survey["recoverable_total"] == 0
        assert survey["stranded"] == 0

        started: list[str] = []
        result = lead_recovery.recover(db_session, strategy, dry_run=False, now=T0,
                                       start_chain=started.append)
        db_session.refresh(lead)
        assert lead.status is LeadStatus.FLAGGED
        assert (result["recovered"], result["stranded"], result["batches"]) == (0, 0, [])
        assert started == []

    def test_a_second_run_asks_no_provider_about_it(self, db_session, strategy, batch,
                                                    path):
        _lead(db_session, strategy, batch)
        _, first = _find(db_session, batch)
        assert first.calls, "the first run does look the lead up"

        _, second = _find(db_session, batch)
        assert second.calls == []
