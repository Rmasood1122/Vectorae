"""Which leads the call sheet lists, and whose (docs/features/daily-call-sheet.md).

Offline, SQLite, no clock read: every created_at compared here is pinned
(M-69). Names, numbers and addresses are made up (R-S5).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.config import Settings
from app.db import models as m
from app.services import business_dataset, call_sheet

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
TX_RAW = {"industry": "Air conditioning contractor", "city": "Austin", "state": "tx",
          "country": "US"}


def make_lead(db, strategy, *, score=90, phone="512-555-0101", status=m.LeadStatus.VERIFIED,
              source=business_dataset.SOURCE, raw=TX_RAW, name="Dana Rivers",
              company="Northside Cooling LLC", email=None, created_at=T0, title=None):
    lead = m.Lead(
        strategy_id=strategy.id, source=source, full_name=name, company=company,
        email=email, phone=phone, status=status, ai_booking_likelihood=score, title=title,
        enrichment_json={"raw": dict(raw)} if raw is not None else None,
        created_at=created_at,
    )
    db.add(lead)
    db.commit()
    return lead


def other_account_strategy(db, email="second@example.com"):
    user = m.User(email=email, email_verified=True)
    db.add(user)
    db.flush()
    product = m.Product(user=user, name="Second Product", description="Something else",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db.add(strategy)
    db.commit()
    return user, strategy


@pytest.fixture()
def strategy(verified_strategy):
    return verified_strategy


def ids(leads):
    return [lead.id for lead in leads]


# -- tenancy (B4, R-C4) ------------------------------------------------------

def test_an_owner_never_gets_another_owners_lead(db_session, strategy, test_user):
    mine = make_lead(db_session, strategy)
    other_user, other_strategy = other_account_strategy(db_session)
    theirs = make_lead(db_session, other_strategy, phone="512-555-0102")

    assert ids(call_sheet.select_leads(db_session, test_user.id, 80)) == [mine.id]
    assert ids(call_sheet.select_leads(db_session, other_user.id, 80)) == [theirs.id]


# -- the bar (B3) ------------------------------------------------------------

def test_the_score_must_be_strictly_above_the_bar(db_session, strategy, test_user):
    make_lead(db_session, strategy, score=80, phone="512-555-0110")
    above = make_lead(db_session, strategy, score=81, phone="512-555-0111")
    make_lead(db_session, strategy, score=None, phone="512-555-0112")

    assert ids(call_sheet.select_leads(db_session, test_user.id, 80)) == [above.id]


@pytest.mark.parametrize("status", [m.LeadStatus.FLAGGED, m.LeadStatus.DROPPED,
                                    m.LeadStatus.CONTACTED, m.LeadStatus.EMAIL_FOUND])
def test_only_a_verified_lead_is_listed(db_session, strategy, test_user, status):
    make_lead(db_session, strategy, status=status)
    assert call_sheet.select_leads(db_session, test_user.id, 80) == []


@pytest.mark.parametrize("phone", [None, "", "   "])
def test_a_lead_with_no_phone_is_not_listed(db_session, strategy, test_user, phone):
    make_lead(db_session, strategy, phone=phone)
    assert call_sheet.select_leads(db_session, test_user.id, 80) == []


def test_a_suppressed_phone_in_another_format_is_not_listed(db_session, strategy, test_user):
    make_lead(db_session, strategy, phone="(512) 555-0120")
    kept = make_lead(db_session, strategy, phone="512-555-0121")
    db_session.add(m.SuppressionEntry(phone="+5125550120", reason="test"))
    db_session.commit()

    assert ids(call_sheet.select_leads(db_session, test_user.id, 80)) == [kept.id]


def test_a_suppressed_email_is_not_listed(db_session, strategy, test_user):
    make_lead(db_session, strategy, phone="512-555-0130", email="stop@example.com")
    kept = make_lead(db_session, strategy, phone="512-555-0131", email="fine@example.com")
    db_session.add(m.SuppressionEntry(email="stop@example.com", reason="test"))
    db_session.commit()

    assert ids(call_sheet.select_leads(db_session, test_user.id, 80)) == [kept.id]


def test_the_order_is_score_then_age_then_id(db_session, strategy, test_user):
    newer = make_lead(db_session, strategy, score=90, phone="512-555-0140",
                      created_at=T0 + timedelta(hours=2))
    older = make_lead(db_session, strategy, score=90, phone="512-555-0141", created_at=T0)
    top = make_lead(db_session, strategy, score=97, phone="512-555-0142",
                    created_at=T0 + timedelta(hours=5))
    twins = sorted(
        (make_lead(db_session, strategy, score=85, phone=f"512-555-015{i}",
                   created_at=T0 + timedelta(hours=1)) for i in range(2)),
        key=lambda lead: lead.id.hex)

    got = ids(call_sheet.select_leads(db_session, test_user.id, 80))
    assert got[:3] == [top.id, older.id, newer.id]
    assert sorted(got[3:], key=lambda i: i.hex) == [t.id for t in twins]
    assert got[3:] == ids(call_sheet.select_leads(db_session, test_user.id, 80))[3:]


def test_the_threshold_is_clamped():
    assert call_sheet.threshold(80) == 80
    assert call_sheet.threshold(-5) == 0
    assert call_sheet.threshold(250) == 100


# -- near misses (B9) --------------------------------------------------------

def test_near_misses_count_the_ten_points_under_the_bar(db_session, strategy, test_user):
    for i, score in enumerate([69, 70, 75, 80, 81, None]):
        make_lead(db_session, strategy, score=score, phone=f"512-555-016{i}")
    make_lead(db_session, strategy, score=75, phone=None)
    make_lead(db_session, strategy, score=75, phone="512-555-0168",
              status=m.LeadStatus.FLAGGED)
    _, other_strategy = other_account_strategy(db_session)
    make_lead(db_session, other_strategy, score=75, phone="512-555-0169")

    assert call_sheet.NEAR_MISS_SPAN == 10
    assert call_sheet.near_miss_count(db_session, test_user.id, 80) == 3


# -- the state on record -----------------------------------------------------

@pytest.mark.parametrize("source, raw, expected", [
    ("dataset", {"state": "tx"}, "tx"),
    ("dataset", {"state": "TX", "country": "US"}, "tx"),
    ("dataset", {"state": "Texas", "country": "US"}, "tx"),
    ("dataset", {"state": "ontario"}, None),
    ("dataset", {"state": "tx", "country": "ca"}, None),
    ("dataset", {"state": None, "country": "US"}, None),
    ("dataset", {}, None),
    ("dataset", None, None),
    ("apollo", {"state": "tx", "country": "US"}, None),
])
def test_lead_state(db_session, strategy, source, raw, expected):
    lead = make_lead(db_session, strategy, source=source, raw=raw)
    assert call_sheet.lead_state(lead) == expected


def test_lead_state_survives_a_raw_that_is_not_a_dict(db_session, strategy):
    lead = make_lead(db_session, strategy)
    lead.enrichment_json = {"raw": "tx"}
    assert call_sheet.lead_state(lead) is None
    lead.enrichment_json = ["tx"]
    assert call_sheet.lead_state(lead) is None


# -- settings parsing --------------------------------------------------------

def test_a_wildcard_can_never_clear_every_state():
    assert call_sheet.cleared_states("*, all, TX, texas, zz") == frozenset({"tx"})
    assert call_sheet.cleared_states("") == frozenset()
    assert call_sheet.cleared_states(None) == frozenset()
    assert call_sheet.cleared_states(" ca ,TX,") == frozenset({"ca", "tx"})


def test_recipients_are_checked_deduplicated_and_capped():
    good = [f"caller{i}@example.com" for i in range(11)]
    raw = ", ".join(["not-an-address", "two words@example.com", "Caller0@Example.com ",
                     "a@b", "<caller@example.com>", *good])
    kept, dropped = call_sheet.recipients(raw)

    assert call_sheet.MAX_RECIPIENTS == 10
    assert kept == good[:10]
    # four bad shapes + the 11th good address; the duplicate is not a drop
    assert dropped == 5
    assert call_sheet.recipients("") == ([], 0)
    assert call_sheet.recipients(None) == ([], 0)


# -- defaults keep everything off (B1) ---------------------------------------

def test_the_six_settings_default_to_off():
    fields = Settings.model_fields
    assert fields["call_sheet_enabled"].default is False
    assert fields["call_sheet_recipients"].default == ""
    assert fields["call_sheet_owner_email"].default == ""
    assert fields["call_sheet_hour_utc"].default == 13
    assert fields["call_sheet_states_cleared"].default == ""
    assert fields["call_sheet_score_threshold"].default == 80
