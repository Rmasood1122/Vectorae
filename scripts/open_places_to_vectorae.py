#!/usr/bin/env python3
"""Turn an open-data place file into a Vectorae dataset-import CSV.

Three open sources publish places (shops, trades, offices) with a name and,
for some rows, a phone and a website. This script reads ONE of them at a time
and writes one row per place in the columns scripts/tdlr_to_vectorae.py and
scripts/cslb_to_vectorae.py write, plus `website`, `state`, `zip`, `country`,
`source_licence` and `attribution`.

  --source alltheplaces   All The Places (chains and franchises only). CC0-1.0.
  --source osm            OpenStreetMap. ODbL-1.0, share-alike, attribution.
  --source overture       Overture Maps places. Each row names its own source
                          dataset; the licence differs by dataset.

docs/features/open-places-sources.md says what each licence asks for. Keep
the OSM output and the Overture output in SEPARATE datasets.

INPUT. Newline-delimited GeoJSON: one feature per line, plain or .gz. The
file is read one line at a time and never held whole. This script reads no
.osm.pbf and no GeoParquet file: both need a package this repository does
not have, and none is added. Convert off this machine first (for example
with the osmium command-line tool's GeoJSON-sequence export, or with a
Parquet reader's JSON export). THE EXACT EXPORT COMMANDS ARE NOT VERIFIED:
none was run for this script. The script never fetches anything.

PROPERTY NAMES ARE NOT VERIFIED AGAINST A REAL FILE. No sample line of any
of the three sources was read when this was written; the names below are the
ones each project documents. Before a real run:
  1. --list-properties prints the property names the file really has;
  2. compare them with the names here; a property this script does not look
     for is simply not read, and the fill report shows the gap as a low
     percentage, never as an error.
  * alltheplaces: name, phone, website, email, addr:city, addr:state,
    addr:postcode, addr:country, `@spider`, `ref`; the category is the first
    of craft / shop / office / amenity the line carries (`brand` is not read
    as a name).
  * osm: tags name, phone or contact:phone, website or contact:website,
    email or contact:email, addr:*, and craft / shop / office / amenity. The
    record id is read from the feature's `id` or `@id` ("node/123", "n123"),
    or from `@type` + `@id`; a line whose element type cannot be told is
    dropped, not guessed.
  * overture: names.primary, phones[0], websites[0], addresses[0] (locality,
    region, postcode, country), confidence, operating_status, id, sources.
    The category is read from `basic_category`, else from the older
    `categories.primary`: which one a given release carries was NOT checked,
    so both are accepted. No email is read from Overture.

What the script will not make up or pass on:
  * A row with no name is dropped and counted.
  * No contact name and no title is ever written: `client_name` and `title`
    are always blank. (Vectorae holds a lead with no title for a person to
    review; that is the intended result.)
  * Email: written only when the part before the @ is exactly one of info,
    office, contact, sales, hello, service, admin, support AND the part
    after it is not a free-mail provider (FREE_MAIL_DOMAINS: info@gmail.com
    is one person's inbox). Any other address is left out and counted as
    "personal-looking email withheld".
  * Phone: written as published. It is a published business listing phone,
    line type unknown, NOT cleared for any call (GAP-CALL-01); the call
    sheet never shows a phone from one of these files. Only the properties
    in PHONE_PROPERTIES are read; a mobile, home or owner phone property is
    never read. When a property holds several numbers the first is written.
    A value that is not a plain number ("mobile: ...", a formula) is
    withheld and counted.
  * A website is written as published. The dataset importer, not this
    script, refuses a social or directory platform's host as a business's
    domain (app/services/business_dataset.py, _domain).
  * A country or a state the line does not state.
  * A cell that a spreadsheet would run: leading = + - @ are removed from
    every text cell.
  * Overture: a row with confidence under --min-confidence (default 0.7, a
    guess to tune, not a measured number), with no confidence, or whose
    operating_status is missing or not "open" is dropped and counted.

Filters: --state TX (the row's own state), --category plumber (repeatable;
whole words, case ignored: "hvac" keeps "hvac_installer", "plumber" does not
keep "plumbers_merchant"), --country US (default; --country any switches it
off). A row naming another country is dropped. A row naming NO country is
kept, with the country left blank, only when the row itself shows it is in
the United States: a US state code or name AND a US-shaped ZIP or a +1 /
ten-digit phone, and nothing that says otherwise (a + calling code other
than 1, a website under another country's suffix, a postcode that is not a
ZIP). Otherwise it is dropped and counted: "WA" is also Western Australia,
and the dataset importer would label such a row US from its state alone.
With a --country other than US a row naming no country is always dropped.

The record id goes in the `license_number` column, because that is the
column the dataset importer reads the record key from. It is NOT a licence
number: it is atp:<spider>:<ref>, osm:<type>/<id> or overture:<id>, so two
sources can never share a key.

Exit codes: 0 file written; 2 usage error or input not found; 4 no row was
kept (nothing is written and an existing output file is left alone).

The fill report goes to stderr: rows read, kept, dropped by reason, and the
percentage with a phone, a website, a role email and a state. It holds
counts only, never text from a row.

Usage (standard library only, no network):
  python3 scripts/open_places_to_vectorae.py places.geojsonl.gz --source osm \\
      --list-properties
  python3 scripts/open_places_to_vectorae.py places.geojsonl.gz --source osm \\
      --state TX --category plumber --category hvac -o osm_tx_trades.csv

Running this script imports nothing: the output is a file on your disk.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import os
import re
import sys
import zlib
from collections import Counter
from pathlib import Path

try:
    from scripts import tdlr_to_vectorae as base
except ImportError:                      # run as `python3 scripts/open_places_to_vectorae.py`
    import tdlr_to_vectorae as base

SOURCES = ("alltheplaces", "osm", "overture")
#: No row was kept: nothing is written.
EXIT_NOTHING_KEPT = 4
#: A guess to tune. No Overture file was measured against it.
DEFAULT_MIN_CONFIDENCE = 0.7
DEFAULT_LIST_LINES = 1000

OUTPUT_COLUMNS = base.IMPORT_COLUMNS + base.EXTRA_COLUMNS + [
    "website", "state", "zip", "country", "source_licence", "attribution"]

LICENCES = {"alltheplaces": ("CC0-1.0", ""),
            "osm": ("ODbL-1.0", "(c) OpenStreetMap contributors")}
OVERTURE_UNKNOWN = "see Overture release notes"
KEY_PREFIX = {"alltheplaces": "atp", "osm": "osm", "overture": "overture"}

#: The only properties a phone is ever read from, best first.
PHONE_PROPERTIES = {"alltheplaces": ["phone"], "osm": ["phone", "contact:phone"],
                    "overture": ["phones"]}
WEBSITE_PROPERTIES = {"alltheplaces": ["website"], "osm": ["website", "contact:website"],
                      "overture": ["websites"]}
EMAIL_PROPERTIES = {"alltheplaces": ["email"], "osm": ["email", "contact:email"],
                    "overture": []}
#: Tags that say what a place is, best first.
CATEGORY_TAGS = ("craft", "shop", "office", "amenity")
#: The whole list. An address whose local part is not exactly one of these is
#: withheld.
ROLE_LOCAL_PARTS = frozenset({"info", "office", "contact", "sales", "hello", "service",
                              "admin", "support"})
PHONE_LABEL = ("published business listing phone, line type unknown, "
               "NOT cleared for any call (GAP-CALL-01)")

_US_STATE_NAMES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA",
    "colorado": "CO", "connecticut": "CT", "delaware": "DE", "district of columbia": "DC",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL",
    "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA",
    "maine": "ME", "maryland": "MD", "massachusetts": "MA", "michigan": "MI",
    "minnesota": "MN", "mississippi": "MS", "missouri": "MO", "montana": "MT",
    "nebraska": "NE", "nevada": "NV", "new hampshire": "NH", "new jersey": "NJ",
    "new mexico": "NM", "new york": "NY", "north carolina": "NC", "north dakota": "ND",
    "ohio": "OH", "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA",
    "rhode island": "RI", "south carolina": "SC", "south dakota": "SD", "tennessee": "TN",
    "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA", "washington": "WA",
    "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY", "puerto rico": "PR",
}
_US_STATE_CODES = frozenset(_US_STATE_NAMES.values())
_US_WORDS = frozenset({"US", "USA", "UNITED STATES", "UNITED STATES OF AMERICA"})
_OSM_TYPES = {"n": "node", "w": "way", "r": "relation",
              "node": "node", "way": "way", "relation": "relation"}
_EMAIL = re.compile(r"^[a-z0-9._%+-]+@((?:[a-z0-9-]+\.)+[a-z]{2,})$")
#: Providers that hand an address to anyone: a role word in front of one of
#: these is still one person's inbox. Not a complete list of such providers.
FREE_MAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "hotmail.com", "outlook.com",
    "live.com", "msn.com", "aol.com", "icloud.com", "me.com", "mac.com", "proton.me",
    "protonmail.com", "gmx.com", "gmx.net", "mail.com", "zoho.com", "yandex.com",
    "comcast.net", "att.net", "sbcglobal.net", "verizon.net", "bellsouth.net", "cox.net",
    "charter.net", "earthlink.net",
})
#: Two-letter suffixes sold as generic names; any other two-letter suffix
#: than .us is read as another country's.
_GENERIC_CC_SUFFIXES = frozenset({"us", "io", "ai", "co", "me", "tv", "cc", "ly", "fm", "gg",
                                  "to", "ws", "bz", "biz"})
_US_ZIP = re.compile(r"\d{5}(?:-\d{4})?")
_PLAIN_PHONE = re.compile(r"[+(]?\d[\d\s().\-/]*(?:\s*(?:x|ext\.?)\s*\d{1,6})?", re.IGNORECASE)
_FORMULA_START = "=+-@\t\r"
_WRAPPER_LINES = frozenset({"[", "]", "]}", "}", "{"})
_COLLECTION_START = re.compile(r'^\{\s*"type"\s*:\s*"FeatureCollection"')


# --------------------------------------------------------------------------
# Small pure helpers
# --------------------------------------------------------------------------

def squash(value) -> str:
    """Whitespace tidied, nothing else. Anything that is not text is ''."""
    return " ".join(value.split()) if isinstance(value, str) else ""


def first_value(value) -> tuple[str, int]:
    """(the first value, how many more there were). A property may hold one
    text, several joined with ';', or a list."""
    if isinstance(value, list):
        parts = [squash(v) for v in value]
    else:
        parts = [squash(v) for v in squash(value).split(";")]
    parts = [p for p in parts if p]
    return (parts[0], len(parts) - 1) if parts else ("", 0)


def role_email(raw: str) -> str:
    """The address, lower-cased, when its local part is a role name; else ''."""
    text = squash(raw).lower()
    match = _EMAIL.match(text)
    if not match or match.group(1) in FREE_MAIL_DOMAINS:
        return ""
    return text if text.split("@", 1)[0] in ROLE_LOCAL_PARTS else ""


def plain(value: str) -> str:
    """A text cell with the characters a spreadsheet reads as the start of a
    formula removed from its front."""
    return squash(value).lstrip(_FORMULA_START + " ")


def plain_phone(value: str) -> str:
    """The value when it is a number and nothing else (7 to 15 digits), else
    ''. "mobile: 512..." and "=HYPERLINK(...)" are not numbers."""
    text = squash(value)
    digits = re.sub(r"\D", "", text)
    return text if _PLAIN_PHONE.fullmatch(text) and 7 <= len(digits) <= 15 else ""


def website_host(value: str) -> str:
    """The host of a published website value, lower-cased; '' when none can
    be told. Text only: nothing is requested."""
    text = squash(value).lower()
    text = re.sub(r"^[a-z][a-z0-9+.-]*:/*", "", text)        # scheme
    text = re.split(r"[/?#\\\s]", text, maxsplit=1)[0]        # path, query, fragment
    text = text.rsplit("@", 1)[-1]                            # user info
    text = re.sub(r":\d*$", "", text)                         # port
    return text.rstrip(".") if re.fullmatch(r"[a-z0-9.-]+", text) else ""


def us_evidence(state: str, postal: str, phone: str, website: str) -> bool:
    """Does a row that names NO country show, by itself, that it is in the
    United States? Needs a US state AND a ZIP or a +1 / ten-digit phone, and
    nothing that says another country."""
    digits = re.sub(r"\D", "", phone)
    dialled_abroad = (phone.startswith("+") and not digits.startswith("1")) \
        or phone.startswith("00")
    suffix = website_host(website).rsplit(".", 1)[-1]
    foreign_site = len(suffix) == 2 and suffix not in _GENERIC_CC_SUFFIXES
    zip_ok = bool(_US_ZIP.fullmatch(postal))
    if dialled_abroad or foreign_site or (postal and not zip_ok):
        return False
    us_phone = bool(digits) and (len(digits) == 10 or (len(digits) == 11 and digits[0] == "1"))
    return state in _US_STATE_CODES and (zip_ok or us_phone)


def state_code(raw: str) -> str:
    """'tx' / 'Texas' / 'US-TX' -> 'TX'; '' when the text is not a state code
    and not a US state's name (never guessed)."""
    text = squash(raw)
    match = re.fullmatch(r"[A-Za-z]{2}-([A-Za-z]{2,3})", text)
    if match:
        text = match.group(1)
    if len(text) == 2 and text.isalpha():
        return text.upper()
    return _US_STATE_NAMES.get(text.lower().rstrip("."), "")


def country_code(raw: str) -> str:
    text = squash(raw).upper().replace(".", "")
    return "US" if text in _US_WORDS else text


def tokens(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split()


def category_matches(category: str, wanted: list[str]) -> bool:
    """Does the category hold one of the wanted texts as whole words, in
    order? "hvac" is in "hvac_installer"; "plumber" is not in
    "plumbers_merchant"."""
    have = tokens(category)
    for want in wanted:
        need = tokens(want)
        if need and any(have[i:i + len(need)] == need
                        for i in range(len(have) - len(need) + 1)):
            return True
    return False


def tag_category(props: dict) -> str:
    """The first of craft / shop / office / amenity, underscores as spaces.
    A bare "yes" says only which kind of place it is, so the tag's name is
    written."""
    for tag in CATEGORY_TAGS:
        value = squash(props.get(tag))
        if value:
            return tag if value.lower() == "yes" else value.replace("_", " ")
    return ""


def osm_record_id(feature: dict, props: dict) -> str:
    """'node/123', or '' when the element type cannot be told."""
    for raw in (feature.get("id"), props.get("@id"), props.get("id")):
        text = str(raw).strip() if isinstance(raw, (str, int)) else ""
        match = re.fullmatch(r"(node|way|relation|n|w|r)/?(\d+)", text, re.IGNORECASE)
        if match:
            return f"{_OSM_TYPES[match.group(1).lower()]}/{match.group(2)}"
        kind = _OSM_TYPES.get(squash(props.get("@type")).lower())
        if text.isdigit() and kind:
            return f"{kind}/{text}"
    return ""


def overture_licence(sources) -> tuple[str, str]:
    """(licence, attribution) from the row's own `sources` list."""
    if not isinstance(sources, list) or not sources:
        return OVERTURE_UNKNOWN, OVERTURE_UNKNOWN
    datasets: list[str] = []
    licences: list[str] = []
    for entry in sources:
        if not isinstance(entry, dict):
            continue
        for found, key in ((datasets, "dataset"), (licences, "license")):
            value = squash(entry.get(key))
            if value and value not in found:
                found.append(value)
    return ("; ".join(licences) or OVERTURE_UNKNOWN,
            "; ".join(datasets) or OVERTURE_UNKNOWN)


# --------------------------------------------------------------------------
# One line -> one row
# --------------------------------------------------------------------------

def _read_first(props: dict, names: list[str]) -> tuple[str, int]:
    for name in names:
        if base.says_personal(name):      # belt and braces: never a personal line
            continue
        value, more = first_value(props.get(name))
        if value:
            return value, more
    return "", 0


def _tagged(source: str, feature: dict, props: dict) -> dict | str:
    """An All The Places or OpenStreetMap line. A text result is the reason
    the line is dropped."""
    if source == "osm":
        if isinstance(props.get("tags"), dict):
            props = {**props, **props["tags"]}
        record = osm_record_id(feature, props)
    else:
        spider, ref = squash(props.get("@spider")), squash(str(props.get("ref") or ""))
        record = f"{spider}:{ref}" if spider and ref else ""
    licence, attribution = LICENCES[source]
    return {"name": squash(props.get("name")), "record": record,
            "phone": _read_first(props, PHONE_PROPERTIES[source]),
            "website": _read_first(props, WEBSITE_PROPERTIES[source])[0],
            "email": _read_first(props, EMAIL_PROPERTIES[source])[0],
            "city": squash(props.get("addr:city")), "state": squash(props.get("addr:state")),
            "zip": squash(str(props.get("addr:postcode") or "")),
            "country": squash(props.get("addr:country")),
            "category": tag_category(props), "licence": licence, "attribution": attribution}


def _overture(feature: dict, props: dict, min_confidence: float) -> dict | str:
    confidence = props.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) \
            or not 0 <= confidence <= 1:      # NaN and Infinity fail this too
        return "no confidence"
    if confidence < min_confidence:
        return "below --min-confidence"
    status = squash(props.get("operating_status"))
    if not status:
        return "no operating_status"
    if status.lower() != "open":
        return "operating_status not open"
    names = props.get("names")
    addresses = props.get("addresses")
    address = addresses[0] if isinstance(addresses, list) and addresses \
        and isinstance(addresses[0], dict) else {}
    categories = props.get("categories")
    category = squash(props.get("basic_category")) or (
        squash(categories.get("primary")) if isinstance(categories, dict) else "")
    record = props.get("id") or feature.get("id")
    licence, attribution = overture_licence(props.get("sources"))
    return {"name": squash(names.get("primary")) if isinstance(names, dict) else "",
            "record": squash(record) if isinstance(record, str) else "",
            "phone": _read_first(props, PHONE_PROPERTIES["overture"]),
            "website": _read_first(props, WEBSITE_PROPERTIES["overture"])[0],
            "email": "",
            "city": squash(address.get("locality")), "state": squash(address.get("region")),
            "zip": squash(str(address.get("postcode") or "")),
            "country": squash(address.get("country")),
            "category": category.replace("_", " "), "licence": licence,
            "attribution": attribution}


def to_row(source: str, feature: dict, *, min_confidence: float, country: str,
           states: list[str], categories: list[str], counts: Counter) -> dict | str:
    """One parsed line -> an output row, or the reason it is dropped."""
    props = feature.get("properties")
    if not isinstance(props, dict):
        props = feature                   # a flat export: the line is the properties
    place = (_overture(feature, props, min_confidence) if source == "overture"
             else _tagged(source, feature, props))
    if isinstance(place, str):
        return place
    place["name"] = plain(place["name"])
    if not place["name"]:
        return "no name"
    if not place["record"]:
        return "no record id"
    row_country = country_code(place["country"])
    if country and row_country and row_country != country:
        return "other country"
    state = state_code(place["state"])
    if country and not row_country and not (
            country == "US" and us_evidence(state, place["zip"], place["phone"][0],
                                            place["website"])):
        return f"country not stated and the row does not show it is in {country}"
    if states and state not in states:
        return "state"
    if categories and not category_matches(place["category"], categories):
        return "category"
    published = squash(place["email"])
    email = role_email(published)
    if published and not email:
        counts["personal-looking email withheld"] += 1
    published_phone, more_phones = place["phone"]
    phone = plain_phone(published_phone)
    if published_phone and not phone:
        counts["phone that is not a plain number withheld"] += 1
    counts["additional phone numbers not written"] += more_phones
    website = plain(place["website"])
    if place["state"] and not state:
        counts["state not a recognised code (written as published)"] += 1
    city, postal = plain(place["city"]), plain(place["zip"])
    return {
        "client_name": "", "email": email, "company": place["name"], "title": "",
        "phone": phone, "license_type": plain(place["category"]),
        "license_number": f"{KEY_PREFIX[source]}:{place['record']}", "license_expires": "",
        "city": city,
        "city_state_zip": f"{city} {state} {postal}" if city and state and postal else city,
        "county": "", "source": source, "website": website,
        "state": state or plain(place["state"]), "zip": postal, "country": plain(row_country),
        "source_licence": plain(place["licence"]), "attribution": plain(place["attribution"]),
    }


# --------------------------------------------------------------------------
# Reading the file, one line at a time
# --------------------------------------------------------------------------

def open_text(path: Path):
    with path.open("rb") as probe:
        gzipped = probe.read(2) == b"\x1f\x8b"
    if gzipped:
        return gzip.open(path, "rt", encoding="utf-8", errors="replace", newline="")
    return path.open("r", encoding="utf-8-sig", errors="replace", newline="")


def features(path: Path, counts: Counter):
    """Yield each feature of the file. A line that is not a feature is
    counted in `counts`, never raised: a download cut short must not lose
    the rows before the cut."""
    number = last_bad = 0
    with open_text(path) as handle:
        try:
            for number, line in enumerate(handle, 1):
                text = line.strip().lstrip("\x1e").rstrip(",").strip()
                if not text:
                    continue
                if text in _WRAPPER_LINES or (_COLLECTION_START.match(text)
                                              and text.endswith("[")):
                    continue                # a FeatureCollection's first or last line
                try:
                    feature = json.loads(text)
                except (ValueError, RecursionError):
                    feature = None
                if not isinstance(feature, dict):
                    counts["unreadable line"] += 1
                    last_bad = number
                    continue
                if feature.get("type") == "FeatureCollection" \
                        and isinstance(feature.get("features"), list):
                    # A whole collection on one line (the ordinary GeoJSON
                    # shape). It is held in memory: this is the one input the
                    # line-at-a-time promise does not cover.
                    for inner in feature["features"]:
                        if isinstance(inner, dict):
                            yield inner
                        else:
                            counts["unreadable line"] += 1
                    continue
                yield feature
        except (EOFError, zlib.error, gzip.BadGzipFile):
            counts["gzip cut short"] += 1
    if last_bad and last_bad == number:
        counts["last line cut short"] += 1


def list_properties(path: Path, lines: int) -> Counter:
    seen: Counter = Counter()
    for n, feature in enumerate(features(path, Counter()), 1):
        props = feature.get("properties")
        props = props if isinstance(props, dict) else feature
        seen.update(str(key) for key in props)
        if isinstance(props.get("tags"), dict):
            seen.update(str(key) for key in props["tags"])
        if n >= lines:
            break
    return seen


def report(source: str, read: int, kept: int, dropped: Counter, notes: Counter,
           filled: Counter) -> str:
    """The fill report: counts and percentages only, never text from a row."""
    lines = [f"fill report ({source}):", f"  rows read: {read}", f"  rows kept: {kept}"]
    for why, n in dropped.most_common():
        lines.append(f"  dropped, {why}: {n}")
    for field in ("phone", "website", "role email", "state"):
        pct = 100.0 * filled[field] / kept if kept else 0.0
        lines.append(f"  {field}: {pct:.1f}% ({filled[field]})")
    for note, n in sorted(notes.items()):
        if n and note not in ("gzip cut short", "last line cut short"):
            lines.append(f"  {note}: {n}")
    lines.append(f"  phone column: {PHONE_LABEL}")
    if notes["last line cut short"]:
        lines.append("warning: the last line could not be read; the file looks cut short "
                     "(an incomplete download?). Rows before it were kept.")
    if notes["gzip cut short"]:
        lines.append("warning: the gzip stream ended early; the file was cut short "
                     "(an incomplete download?). Rows before the cut were kept.")
    return "\n".join(lines)


def _positive(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        raise argparse.ArgumentTypeError("must be a whole number, 1 or more")
    return value


def _confidence(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number from 0 to 1") from None
    if not 0 <= value <= 1:
        raise argparse.ArgumentTypeError("must be a number from 0 to 1")
    return value


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("places_file", type=Path,
                    help="newline-delimited GeoJSON, plain or .gz, already on your disk")
    ap.add_argument("--source", required=True, choices=SOURCES,
                    help="which project published the file")
    ap.add_argument("-o", "--output", type=Path, default=Path("vectorae_places.csv"))
    ap.add_argument("--state", action="append", default=[], metavar="XX",
                    help="keep rows whose own state is this two-letter code (repeatable)")
    ap.add_argument("--category", action="append", default=[],
                    help="keep rows whose category holds this text as whole words, case "
                         "ignored (repeatable)")
    ap.add_argument("--country", default="US",
                    help="drop rows that name another country; rows naming none are kept "
                         "with the country blank. 'any' switches this off (default US)")
    ap.add_argument("--min-confidence", type=_confidence, default=DEFAULT_MIN_CONFIDENCE,
                    metavar="0..1",
                    help="overture only: drop rows under this confidence "
                         f"(default {DEFAULT_MIN_CONFIDENCE:g}, a guess to tune)")
    ap.add_argument("--limit", type=_positive, default=None,
                    help="stop after this many rows")
    ap.add_argument("--list-properties", nargs="?", type=_positive, const=DEFAULT_LIST_LINES,
                    default=None, metavar="N",
                    help="print the property names seen in the first N lines "
                         f"(default {DEFAULT_LIST_LINES}), then stop")
    args = ap.parse_args(argv)

    src, out = args.places_file, args.output
    if not src.exists():
        print(f"error: {src} not found", file=sys.stderr)
        return 2
    if args.list_properties is not None:
        for name, n in sorted(list_properties(src, args.list_properties).items()):
            print(f"{n:>8}  {name}")
        return 0
    part = out.with_name(out.name + ".part")
    for target in (out, part):
        if target.exists() and target.samefile(src):
            print(f"error: -o {out} would overwrite the file being read", file=sys.stderr)
            return 2
    states = []
    for raw in args.state:
        code = state_code(raw)
        if not code:
            ap.error(f"--state takes a two-letter code or a US state name, not {raw!r}")
        states.append(code)
    country = "" if args.country.strip().lower() == "any" else country_code(args.country)

    notes: Counter = Counter()
    dropped: Counter = Counter()
    filled: Counter = Counter()
    seen: set[str] = set()
    read = kept = 0
    try:
        # errors="replace": a name holding half a character pair (a lone
        # surrogate) is written with a "?" instead of ending the run.
        with part.open("w", newline="", encoding="utf-8", errors="replace") as handle:
            writer = csv.DictWriter(handle, fieldnames=OUTPUT_COLUMNS)
            writer.writeheader()
            for feature in features(src, notes):
                read += 1
                row = to_row(args.source, feature, min_confidence=args.min_confidence,
                             country=country, states=states, categories=args.category,
                             counts=notes)
                if isinstance(row, str):
                    dropped[row] += 1
                    continue
                if row["license_number"] in seen:
                    dropped["duplicate"] += 1
                    continue
                seen.add(row["license_number"])
                writer.writerow(row)
                kept += 1
                filled["phone"] += bool(row["phone"])
                filled["website"] += bool(row["website"])
                filled["role email"] += bool(row["email"])
                filled["state"] += bool(state_code(row["state"]))
                if args.limit and kept >= args.limit:
                    break
    except BaseException:
        part.unlink(missing_ok=True)
        raise

    print(report(args.source, read, kept, dropped, notes, filled), file=sys.stderr)
    if not kept:
        part.unlink(missing_ok=True)
        print("error: no row was kept. Nothing was written. --list-properties prints the "
              "property names the file has; check --source, --state, --category and "
              "--country against them.", file=sys.stderr)
        return EXIT_NOTHING_KEPT
    os.replace(part, out)
    print(f"wrote {kept} rows to {out}", file=sys.stderr)
    if args.source == "osm":
        print("note: OpenStreetMap rows are ODbL-1.0 (attribution and share-alike). Keep "
              "them in a dataset of their own; see docs/features/open-places-sources.md.",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
