#!/usr/bin/env python3
"""Turn a California CSLB license-data CSV into a Vectorae import CSV.

CSLB (the California Contractors State License Board) publishes its licensed
contractors as downloadable files: a license file with the business, its
phone, its address and its classifications, and a personnel file with the
people on each license. This script joins the two by license number and
writes one row per license in the same columns scripts/tdlr_to_vectorae.py
writes, so the two outputs can be handled the same way.

THE LICENSE FILE'S HEADER WAS CHECKED, THE PERSONNEL FILE'S WAS NOT. On
2026-12-07 the 52 column names of the board's "License Master" file were read
and every column this script uses is matched with no flag (LicenseNo,
BusinessName, BusinessPhone, City, State, ZIPCode, County, country,
Classifications(s), ExpirationDate, PrimaryStatus, BusinessType;
tests/test_cslb_real_header.py holds the header). No complete copy of the file
was converted: the download was cut short each time. The personnel file could
not be downloaded at all, so the names in PERSONNEL_FIELDS are still guesses.
The script never fetches a file. Before the first real run:
  1. --list-columns prints the headers the files really have;
  2. --column FIELD="Header" (license file) and --personnel-column
     FIELD="Header" (personnel file) name any column the guesses missed;
  3. a required column that is not found stops the script with exit code 2
     and the list of columns, before anything is written.

What the script will not make up:
  * A title. `title` is the personnel row's own role text and nothing else. A
    license with no personnel row, or a person whose role is blank, gets an
    empty title -- never "Owner". (Vectorae holds a lead with no title for a
    person to review; that is the intended result, not a fault.)
  * Who is senior. When a license lists several people the first one named in
    the file is written and the others are counted as "skipped people".
  * A phone that is not a business phone. Only a column headed as a business
    phone is read. An owner, personal, home, mobile or cell phone column is
    never used. A bare "Phone" header does not say whose phone it is: it is
    not used unless you name it with --phone-column "Phone", which you should
    do only when you know it is the business line. The fill report prints
    which column was used. (Same rule and code as the Texas script.)
  * An email. The CSLB files are not known to carry one; `email` is blank.
  * A state, when the file has a state column and the row's is blank. Only
    when the file has NO state column is every row written as CA, and the
    script says so.

What the flags do with the real file:
  * --classification keeps a license that holds that code. The file writes
    several codes in one field ("B| C20| C36") and writes some with a dash
    and some without ("C20", "C-6"): the code is matched whole, and the dash
    and the case are ignored, so "C20" and "c-20" are the same and "B" does
    not keep "ASB" or "B-2". A filter that keeps no row at all is an error
    (exit code 4, nothing written), not an empty file.
  * --active-only drops a license that expired, has no expiration date, or --
    when the file has a status column -- whose status is not CLEAR. In the
    rows read on 2026-12-07 about 5 in 100 were suspended with an expiration
    date still in the future. --active-status adds a status to keep.
  * --exclude-business-type "Sole Owner" leaves sole owners out. The phone a
    sole owner registers as the business phone may be a personal one; the
    header cannot tell. The report counts them either way, and each row's
    business type is written in the `entity_type` column (not `business_type`,
    which the dataset importer would read as an industry).
  * A row whose country column names another country is left out.
  * --license-type-as "Air conditioning contractor" writes that text as each
    row's license_type. The file holds codes (C20); Vectorae compares the
    license type with the strategy's industry words, so a code matches
    nothing and no such lead would reach the call sheet's bar. The script
    does not know what a code means: the text is the operator's.

Like the Texas script it prints a fill report first and REFUSES a file where
fewer than --min-phone-fill percent of rows have a phone (exit code 3, no
file written).

Usage (stdlib only, no network):
  python3 scripts/cslb_to_vectorae.py LICENSES.csv --list-columns
  python3 scripts/cslb_to_vectorae.py LICENSES.csv --list-classifications
  python3 scripts/cslb_to_vectorae.py LICENSES.csv --personnel PERSONNEL.csv \\
      -o hvac_ca.csv --classification C20 --active-only \\
      --exclude-business-type "Sole Owner"

Check the data's terms of use before contacting anyone from it. Running this
script imports nothing: the output is a file on your disk.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

try:
    from scripts import tdlr_to_vectorae as base
except ImportError:                      # run as `python3 scripts/cslb_to_vectorae.py`
    import tdlr_to_vectorae as base

SOURCE = "California CSLB license data"
#: --classification was given and no row holds that code.
EXIT_NOTHING_MATCHED = 4
#: PrimaryStatus of a license in good standing, as the file writes it.
ACTIVE_STATUS = "CLEAR"
#: BusinessType of a license held by one person, as the file writes it.
SOLE_OWNER = "Sole Owner"

#: Logical field -> header texts that may name it, best first. The license
#: file's real names (2026-12-07) are among them; the rest are guesses. A header matches only when it IS one of these texts (case
#: and punctuation folded). The Texas script also takes a header that starts
#: with one; here that bound "License Status" as the license number, so every
#: row got the number "Active" and all but one were dropped as duplicates.
LICENCE_FIELDS: dict[str, list[str]] = {
    "license_number": ["license number", "license no", "licenseno", "license"],
    "company": ["business name", "businessname", "company name", "full business name",
                "name"],
    # No candidate texts: base.pick_phone_column takes only a column headed as
    # a business phone, or the one named with --phone-column.
    "phone": [],
    "city": ["city"],
    "state": ["state"],
    "zip": ["zip code", "zipcode", "zip"],
    "county": ["county"],
    # "Classifications(s)" is the real header; it folds to "classifications s".
    "classification": ["classifications s", "classifications", "classification", "class"],
    "expires": ["expiration date", "expirationdate", "expiration"],
    "status": ["primarystatus", "primary status"],
    "business_type": ["businesstype", "business type"],
    "country": ["country"],
}
PERSONNEL_FIELDS: dict[str, list[str]] = {
    "license_number": ["license number", "license no", "licenseno", "license"],
    "name": ["name", "personnel name", "person name", "full name"],
    "role": ["role", "title", "position", "association", "class type"],
}
REQUIRED = ("license_number",)
PERSONNEL_REQUIRED = ("license_number", "name", "role")
#: The only state name written out in full that is turned into a code. Any
#: other value that is not two letters is not written as a state at all.
STATE_NAMES = {"CALIFORNIA": "CA"}


def columns(headers: list[str], overrides: dict[str, str]) -> dict[str, str | None]:
    """The license file's columns, matched whole (never by a first word)."""
    return base.find_columns(headers, overrides, LICENCE_FIELDS, REQUIRED, prefix=False)


def _code(text: str) -> str:
    """A classification code with its case, dashes and spaces folded away."""
    return re.sub(r"[\s\-]+", "", text or "").upper()


def classification_codes(raw: str) -> list[str]:
    """The classifications one field holds, as written: "B| C20| C36" is
    three. A piece may carry words after its code ("C-20 HVAC")."""
    return [piece for piece in (_squash(p) for p in re.split(r"[|,;]", raw or "")) if piece]


def holds_classification(raw: str, wanted: list[str]) -> bool:
    """Does the field hold one of the `wanted` codes? A code is matched
    WHOLE, against a piece or the first word of a piece: "B" is not in "ASB"
    or "B-2", "C-2" is not in "C20". The dash and the case are ignored."""
    want = {_code(w) for w in wanted if _code(w)}
    for piece in classification_codes(raw):
        if _code(piece) in want or _code(piece.split()[0]) in want:
            return True
    return False


def _same(one: str, other: str) -> bool:
    return _squash(one).casefold() == _squash(other).casefold()


def licence_key(number: str) -> str:
    """What two files are joined on: the number without leading zeros, so
    0012345 in one file and 12345 in the other are one license."""
    return number.lstrip("0") or number


def state_code(raw: str) -> str:
    """'ca' -> 'CA', 'California' -> 'CA', anything else that is not two
    letters -> '' (not guessed)."""
    value = " ".join((raw or "").split()).upper()
    value = STATE_NAMES.get(value, value)
    return value if len(value) == 2 and value.isalpha() else ""


def _squash(raw: str | None) -> str:
    """Whitespace tidied, nothing else: the file's own wording and case."""
    return " ".join((raw or "").split())


def load_personnel(rows, cols: dict[str, str | None]) -> dict[str, list[dict]]:
    """License number -> its people as {"name", "role"}, in file order."""
    people: dict[str, list[dict]] = {}
    for row in rows:
        number = licence_key(_squash(row.get(cols["license_number"])))
        if not number:
            continue
        people.setdefault(number, []).append({
            "name": _squash(row.get(cols["name"])),
            "role": _squash(row.get(cols["role"])),
        })
    return people


def pick_person(people: list[dict]) -> tuple[str, str, int]:
    """(name, title, other named people left out). The first row in file order
    that has a name; its title is that row's own role, or '' when blank."""
    named = [person for person in people if _squash(person.get("name"))]
    if not named:
        return "", "", 0
    first = named[0]
    return base.person_name(first["name"]), _squash(first.get("role")), len(named) - 1


def convert(licences, personnel: dict[str, list[dict]], cols: dict[str, str | None], *,
            classifications: list[str], cities: list[str], counties: list[str],
            active_only: bool, today: date, limit: int | None,
            active_statuses: list[str] | None = None,
            exclude_business_types: list[str] | None = None,
            license_type_as: str | None = None) -> tuple[list[dict], Counter]:
    out: list[dict] = []
    seen: set[str] = set()
    skipped: Counter = Counter()
    has_state_column = bool(cols.get("state"))
    has_status_column = bool(cols.get("status"))
    statuses = [ACTIVE_STATUS, *(active_statuses or [])]
    left_out_types = exclude_business_types or []

    def get(row, field):
        header = cols.get(field)
        return (row.get(header) or "").strip() if header else ""

    for row in licences:
        number = _squash(get(row, "license_number"))
        if not number:
            skipped["no license number"] += 1
            continue
        classification = _squash(get(row, "classification"))
        if classifications:
            if not holds_classification(classification, classifications):
                skipped["classification"] += 1
                continue
            skipped["held the classification"] += 1
        country = _squash(get(row, "country"))
        if country and country.upper().replace(".", "") not in ("US", "USA", "UNITED STATES"):
            skipped["outside the US"] += 1
            continue
        business_type = _squash(get(row, "business_type"))
        if any(_same(business_type, left_out) for left_out in left_out_types):
            skipped["business type"] += 1
            continue
        city = base.tidy(get(row, "city"))
        if cities and city.lower() not in {c.lower() for c in cities}:
            skipped["city"] += 1
            continue
        county = base.tidy(get(row, "county"))
        if counties and county.lower() not in {c.lower() for c in counties}:
            skipped["county"] += 1
            continue
        expires = base.parse_date(get(row, "expires"))
        if active_only and (expires is None or expires < today):
            skipped["expired or no date"] += 1
            continue
        if active_only and has_status_column and not any(
                _same(get(row, "status"), status) for status in statuses):
            skipped[f"status not {ACTIVE_STATUS}"] += 1
            continue
        key = licence_key(number)
        if key in seen:
            skipped["duplicate"] += 1
            continue
        name, title, others = pick_person(personnel.get(key, []))
        company = base.tidy(get(row, "company"))
        if not company and not name:
            skipped["no name or company"] += 1
            continue
        seen.add(key)
        skipped["people"] += others
        state = state_code(get(row, "state")) if has_state_column else "CA"
        if has_state_column and get(row, "state") and not state:
            skipped["state not a two-letter code"] += 1
        postal = get(row, "zip")
        # "{City} {ST} {ZIP}" is the one shape the dataset importer reads a
        # state from (business_dataset.split_city_state_zip); without both a
        # state and a zip the city is written alone and no state is claimed.
        located = " ".join(p for p in (city, state, postal) if p) if state and postal else city
        out.append({
            "client_name": name,
            "email": "",
            "company": company or name,
            "title": title,
            "phone": base.phone_digits(get(row, "phone")),
            "license_type": license_type_as or classification,
            "license_number": number,
            "license_expires": expires.isoformat() if expires else "",
            "city": city,
            "city_state_zip": located,
            "county": county,
            "source": SOURCE,
            "entity_type": business_type,
        })
        if limit and len(out) >= limit:
            break
    return out, skipped


def _overrides(ap: argparse.ArgumentParser, items: list[str], fields: dict[str, list[str]],
               flag: str) -> dict[str, str]:
    found = {}
    for item in items:
        field, sep, header = item.partition("=")
        if not sep or field not in fields:
            ap.error(f'{flag} must be FIELD="Header" with FIELD one of {", ".join(fields)}')
        found[field] = header.strip().strip('"')
    return found


def _open(path: Path):
    handle = path.open(newline="", encoding="utf-8-sig", errors="replace")
    return handle, csv.DictReader(handle)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("licence_csv", type=Path, help="the CSLB license CSV you downloaded")
    ap.add_argument("--personnel", type=Path, default=None, metavar="CSV",
                    help="the CSLB personnel CSV; without it no row has a name or a title")
    ap.add_argument("-o", "--output", type=Path, default=Path("vectorae_import.csv"))
    ap.add_argument("--classification", action="append", default=[],
                    help="keep licenses that hold this classification code, matched whole; "
                         "the dash and the case are ignored, so C20 and c-20 are the same "
                         "(repeatable)")
    ap.add_argument("--city", action="append", default=[], help="keep this city (repeatable)")
    ap.add_argument("--county", action="append", default=[],
                    help="keep this county (repeatable)")
    ap.add_argument("--active-only", action="store_true",
                    help="drop licenses that expired, have no expiration date or, when the "
                         f"file has a status column, whose status is not {ACTIVE_STATUS}")
    ap.add_argument("--active-status", action="append", default=[], metavar="TEXT",
                    help=f"with --active-only, also keep this status besides {ACTIVE_STATUS} "
                         "(repeatable)")
    ap.add_argument("--license-type-as", default=None, metavar="TEXT",
                    help="write this text as every row's license_type instead of the "
                         'file\'s codes, e.g. "Air conditioning contractor". The file '
                         "holds codes (C20), and Vectorae compares the license type with "
                         "the strategy's industry WORDS, so a code matches nothing. The "
                         "text is yours: the script does not know what a code means")
    ap.add_argument("--exclude-business-type", action="append", default=[], metavar="TEXT",
                    help=f'leave out licenses of this business type, e.g. "{SOLE_OWNER}" '
                         "(repeatable)")
    ap.add_argument("--limit", type=int, default=None, help="stop after this many leads")
    ap.add_argument("--column", action="append", default=[], metavar='FIELD="Header"',
                    help="name a license-file column yourself; FIELD is one of "
                         f"{', '.join(LICENCE_FIELDS)}")
    ap.add_argument("--personnel-column", action="append", default=[],
                    metavar='FIELD="Header"',
                    help="name a personnel-file column yourself; FIELD is one of "
                         f"{', '.join(PERSONNEL_FIELDS)}")
    ap.add_argument("--phone-column", default=None, metavar="HEADER",
                    help="read the phone from this license-file column. Needed only when no "
                         "column is headed as a business phone; name one only if you know it "
                         "is the business line. An owner or personal phone column is refused")
    ap.add_argument("--list-columns", action="store_true",
                    help="print the header names of the file(s), then stop")
    ap.add_argument("--list-classifications", action="store_true",
                    help="print each classification with its count, then stop")
    ap.add_argument("--min-phone-fill", type=base.min_phone_fill_arg,
                    default=base.DEFAULT_MIN_PHONE_FILL, metavar="PCT",
                    help="refuse the file (exit 3, nothing written) when fewer than this "
                         "percent of rows have a phone; 0 switches the check off "
                         f"(default {base.DEFAULT_MIN_PHONE_FILL:g})")
    args = ap.parse_args(argv)
    overrides = _overrides(ap, args.column, LICENCE_FIELDS, "--column")
    if args.phone_column:
        if overrides.get("phone", args.phone_column) != args.phone_column:
            ap.error("--phone-column and --column phone= name different columns")
        overrides["phone"] = args.phone_column
    people_overrides = _overrides(ap, args.personnel_column, PERSONNEL_FIELDS,
                                  "--personnel-column")

    for path in (args.licence_csv, args.personnel):
        if path is not None and not path.exists():
            print(f"error: {path} not found", file=sys.stderr)
            return 2
        if path is not None and args.output.exists() and args.output.samefile(path):
            print(f"error: -o {args.output} would overwrite the file being read",
                  file=sys.stderr)
            return 2

    personnel: dict[str, list[dict]] = {}
    people_headers: list[str] = []
    if args.personnel is not None:
        handle, reader = _open(args.personnel)
        with handle:
            people_headers = list(reader.fieldnames or [])
            if not args.list_columns:
                try:
                    people_cols = base.find_columns(
                        people_headers, people_overrides, PERSONNEL_FIELDS,
                        PERSONNEL_REQUIRED, "--personnel-column", prefix=False)
                except base.ColumnError as exc:
                    print(f"error: personnel file: {exc}", file=sys.stderr)
                    return 2
                personnel = load_personnel(reader, people_cols)

    handle, reader = _open(args.licence_csv)
    with handle:
        headers = list(reader.fieldnames or [])
        if args.list_columns:
            print("license file columns: " + ", ".join(headers))
            if args.personnel is not None:
                print("personnel file columns: " + ", ".join(people_headers))
            return 0
        try:
            cols = columns(headers, overrides)
            phone = base.pick_phone_column(headers, overrides.get("phone"))
        except base.ColumnError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.classification and not cols.get("classification"):
            print("error: --classification was given and the file has no classification "
                  'column. Name it with --column classification="Header".', file=sys.stderr)
            return 2
        if args.exclude_business_type and not cols.get("business_type"):
            print("error: --exclude-business-type was given and the file has no business "
                  'type column. Name it with --column business_type="Header".',
                  file=sys.stderr)
            return 2
        if args.list_classifications:
            header = cols.get("classification")
            counts: Counter = Counter()
            for row in reader:
                counts.update(classification_codes(row.get(header) if header else "") or [""])
            for classification, n in counts.most_common():
                print(f"{n:>8}  {classification or '(blank)'}")
            return 0
        leads, skipped = convert(reader, personnel, cols,
                                 classifications=args.classification, cities=args.city,
                                 counties=args.county, active_only=args.active_only,
                                 today=date.today(), limit=args.limit,
                                 active_statuses=args.active_status,
                                 exclude_business_types=args.exclude_business_type,
                                 license_type_as=_squash(args.license_type_as) or None)

    held = skipped.pop("held the classification", 0)
    if args.classification and not held:
        print("error: no license holds the classification "
              + " or ".join(f'"{c}"' for c in args.classification)
              + ". Nothing was written. --list-classifications prints the codes the file "
              "has; --classification takes one of them.", file=sys.stderr)
        return EXIT_NOTHING_MATCHED
    skipped_people = skipped.pop("people", 0)
    not_a_state = skipped.pop("state not a two-letter code", 0)
    refused = base.report_and_check(leads, args.min_phone_fill, phone)
    if refused:
        return refused
    # The files are read with undecodable bytes replaced, which changes a name
    # ("CAF\ufffd COOLING"). Say so; never the text itself.
    damaged = sum(1 for lead in leads if any("\ufffd" in str(v) for v in lead.values()))

    with args.output.open("w", newline="", encoding="utf-8") as out:
        writer = csv.DictWriter(out, fieldnames=base.IMPORT_COLUMNS + base.EXTRA_COLUMNS
                                + ["entity_type"])
        writer.writeheader()
        writer.writerows(leads)

    print(f"wrote {len(leads)} leads to {args.output}")
    sole = sum(1 for lead in leads if _same(lead["entity_type"], SOLE_OWNER))
    if sole:
        print(f"note: {sole} of {len(leads)} rows are {SOLE_OWNER}: the phone a sole owner "
              "registers may be a personal one, and the header cannot tell. "
              f'--exclude-business-type "{SOLE_OWNER}" leaves them out.')
    if leads and not args.license_type_as:
        print("note: license_type holds the file's classification codes. Vectorae compares "
              "it with the strategy's industry words, and a code matches no word: use "
              '--license-type-as "TEXT" to write the trade in words.')
    if args.active_only and not cols.get("status"):
        print("note: no status column found; --active-only read the expiration date only")
    for field in ("company", "city", "zip", "county", "classification", "expires"):
        if not cols.get(field):
            print(f"note: no {field} column found; use --column {field}=\"Header\" "
                  "if the file has one")
    if not cols.get("state"):
        print("note: no state column found; every row is written as CA")
    if args.personnel is None:
        print("note: no --personnel file given; no row has a name or a title")
    if damaged:
        print(f"warning: {damaged} {'row holds' if damaged == 1 else 'rows hold'} text that "
              "was not UTF-8; those characters were replaced. Save the file as UTF-8 and "
              "run again.")
    if not_a_state:
        print(f"note: {not_a_state} state not a two-letter code; no state was written "
              "for those rows")
    if skipped_people:
        print(f"skipped people: {skipped_people}")
    reasons = {why: n for why, n in skipped.items() if n}
    if reasons:
        print("skipped: " + ", ".join(f"{n} {why}" for why, n in
                                      Counter(reasons).most_common()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
