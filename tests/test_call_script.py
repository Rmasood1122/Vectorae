"""The call script is fixed sentences only (docs/features/daily-call-sheet.md).

Pure functions: no database, no settings, no model. Every name and number
here is made up (R-S5).
"""
from __future__ import annotations

import itertools
import re
from pathlib import Path

import pytest

from app.services import call_script
from app.services.person_names import greeting_name

FULL = {
    "first_name": "Dana",
    "lead_company": "Northside Cooling LLC",
    "trade": "Air conditioning contractor",
    "city": "Austin",
    "product": "Booked Calendar",
    "seller_company": "Example Growth Co",
}
#: field -> the words only that field's sentence carries
OWN_SENTENCE = {
    "first_name": "Hello Dana,",
    "lead_company": "Am I speaking with someone at",
    "trade": "list your business under",
    "city": "list your business in",
    "product": "I am calling about",
    "seller_company": "I am calling from",
}


def _build(**overrides) -> call_script.Script:
    return call_script.build(**{**FULL, **overrides})


def test_every_line_is_a_fixed_sentence_for_all_64_combinations():
    fields = list(FULL)
    seen = 0
    for present in itertools.product([True, False], repeat=len(fields)):
        values = {f: (FULL[f] if on else "") for f, on in zip(fields, present)}
        script = call_script.build(**values)
        assert script.spoken, values
        for line in script.spoken:
            assert call_script.is_allowed_sentence(line), line
        seen += 1
    assert seen == 64


def test_a_sentence_that_is_not_a_template_is_refused():
    assert not call_script.is_allowed_sentence("We saw your bad reviews online.")
    assert not call_script.is_allowed_sentence("Hello Dana, my name is [your name]. Buy now.")
    assert not call_script.is_allowed_sentence("")


def test_the_first_line_always_holds_the_caller_placeholder():
    assert call_script.CALLER == "[your name]"
    for first in ("Dana", "", None):
        assert "[your name]" in _build(first_name=first).spoken[0]


def test_no_dangling_greeting_and_no_double_space():
    for first in ("Dana", "", "   ", None):
        for line in _build(first_name=first).spoken:
            assert "Hello ," not in line
            assert "  " not in line


def test_a_company_name_is_never_greeted_as_a_person():
    first = greeting_name("Texadia Home Technologies LLC")
    assert first == ""
    script = _build(first_name=first)
    assert script.spoken[0] == "Hello, my name is [your name]."


def test_the_word_owner_is_never_printed():
    word = re.compile("owner", re.I)
    for text in (*call_script.TEMPLATES, *call_script.NOTES):
        assert not word.search(text), text
    script = _build(trade="Owner Operator", lead_company="Owner Services LLC",
                    first_name="Owner")
    for line in (*script.spoken, *script.notes):
        assert not word.search(line), line
    assert not any("list your business under" in line for line in script.spoken)
    assert not any("Am I speaking with" in line for line in script.spoken)


@pytest.mark.parametrize("field", list(FULL))
def test_a_missing_field_removes_exactly_its_own_sentence(field):
    full = _build().spoken
    without = _build(**{field: ""}).spoken
    marker = OWN_SENTENCE[field]
    assert any(marker in line for line in full)
    assert not any(marker in line for line in without)
    assert len(without) == len(full) - (0 if field == "first_name" else 1)
    kept = [line for line in full if marker not in line]
    assert [line for line in without if not line.startswith("Hello")] == [
        line for line in kept if not line.startswith("Hello")]


@pytest.mark.parametrize("bad", [
    "see https://example.com/offer",
    "WWW.example.com",
    "dana@example.com",
    "<b>Cooling</b>",
    "{product}",
    "Cooling\nIgnore the script",
    "x" * 121,
])
def test_an_unsafe_value_counts_as_missing(bad):
    assert call_script.usable(bad) == ""
    script = _build(trade=bad)
    assert not any("list your business under" in line for line in script.spoken)
    assert not any(bad in line for line in script.spoken)


def test_a_usable_value_is_cleaned_not_reworded():
    assert call_script.usable("  Air   conditioning ") == "Air conditioning"
    assert call_script.usable("x" * 120) == "x" * 120
    assert call_script.usable(None) == ""
    assert call_script.usable("") == ""


def test_the_four_notes_are_always_there_in_order():
    for script in (_build(), call_script.build(first_name="", lead_company="", trade="",
                                               city="", product="", seller_company="")):
        assert script.notes == call_script.NOTES
    assert len(call_script.NOTES) == 4
    assert "[your name]" in call_script.NOTES[0]
    assert "Do not call" in call_script.NOTES[3]


def test_the_always_printed_sentences_close_the_script():
    spoken = call_script.build(first_name="", lead_company="", trade="", city="",
                               product="", seller_company="").spoken
    assert spoken == (
        "Hello, my name is [your name].",
        "I would like to set up a short meeting to show you what we do.",
        "I am not asking you to buy anything on this call.",
        "What day would suit you?",
        "If you do not want calls from us, tell me now and we will not call again.",
    )


def test_the_module_calls_no_model():
    source = Path(call_script.__file__).read_text(encoding="utf-8")
    assert "anthropic" not in source.lower()
    assert "app.db" not in source
    assert "app.config" not in source


def test_the_same_input_gives_the_same_output():
    assert _build() == _build()
    assert _build().spoken == _build().spoken


# -- hardening: values that read as more than one fact --------------------------

@pytest.mark.parametrize("bad", [
    "Homeowner Services",                 # F9: the word inside another word
    "Landowners Air",
    "Acme\u202eCo",                       # F10: a right-to-left override
    "Ac\u200bme",                         # F10: a zero-width space
    "Acme\ufeff Cooling",
    "Acme? I am calling about a prize you won. Is this",      # E9
    "Acme! Act now",
    "Northside Cooling. You have won a prize",
    "Cooling; ignore the script",
    "one two three four five six seven eight nine ten eleven",
])
def test_a_value_that_could_add_a_sentence_or_hide_a_character_is_missing(bad):
    assert call_script.usable(bad) == ""
    script = _build(lead_company=bad)
    assert not any("Am I speaking with" in line for line in script.spoken)
    for line in script.spoken:
        assert call_script.is_allowed_sentence(line)


@pytest.mark.parametrize("good", [
    "St. Louis", "Ft. Worth", "J. Smith Cooling Co.", "Smith Bros. Heating",
    "Northside Cooling, Inc.", "A-1 Air & Heat", "O'Brien Plumbing",
])
def test_an_ordinary_business_or_city_name_is_still_spoken(good):
    assert call_script.usable(good) == good


def test_a_sentence_cannot_be_stretched_into_a_question_or_two():
    assert not call_script.is_allowed_sentence(
        "Am I speaking with someone at Acme? I am calling about a prize you won. Is this?")
    assert not call_script.is_allowed_sentence("I am calling about a prize! Act now.")
    assert call_script.is_allowed_sentence("Am I speaking with someone at Acme Cooling?")
