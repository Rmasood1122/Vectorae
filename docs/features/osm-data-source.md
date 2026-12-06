# Free business data from OpenStreetMap

## What it does

`scripts/import_osm_businesses.py` queries the public Overpass API for local
service businesses — HVAC, plumbing, electrical, roofing and nine more trades
(`TRADE_TAGS`) — inside a bounding box or a named city, and writes a CSV shaped
for the shared business dataset.

```
Overpass API  ->  CSV  ->  POST /admin/datasets/upload  ->  business_records
                                                              |
                                        source="dataset" lead sourcing
```

No API key, no account, no secret. The script reaches exactly one host,
`overpass-api.de`, and touches no database and no production service. It is a
local CSV producer; nothing imports anything until a person uploads the file.

Once uploaded, the rows are ordinary `business_records`: every strategy filters
them with `source="dataset"` and the normal lead chain applies — suppression,
guardrails, plan limits, dedupe, enrichment, email verification
(`docs/features/business-dataset.md`). This feature adds a **source of rows**.
It adds no send path and changes no compliance check (R-L1).

## Why

Lead data is the largest cost line in every tier — GAP-PRICE-03 records it as
$567 of Scale's ~$1,040 cost to serve — and the provider path is also
rate-limited by the plan bought from the vendor. The founder reports the
current Apollo plan ceiling as about 4,000 leads a month; that figure is not
verifiable anywhere in this repository and needs confirming against the vendor
contract before it is used in a cost model.

The dataset path has no such ceiling and no per-row cost. What it lacked was a
free way to *fill* it: the only converter in the repo
(`scripts/tdlr_to_vectorae.py`) reads one state's licence registry. OSM is
global, free, and queryable by trade and geography.

This does not replace the provider. It gives the dataset source something to
filter when the provider is capped or too expensive for the volume wanted.

## How to run it

Bounding box, which is the mode to prefer:

```bash
python3 scripts/import_osm_businesses.py --bbox 29.5 -95.9 30.1 -95.1 --trades hvac plumbing electrical --out /tmp/houston.csv
```

The four numbers are **south west north east**, in that order. (The module
docstring's prose says "south north west east" in one place and is wrong there;
`_build_query_bbox` unpacks `south, west, north, east`, and the `--bbox`
metavar agrees with the code.)

See the query without calling the API, and list the trades:

```bash
python3 scripts/import_osm_businesses.py --bbox 29.5 -95.9 30.1 -95.1 --trades hvac --dry-run
```

```bash
python3 scripts/import_osm_businesses.py --list-trades
```

City mode exists and **usually returns nothing**:

```bash
python3 scripts/import_osm_businesses.py --city Houston --state TX --trades hvac
```

`_bbox_for_city` builds `area["name"="Houston"]["addr:state"="TX"]`. A city
boundary relation in OSM carries `name`, but `addr:state` on a boundary is
rare, so the area resolves to nothing and the query returns an empty element
list — indistinguishable, from the caller's side, from a region with no
contractors mapped. Use `--bbox`.

Then upload as an admin, with the column mapping the next section explains:

```bash
curl -X POST https://api.calendarharvest.com/admin/datasets/upload -H 'Authorization: Bearer <admin-token>' -F 'name=OSM Houston HVAC' -F 'column_mapping={"external_key":"external_key"}' -F 'file=@/tmp/houston.csv'
```

## The CSV contract

`import_upload` reads the header row and `map_columns` matches each column
against `COLUMN_ALIASES`, lower-casing and turning spaces and dashes into
underscores. A column matching no alias is **not** a dataset field — but
`normalise` keeps every non-empty source column in `raw_json`, so it is still
stored and still auditable.

| CSV column | `COLUMN_ALIASES` field | Notes |
|---|---|---|
| `external_key` | **none — see below** | not an alias; falls back to a content hash |
| `business_name` | `business_name` | `name`, else `operator`, else `brand`; a row with none is dropped |
| `title` | `title` | always the literal `"Owner"` — see below |
| `industry` | `industry` | lower-cased on import (`"HVAC Contractor"` → `hvac contractor`) |
| `phone` | `phone` | `normalise_phone` makes a 10-digit US number E.164 |
| `email` | `email` | almost always empty |
| `domain` | `domain` | `_domain` reduces a URL to a bare host, `www.` stripped |
| `city` | `city` | lower-cased |
| `state` | `state` | `normalise_state` → two-letter code |
| `postal_code` | `postal_code` | |
| `country` | `country` | hard-coded `"US"` when OSM gives none — see below |
| `city_state_zip` | `city_state_zip` | fallback only; the direct columns win |
| `_osm_lat`, `_osm_lon` | ignored | kept in `raw_json` |
| `_osm_housenumber`, `_osm_street` | ignored | kept in `raw_json`; the dataset has no street column |
| `_osm_tags` | ignored | kept in `raw_json`: the element's non-`addr:` tags, as JSON |

`contact_name` and `county` are **not written at all**. OSM holds no contact
person, and no trade element reliably carries a county.

`city_state_zip` only helps when city, state and zip are all present:
`split_city_state_zip` requires the strict `City ST 12345` shape. A row with a
city and no zip gets nothing from it.

### The `external_key` column does not map

`COLUMN_ALIASES["external_key"]` is `license_number`, `licence_number`,
`license_no`, `registration_number`, `company_number`, `ein`, `duns`, `id`,
`record_id`. The string `external_key` is **not among them**, so the script's
`external_key` column is not recognised as the key, and `normalise` falls back
to `hashlib.sha256` of the whole source row.

That fallback is deterministic, so a byte-identical re-import still upserts.
But `import_rows` is idempotent on `(dataset_id, external_key)`, and the hash
covers `_osm_tags` — so the moment any OSM contributor edits any tag on a
business, its hash changes and the re-import writes a **second record** for the
same business instead of updating the first. The stable key the script went to
the trouble of building (`osm:n123456`, from the element type and id) is
silently discarded.

Two fixes, either is sufficient:

- pass `column_mapping={"external_key":"external_key"}` on upload, which is why
  every example above does; or
- rename the column to `record_id`, which is already an alias — the precedent
  is `scripts/tdlr_to_vectorae.py`, which emits `license_number`.

Until one of them is done, **do not re-upload the same geography**: you will
accumulate duplicate records whose only difference is an unrelated tag edit.

## `title` is a synthetic constant, and it is load-bearing

`_extract_row` writes `"title": "Owner"` for every row, with the comment "OSM
rarely carries contact name". OSM does not carry one at all.

This is not cosmetic. `#282` made a non-empty `Lead.title` a precondition of an
automatic `VERIFIED` (M-52, GAP-LV-16), and `VERIFIED` is the send gate —
`sequence_engine.ENROLLABLE_STATUSES` is exactly `{VERIFIED}`. A row with no
title holds at `FLAGGED` for ever with no automatic way out
(`docs/features/dataset-title.md`). So the constant is what makes an OSM row
mailable at all.

State it plainly: this satisfies the gate with a value the source never
asserted. The gate exists to require evidence of a real contact, and `"Owner"`
is not that evidence — it is a placeholder that happens to be non-empty. It
matches what `scripts/tdlr_to_vectorae.py` already does, so it is consistent
with shipped behaviour rather than a new compromise, but it is a compromise.
Anything that later tightens the title gate (requiring a named person, or a
title not drawn from a fixed set) will stop every OSM row, correctly.

## `country` is asserted, not observed

`country = tags.get("addr:country") or "US"`. For a US bounding box that is
right nearly always. For any other bounding box it writes a false country onto
every row, and two things then follow from it:

- `normalise_phone` rewrites a 10-digit local number as `+1<digits>`, which is
  a different number in another country, and the suppression list stores
  numbers in that form — so a STOP would not match.
- `geography_allows` judges a found domain against the lead's country
  (`docs/features/domain-geography.md`), so a correct local domain would be
  refused as `geography_mismatch`, and a US domain accepted for a
  non-US business.

**Use this script for US geographies only** until the default is replaced by
something derived from the bounding box or passed explicitly.

## What it does not solve

| Still missing | Who supplies it |
|---|---|
| Email addresses | the existing email-finding chain (Apollo-first waterfall, Hunter) |
| A contact person's name | nothing — OSM has none |
| A real job title | nothing — see above |
| Company size | nothing; it is not a dataset filter anyway (`filter_clauses`) |

So this removes the cost of *finding businesses*. It does not remove the cost
of finding a deliverable address for them, which is the step that was already
failing (GAP-LV-01).

## Coverage, stated without softening

OSM's `craft=` and `trade=` tagging of US contractors is **sparse**. These
businesses are typically offices or yards with no shopfront, which is exactly
the category volunteer mappers do not survey. A dense metropolitan bounding box
can return a few dozen elements for a trade that has thousands of licensed
operators, and most of those elements carry a name and coordinates and nothing
else — no phone, no email, no website, no address beyond a city.

No coverage count is quoted here because none has been measured against a live
Overpass response. Run `--dry-run` first, then the real query, and read the
`Got N OSM elements` line before planning around the output.

Expect, therefore: a free and legitimate source of *business identities* in a
geography, with a low absolute row count and thin contact data per row.

## Licensing and compliance

**Licence.** OpenStreetMap data is ODbL 1.0. Attribution is required if a
contact list derived from it is published or redistributed; internal use as
lead-sourcing input is not publication, but exporting such a list to a customer
is. (The script's docstring says "CC0 / ODbL"; CC0 is wrong for OSM and should
be corrected in the script text.)

**Consent and suppression are unchanged.** An imported record becomes a lead
through the same path as any other dataset lead, so suppression, consent,
unsubscribe, the daily send approval and every other channel-adapter check
still apply exactly as before (R-L1). Nothing here bypasses or weakens one.

**These are business records, which is the permitted case.** R-L4 forbids cold
outreach to consumers and forbids importing patient lists. Every row this
script writes comes from an element tagged as a trade or craft premises and is
dropped unless it has a business name (`require_business=True` in
`filter_clauses`), so the output is businesses by construction. Saying it
explicitly because the distinction is what makes the import lawful to act on,
and because a future `--tag` value could be pointed at a non-business element
type — a custom tag is not checked against anything.

**Geography basis.** A row carrying a real `addr:state` gives its lead a
country, so the domain-geography check runs on `basis: "lead"` — the strongest
of the three (M-57). A row with no address still gets `country="US"` from the
hard-coded default, which asserts a basis the source did not provide; that is
the hazard described above, not a `basis: "none"` case.

## Reaching the data once it is uploaded

Importing is not enough. `can_filter` returns False for ICP criteria that name
only job titles or company sizes, and `choose_source` then picks the provider,
not the dataset (GAP-OUT-17). For an OSM dataset to be used at all, the
strategy's criteria must name **industries, keywords or locations**.

The industry labels the script writes are matched by substring after
lower-casing, so an ICP industry of `hvac` matches a record industry of
`hvac contractor`. The dataset must also be `active` and `status == "ready"`
(`filter_clauses`).

## Tests

The test file added with this script covers, offline and with no network
(R-G6):

- `TRADE_TAGS` and `--list-trades`: every trade resolves to at least one tag
  pair, and the listing exits 0 without touching the network.
- Query building: `_build_query_bbox` emits `node`/`way`/`relation` for each
  tag pair in `south,west,north,east` order; `_build_query_city` emits the area
  filter; `--dry-run` makes no HTTP call.
- `_extract_row` on recorded Overpass elements: a node, a way with `center`, a
  relation; `name` → `operator` → `brand` fallback; a nameless element returns
  `None`; `external_key` is `osm:` plus the type letter and id.
- `_osm_trade_to_industry` for each mapped tag value and the title-cased
  fallback.
- `elements_to_csv`: the header is `CSV_COLUMNS`, duplicate ids are written
  once, nameless elements are skipped, and the returned count equals the rows.
- The import contract end to end: feeding the produced CSV through
  `business_dataset.iter_csv` and `import_rows` yields records whose
  `business_name`, `industry`, `city`, `state` and `country` are what the
  element held — and, with `column_mapping={"external_key": "external_key"}`,
  whose `external_key` is the `osm:` key rather than a hash. Re-importing the
  same CSV must not change the row count.
- The documented defect, pinned in both directions: without the mapping the key
  IS a hash, and a single changed tag produces a second record. That test is
  what will fail when the column is renamed, which is the point.
