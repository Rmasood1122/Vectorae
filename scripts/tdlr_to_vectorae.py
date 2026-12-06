#!/usr/bin/env python3
"""Turn a Texas TDLR license-data CSV into a Vectorae bulk-import CSV.

TDLR (Texas Department of Licensing and Regulation) publishes its license
holders as a downloadable CSV (data.texas.gov, "TDLR - All Licenses"). This
script picks the contractors you want (license type, city, county, still
licensed) and writes them in the columns the strategy page's Bulk Import
reads: client_name, email, company, title, phone -- plus the license details
as extra columns, which the import keeps with each row.

The license data is not known to carry email addresses. Rows without one are
still written, with `email` left blank, so you can fill emails in (from the
company's website or Google Business Profile) and upload the same file. The
import skips any row whose email is still blank.

The TDLR file's exact column names were not checked when this was written, so
columns are found by their header text (see FIELDS). If a column is not found
the script says which, and --column FIELD="Exact Header" names it.

Usage (stdlib only, no network):
  python3 scripts/tdlr_to_vectorae.py TDLR.csv --list-license-types
  python3 scripts/tdlr_to_vectorae.py TDLR.csv -o hvac_houston.csv \\
      --license-type "air conditioning" --city houston --city dallas --active-only

Before anything is written the script prints a fill report (how many rows
have a phone, a name, a title, a state and an email, and each license type
with its count) and REFUSES a file where fewer than --min-phone-fill percent
of the rows have a phone: exit code 3, no file written. The leads are for
phone calls, and a registry file with no phones cannot supply them.
--min-phone-fill 0 switches the check off, for the email-fill use above.

Check the data's terms of use before contacting anyone from it. Every message
still goes through Vectorae's compliance checks and daily send approval.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path

#: Vectorae's import columns, in order. `email` is the one the import requires.
IMPORT_COLUMNS = ["client_name", "email", "company", "title", "phone"]
EXTRA_COLUMNS = ["license_type", "license_number", "license_expires", "city",
                 # The city field VERBATIM. city_of() strips the state and zip
                 # out of it for the --city filter, and the registry has no
                 # separate state column, so without this the state was lost
                 # at conversion -- and business_dataset infers country="US"
                 # only from a recognised state code (GAP-LV-04).
                 "city_state_zip", "county",
                 "source"]
SOURCE = "Texas TDLR license data"

#: Logical field -> header texts that name it, best first. Headers are compared
#: lower-cased with punctuation folded to spaces ("BUSINESS CITY, STATE ZIP"
#: -> "business city state zip"); a candidate matches a header equal to it,
#: then a header that starts with it.
FIELDS: dict[str, list[str]] = {
    "license_type": ["license type", "license subtype", "type"],
    "license_number": ["license number", "license no", "license"],
    "expires": ["license expiration date", "expiration date", "license expiration",
                "expiration"],
    "company": ["business name", "company name", "company", "dba"],
    "name": ["owner name", "licensee name", "name"],
    "phone": ["business phone", "owner phone number", "owner phone", "phone number",
              "phone"],
    "city": ["business city", "city"],
    "county": ["business county", "county"],
    "email": ["email", "e mail", "business email", "email address"],
}
REQUIRED = ("license_type",)
#: Exit code when the file is refused for too few phones (2 is a usage error).
EXIT_REFUSED = 3
#: Percent of rows that must carry a phone. A builder's number: the decision
#: behind it says only that a file with "low" phone fill is refused.
DEFAULT_MIN_PHONE_FILL = 50.0
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


class ColumnError(ValueError):
    pass


def norm_header(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split())


def find_columns(headers: list[str], overrides: dict[str, str],
                 fields: dict[str, list[str]] | None = None,
                 required: tuple[str, ...] | None = None,
                 flag: str = "--column", prefix: bool = True) -> dict[str, str | None]:
    """Field -> the CSV header that holds it (None when absent).

    `fields`, `required` and `flag` default to this script's own; another
    converter (scripts/cslb_to_vectorae.py) passes its own. `prefix=False`
    matches a header only when it is, in full, one of the candidate texts: a
    header that merely starts with one ("License Status" for "license") is
    then never taken."""
    fields = FIELDS if fields is None else fields
    required = REQUIRED if required is None else required
    by_norm = {norm_header(h): h for h in headers}
    found: dict[str, str | None] = {}
    used: set[str] = set()
    for field, candidates in fields.items():
        if field in overrides:
            want = overrides[field]
            match = want if want in headers else by_norm.get(norm_header(want))
            if match is None:
                raise ColumnError(f'{flag} {field}="{want}": no such column. '
                                  f"Columns are: {', '.join(headers)}")
            found[field] = match
            used.add(match)
            continue
        match = None
        for cand in candidates:
            exact = by_norm.get(cand)
            if exact and exact not in used:
                match = exact
                break
        if match is None and prefix:
            for cand in candidates:
                match = next((h for n, h in by_norm.items()
                              if n.startswith(cand + " ") and h not in used), None)
                if match:
                    break
        found[field] = match
        if match:
            used.add(match)
    missing = [f for f in required if not found.get(f)]
    if missing:
        raise ColumnError(
            f"Could not find the {', '.join(missing)} column. Columns are: "
            f"{', '.join(headers)}. Name it with {flag} FIELD=\"Header\".")
    return found


def parse_date(text: str) -> date | None:
    text = (text or "").strip()
    for fmt in ("%m%d%Y", "%Y-%m-%d", "%m/%d/%Y", "%Y-%m-%dT%H:%M:%S.%f",
                "%Y-%m-%dT%H:%M:%S", "%m/%d/%y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def person_name(raw: str) -> str:
    """'SMITH, JOHN A' -> 'John A Smith'; 'JANE DOE' -> 'Jane Doe'."""
    raw = " ".join((raw or "").split())
    if not raw:
        return ""
    if raw.count(",") == 1:
        last, first = (p.strip() for p in raw.split(","))
        if last and first:
            raw = f"{first} {last}"
    return raw.title() if raw.isupper() or raw.islower() else raw


def tidy(raw: str) -> str:
    raw = " ".join((raw or "").split())
    return raw.title() if raw.isupper() else raw


def phone_digits(raw: str) -> str:
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return f"+1{digits}" if len(digits) == 10 else ""


def city_of(raw: str) -> str:
    """A TDLR-style 'HOUSTON TX 77002' (city, state, zip in one field) -> 'Houston'."""
    raw = " ".join((raw or "").split())
    raw = re.sub(r",?\s+[A-Z]{2}\s+\d{5}(-\d{4})?$", "", raw)
    return tidy(raw.rstrip(","))


_STATE_ZIP_RE = re.compile(r"[,\s]+([A-Za-z]{2})\s+\d{5}(-\d{4})?$")


def state_of(city_state_zip: str) -> str:
    """'Houston Tx 77002' -> 'TX'; '' when the text does not end in a state and a zip."""
    match = _STATE_ZIP_RE.search(" ".join((city_state_zip or "").split()))
    return match.group(1).upper() if match else ""


def fill_report(leads: list[dict]) -> dict:
    """How full the converted rows are: counts and percentages only."""
    rows = len(leads)

    def pct(test) -> float:
        return 100.0 * sum(1 for lead in leads if test(lead)) / rows if rows else 0.0

    return {
        "rows": rows,
        "phone": pct(lambda lead: lead.get("phone")),
        "name": pct(lambda lead: lead.get("client_name")),
        "title": pct(lambda lead: lead.get("title")),
        "state": pct(lambda lead: state_of(lead.get("city_state_zip", ""))),
        "email": pct(lambda lead: lead.get("email")),
        "license_types": Counter(lead.get("license_type", "") for lead in leads),
    }


def format_report(report: dict) -> str:
    """The report as text: counts, percentages and license-type names. Never a
    phone, a name or an address from a row."""
    rows = report["rows"]
    lines = [f"fill report: {rows} rows"]
    for field in ("phone", "name", "title", "state", "email"):
        lines.append(f"  {field}: {report[field]:.1f}% ({round(report[field] * rows / 100)})")
    lines.append("license types:")
    for ltype, n in report["license_types"].most_common():
        lines.append(f"{n:>8}  {ltype or '(blank)'}")
    return "\n".join(lines)


def refusal(report: dict, min_phone_fill: float) -> str | None:
    """The sentence to refuse with, or None when the file may be written."""
    if not report["rows"] or min_phone_fill <= 0 or report["phone"] >= min_phone_fill:
        return None
    return (f"refused: only {report['phone']:.1f}% of rows have a phone "
            f"(minimum {min_phone_fill:.1f}%). No file was written.")


def min_phone_fill_arg(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number from 0 to 100") from None
    if not 0 <= value <= 100:
        raise argparse.ArgumentTypeError("must be a number from 0 to 100")
    return value


def report_and_check(leads: list[dict], min_phone_fill: float) -> int:
    """Print the fill report; 0 when the file may be written, EXIT_REFUSED when not."""
    report = fill_report(leads)
    print(format_report(report))
    print("Compare these licence types with the strategy's industry words before any import.")
    if min_phone_fill <= 0:
        print("warning: phone check switched off")
    problem = refusal(report, min_phone_fill)
    if problem:
        print(problem, file=sys.stderr)
        return EXIT_REFUSED
    return 0


def _matches_any(value: str, wanted: list[str]) -> bool:
    value = value.lower()
    return any(w.lower() in value for w in wanted)


def convert(rows, cols: dict[str, str | None], *, license_types: list[str],
            cities: list[str], counties: list[str], active_only: bool,
            today: date, limit: int | None) -> tuple[list[dict], Counter]:
    out: list[dict] = []
    seen: set[tuple] = set()
    skipped: Counter = Counter()

    def get(row, field):
        header = cols.get(field)
        return (row.get(header) or "").strip() if header else ""

    for row in rows:
        ltype = get(row, "license_type")
        if license_types and not _matches_any(ltype, license_types):
            skipped["license type"] += 1
            continue
        city = city_of(get(row, "city"))
        if cities and city.lower() not in {c.lower() for c in cities}:
            skipped["city"] += 1
            continue
        county = tidy(get(row, "county"))
        if counties and county.lower() not in {c.lower() for c in counties}:
            skipped["county"] += 1
            continue
        expires = parse_date(get(row, "expires"))
        if active_only and (expires is None or expires < today):
            skipped["expired or no date"] += 1
            continue
        company = tidy(get(row, "company"))
        name = person_name(get(row, "name"))
        if not company and not name:
            skipped["no name or company"] += 1
            continue
        email = get(row, "email").lower()
        if email and not EMAIL_RE.match(email):
            email = ""
        phone = phone_digits(get(row, "phone"))
        key = (email,) if email else (company.lower(), phone or name.lower())
        if key in seen:
            skipped["duplicate"] += 1
            continue
        seen.add(key)
        out.append({
            "client_name": name,
            "email": email,
            "company": company or name,
            "title": "Owner" if name else "",
            "phone": phone,
            "license_type": tidy(ltype),
            "license_number": get(row, "license_number"),
            "license_expires": expires.isoformat() if expires else "",
            "city": city,
            "city_state_zip": tidy(get(row, "city")),
            "county": county,
            "source": SOURCE,
        })
        if limit and len(out) >= limit:
            break
    return out, skipped


def _read(path: Path):
    handle = path.open(newline="", encoding="utf-8-sig", errors="replace")
    return handle, csv.DictReader(handle)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("input", type=Path, help="the TDLR license CSV you downloaded")
    ap.add_argument("-o", "--output", type=Path, default=Path("vectorae_import.csv"))
    ap.add_argument("--license-type", action="append", default=[],
                    help="keep rows whose license type contains this text (repeatable)")
    ap.add_argument("--city", action="append", default=[], help="keep this city (repeatable)")
    ap.add_argument("--county", action="append", default=[],
                    help="keep this county (repeatable)")
    ap.add_argument("--active-only", action="store_true",
                    help="drop licenses that expired or have no expiration date")
    ap.add_argument("--limit", type=int, default=None, help="stop after this many leads")
    ap.add_argument("--column", action="append", default=[], metavar='FIELD="Header"',
                    help=f"name a column yourself; FIELD is one of {', '.join(FIELDS)}")
    ap.add_argument("--list-license-types", action="store_true",
                    help="print each license type with its count, then stop")
    ap.add_argument("--min-phone-fill", type=min_phone_fill_arg,
                    default=DEFAULT_MIN_PHONE_FILL, metavar="PCT",
                    help="refuse the file (exit 3, nothing written) when fewer than this "
                         "percent of rows have a phone; 0 switches the check off "
                         f"(default {DEFAULT_MIN_PHONE_FILL:g})")
    args = ap.parse_args(argv)

    overrides = {}
    for item in args.column:
        field, sep, header = item.partition("=")
        if not sep or field not in FIELDS:
            ap.error(f'--column must be FIELD="Header" with FIELD one of {", ".join(FIELDS)}')
        overrides[field] = header.strip().strip('"')

    if not args.input.exists():
        print(f"error: {args.input} not found", file=sys.stderr)
        return 2
    handle, reader = _read(args.input)
    with handle:
        try:
            cols = find_columns(list(reader.fieldnames or []), overrides)
        except ColumnError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.list_license_types:
            counts = Counter((row.get(cols["license_type"]) or "").strip() for row in reader)
            for ltype, n in counts.most_common():
                print(f"{n:>8}  {ltype}")
            return 0
        leads, skipped = convert(reader, cols, license_types=args.license_type,
                                 cities=args.city, counties=args.county,
                                 active_only=args.active_only, today=date.today(),
                                 limit=args.limit)

    refused = report_and_check(leads, args.min_phone_fill)
    if refused:
        return refused

    with args.output.open("w", newline="", encoding="utf-8") as out:
        writer = csv.DictWriter(out, fieldnames=IMPORT_COLUMNS + EXTRA_COLUMNS)
        writer.writeheader()
        writer.writerows(leads)

    with_email = sum(1 for lead in leads if lead["email"])
    print(f"wrote {len(leads)} leads to {args.output} ({with_email} with an email, "
          f"{len(leads) - with_email} need one)")
    for field in ("company", "name", "phone", "email"):
        if not cols.get(field):
            print(f"note: no {field} column found; use --column {field}=\"Header\" "
                  "if the file has one")
    if skipped:
        print("skipped: " + ", ".join(f"{n} {why}" for why, n in skipped.most_common()))
    if len(leads) - with_email:
        print("next: fill in the email column, then upload the file on the strategy "
              "page (Bulk Import). Rows left blank are skipped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
