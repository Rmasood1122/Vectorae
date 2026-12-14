# Open-government lead sources (a catalogue, not a new fetcher)

## What this adds

`app/services/lead_source_catalog.py` names **24 open-government data sources**
that lead sourcing can read, and `scripts/import_open_data_source.py` imports
one of them. Before this, lead sourcing was dataset-only
(`business_dataset.choose_source`) and the only data on offer was one
hand-converted Texas licence CSV, which is why
`lead_search_found_none` kept firing (GAP-LV-24, GAP-LV-25).

**No new network code, no new dependency, no paid API, no scraping.** Every
source is a Socrata (SODA2) endpoint, which `business_dataset.iter_socrata`
already pages behind the SSRF guard, with an explicit column mapping, which
`business_dataset.import_rows` already takes as `override`. The catalogue is a
list of endpoints, the mapping each one needs, and the provenance that has to
travel with its rows. No route, no migration, no setting, no scheduled job,
and nothing on the send path changed (R-L1).

## The sources, as measured on 2026-12-12

Every number below was produced by running `$select=count(*)` and
`$select=count(*)&$where=<column> IS NOT NULL` against the live endpoint on
2026-12-12. They are measurements, not estimates — and not quality claims: a
non-null phone may still be wrong, and a non-null email may be an
accountant's.

| key | jurisdiction | rows | name | phone | email | licence |
|---|---|---:|---:|---:|---:|---|
| `tx_tdlr_all_licences` | TX | 976,150 | 98.9% | 10.3% | — | TX public record |
| `ct_business_registry_active` | CT | 451,141 | 100% | — | **97.8%** | Public Domain |
| `wa_lni_contractors` | WA | 161,749 | 100% | **99.96%** | — | ODC-PDDL |
| `tx_tabc_licences` | TX | 129,362 | 91.8% | — | — | TX public record |
| `nyc_dob_licences` | NYC | 103,388 | 78.4% | 75.9% | **40.6%** | NYC Open Data |
| `seattle_business_licences` | Seattle | 85,896 | 100% | 99.5% | — | Public Domain |
| `nyc_dcwp_licences` | NYC | 74,928 | 100% | — | — | NYC Open Data |
| `or_ccb_contractors` | OR | 56,756 | 100% | 99.97% | — | Public Domain |
| `or_bcd_contractors` | OR | 46,916 | 100% | — | — | Public Domain |
| `wa_dol_trade_licences` | WA | 38,749 | 100% | 98.7% | — | **ODbL (share-alike)** |
| `nola_occupational_licences` | New Orleans | 38,238 | 68.9% | 83.2% | — | City open data |
| `ny_dol_contractor_registry` | NY | 15,489 | 100% | 99.9% | — | NY Open Data |
| `md_plant_dealers` | MD | 3,983 | 100% | — | — | MD open data |
| `ny_mold_contractors` | NY | 2,555 | 100% | 98.0% | — | NY Open Data |
| `wa_dcyf_childcare` | WA | 2,554 | 100% | — | — | WA open data |
| `mdmont_vehicle_repair` | Montgomery Co. MD | 2,497 | 75.2% | 97.8% | — | Public Domain |
| `de_wastewater_licensees` | DE | 629 | 100% | 100% | 77.9% | Public Domain |
| `ny_elevator_contractors` | NY | 303 | 100% | 93.4% | — | NY Open Data |
| `mo_county_clerk_licences` | MO | 222 | 100% | 98.7% | — | MO open data |
| `il_asbestos_contractors` | IL | 148 | 100% | 100% | 93.2% | IL open data |
| `seattle_tree_services` | Seattle | 115 | 100% | 97.4% | 98.3% | Public Domain |
| `de_water_well_contractors` | DE | 114 | 100% | 100% | 92.1% | DE open data |
| `md_meter_service_companies` | MD | 45 | 100% | 100% | — | MD open data |
| `md_scale_service_companies` | MD | 41 | 100% | 100% | — | MD open data |

A dash means the column is **not mapped**, which is not the same as absent —
see "The business-phone rule" below.

### The two findings that change how these are used

1. **Texas TDLR, the biggest source, is the weakest.** Only **13.07%** of its
   976,150 rows carry a city/state/zip, so about 849,000 of them get **no
   state**. A state-worded ICP location matches almost none of it, and such a
   lead is mailable with no country established anywhere (MEMORY.md M-57,
   GAP-LV-17). `business_county` **is** filled on 97.88%, and
   `business_dataset._location_clause` matches a location against the county as
   well as the city and the state, dropping a trailing `" county"` — so for
   this source word the ICP location as **the county alone** (`Travis County`).
   `Travis County, Texas` will **not** work: the parts of one location string
   are ANDed, so it demands a state these rows do not have.
2a. **Connecticut's industry is `naics_code`, not `business_type`** (corrected
   2026-12-14). `business_type` is the legal form (LLC 352,298, Stock 58,199,
   Non-Stock 28,129 of the active slice), which no strategy's industry term
   matches: the first 4,000 rows imported under it sourced 0 leads in a live
   run. `naics_code` holds a NAICS title and code on 439,956 of 451,141 active
   rows (97.5%, measured 2026-12-14). Rows imported before the correction need
   a re-import; it updates them in place by `accountnumber`.

2. **Filtering Connecticut first is what makes it worth reading.** Over all
   1,312,751 rows its email fill looks like 62%; over the 451,141 rows with
   status `Active` — which the entry's `where` selects — it is **97.8%**. A
   dead company is what has no email. That one filter turns the source from
   mediocre into the largest email-bearing source in the catalogue.

## Licences, and what has not been reviewed

`licence` and `commercial_use` on each entry are what the portal's own
catalogue entry states. **They are a builder's reading of public licence
summaries, not legal advice, and no lawyer has reviewed them** — the same
standing caveat as `docs/features/open-places-sources.md`. Nothing in this
change claims a number may be **called**: GAP-CALL-01 is open, and the call
sheet's own source rules decide that.

One source carries an obligation the others do not:

- **`wa_dol_trade_licences` is ODbL 1.0 (share-alike).** Its entry sets
  `share_alike=True`, and `provenance()` writes
  `vectorae_source_share_alike: yes` onto **every row**, because the
  obligation travels with the data and a dataset-level note does not reach a
  row read on its own. Keep it in its own dataset and do not merge its rows
  with another licence's, for the reason given in `open-places-sources.md`.
  Where the share-alike line sits for this product is still an open lawyer
  question there, and this change does not answer it.

### Sources looked at and left out, with the reason

| Source | Why not |
|---|---|
| NYC Trade Waste Hauler Licensees (`867j-5pgi`), NYC Construction/Demolition Registrants (`cspg-yi7g`) | **Daily snapshots.** Measured: 2,663,173 rows holding **981 rows per `export_date`** — about 981 real registrants. Importing would read 3.4M rows across both for ~2,500 businesses. Worth revisiting with an `export_date` filter |
| Gainesville FL Businesses (`hk2b-em59`) | Last data update **2023-04-25**. 7,405 rows with 99.6% phone, but two and a half years stale |
| Columbia SC Business Licences (`54d2-wqcs`) | Last data update **2022-07-09**, and no phone column |
| Montgomery County MD New Home Builders (`c7hs-c9qq`) | `businessname` filled on **48 of 2,582** rows |
| Apify "contractor licence" actors (several) | Third-party **scrapers** of state websites, not official APIs. Terms of use unverified, and R-L3's reasoning applies to any site whose terms a scrape would breach |
| Apollo, Hunter search | Paid providers. Hunter stays in use for domain lookup and email verification; this change does not touch either |

## The business-phone rule is applied in the catalogue

Founder decision, 2026-12-06: only a business phone may ever be imported
(`docs/features/licence-registry-sources.md`). The catalogue applies it, so a
dash in the phone column above can mean three different things:

- **An owner's or personal column is never mapped** — `owner_telephone`
  (Texas), `cellphone` (Delaware), `manager_phone` (Missouri),
  `storage_phone` (Montgomery County). `business_dataset.map_columns` would
  refuse one anyway; `tests/test_lead_source_catalog.py` catches it first.
- **A column that does not say whose line it is is not mapped either**, even
  where it is nearly always filled: `contact_phone` on NYC DCWP (72.5%),
  `contact_phone` on the Maryland plant dealers (80.6%),
  `primarycontactphonenumber` on WA DCYF (99.6%). Naming such a column is the
  **operator's own statement** that it is a business line; a catalogue entry
  cannot make that statement for them. An operator who establishes otherwise
  can add it to the entry.
- **The column is empty.** Texas TABC has a `phone` column that was measured
  **empty on all 129,362 rows**, so it is not mapped.

Two other columns are deliberately unmapped: `bond_company_phone_number` on
WA DOL is the **bonding company's** line, and `fax` columns are not phones to
call.

## Provenance

`provenance(source)` returns keys that are added to every row before it
reaches `normalise`, which keeps every non-empty source column in
`business_records.raw_json`:

| key | what it holds |
|---|---|
| `vectorae_source_key` | the catalogue key |
| `vectorae_source_licence` | the licence as the portal states it |
| `vectorae_source_url` | the endpoint the row came from |
| `vectorae_source_attribution` | the authority to attribute, when there is one |
| `vectorae_source_share_alike` | `yes`, only on a share-alike source |

Per-row, not only per-dataset: an attribution or share-alike obligation has to
be answerable for a single record, and `business_datasets` has no licence
column (no migration was added for one). The dataset row still carries the
name, the endpoint and the mapping it used.

## The asserted owner title

**Founder decision, 2026-12-12, on a decision card: "treat the licence holder
as the owner."** Without it nothing imported here can be emailed.

Why: **none of the 24 sources carries a job title.** All 24 were checked
against the live Socrata catalogue; six had a role-looking column and all six
were something else — a personal phone (`owner_telephone`), an owner's *name*
(`owner`), a legal form (`ownership_type`), a childcare headcount
(`licensecapacity`) and petroleum meter categories. That is inherent to the
data: licence registries record licensees, not job titles.

That matters because a title-less lead never reaches a campaign.
`dataset_lead_source` sets `title=record.title or None`,
`lead_status.has_named_role` is then false, and
`gate_automatic_verification` holds the lead at FLAGGED — while
`ENROLLABLE_STATUSES` is exactly `{VERIFIED}`. So before this change a real
import produced rows no sequence could touch, 2.19M of them (the same trap
GAP-LV-16 describes, from the other end).

How it works:

- `lead_source_catalog.ASSUMED_OWNER_TITLE` is `"Owner"`, and each source
  carries `assumed_title`, defaulting to it. A future source whose registrant
  is **not** the owner — a complaints or inspection file — sets `None`, and its
  rows then hold at FLAGGED as before.
- `import_mapping(source)` is `source.columns` plus `title ->
  vectorae_assumed_title`. `columns` itself stays a record of the source's
  **own** columns; nothing in any registry is called `vectorae_assumed_title`.
- `assumed_title_cell(source, row)` returns the cell **only for a row that
  names a contact**. A business with nobody to address gets no title and still
  holds at FLAGGED — asserting a role for nobody would turn that hold into a
  silent pass.
- `provenance` writes `vectorae_source_title_assumed` on every row, so a
  reader of a single record can tell an asserted role from a stated one.
- The column name matches no alias in `COLUMN_ALIASES["title"]`, so
  `business_dataset.title_from_raw` cannot read it back as a title the source
  gave and `backfill_titles` keeps its "never guesses one" promise.

**Why the word is "Owner" and not the more literal "Licence holder".**
Measured, not chosen by ear: `lead_scoring.seniority` reads titles, and
`"Licence holder"`, `"License holder"` and `"Licensee"` match no pattern in
it, so they score **0.3** — the known-junior value, **below a blank title's
0.4** (MEMORY.md M-53). The honest-sounding string would have ranked every
imported lead as junior, worse than importing no title at all. `"Owner"`
scores 1.0. `scripts/tdlr_to_vectorae.py` already asserts the same word for
Texas.

Measured end to end against the live Washington endpoint, 2026-12-12: of
4,000 rows, **3,994 took the title — exactly those naming a contact** — and 6
were left title-less.

### What this is not, and the two consequences to know

1. **It reaches prospect-facing copy.** `lead.title` is a merge token in
   `message_personalization._LEAD_FIELDS` and is passed into four copy
   prompts, so a generated email may say "as the owner of …". For a licence
   holder that is usually right and is not always right: the named contact on
   a registration can be a manager or a registered agent. Nothing in the send
   path checks it, and a prompt rule would only be advisory (M-86).
2. **It lifts every imported lead's Fit score.** Seniority is 1.0 instead of
   a title-less 0.4, which carries real weight in F-P-T-A. That is the
   intended effect of the decision, not a side effect, but it means these
   leads now outrank scored leads whose titles are genuinely junior.

Both are reported, not fixed (R-C1). Changing the asserted word is a
one-line change to `ASSUMED_OWNER_TITLE`, and
`test_the_string_chosen_scores_as_senior_and_the_honest_sounding_ones_do_not`
fails if it moves.

## Cross-source duplicates

Two registries covering the same trade in the same area list the same
business. `dedupe_key(business_name, state)` is the comparison key: it folds
case, spells `&` as `and`, removes dots so `L.L.C.` is one token, drops a
leading or trailing legal form, removes the spacing so `A-1` and `A1` land
together, and pairs the result with the state.

What it is **not**:

- It is **not** a name cleaner. The legal form is dropped for the comparison
  only; the stored name keeps it on purpose (MEMORY.md M-55 — stripping it
  leaves a company with no evidence of being one, which then greets
  "Hi Solar2sk").
- It is **not** the lead pipeline's dedupe, which matches on email and phone
  and decides what is enrolled. This is a report a person reads before
  importing a second registry over the same ground.
- Removing the spacing makes `Air Tech` and `Airtech` collide. That is the
  intended direction of error for a report: it over-states overlap rather than
  hiding it.
- It returns `None` when there is no name, so two nameless rows are never
  read as one business.

It is used two ways by the script: within the sample ("14 of 300 rows repeat
another row's business" — WA L&I lists one business once per licence type),
and with `--dedupe-against DATASET_NAME` against an existing dataset. That
flag loads the other dataset's keys into memory and **refuses a dataset over
200,000 records** rather than loading it, because the worker beside it has
512 MiB (MEMORY.md M-38).

## Using it

```bash
# what is on offer, and what was measured about each
python3 scripts/import_open_data_source.py --list

# read a sample, report the mapping, the fill and the overlap. Writes NOTHING.
python3 scripts/import_open_data_source.py --source wa_lni_contractors

# ... and how much of it one existing dataset already holds
python3 scripts/import_open_data_source.py --source seattle_business_licences \
    --dedupe-against "Washington L&I Contractor License Data - General [wa_lni_contractors]"

# the real import, against DATABASE_URL
python3 scripts/import_open_data_source.py --source wa_lni_contractors --apply
```

A dry run is the default because `--apply` changes data (**R-S7**: it needs the
founder's go-ahead) and because the catalogue's numbers are from one day — the
dry run is how an operator sees what the endpoint returns *today*.

`--apply` finds the dataset by `source.dataset_name`, which carries the key, so
a re-import **upserts** into the same dataset rather than making a second copy;
`import_rows` is idempotent on `(dataset_id, external_key)`.

### What the dry run refuses, and what it only warns about

Socrata **leaves a null field out of the row object** rather than sending it as
null, so a column's absence from a row says nothing about whether the column
exists. The first version of the dry run checked the first row's keys and
falsely refused both `nyc_dob_licences` and `tx_tdlr_all_licences`. So:

- **Refused (exit 3)** when a column the catalogue measured at **90% or more**
  filled is empty on **every** sampled row — the portal has most likely
  renamed or dropped it, and the fix is the catalogue entry, never letting the
  field fall back to a guessed column.
- **Warned** when the sample's fill is under half the measured fill. A sparse
  column can simply be empty near the start of the data: `business_telephone`
  on Texas TDLR is 10.28% overall and 0% in the first 200 rows.
- The sample is **the first rows by `:id`, not a random draw**, and the output
  says so. It correlates with age and region.

| Exit code | Meaning |
|---|---|
| 0 | the run did what was asked |
| 2 | usage error, or no such source (the message lists every key) |
| 3 | the dry run found nothing importable |
| 4 | the import failed; the dataset row carries the reason |

## What is NOT done

- **No import was run.** `--apply` touches data (R-S7) and no founder
  go-ahead was given. Every number here comes from count queries and dry runs.
- **No lawyer review** of any licence statement, and the ODbL share-alike
  question is open.
- **No scheduled refresh.** A source is re-read when a person runs the script.
- **No row count on `business_datasets`** for licence or attribution: those
  live per-row in `raw_json`. A column for them would need a migration.
- **No ICP wording was changed**, so a strategy whose criteria match none of
  these industries still sources nothing (GAP-LV-25). The industry words a
  given source uses are its own licence-type vocabulary, visible through
  `business_dataset.facets()` after an import.
- **No non-Socrata source.** Everything here is reachable with the paging code
  that already exists; a portal on another platform would need a reader.

## Tests

`tests/test_lead_source_catalog.py`, 43 cases, offline (R-G6), no endpoint
called. What they pin:

- the catalogue has at least 20 sources, unique keys and dataset names, and
  every entry states a licence, a commercial-use position and a measurement;
- **no measured fill exceeds its row count** — the Connecticut entry was
  first wrong this exact way (active-slice rows against whole-table fill) and
  printed 290.98%;
- `fill_percent` does not round 99.96% up to 100%;
- every mapped field is a real `business_dataset` field, every entry maps a
  name to call the lead by, no entry maps a personal phone column, no two
  fields share a column, and `map_columns` accepts every mapping as an
  override — a mapping it refuses would otherwise fail only on a real import;
- a row shaped like each source normalises, with the phone in E.164;
- every URL passes the importer's SSRF shape check, and a `$where` filter
  **survives paging** (one that `socrata_page_url` dropped would silently
  import Connecticut's 861,610 inactive rows);
- provenance names the source, licence and endpoint, says `yes` on the
  share-alike source and nothing on the others, reaches `raw_json` without
  becoming a mapped field, and collides with no real column;
- `dedupe_key` folds four pairs of spellings together, keeps two states apart,
  returns `None` for seven nothing-to-compare inputs, and does not mutate the
  name it was given.

Sabotage-checked: mapping `owner_telephone` as the phone and setting a fill
above the row count each turn four cases red.
