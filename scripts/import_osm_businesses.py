#!/usr/bin/env python3
"""Import free business data from OpenStreetMap (via Overpass API) into Vectorae.

Queries the Overpass API (completely free, no API key) for local service businesses
(HVAC, plumbing, electrical, contractors, etc.) by geography and trade type, then
imports the results into the shared business dataset via the admin API.

HOW IT WORKS
  1. Builds an Overpass QL query for the given trades and location (city/state or
     bounding box).
  2. Hits https://overpass-api.de/api/interpreter (free, public, ~1M queries/day).
  3. Streams nodes/ways/relations that match into CSV rows.
  4. Saves a CSV that can be uploaded via POST /admin/datasets/upload  OR
     printed to stdout for review.

TYPICAL USAGE (dry run to preview):
  python3 scripts/import_osm_businesses.py \\
      --city "Houston" --state "TX" \\
      --trades hvac plumbing electrical \\
      --dry-run

  python3 scripts/import_osm_businesses.py \\
      --city "Houston" --state "TX" \\
      --trades hvac plumbing electrical \\
      --out /tmp/houston_contractors.csv

Then upload the CSV at: POST /admin/datasets/upload  (or via the Admin UI).

BOUNDING BOX MODE (more precise, faster):
  python3 scripts/import_osm_businesses.py \\
      --bbox 29.5 -95.9 30.1 -95.1 \\
      --trades hvac plumbing electrical roofing

The bbox argument order is: south west north east (the same order Overpass uses).

WHAT TRADES ARE AVAILABLE
  Run with --list-trades to see all supported trade keywords.
  Custom tags: --tag "craft=hvac" --tag "trade=plumber"

No network is required for --dry-run --list-trades.
No secrets or production connections needed. OpenStreetMap data is ODbL licensed
(NOT CC0): a derived database carries share-alike obligations.
Check the OpenStreetMap attribution requirements before publishing a contact list.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
import urllib.request
from typing import Iterator

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
REQUEST_TIMEOUT = 60  # seconds

# ---------------------------------------------------------------------------
# Trade keyword → Overpass tags to query
# ---------------------------------------------------------------------------

# `craft=*` is the tag OSM actually uses for a trade business; `trade=*` is
# not an established key and is all but unused. Global object counts read from
# the Taginfo API on 2026-12-06 (taginfo.openstreetmap.org/api/4/tag/stats),
# which is why each list below leads with craft and the dead singular
# `trade=*` forms were dropped:
#   craft=carpenter 21699   craft=electrician 15091  craft=hvac     12911
#   craft=plumber   12546   craft=roofer      6201    craft=painter   6587
#   craft=cleaning   4988   craft=locksmith   2062    craft=pest_control 204
#   shop=car_repair 299425  trade=plumbing    1601    trade=electrical 524
#   trade=heating     115   trade=roofing       71    trade=hvac        61
#   trade=air_conditioning 7  trade=plumber 11  trade=roofer 4
#   trade=electrician 1   trade=contractor 3   trade=general_contractor 1
# The `trade=*` values kept are only those measured above ~70 objects.
TRADE_TAGS: dict[str, list[tuple[str, str]]] = {
    "hvac": [
        ("craft", "hvac"),
        ("shop", "hvac"),
        ("craft", "heating"),
        ("trade", "heating"),
        ("trade", "hvac"),
    ],
    "plumbing": [
        ("craft", "plumber"),
        ("trade", "plumbing"),
    ],
    "electrical": [
        ("craft", "electrician"),
        ("trade", "electrical"),
    ],
    "roofing": [
        ("craft", "roofer"),
        ("trade", "roofing"),
    ],
    "painting": [
        ("craft", "painter"),
    ],
    "carpentry": [
        ("craft", "carpenter"),
        ("craft", "joiner"),
    ],
    "flooring": [
        ("craft", "floorer"),
        ("craft", "flooring"),
        ("craft", "tiler"),
    ],
    "landscaping": [
        ("craft", "gardener"),
        ("landuse", "plant_nursery"),
        ("shop", "garden_centre"),
    ],
    "pest_control": [
        ("craft", "pest_control"),
    ],
    "cleaning": [
        ("craft", "cleaning"),
        ("shop", "dry_cleaning"),
        ("office", "cleaning_service"),
    ],
    "contractor": [
        ("craft", "builder"),
        ("craft", "construction"),
        ("office", "construction_company"),
    ],
    "auto": [
        ("shop", "car_repair"),
        ("shop", "tyres"),
    ],
    "locksmith": [
        ("craft", "locksmith"),
    ],
}

ALL_TRADES = sorted(TRADE_TAGS.keys())


# ---------------------------------------------------------------------------
# Overpass query builder
# ---------------------------------------------------------------------------

def _bbox_for_city(city: str, state: str) -> str:
    """Return an Overpass area filter for a US city/state.

    Uses the Overpass 'area' feature: looks up the city boundary by name.
    Returns the QL filter string (e.g. area.city).
    """
    # We'll use an area lookup; returned as part of the full query.
    return f'area["name"="{city}"]["addr:state"="{state.upper()}"]'


def _build_query_bbox(tags: list[tuple[str, str]], bbox: tuple[float, float, float, float],
                      timeout: int = 25) -> str:
    south, west, north, east = bbox
    bbox_str = f"{south},{west},{north},{east}"
    unions = []
    for key, value in tags:
        unions.append(f'  node["{key}"="{value}"]({bbox_str});')
        unions.append(f'  way["{key}"="{value}"]({bbox_str});')
        unions.append(f'  relation["{key}"="{value}"]({bbox_str});')
    return f"[out:json][timeout:{timeout}];\n(\n" + "\n".join(unions) + "\n);\nout center tags;"


def _build_query_city(tags: list[tuple[str, str]], city: str, state: str,
                      timeout: int = 30) -> str:
    area_filter = _bbox_for_city(city, state)
    unions = []
    for key, value in tags:
        unions.append(f'  node["{key}"="{value}"](area.searcharea);')
        unions.append(f'  way["{key}"="{value}"](area.searcharea);')
        unions.append(f'  relation["{key}"="{value}"](area.searcharea);')
    return (
        f"[out:json][timeout:{timeout}];\n"
        f"{area_filter}->.searcharea;\n"
        f"(\n"
        + "\n".join(unions)
        + "\n);\nout center tags;"
    )


# ---------------------------------------------------------------------------
# Row normalisation: OSM element → CSV row
# ---------------------------------------------------------------------------

def _extract_row(element: dict, trade_label: str,
                 assume_country: str = "") -> dict | None:
    """Convert one OSM node/way/relation to a CSV row dict.

    Returns None if the element has no business name (required by
    business_dataset.import_rows, require_business=True).
    """
    tags = element.get("tags", {})

    business_name = (
        tags.get("name")
        or tags.get("operator")
        or tags.get("brand")
    )
    if not business_name:
        return None

    # Geographic coordinates: nodes have lat/lon directly; ways/relations
    # have a 'center' sub-object when queried with 'out center'.
    lat = element.get("lat") or (element.get("center") or {}).get("lat")
    lon = element.get("lon") or (element.get("center") or {}).get("lon")

    # Stable unique id within OSM. The column MUST be named `record_id`:
    # business_dataset.COLUMN_ALIASES maps the external_key FIELD from
    # ("license_number", ..., "id", "record_id") and "external_key" is not
    # among them, so a column called external_key is never mapped and
    # normalise() falls back to a sha256 of the whole row — which changes
    # whenever any upstream OSM tag changes, so re-importing would insert a
    # duplicate instead of upserting.
    osm_type = element.get("type", "node")[0]  # n/w/r
    record_id = f"osm:{osm_type}{element['id']}"

    city = (
        tags.get("addr:city")
        or tags.get("addr:suburb")
        or ""
    )
    state = tags.get("addr:state") or tags.get("addr:province") or ""
    postal_code = tags.get("addr:postcode") or ""
    # Never fabricate a country. OSM's addr:country is usually absent, and an
    # asserted "US" would be indistinguishable from an observed one -- which
    # geography_allows then trusts, and which decides whether a lawful basis
    # can be shown for the send (M-57, GAP-LV-17). An operator who queried a
    # US bbox may assert it with --assume-country; that assertion is then in
    # the command, not hidden in this file.
    country = tags.get("addr:country") or assume_country
    street = tags.get("addr:street") or ""
    housenumber = tags.get("addr:housenumber") or ""
    phone = _us_phone_digits(
        tags.get("phone")
        or tags.get("contact:phone")
        or tags.get("mobile")
        or ""
    )
    email = (
        tags.get("email")
        or tags.get("contact:email")
        or ""
    )
    website = (
        tags.get("website")
        or tags.get("contact:website")
        or tags.get("url")
        or ""
    )

    # Build a composite city_state_zip for the dataset import
    city_state_zip = " ".join(filter(None, [city, state, postal_code])) or ""

    # Trade label as industry
    industry = _osm_trade_to_industry(tags, trade_label)

    return {
        "record_id": record_id,
        "business_name": business_name,
        "title": "Owner",        # OSM rarely carries contact name; default to Owner
        "industry": industry,
        "phone": phone,
        "email": email,
        "domain": website,
        "city": city,
        "state": state,
        "postal_code": postal_code,
        "country": country,
        "city_state_zip": city_state_zip,
        # Carry OSM metadata for auditability
        "_osm_lat": str(lat) if lat else "",
        "_osm_lon": str(lon) if lon else "",
        "_osm_housenumber": housenumber,
        "_osm_street": street,
        "_osm_tags": json.dumps({k: v for k, v in tags.items()
                                 if not k.startswith("addr:")}),
    }


def _us_phone_digits(value: str) -> str:
    """A US OSM phone tag as bare digits, so the importer can build E.164.

    business_dataset.normalise_phone returns any value that already starts
    with "+" UNCHANGED, and OSM writes phones in international style
    ("+1 713-555-0101"). Left as-is every OSM phone would be stored in a
    non-E.164 form and would never match the suppression list. Stripping the
    US country code and punctuation lets normalise_phone produce
    "+17135550101". A non-US number is handed over untouched.
    """
    if not value:
        return ""
    first = value.split(";")[0].strip()          # OSM allows "a;b" lists
    digits = re.sub(r"\D", "", first)
    if first.startswith("+") and not digits.startswith("1"):
        return first                              # not US/CA: leave it alone
    digits = digits.removeprefix("1") if len(digits) == 11 else digits
    return digits if len(digits) == 10 else first


def _osm_trade_to_industry(tags: dict, trade_label: str) -> str:
    """Map OSM trade/craft tag to a human-readable industry label."""
    mapping = {
        "hvac": "HVAC Contractor",
        "air_conditioning": "HVAC Contractor",
        "heating": "Heating Contractor",
        "plumber": "Plumbing Contractor",
        "plumbing": "Plumbing Contractor",
        "electrician": "Electrical Contractor",
        "electrical": "Electrical Contractor",
        "roofer": "Roofing Contractor",
        "roofing": "Roofing Contractor",
        "painter": "Painting Contractor",
        "painting": "Painting Contractor",
        "flooring": "Flooring Contractor",
        "landscaping": "Landscaping Service",
        "pest_control": "Pest Control",
        "cleaning": "Cleaning Service",
        "general_contractor": "General Contractor",
        "contractor": "General Contractor",
        "construction": "Construction Contractor",
        "locksmith": "Locksmith",
        "car_repair": "Auto Repair",
    }
    for key in ("trade", "craft", "shop", "office"):
        val = tags.get(key, "")
        if val in mapping:
            return mapping[val]
    # Fallback: capitalise trade label
    return trade_label.replace("_", " ").title() + " Contractor"


# ---------------------------------------------------------------------------
# Overpass HTTP call
# ---------------------------------------------------------------------------

def _query_overpass(query: str, dry_run: bool = False) -> list[dict]:
    """POST the Overpass query and return the elements list."""
    if dry_run:
        print(f"[dry-run] Overpass query:\n{query}", file=sys.stderr)
        return []
    import urllib.parse  # noqa: PLC0415
    data = ("data=" + urllib.parse.quote(query)).encode()
    req = urllib.request.Request(
        OVERPASS_URL,
        data=data,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
        body = resp.read()
    result = json.loads(body)
    return result.get("elements", [])


# ---------------------------------------------------------------------------
# CSV generation
# ---------------------------------------------------------------------------

CSV_COLUMNS = [
    "record_id", "business_name", "title", "industry",
    "phone", "email", "domain",
    "city", "state", "postal_code", "country", "city_state_zip",
    "_osm_lat", "_osm_lon", "_osm_housenumber", "_osm_street", "_osm_tags",
]


def elements_to_csv(elements: list[dict], trade_label: str,
                    out: io.TextIOBase, assume_country: str = "") -> int:
    """Write OSM elements as CSV rows, return count written."""
    writer = csv.DictWriter(out, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    written = 0
    seen_keys: set[str] = set()
    for el in elements:
        row = _extract_row(el, trade_label, assume_country)
        if row is None:
            continue
        key = row["record_id"]
        if key in seen_keys:
            continue
        seen_keys.add(key)
        writer.writerow(row)
        written += 1
    return written


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    import urllib.parse  # noqa: PLC0415

    parser = argparse.ArgumentParser(
        description="Import OSM business data into Vectorae (free, no API key).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--city", help="City name (e.g. Houston)")
    parser.add_argument("--state", help="Two-letter US state code (e.g. TX)")
    parser.add_argument("--bbox", nargs=4, type=float, metavar=("SOUTH", "WEST", "NORTH", "EAST"),
                        help="Bounding box (overrides --city/--state)")
    parser.add_argument("--trades", nargs="+", choices=ALL_TRADES, default=[],
                        help="Trade types to query. Default: hvac plumbing electrical")
    parser.add_argument("--tag", action="append", dest="extra_tags", default=[],
                        metavar="key=value",
                        help="Extra OSM tag filter, e.g. 'craft=hvac' (may repeat)")
    parser.add_argument("--out", metavar="FILE",
                        help="Write CSV to FILE (default: stdout)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print the Overpass query but do not hit the API")
    parser.add_argument("--list-trades", action="store_true",
                        help="List supported trade keywords and exit")
    parser.add_argument("--assume-country", default="", metavar="CC",
                        help="Two-letter country code to record for a business whose "
                             "OSM tags do not say (e.g. US when querying a US bbox). "
                             "Left empty the country is blank rather than guessed, "
                             "because a fabricated one cannot be told from an "
                             "observed one and geography checks trust it.")
    parser.add_argument("--timeout", type=int, default=30,
                        help="Overpass timeout in seconds (default: 30)")

    args = parser.parse_args(argv)

    if args.list_trades:
        print("Supported --trades values:")
        for trade in ALL_TRADES:
            tags = TRADE_TAGS[trade]
            print(f"  {trade:20s}  OSM tags: {tags[:2]}")
        return 0

    trades = args.trades or ["hvac", "plumbing", "electrical"]

    # Collect all tag pairs from named trades + extra --tag flags
    all_tags: list[tuple[str, str]] = []
    for trade in trades:
        all_tags.extend(TRADE_TAGS[trade])
    for tag_str in (args.extra_tags or []):
        if "=" not in tag_str:
            print(f"ERROR: --tag must be key=value, got: {tag_str}", file=sys.stderr)
            return 1
        k, v = tag_str.split("=", 1)
        all_tags.append((k.strip(), v.strip()))

    if not all_tags:
        print("ERROR: no tags to query. Use --trades or --tag.", file=sys.stderr)
        return 1

    # Build query
    if args.bbox:
        south, west, north, east = args.bbox
        query = _build_query_bbox(all_tags, (south, west, north, east), timeout=args.timeout)
        location_label = f"bbox({south},{west},{north},{east})"
    elif args.city and args.state:
        query = _build_query_city(all_tags, args.city, args.state, timeout=args.timeout)
        location_label = f"{args.city}, {args.state}"
    else:
        print("ERROR: provide --city + --state OR --bbox.", file=sys.stderr)
        parser.print_help()
        return 1

    print(f"Querying Overpass for {trades} in {location_label}...", file=sys.stderr)

    if not args.dry_run:
        try:
            elements = _query_overpass(query)
        except Exception as exc:  # noqa: BLE001
            print(f"ERROR: Overpass query failed: {exc}", file=sys.stderr)
            return 1

        print(f"Got {len(elements)} OSM elements.", file=sys.stderr)
    else:
        print("[dry-run] Overpass query:\n" + query, file=sys.stderr)
        elements = []

    # Write CSV
    if args.out:
        with open(args.out, "w", newline="", encoding="utf-8") as fh:
            trade_label = trades[0] if len(trades) == 1 else "contractor"
            count = elements_to_csv(elements, trade_label, fh, args.assume_country)
        print(f"Wrote {count} businesses to {args.out}", file=sys.stderr)
        print(f"\nNext step: upload via the Vectorae admin API:", file=sys.stderr)
        trades_str = " ".join(trades)
        print("  curl -X POST https://api.calendarharvest.com/admin/datasets/upload \\", file=sys.stderr)
        print("       -H 'Authorization: Bearer <admin-token>' \\", file=sys.stderr)
        print(f"       -F 'name=OSM {location_label} {trades_str}' \\", file=sys.stderr)
        print(f"       -F 'file=@{args.out}'", file=sys.stderr)
    else:
        trade_label = trades[0] if len(trades) == 1 else "contractor"
        count = elements_to_csv(elements, trade_label, sys.stdout, args.assume_country)
        print(f"Wrote {count} rows to stdout.", file=sys.stderr)

    return 0


if __name__ == "__main__":
    import urllib.parse  # noqa: PLC0415 (re-imported in main for --list-trades fast path)
    sys.exit(main())
