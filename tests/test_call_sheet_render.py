"""What the call sheet prints, and what it never prints
(docs/features/daily-call-sheet.md). Offline; the date is passed in, no clock
is read (M-69). Names, numbers and addresses are made up (R-S5).
"""
from __future__ import annotations

import re
import uuid
from datetime import date

import pytest

from app.services import call_script, call_sheet
from tests.test_call_sheet_selection import TX_RAW, make_lead

DAY = date(2026, 12, 7)
CA_RAW = {"industry": "Plumbing contractor", "city": "Fresno", "state": "ca", "country": "US"}
FOOTER = (
    "These numbers have not been checked against any Do Not Call list or for phone type "
    "(mobile or landline).",
    "A shown phone means only that calling in that state was switched on by the account owner.",
    "A lead listed with a hidden phone is listed one more time when its state is cleared.",
    "This is an internal message. It was not sent to any lead. Do not forward it. "
    "Delete it when you have finished with it.",
)


def digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def sheet(db, leads, cleared=frozenset(), **kwargs):
    entries = call_sheet.build_entries(db, leads, cleared)
    kwargs = {"run_date": DAY, "threshold": 80, "near_misses": 0, **kwargs}
    return entries, call_sheet.render(entries, **kwargs)


def hand_entry(**overrides) -> call_sheet.SheetEntry:
    values = dict(
        lead_id=uuid.uuid4(), display_name="Dana Rivers", company="Northside Cooling LLC",
        trade="Air conditioning contractor", city="Austin", state="tx", score=91,
        phone=None, hidden_reason=call_sheet.HIDDEN_NOT_CLEARED,
        call_window=call_sheet.call_window("tx"),
        script=call_script.build(first_name="Dana", lead_company="Northside Cooling LLC",
                                 trade="Air conditioning contractor", city="Austin",
                                 product="", seller_company=""),
    )
    return call_sheet.SheetEntry(**{**values, **overrides})


@pytest.fixture()
def strategy(verified_strategy):
    return verified_strategy


# -- B5: nothing cleared, no phone anywhere ----------------------------------

def test_with_no_state_cleared_no_phone_is_printed(db_session, strategy):
    leads = [make_lead(db_session, strategy, phone="512-555-0101"),
             make_lead(db_session, strategy, phone="(559) 555-0102", raw=CA_RAW),
             make_lead(db_session, strategy, phone="512-555-0103", raw={})]
    entries, (subject, html, text) = sheet(db_session, leads)

    assert [e.phone for e in entries] == [None, None, None]
    for part in (subject, html, text):
        for lead in leads:
            assert digits(lead.phone) not in digits(part)
            assert lead.phone not in part
    assert text.count("Phone: Phone hidden:") == 3
    assert text.count(call_sheet.HIDDEN_NOT_CLEARED) == 2
    assert text.count(call_sheet.HIDDEN_STATE_UNKNOWN) == 1


# -- B6: a cleared state shows only its own dataset leads --------------------

def test_a_cleared_state_shows_only_its_own_dataset_leads(db_session, strategy):
    texas = make_lead(db_session, strategy, phone="512-555-0111")
    no_state = make_lead(db_session, strategy, phone="512-555-0112", raw={})
    california = make_lead(db_session, strategy, phone="559-555-0113", raw=CA_RAW)
    apollo = make_lead(db_session, strategy, phone="512-555-0114", source="apollo")
    entries, (_, html, text) = sheet(db_session, [texas, no_state, california, apollo],
                                     frozenset({"tx"}))

    assert [(e.phone, e.hidden_reason) for e in entries] == [
        ("512-555-0111", ""),
        (None, call_sheet.HIDDEN_STATE_UNKNOWN),
        (None, call_sheet.HIDDEN_NOT_CLEARED),
        (None, call_sheet.HIDDEN_STATE_UNKNOWN),
    ]
    for part in (html, text):
        assert "512-555-0111" in part
        for hidden in (no_state, california, apollo):
            assert digits(hidden.phone) not in digits(part.replace("512-555-0111", ""))


@pytest.mark.parametrize("phone, shown", [
    ("555-0101", False),                 # seven digits
    ("+44 20 7946 0958", False),         # not a US shape
    ("2-512-555-0101", False),           # eleven digits not starting with 1
    ("1 (512) 555-0101", True),
    (" 512.555.0101 ", True),
])
def test_only_a_us_shaped_number_is_shown(db_session, strategy, phone, shown):
    lead = make_lead(db_session, strategy, phone=phone)
    got, reason = call_sheet.phone_for(lead, frozenset({"tx"}))
    if shown:
        assert (got, reason) == (phone.strip(), "")
    else:
        assert (got, reason) == (None, call_sheet.HIDDEN_NOT_US_NUMBER)


# -- escaping and what is never printed --------------------------------------

def test_markup_in_a_company_name_is_escaped(db_session, strategy):
    lead = make_lead(db_session, strategy, company="<script>alert(1)</script> Cooling")
    _, (_, html, text) = sheet(db_session, [lead])
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "<a " not in html and "<img" not in html and "http" not in html
    # ... and the unsafe value never reaches the spoken script
    assert "Am I speaking with someone at" not in text


def test_a_long_value_is_cut_and_a_line_break_cannot_forge_a_line(db_session, strategy):
    lead = make_lead(db_session, strategy, company="A" * 150 + "\nPhone: 512-555-0199")
    _, (_, html, text) = sheet(db_session, [lead])
    assert "\nPhone: 512-555-0199" not in text
    assert text.count("\nPhone: ") == 1
    hand = hand_entry(company="B" * 500)
    _, _, long_text = call_sheet.render([hand], run_date=DAY, threshold=80, near_misses=0)
    assert "B" * 200 in long_text and "B" * 201 not in long_text


def test_the_leads_email_and_title_are_never_printed(db_session, strategy):
    lead = make_lead(db_session, strategy, email="dana.rivers@example.com",
                     title="Chief Cooling Officer")
    _, parts = sheet(db_session, [lead], frozenset({"tx"}))
    for part in parts:
        assert "dana.rivers@example.com" not in part
        assert "example.com" not in part
        assert "Chief Cooling Officer" not in part


def test_the_subject_holds_the_date_and_a_count_only(db_session, strategy):
    leads = [make_lead(db_session, strategy, phone=f"512-555-012{i}") for i in range(2)]
    _, (subject, _, _) = sheet(db_session, leads, frozenset({"tx"}))
    assert subject == "Vectorae call sheet 2026-12-07: 2 new leads"


# -- when to call ------------------------------------------------------------

def test_the_call_window_names_the_zone_only_when_the_state_is_known(db_session, strategy):
    texas = make_lead(db_session, strategy)
    unknown = make_lead(db_session, strategy, phone="512-555-0131", raw={})
    entries, (_, _, text) = sheet(db_session, [texas, unknown])

    assert entries[0].call_window == (
        "Call only between 8 a.m. and 9 p.m. their time (America/Chicago). Some states have "
        "more than one time zone. Check the local time before you call.")
    assert entries[1].call_window == (
        "Local time is not known. Find the local time before you call. Never call before "
        "8 a.m. or after 9 p.m. their time.")
    assert call_sheet.call_window(None) == entries[1].call_window
    assert call_sheet.call_window("zz") == entries[1].call_window
    assert text.count("When to call: ") == 2


# -- the body ----------------------------------------------------------------

def test_the_body_lists_each_lead_with_its_fields_and_script(db_session, strategy, test_user):
    test_user.company_name = "Example Growth Co"
    db_session.commit()
    lead = make_lead(db_session, strategy, score=93)
    entries, (_, html, text) = sheet(db_session, [lead], frozenset({"tx"}))

    entry = entries[0]
    assert (entry.lead_id, entry.display_name, entry.company) == (
        lead.id, "Dana Rivers", "Northside Cooling LLC")
    assert (entry.trade, entry.city, entry.state, entry.score) == (
        TX_RAW["industry"], "Austin", "tx", 93)
    for line in (
        "Call sheet for 2026-12-07. 1 new leads scored above 80. Each lead is listed once.",
        "Lead 1 of 1", "Name: Dana Rivers", "Company: Northside Cooling LLC",
        "Trade: Air conditioning contractor", "Place: Austin, TX", "Score: 93",
        "Phone: 512-555-0101", "What to say:",
        "  1. Hello Dana, my name is [your name].",
        "  2. I am calling from Example Growth Co.",
        "  3. Am I speaking with someone at Northside Cooling LLC?",
        "  4. I am calling about SEO System X.",
        "For the caller, do not read aloud:",
        "  - " + call_script.NOTES[0],
    ):
        assert line in text.splitlines(), line
    assert "Hello Dana, my name is [your name]." in html
    assert "<p>" in html and "<br>" in html
    for line in entry.script.spoken:
        assert call_script.is_allowed_sentence(line)


def test_missing_fields_read_not_on_record(db_session, strategy):
    lead = make_lead(db_session, strategy, name=None, company=None, source="apollo", raw=None)
    _, (_, _, text) = sheet(db_session, [lead])
    lines = text.splitlines()
    for line in ("Name: not on record", "Company: not on record", "Trade: not on record",
                 "Place: not on record"):
        assert line in lines, line
    assert "  1. Hello, my name is [your name]." in lines


def test_a_name_copied_into_company_is_not_spoken_as_a_company(db_session, strategy):
    lead = make_lead(db_session, strategy, name="Dana Rivers", company="Dana Rivers")
    _, (_, _, text) = sheet(db_session, [lead])
    assert "Am I speaking with someone at" not in text
    assert "Company: Dana Rivers" in text


def test_the_callers_own_account_name_is_never_printed(db_session, strategy, test_user):
    test_user.full_name = "Morgan Seller"
    db_session.commit()
    _, parts = sheet(db_session, [make_lead(db_session, strategy)], frozenset({"tx"}))
    for part in parts:
        assert "Morgan" not in part


# -- B9: the zero-lead mail --------------------------------------------------

def test_the_zero_lead_mail_is_short_and_names_nobody():
    subject, html, text = call_sheet.render([], run_date=DAY, threshold=80, near_misses=4)
    assert subject == "Vectorae call sheet 2026-12-07: no new leads"
    assert text.splitlines()[:2] == ["No new leads above 80 today.",
                                     "4 verified leads scored from 70 to 80."]
    assert "Lead 1" not in text and "Phone:" not in text and "Name:" not in text
    assert "No new leads above 80 today." in html
    for line in FOOTER:
        assert line in text and line in html.replace("&#x27;", "'")


def test_the_held_over_and_scoring_off_lines():
    plain = call_sheet.render([hand_entry()], run_date=DAY, threshold=80, near_misses=0)
    assert "waiting" not in plain[2] and "switched off" not in plain[2]

    _, html, text = call_sheet.render([hand_entry()], run_date=DAY, threshold=80,
                                      near_misses=0, held_over=3, scoring_on=False)
    for line in ("3 more leads are waiting and will be listed tomorrow.",
                 "Lead scoring is switched off, so new leads are not being scored."):
        assert line in text.splitlines() and line in html

    _, _, empty = call_sheet.render([], run_date=DAY, threshold=80, near_misses=0,
                                    scoring_on=False)
    assert "Lead scoring is switched off, so new leads are not being scored." in empty


def test_the_four_footer_lines_close_every_mail():
    for entries in ([], [hand_entry()]):
        _, html, text = call_sheet.render(entries, run_date=DAY, threshold=80, near_misses=0)
        assert tuple(text.splitlines()[-4:]) == FOOTER
        for line in FOOTER:
            assert line in html


def test_render_is_pure_and_repeatable():
    entry = hand_entry()
    first = call_sheet.render([entry], run_date=DAY, threshold=80, near_misses=1)
    assert first == call_sheet.render([entry], run_date=DAY, threshold=80, near_misses=1)
    assert call_sheet.MAX_LEADS_PER_SHEET == 50
