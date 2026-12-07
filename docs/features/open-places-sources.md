# Open place data as a lead source (converter only)

## What it does

`scripts/open_places_to_vectorae.py` turns a place file from one of three
open-data projects, already on the operator's disk, into the CSV layout the
licence converters write (`docs/features/licence-registry-sources.md`), which
the dataset importer reads (`docs/features/business-dataset.md`).

It is a script only. It adds no application code, no migration, no route, no
setting and no scheduled job. It opens no network connection, downloads
nothing, calls no paid service and imports nothing into Vectorae: its output
is a file. Nothing in the product runs it; a person does.

| `--source` | Project | What it holds | Licence written on each row |
|---|---|---|---|
| `alltheplaces` | All The Places | locations of **chains and franchises only**, read from the brands' own store locators | `CC0-1.0`, attribution blank |
| `osm` | OpenStreetMap (for example a Geofabrik extract) | anything a volunteer mapped | `ODbL-1.0`, attribution `(c) OpenStreetMap contributors` |
| `overture` | Overture Maps places | places merged from several contributors | the row's own `sources` dataset and licence; `see Overture release notes` when the row carries none |

## What is NOT VERIFIED

Read this before a first run. None of it was checked against a real file,
because no file was downloaded for this change.

- **Property names.** The names the script looks for (`name`, `phone`,
  `contact:phone`, `addr:state`, `@spider`, `ref`, `names.primary`,
  `phones`, `addresses`, `confidence`, `operating_status`, `sources`, ...)
  are the ones each project documents. `--list-properties` prints the names
  a given file really has. A property the script does not look for is not
  read, and shows up as a low percentage in the fill report, not as an error.
- **The Overture category field.** Research for this project says the old
  `categories` field was removed in 2026 and `basic_category` replaced it. No
  sample line was supplied, so the script accepts both and prefers
  `basic_category`.
- **The Overture `sources[].license` key.** The script writes it when a row
  has it. Whether a release carries a licence per source entry was not
  checked; when it does not, the row says `see Overture release notes` and a
  person has to look the dataset up.
- **The Overture `region` format.** Both `TX` and `US-TX` are read as `TX`.
- **The OpenStreetMap record id.** It depends on the export tool. The script
  reads `node/123`, `n123`, or `@type` + `@id`; a line whose element type
  cannot be told is dropped and counted as `no record id`, not guessed.
- **The export commands.** The script reads newline-delimited GeoJSON, plain
  or gzip. `.osm.pbf` and GeoParquet need a package this repository does not
  have and none was added (R-C3), so the operator converts off this machine
  first. No export command was run or tested for this change.
- **Field completeness.** How many rows of any of the three sources carry a
  phone, a website or an email is **unmeasured**. The fill report measures it
  for the file it is given; no number is claimed here.
- **Every licence statement below.** They are a builder's reading of the
  public licence summaries, not legal advice, and no lawyer has reviewed
  them.

## The three licences and what they ask for

| Source | Licence | Obligations as understood (not legal advice) |
|---|---|---|
| All The Places | CC0-1.0 (public-domain dedication) | none on the data. The brands' own terms for their store locators are a separate question nobody has reviewed |
| OpenStreetMap | Open Database License 1.0 | **attribution** (`(c) OpenStreetMap contributors`, with the licence named) wherever the data or something made from it is shown to others; **share-alike**: a database derived from it that is made available outside the organisation must be offered under ODbL; **keep open**: no technical restriction on a shared copy without an unrestricted one beside it |
| Overture places | differs per contributing dataset; the release notes list them | whatever the row's own source dataset asks for, which may include attribution. Read the release notes for the release the file came from |

Open lawyer questions, all undecided:

1. **Where the share-alike line sits.** OSM-derived rows carry share-alike if
   they are "made available outside the organisation". Whether showing a
   customer a lead that came from an OSM row, exporting it, or sending it to
   an enrichment provider counts as that is a question for counsel. Until it
   is answered, treat OSM-derived rows as carrying the obligation.
2. **Whether enriching an OSM row (adding an email found elsewhere) makes
   the enriched table a derivative database.**
3. **What each Overture contributor's licence requires in a product screen.**

## Keep the sources in separate datasets

Import the OSM output and the Overture output into **separate** business
datasets, and do not deduplicate them into one table. A table that merges
ODbL rows with rows under another licence risks becoming an ODbL derivative
database as a whole. The script helps in two ways and enforces neither:

- it reads one `--source` per run and writes one file;
- every record key is prefixed by its source, so two sources can never be
  mistaken for the same record: `atp:<spider>:<ref>`, `osm:<type>/<id>`,
  `overture:<id>`.

The key is written in the `license_number` column because that is the column
the importer reads the record key from. **It is not a licence number.**

`source`, `source_licence` and `attribution` are not fields the importer
knows; it keeps every non-empty unmapped column in the record's `raw_json`,
so they travel with the record (`tests/test_open_places_to_vectorae.py`
proves this with the importer's own functions). Nothing in the product reads
them back or shows an attribution today.

## Sources that are refused or waiting

- **Google sources are refused**: Google Search, Google Maps, the Places API
  as a store of records, and scrapers of search result pages or of review
  sites. They were rejected earlier in this project because their terms
  forbid collecting and keeping the data this way. The terms were not
  re-read for this change; nothing here reopens that decision.
- **Common Crawl waits for counsel.** It is a crawl of other people's web
  pages; what may be taken from it for outreach has not been reviewed. It is
  not a `--source` and no code reads it.
- **LinkedIn** is not a source (R-L3).

## What the script writes, and what it will not

Columns, in order: the twelve the licence converters write (`client_name`,
`email`, `company`, `title`, `phone`, `license_type`, `license_number`,
`license_expires`, `city`, `city_state_zip`, `county`, `source`), then
`website`, `state`, `zip`, `country`, `source_licence`, `attribution`.

| Rule | Behaviour |
|---|---|
| No name | the row is dropped and counted. A brand is not used in place of a name |
| Contact name, title | never written: `client_name` and `title` are always blank. Nothing is made up (M-52). A lead from these rows has no title and is held for a person to review, as designed |
| Email | written only when the part before the `@` is exactly one of `info`, `office`, `contact`, `sales`, `hello`, `service`, `admin`, `support` **and** the part after it is not a free-mail provider (`FREE_MAIL_DOMAINS` in the script: `info@gmail.com` is one person's inbox; the list is not complete); any other address, a malformed one included, is left out and counted as `personal-looking email withheld`. Reason: no harvesting of named people (GDPR / CAN-SPAM posture). No email is read from Overture |
| Phone | written as published, first number when there are several, and only when the value is a plain number of 7 to 15 digits: `mobile: 512...` or a formula is withheld and counted. Read only from `phone` (All The Places), `phone` or `contact:phone` (OSM), `phones[0]` (Overture). A mobile, home or owner phone property is never read |
| Website | written as published; the importer reduces it to a domain, and takes **no** domain from a social or directory platform's page (`app/services/business_dataset.py` (PLATFORM_HOSTS)), so a place that lists its Facebook page as its website has no domain on record |
| Formula text | leading `=`, `+`, `-`, `@` and tabs are removed from every text cell, so no cell runs as a formula when the file is opened in a spreadsheet. A phone keeps its leading `+` because only a plain number is written there |
| Category | written in `license_type`, which the importer reads as the industry. OSM and All The Places: the first of `craft`, `shop`, `office`, `amenity` |
| Country, state | only what the line states. Under the default `--country US`, a row with no country is kept, country blank, **only when the row itself shows it is in the United States**: a US state code or name, **and** a US-shaped ZIP or a +1 / ten-digit phone, **and** nothing saying otherwise (a `+` calling code other than 1, a website under another country's two-letter suffix, a postcode that is not a ZIP). Any other row naming no country is dropped and counted. Reason: the importer infers `US` from a US state code, and `WA` is also Western Australia, `PA` and `MA` are Brazilian states |
| Overture | a row under `--min-confidence`, with no confidence, or whose `operating_status` is missing or not `open` is dropped and counted |
| Duplicate record key | written once, counted |

**Phones are not cleared for calling, and the call sheet never shows one.**
`call_sheet.phone_for` hides the phone of any lead whose record key starts
`atp:`, `osm:` or `overture:` (`app/services/call_sheet.py`
(OPEN_PLACE_KEY_PREFIXES)), whatever state the owner has cleared. The fill report labels the column
`published business listing phone, line type unknown, NOT cleared for any
call`. A listing phone can be a personal mobile, especially for a sole
trader; nothing here checks the line type, a do-not-call registry or any
calling law. GAP-CALL-01 stays open and this script does not narrow it.

`--min-confidence` defaults to 0.7. That is a guess to tune, not a measured
or decided number.

## Filters and exit codes

- `--state TX` keeps rows whose own state is that code (repeatable). A row
  with no state is not kept by a state filter.
- `--category plumber` keeps rows whose category holds the text as whole
  words, case ignored (repeatable): `hvac` keeps `hvac_installer`, `plumber`
  does not keep `plumbers_merchant`.
- `--country US` is the default: a row naming another country is dropped, and
  a row naming none is kept only on the evidence in the table above. With any
  other `--country` a row naming none is always dropped. `--country any`
  switches all of it off.
- `--limit N` stops after N rows; N must be 1 or more.
- `--list-properties [N]` prints the property names seen in the first N
  lines (default 1000) with their counts, names only, and stops.

| Exit code | Meaning |
|---|---|
| 0 | file written |
| 2 | usage error, input not found, or the output would overwrite the input |
| 4 | no row was kept; nothing is written and an existing output file is left alone |

Unlike the licence converters there is no minimum phone fill: a row with a
website and no phone is still useful for email, so a low phone percentage is
reported, not refused.

## Reading large and damaged files

The input is read one line at a time and each kept row is written at once
(to `<output>.part`, renamed when the run ends), so a file of any size does
not have to fit in memory. The one thing held is the set of record keys
already written, to drop duplicates: memory grows with the rows **kept**, so
a filter keeps it small.

A line that is not valid JSON is counted as `unreadable line` and skipped.
When it is the last line, the report says the file looks cut short. A gzip
stream that ends early is reported the same way. In both cases the rows
before the cut are kept. The first and last lines of a GeoJSON
FeatureCollection written one feature per line are skipped without being
counted as damage.

The fill report goes to stderr: rows read, rows kept, rows dropped by
reason, and the percentage and count with a phone, a website, a role email
and a state. It holds counts only, never a name, a phone or an address.

## Importing the output (not done here)

Not run for this change (R-S7). The importer is
`scripts/import_business_dataset.py`; it needs its own dry run and a
founder's go-ahead, and one dataset per source (above).

## Not decided, not built

- Whether any of these sources may be used for outreach at all, per licence
  and per jurisdiction: lawyer.
- Showing an attribution anywhere in the product.
- Reading `.osm.pbf` or GeoParquet directly (needs a new dependency).
- A line-type check or any clearance for calling (GAP-CALL-01).
- A website that is really a social-media page becomes that site's domain at
  import; the script does not filter those.
- The importer keeps a phone that starts with `+` exactly as published
  (`+1 512-555-0101`), so it is not in the `+15125550101` form the
  suppression list stores. That is importer behaviour, not changed here.

## Tests

`tests/test_open_places_to_vectorae.py`, offline, synthetic lines only: one
line per source to the expected row, licence and attribution; OSM
`contact:*` tags; a personal phone tag never read; role email kept and
personal-looking email withheld; nameless rows dropped; the Overture
confidence floor and status; filters, and a filter that keeps nothing
writing nothing; gzip equal to plain; the output header and a row through
the importer's `map_columns` and `normalise`; a cut-short last line and a
cut-short gzip file; the report holding no row text; the script importing
nothing outside the standard library.

## Hardening after review (2026-12-07)

Reproduced by two independent reviews; each has a test in
`tests/test_open_places_hardening.py` that failed on the first build.

| Defect | Now |
|---|---|
| A Perth row (`addr:state=WA`, no country) kept, then labelled `US` by the importer | dropped unless the row shows it is American |
| A `+44` phone and a `.co.uk` site kept under `--country US` | dropped |
| `info@gmail.com` written as a role address; `sales@x.example.com?subject=hi` accepted | withheld |
| One line with half a character pair, or 100,000 nested brackets, ended the run with nothing written | written with `?`, or counted as unreadable |
| A whole FeatureCollection on one line kept nothing, silently | its features are read (the file is then held in memory) |
| Overture `confidence: NaN` passed any floor | dropped as `no confidence` |
| `--limit 0` / `-1` accepted | usage error |
| `mobile: +1 512 ... (owner cell)` written as the phone | withheld and counted |
| `=HYPERLINK(...)` written as a name | leading formula characters removed |
| A place's Facebook or Yelp page became its domain | the importer takes no platform host as a domain |
| The "not cleared for any call" label lived only on stderr | the call sheet hides these phones |

Not changed: `--list-properties` prints property NAMES as the file has them; a
file whose keys are themselves personal data would print them. A row that
states `US` and carries a foreign phone is kept as stated.
