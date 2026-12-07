"""The call score: a score for phoning, read by the call sheet only
(docs/features/daily-call-sheet.md, "The call score").

Founder decision 2026-12-06: the call sheet lists a lead whose call score is
77 or more, and the call score needs neither an email address nor a title.
Offline, pure, no clock read. Names and numbers are made up (R-S5).
"""
from __future__ import annotations

import itertools

import pytest

from app.db import models as m
from app.services import call_score, call_sheet, lead_scoring

ICP = {"industries": ["Air conditioning contractor"]}


def lead(*, title=None, industry="Air conditioning contractor", state="tx",
         phone="512-555-0101", company="Northside Cooling LLC", country="US",
         email=None, status=m.LeadStatus.FLAGGED, likelihood=None):
    raw = {"city": "Austin"}
    if state:
        raw["state"] = state
    if country:
        raw["country"] = country
    enrichment = {"raw": raw}
    if industry:
        enrichment["enrichment"] = {"organization": {"industry": industry}}
    return m.Lead(source="dataset", full_name="Dana Rivers", company=company, title=title,
                  phone=phone, email=email, status=status, enrichment_json=enrichment,
                  ai_booking_likelihood=likelihood)


def score(row, icp=ICP):
    return call_sheet.score_of(row, icp)


def part(result, name):
    return next(p for p in result.parts if p.name == name)


# -- it needs neither an email nor a title -----------------------------------

def test_a_lead_with_no_email_and_no_title_can_pass_the_founders_bar():
    result = score(lead())

    assert result.total == 86
    assert result.total >= 77
    assert [(p.name, p.points, p.evidence) for p in result.parts] == [
        ("industry", 40, True), ("phone", 25, True), ("place", 15, True),
        ("role", 6, False)]


def test_the_weights_add_up_to_one_hundred():
    assert sum(call_score.WEIGHTS.values()) == 100
    assert score(lead(title="Owner")).total == 100


def test_the_email_and_the_existing_score_change_nothing():
    plain = score(lead())
    assert score(lead(email="dana@example.com", status=m.LeadStatus.VERIFIED,
                      likelihood=99)).total == plain.total
    assert score(lead(likelihood=5)).total == plain.total


def test_the_score_writes_nothing_on_the_lead():
    row = lead(likelihood=41)
    before = dict(row.enrichment_json)
    score(row)

    assert row.ai_booking_likelihood == 41
    assert row.ai_score_factors is None and row.ai_score_reason is None
    assert row.enrichment_json == before
    assert row.status is m.LeadStatus.FLAGGED


# -- each part says whether it is evidence or a floor ------------------------

@pytest.mark.parametrize("kwargs, name, points, evidence", [
    ({}, "industry", 40, True),
    ({"industry": "Roofing", "company": "Rivers Air Service"}, "industry", 30, True),
    ({"industry": "Roofing"}, "industry", 6, True),
    ({"industry": None}, "industry", 6, False),
    ({}, "phone", 25, True),
    ({"phone": "+44 20 7946 0000"}, "phone", 0, True),
    ({}, "place", 15, True),
    ({"state": None, "country": "ca"}, "place", 0, True),
    ({"state": None, "country": None}, "place", 0, False),
    ({"title": "Owner"}, "role", 20, True),
    ({"title": "Operations Director"}, "role", 16, True),
    ({"title": "Service Manager"}, "role", 11, True),
    ({"title": "Technician"}, "role", 6, True),
    ({"title": None}, "role", 6, False),
    ({"title": "   "}, "role", 6, False),
])
def test_each_part(kwargs, name, points, evidence):
    got = part(score(lead(**kwargs)), name)
    assert (got.points, got.evidence) == (points, evidence)
    assert got.reason and got.out_of == call_score.WEIGHTS[name]


def test_a_strategy_that_names_no_industry_gives_every_lead_the_floor():
    got = part(score(lead(), icp={}), "industry")
    assert (got.points, got.evidence) == (6, False)


def test_a_floor_is_named_as_a_floor():
    result = score(lead(industry=None, state=None, country=None))

    assert result.floors == ("industry", "place", "role")
    assert score(lead(title="Owner")).floors == ()
    for name in result.floors:
        assert "floor" in part(result, name).label


def test_the_industry_floor_is_read_from_the_one_value_that_means_no_evidence():
    """`call_score` treats `lead_scoring.industry_match == 0.5` as "nothing
    to compare". If that function ever returns 0.5 for a real comparison, or
    another value for none, this fails."""
    assert call_score.NOTHING_TO_COMPARE == 0.5
    assert lead_scoring.industry_match(lead(industry=None), ICP) == 0.5
    assert lead_scoring.industry_match(lead(), {}) == 0.5
    assert lead_scoring.industry_match(lead(), ICP) == 1.0
    assert lead_scoring.industry_match(
        lead(industry="Roofing", company="Rivers Air Service"), ICP) == 0.75
    assert lead_scoring.industry_match(lead(industry="Roofing"), ICP) == 0.15


# -- missing data never outranks known-bad data (M-53) -----------------------

def test_no_title_never_outranks_a_known_junior_title():
    assert score(lead(title=None)).total <= score(lead(title="Technician")).total
    # the existing score does the opposite, and is not changed here
    assert lead_scoring.seniority(None) > lead_scoring.seniority("Technician")


def test_no_industry_never_outranks_a_known_wrong_industry():
    assert score(lead(industry=None)).total <= score(lead(industry="Roofing")).total


def test_no_place_never_outranks_a_known_place_outside_the_us():
    unknown = score(lead(state=None, country=None)).total
    assert unknown <= score(lead(state=None, country="ca")).total


def test_every_mix_of_missing_parts_scores_at_or_under_the_same_mix_known_bad():
    missing = {"industry": {"industry": None}, "place": {"state": None, "country": None},
               "role": {"title": None}}
    known_bad = {"industry": {"industry": "Roofing"},
                 "place": {"state": None, "country": "ca"}, "role": {"title": "Technician"}}
    for size in range(1, 4):
        for names in itertools.combinations(missing, size):
            gone, bad = {}, {}
            for name in names:
                gone.update(missing[name])
                bad.update(known_bad[name])
            assert score(lead(**gone)).total <= score(lead(**bad)).total, names


def test_a_floor_never_scores_above_the_lowest_value_evidence_can_give():
    lowest_role = min(value for _, value in lead_scoring._SENIORITY)
    assert call_score.ROLE_FLOOR <= min(lowest_role, lead_scoring.seniority("Technician"))
    assert call_score.INDUSTRY_FLOOR <= 0.15
    assert call_score.PLACE_FLOOR == 0.0


# -- deterministic, no model, no network -------------------------------------

def test_the_same_lead_scores_the_same_twice_and_calls_no_model(monkeypatch):
    from app.services import anthropic_client

    def refuse(*args, **kwargs):
        raise AssertionError("the call score must not call a model")

    monkeypatch.setattr(anthropic_client, "get_client", refuse)
    row = lead(title="Service Manager")
    assert score(row) == score(row)


def test_odd_lead_data_does_not_raise():
    row = lead()
    row.enrichment_json = ["not", "a", "dict"]
    assert 0 <= score(row).total <= 100
    row.enrichment_json = None
    row.phone = None
    assert score(row).total == 12


# -- a title that says the person is NOT the one who decides ------------------

@pytest.mark.parametrize("title", [
    "Former Owner", "Not the owner", "Assistant to the Owner", "Partner Success Intern",
    "President's assistant", "Deceased - former principal", "Ex-Owner", "Retired founder",
    "Owner (retired)", "Asst. to the President", "Secretary to the Director",
    "Previous owner", "Formerly President",
])
def test_a_title_that_denies_the_role_gets_no_senior_points(title):
    # Found 2026-12-07: `lead_scoring.seniority` matches a word, so each of
    # these scored 20 of 20, above a lead with no title at all.
    part = call_score.role_part(title)
    assert (part.points, part.evidence) == (6, True)
    assert part.reason == "a title that says the person is not in a senior role now"


@pytest.mark.parametrize("title, points", [
    ("Owner", 20), ("Co-Owner", 20), ("Founder & President", 20), ("VP Operations", 16),
    # measured, not chosen: `lead_scoring._SENIORITY` matches "president" first
    ("Vice President", 20),
    ("Managing Partner", 20), ("Owner/Operator", 20), ("Executive Director", 16),
    ("Internal Operations Director", 16),      # "intern" is not a word in it
    ("Notary and Owner", 20),                  # nor is "not"
    ("Latex Coatings Owner", 20),
])
def test_an_ordinary_senior_title_keeps_its_points(title, points):
    assert call_score.role_part(title).points == points
