"""The dataset importer and personal phone columns
(docs/features/licence-registry-sources.md, "Business phones only").

Found 2026-12-07: a CSV handed straight to the importer, not through a
converter, kept every source column in `business_records.raw_json`, so an
"Owner Phone" or "Owner Mobile" value was stored even though it is never
read as the lead's phone; "Contact Phone" was taken as the phone with nobody
naming it; and a column mapping could name an owner's phone as the phone.

Offline; made-up names and 555-01xx numbers (R-S5).
"""
from __future__ import annotations

import re

import pytest

from app.services import business_dataset as bd
from scripts import tdlr_to_vectorae as tdlr

PERSONAL = ["Owner Phone", "Owner Mobile", "OWNER_CELL", "Home Phone", "HomePhone",
            "Personal Phone Number", "Cell", "Mobile Phone", "Business Owner Phone",
            "Business Mobile", "Residence Telephone", "Spouse Phone", "Owner Ph",
            "Principal Telephone", "Qualifier Cell", "Emergency Phone"]
KEPT = ["Business Name", "Owner Name", "Phone", "Business Phone", "State", "License Type",
        "Title", "Owner Title", "Home Improvement Class", "Cellar Works Category",
        "Business Phone Ext", "Fax", "Office Phone", "Owner Phone Type"]
#: Read as a personal phone though it is not one: "mobile" is a phone word and
#: a personal word. A column so headed is not stored. Pinned, not wanted.
MISREAD = ["Mobile Home Installer"]


def digits(value: object) -> str:
    return re.sub(r"\D", "", str(value))


def test_an_owners_phone_is_not_stored_with_the_raw_row():
    columns = ["Business Name", "Owner Name", "Phone", "Owner Phone", "Owner Mobile", "State"]
    row = {"Business Name": "Sample Air LLC", "Owner Name": "Dana Rivers",
           "Phone": "512-555-0142", "Owner Phone": "512-555-0199",
           "Owner Mobile": "512-555-0100", "State": "TX"}

    record = bd.normalise(row, bd.map_columns(columns))

    stored = digits(record["raw_json"])
    assert "5125550199" not in stored and "5125550100" not in stored
    assert set(record["raw_json"]) == {"Business Name", "Owner Name", "Phone", "State"}
    assert digits(record["phone"]).endswith("5125550142")


@pytest.mark.parametrize("header", PERSONAL)
def test_a_personal_phone_header_is_recognised(header):
    assert bd.is_personal_phone_column(header) is True
    assert "x" not in bd.normalise({"Business Name": "Sample Air LLC", header: "x"},
                                   {"business_name": "Business Name"})["raw_json"].values()


@pytest.mark.parametrize("header", KEPT)
def test_any_other_column_is_still_stored(header):
    assert bd.is_personal_phone_column(header) is False


@pytest.mark.parametrize("header", MISREAD)
def test_a_header_made_of_a_phone_word_and_a_personal_word_is_misread(header):
    assert bd.is_personal_phone_column(header) is True


@pytest.mark.parametrize("header", PERSONAL + KEPT + MISREAD)
def test_the_importer_and_the_converters_agree_on_what_is_personal(header):
    assert bd.is_personal_phone_column(header) == (tdlr.phone_kind(header) == "personal")


def test_the_row_hash_used_as_a_key_is_unchanged():
    # The key of a row with no key column is a hash of the WHOLE source row,
    # dropped columns included: changing that would give already-imported
    # rows a new key and import them a second time.
    mapping = {"business_name": "Business Name"}
    one = bd.normalise({"Business Name": "Sample Air LLC", "Owner Phone": "512-555-0199"}, mapping)
    two = bd.normalise({"Business Name": "Sample Air LLC", "Owner Phone": "512-555-0111"}, mapping)

    assert one["external_key"] != two["external_key"]
    assert "512" not in one["external_key"]


@pytest.mark.parametrize("header", ["Owner Phone", "Home Phone", "Business Mobile"])
def test_a_mapping_may_not_name_a_personal_column_as_the_phone(header):
    with pytest.raises(bd.DatasetError, match="owner or personal phone"):
        bd.map_columns(["Business Name", header], {"phone": header})


def test_contact_phone_is_taken_only_when_the_mapping_names_it():
    columns = ["Business Name", "Contact Phone", "State"]

    assert "phone" not in bd.map_columns(columns)
    assert bd.map_columns(columns, {"phone": "Contact Phone"})["phone"] == "Contact Phone"


def test_the_converters_output_column_is_still_read():
    assert bd.map_columns(["company", "client_name", "phone"])["phone"] == "phone"
    assert bd.map_columns(["Business Name", "Business Phone"])["phone"] == "Business Phone"
