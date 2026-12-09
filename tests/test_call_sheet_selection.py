"""Which leads the call sheet lists, and whose (docs/features/daily-call-sheet.md).

Offline, SQLite, no clock read: every created_at compared here is pinned
(M-69). Names, numbers and addresses are made up (R-S5).

Founder decision 2026-12-06 changed what these tests expect: the sheet is
chosen by the CALL SCORE (app/services/call_score.py), not by
`ai_booking_likelihood`, and a lead is listed when that score is the bar OR
MORE (default 77), where it used to be strictly above 80. The call score is
worked out from the record, so `make_lead(score=...)` builds a record that
scores exactly that (SHAPES) and leaves `ai_booking_likelihood` empty.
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


BAR = 77
ICP = {"icp": {"industries": ["Air conditioning contractor"]}, "tactics": {}}
_RELATED = {"industry": "Roofing", "company": "Rivers Air Service"}   # 30 of 40
_OTHER = {"industry": "Roofing"}                                      # 6 of 40
#: What makes a dataset lead in Texas with a US number score exactly this
#: (industry + phone 25 + place 15 + role). Nothing else is reachable here.
SHAPES: dict[int, dict] = {
    100: {"title": "Owner"}, 96: {"title": "Operations Director"},
    91: {"title": "Service Manager"}, 86: {},
    90: {**_RELATED, "title": "Owner"}, 81: {**_RELATED, "title": "Service Manager"},
    76: dict(_RELATED),
    66: {**_OTHER, "title": "Owner"}, 62: {**_OTHER, "title": "Operations Director"},
    57: {**_OTHER, "title": "Service Manager"}, 52: dict(_OTHER),
}
_UNSET = object()


def make_lead(db, strategy, *, score=86, phone="512-555-0101", status=m.LeadStatus.VERIFIED,
              source=business_dataset.SOURCE, raw=TX_RAW, name="Dana Rivers",
              company=_UNSET, email=None, created_at=T0, title=None, likelihood=None):
    """A lead whose call score is `score` when the other arguments are left
    alone. `likelihood` is the existing score, which the sheet must not read."""
    shape = SHAPES[score]
    if not strategy.pattern_inputs_json:
        strategy.pattern_inputs_json = ICP
    enrichment = None
    if raw is not None:
        enrichment = {"raw": dict(raw)}
        industry = shape.get("industry", raw.get("industry"))
        if industry:
            enrichment["enrichment"] = {"organization": {"industry": industry}}
    lead = m.Lead(
        strategy_id=strategy.id, source=source, full_name=name,
        company=shape.get("company", "Northside Cooling LLC") if company is _UNSET else company,
        email=email, phone=phone, status=status, ai_booking_likelihood=likelihood,
        title=shape.get("title") if title is None else title,
        enrichment_json=enrichment, created_at=created_at,
    )
    db.add(lead)
    db.commit()
    return lead


def call_scores(db, leads):
    return [entry.score for entry in call_sheet.build_entries(db, leads, frozenset())]


def test_the_helper_builds_the_score_it_is_asked_for(db_session, verified_strategy):
    for n, score in enumerate(SHAPES):
        lead = make_lead(db_session, verified_strategy, score=score, phone=f"512-555-02{n:02d}")
        assert call_scores(db_session, [lead]) == [score]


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

    assert ids(call_sheet.select_leads(db_session, test_user.id, BAR)) == [mine.id]
    assert ids(call_sheet.select_leads(db_session, other_user.id, BAR)) == [theirs.id]


# -- the bar (B3) ------------------------------------------------------------

def test_a_score_at_the_bar_is_listed_and_one_under_it_is_not(db_session, strategy, test_user):
    under = make_lead(db_session, strategy, score=76, phone="512-555-0110")
    above = make_lead(db_session, strategy, score=81, phone="512-555-0111")

    assert ids(call_sheet.select_leads(db_session, test_user.id, 77)) == [above.id]
    # the bar itself is in: "77 or more", not "more than 77"
    assert ids(call_sheet.select_leads(db_session, test_user.id, 81)) == [above.id]
    assert call_sheet.select_leads(db_session, test_user.id, 82) == []
    assert ids(call_sheet.select_leads(db_session, test_user.id, 76)) == [above.id, under.id]


def test_the_existing_score_is_not_read(db_session, strategy, test_user):
    low_call = make_lead(db_session, strategy, score=52, phone="512-555-0113", likelihood=99)
    unscored = make_lead(db_session, strategy, score=86, phone="512-555-0114", likelihood=None)
    low_old = make_lead(db_session, strategy, score=86, phone="512-555-0115", likelihood=3,
                        created_at=T0 + timedelta(hours=1))

    assert ids(call_sheet.select_leads(db_session, test_user.id, BAR)) == [unscored.id,
                                                                           low_old.id]
    db_session.refresh(low_call)
    assert (low_call.ai_booking_likelihood, low_old.ai_booking_likelihood) == (99, 3)


def test_a_lead_with_no_title_and_no_email_is_listed(db_session, strategy, test_user):
    lead = make_lead(db_session, strategy, title=None, email=None)
    assert lead.title is None and lead.email is None
    assert ids(call_sheet.select_leads(db_session, test_user.id, BAR)) == [lead.id]


@pytest.mark.parametrize("status", [m.LeadStatus.FLAGGED, m.LeadStatus.DROPPED,
                                    m.LeadStatus.CONTACTED, m.LeadStatus.EMAIL_FOUND])
def test_only_a_verified_lead_is_listed(db_session, strategy, test_user, status):
    make_lead(db_session, strategy, status=status)
    assert call_sheet.select_leads(db_session, test_user.id, BAR) == []


@pytest.mark.parametrize("phone", [None, "", "   "])
def test_a_lead_with_no_phone_is_not_listed(db_session, strategy, test_user, phone):
    make_lead(db_session, strategy, phone=phone)
    assert call_sheet.select_leads(db_session, test_user.id, BAR) == []


def test_a_suppressed_phone_in_another_format_is_not_listed(db_session, strategy, test_user):
    make_lead(db_session, strategy, phone="(512) 555-0120")
    kept = make_lead(db_session, strategy, phone="512-555-0121")
    db_session.add(m.SuppressionEntry(phone="+5125550120", reason="test"))
    db_session.commit()

    assert ids(call_sheet.select_leads(db_session, test_user.id, BAR)) == [kept.id]


def test_a_suppressed_email_is_not_listed(db_session, strategy, test_user):
    make_lead(db_session, strategy, phone="512-555-0130", email="stop@example.com")
    kept = make_lead(db_session, strategy, phone="512-555-0131", email="fine@example.com")
    db_session.add(m.SuppressionEntry(email="stop@example.com", reason="test"))
    db_session.commit()

    assert ids(call_sheet.select_leads(db_session, test_user.id, BAR)) == [kept.id]


def test_the_order_is_score_then_age_then_id(db_session, strategy, test_user):
    newer = make_lead(db_session, strategy, score=91, phone="512-555-0140",
                      created_at=T0 + timedelta(hours=2))
    older = make_lead(db_session, strategy, score=91, phone="512-555-0141", created_at=T0)
    top = make_lead(db_session, strategy, score=100, phone="512-555-0142",
                    created_at=T0 + timedelta(hours=5))
    twins = sorted(
        (make_lead(db_session, strategy, score=86, phone=f"512-555-015{i}",
                   created_at=T0 + timedelta(hours=1)) for i in range(2)),
        key=lambda lead: lead.id.hex)

    got = ids(call_sheet.select_leads(db_session, test_user.id, BAR))
    assert got[:3] == [top.id, older.id, newer.id]
    assert sorted(got[3:], key=lambda i: i.hex) == [t.id for t in twins]
    assert got[3:] == ids(call_sheet.select_leads(db_session, test_user.id, BAR))[3:]


def test_a_threshold_out_of_range_is_the_default():
    # Requirement changed 2026-12-07 (was "clamped"): -5 became a bar of 0,
    # which lists every lead. A value outside 0..100 is now the default.
    assert call_sheet.threshold(77) == 77
    assert call_sheet.threshold(-5) == 77
    assert call_sheet.threshold(250) == 77


# -- near misses (B9) --------------------------------------------------------

def test_near_misses_count_the_ten_points_under_the_bar(db_session, strategy, test_user):
    # with the bar at 86 the ten points under it are 76 to 85
    for i, score in enumerate([66, 76, 81, 81, 86, 91]):
        make_lead(db_session, strategy, score=score, phone=f"512-555-016{i}")
    make_lead(db_session, strategy, score=81, phone=None)
    make_lead(db_session, strategy, score=81, phone="512-555-0168",
              status=m.LeadStatus.FLAGGED)
    _, other_strategy = other_account_strategy(db_session)
    make_lead(db_session, other_strategy, score=81, phone="512-555-0169")

    assert call_sheet.NEAR_MISS_SPAN == 10
    assert call_sheet.near_miss_count(db_session, test_user.id, 86) == 3
    # a lead AT the bar is listed, so it is not a near miss
    assert call_sheet.near_miss_count(db_session, test_user.id, 81) == 1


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

def test_the_settings_default_to_off():
    fields = Settings.model_fields
    assert fields["call_sheet_enabled"].default is False
    assert fields["call_sheet_recipients"].default == ""
    assert fields["call_sheet_owner_email"].default == ""
    assert fields["call_sheet_hour_local"].default == 8
    assert fields["call_sheet_timezone"].default == "America/New_York"
    assert fields["call_sheet_states_cleared"].default == ""
    # founder decision 2026-12-06: "more than or equal to 77"
    assert fields["call_sheet_score_threshold"].default == 77


# -- the read is bounded -----------------------------------------------------

def test_a_run_scores_at_most_the_scan_cap_newest_first(db_session, strategy, test_user):
    """The call score is not stored, so it cannot be a filter in the query;
    the run reads a bounded number of never-listed leads instead."""
    old = make_lead(db_session, strategy, score=100, phone="512-555-0170", created_at=T0)
    newer = [make_lead(db_session, strategy, score=86, phone=f"512-555-017{i}",
                       created_at=T0 + timedelta(hours=i)) for i in (1, 2)]

    found = call_sheet.scan(db_session, test_user.id, BAR, frozenset(), scan_cap=2)
    assert sorted(ids(found.leads), key=lambda i: i.hex) == sorted(
        (lead.id for lead in newer), key=lambda i: i.hex)
    assert found.capped is True, "the mail must say more leads are waiting"

    everything = call_sheet.scan(db_session, test_user.id, BAR, frozenset())
    assert ids(everything.leads)[0] == old.id and everything.capped is False
    assert call_sheet.SCAN_CAP == 2000


def test_the_scan_reports_near_misses_with_the_leads(db_session, strategy, test_user):
    listed = make_lead(db_session, strategy, score=86, phone="512-555-0180")
    make_lead(db_session, strategy, score=76, phone="512-555-0181")
    make_lead(db_session, strategy, score=52, phone="512-555-0182")

    found = call_sheet.scan(db_session, test_user.id, BAR, frozenset())
    assert (ids(found.leads), found.near_misses, found.items) == ([listed.id], 1, {})


def test_the_scan_reads_past_one_page(db_session, strategy, test_user, monkeypatch):
    monkeypatch.setattr(call_sheet, "_SCAN_PAGE", 2)
    made = [make_lead(db_session, strategy, score=86, phone=f"512-555-019{i}",
                      created_at=T0 + timedelta(minutes=i)) for i in range(5)]

    assert set(ids(call_sheet.select_leads(db_session, test_user.id, BAR))) == set(ids(made))
    found = call_sheet.scan(db_session, test_user.id, BAR, frozenset())
    assert ids(found.leads) == ids(made) and found.capped is False
    assert call_sheet.scan(db_session, test_user.id, BAR, frozenset(), scan_cap=4).capped
    assert not call_sheet.scan(db_session, test_user.id, BAR, frozenset(), scan_cap=5).capped
