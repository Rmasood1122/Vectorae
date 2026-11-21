"""Registry names are not person names, and must not be greeted as one.

Spec: docs/features/person-names.md.

TWO REAL FAULTS, both reproduced from live rows (GAP-LV-03):

1. `person_name` treated ANY comma as "LAST, FIRST", so a company name with
   a legal suffix was swapped instead of tidied:
       'TEXADIA HOME TECHNOLOGIES, LLC' -> 'Llc Texadia Home Technologies'
   That string became `Lead.full_name`, which is both the greeting source
   and the string the email finder searches on.

2. The `lead.first_name` merge token is `full_name.split(' ')[0]`
   (`app/services/message_personalization.py`) -- NOT a column; `leads` has
   no first_name. So any company name in `full_name` produced a greeting:
       'Mccarthy Building Companies Inc.' -> 'Hi Mccarthy'

Fixing (1) alone would leave every lead already stored, and every lead from
the CSV and Apollo paths, still greetable by surname-of-a-company. Both are
fixed, which is why this lives in one module.

Offline and deterministic (R-G6): pure functions, no DB, no model.
"""

from __future__ import annotations

import pytest

from app.services import person_names as pn


class TestPersonNameOnRealPeople:
    """Unchanged behaviour: a registry person really is 'LAST, FIRST'."""

    @pytest.mark.parametrize("raw,expected", [
        ("SMITH, JOHN A", "John A Smith"),
        ("jane doe", "Jane Doe"),
        ("LEE-HO, ANNA", "Anna Lee-Ho"),
        ("McDonald, Ray", "Ray McDonald"),
        ("  ", None),
        (None, None),
    ])
    def test_a_person_is_still_reordered(self, raw, expected):
        assert pn.person_name(raw) == expected


class TestPersonNameOnCompanies:
    """The fault: a legal-form suffix is not a first name."""

    @pytest.mark.parametrize("raw,expected", [
        ("TEXADIA HOME TECHNOLOGIES, LLC", "Texadia Home Technologies LLC"),
        ("SOLAR2SK, LLC", "Solar2sk LLC"),
        ("ACME HVAC, INC", "Acme Hvac INC"),
        ("Bright Spark, Inc.", "Bright Spark Inc."),
        ("NORTH HVAC, L.L.C.", "North Hvac L.L.C."),
        ("SPARK CO, LTD", "Spark CO LTD"),
        ("ACME, LLC, INC", "Acme LLC INC"),
    ])
    def test_a_legal_suffix_is_kept_in_place_not_swapped(self, raw, expected):
        """Kept, not dropped: the surviving legal form is the evidence
        looks_like_company needs. Dropping it left 'SOLAR2SK, LLC' as
        'Solar2sk', which then greeted "Hi Solar2sk"."""
        assert pn.person_name(raw) == expected

    @pytest.mark.parametrize("raw", [
        "TEXADIA HOME TECHNOLOGIES, LLC", "SOLAR2SK, LLC", "ACME HVAC, INC",
        "Bright Spark, Inc.", "NORTH HVAC, L.L.C.", "SPARK CO, LTD",
    ])
    def test_the_result_is_never_greetable(self, raw):
        """The property that actually matters end to end."""
        assert pn.greeting_name(pn.person_name(raw)) == ""

    def test_a_bare_legal_form_is_not_a_name(self):
        assert pn.person_name("LLC") == "LLC"   # no other part to attach it to

    @pytest.mark.parametrize("raw,expected", [
        ("SMITH, J. C.", "J. C. Smith"),
        ("SMITH, J C", "J C Smith"),
        ("OKONKWO, C", "C Okonkwo"),
    ])
    def test_a_first_name_of_initials_is_still_a_person(self, raw, expected):
        """Caught in review, not by luck: an earlier rule ignored single
        letters, so 'J. C.' collapsed to {c} and read as a legal form -- and
        a real person with two initials was left unswapped. Registry owner
        names really are written this way."""
        assert pn.person_name(raw) == expected

    @pytest.mark.parametrize("raw,expected", [
        ("ACME, CO LTD", "Acme CO LTD"),
        ("ACME, CO. LTD.", "Acme CO. LTD."),
    ])
    def test_a_multi_word_legal_form_is_still_a_legal_form(self, raw, expected):
        """The counterpart: every word a legal form means the whole part is
        one, which is what keeps 'CO LTD' from being read as a surname."""
        assert pn.person_name(raw) == expected
        assert pn.greeting_name(pn.person_name(raw)) == ""

    def test_three_unrelated_parts_are_joined_not_guessed(self):
        """No rule says which of three comma parts is the surname."""
        assert pn.person_name("ALPHA, BETA, GAMMA") == "Alpha Beta Gamma"


class TestLooksLikeCompany:
    @pytest.mark.parametrize("name", [
        "Texadia Home Technologies",
        "Mccarthy Building Companies Inc.",
        "Cool Air Services LLC",
        "Bright Spark Electric",
        "Acme Solutions",
        "Llc Texadia Home Technologies",     # an already-mangled stored row
    ])
    def test_a_company_is_recognised(self, name):
        assert pn.looks_like_company(name) is True

    @pytest.mark.parametrize("name", [
        "John A Smith", "Jane Doe", "Anna Lee-Ho", "Ray McDonald", "Sara Khan",
    ])
    def test_a_person_is_not(self, name):
        assert pn.looks_like_company(name) is False

    def test_nothing_is_not_a_company(self):
        assert pn.looks_like_company(None) is False
        assert pn.looks_like_company("") is False


class TestGreetingName:
    """What the `lead.first_name` merge token may say."""

    @pytest.mark.parametrize("full_name,expected", [
        ("John A Smith", "John"),
        ("Jane Doe", "Jane"),
        ("Ray McDonald", "Ray"),
    ])
    def test_a_person_is_greeted_by_first_name(self, full_name, expected):
        assert pn.greeting_name(full_name) == expected

    @pytest.mark.parametrize("full_name", [
        "Llc Texadia Home Technologies",      # "Hi Llc"
        "Mccarthy Building Companies Inc.",   # "Hi Mccarthy"
        "Texadia Home Technologies",          # "Hi Texadia"
        "Cool Air Services LLC",
        None,
        "",
        "   ",
    ])
    def test_a_company_is_not_greeted_at_all(self, full_name):
        """Empty is SAFE here: message_personalization degrades an empty lead
        field to a model brief rather than rendering an empty variable
        (app/services/message_personalization.py), and a variable that cannot
        be filled raises -- so this fails closed, never 'Hi ,'."""
        assert pn.greeting_name(full_name) == ""


class TestTheDomainLookupShimStillWorks:
    """`domain_lookup.person_name` has two live callers
    (`dataset_lead_source`, `scripts/tdlr_to_vectorae.py`) and its own tests;
    it re-exports this module so both keep working (the M-31 shim pattern)."""

    def test_it_is_the_same_function(self):
        from app.services import domain_lookup

        assert domain_lookup.person_name is pn.person_name


class TestTheMergeTokenUsesIt:
    """`lead.first_name` is the token a template renders, and it is derived
    from full_name -- `leads` has no first_name column."""

    def _render(self, full_name):
        from app.db import models as m
        from app.services.message_personalization import _LEAD_FIELDS

        return _LEAD_FIELDS["lead.first_name"](m.Lead(full_name=full_name))

    def test_a_person_still_renders_a_first_name(self):
        assert self._render("John A Smith") == "John"

    @pytest.mark.parametrize("full_name", [
        "Llc Texadia Home Technologies",
        "Mccarthy Building Companies Inc.",
        "Cool Air Services LLC",
    ])
    def test_a_company_renders_nothing(self, full_name):
        assert self._render(full_name) == ""
