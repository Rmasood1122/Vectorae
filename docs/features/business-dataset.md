# Shared business dataset — import once, every pipeline filters it

## What it does

An admin gives Vectorae **one large business dataset, once**: a public registry
(for example Texas TDLR "All Licenses", ~967k rows), a CSV export, or any JSON
API. From then on, **every strategy (pipeline) of every user** can source leads
from it. Vectorae filters the shared records by that strategy's ICP criteria
and hands the matches to the normal lead chain.

```
admin, once:   API URL / CSV / JSON  ──►  business_datasets + business_records
every batch:   strategy ICP criteria ──►  filter records ──►  lead chain
                                          (skip ones this     (suppression, guardrails,
                                           strategy has)       plan limits, dedupe,
                                                               email find + verify)
```

## Admin: importing a dataset

| Route | What |
|---|---|
| `POST /admin/datasets` `{name, url, column_mapping?}` | Import from an API URL in the background (202). A Socrata endpoint is paged with `$limit`/`$offset` (50,000 rows a page), so the 1,000-row default limit does not apply. |
| `POST /admin/datasets/upload` (form: `file`, `name`, `column_mapping?`) | Import a `.csv`, `.json` (array) or `.jsonl` file, up to 100 MB, in the request. |
| `GET /admin/datasets`, `GET /admin/datasets/{id}` | Status, counts, the column mapping used, the error if it failed, and the top industries / states / cities. |
| `PATCH /admin/datasets/{id}` `{active}` | Switch a dataset off (its rows stop matching) without deleting it. |
| `DELETE /admin/datasets/{id}` | Delete the dataset and its rows. Leads already sourced from it stay. |

For files over 100 MB, run the import against the database directly:

```bash
python3 scripts/import_business_dataset.py --name "TDLR All Licenses" \
    --url https://data.texas.gov/resource/7358-krk7.json
```

**Re-importing is safe.** Rows are keyed on `(dataset, external_key)`, where the
external key is the licence or registration number when there is one, and a
hash of the row otherwise. Running the same import again updates rows and never
duplicates them. The import commits every 1,000 rows, so an interrupted import
keeps what it already wrote.

**Column mapping** is auto-detected from known column names (TDLR's included:
`business_name`, `name`, `license_type`, `license_number`,
`business_address_city_state_zip`, `business_county`, `business_phone_number`).
Pass `column_mapping` (`field -> source column`) to override any of it. Fields:
`external_key, business_name, contact_name, industry, city_state_zip, city,
state, county, postal_code, country, phone, email, domain`. An import with no
business- or contact-name column is refused.

**Normalisation.** City, state and industry are lower-cased. US state names
become two-letter codes. `"AUSTIN TX 78701-1234"` is split into city, state and
zip. US phone numbers are stored in E.164 (`+15125550101`), so that the
suppression list, which stores numbers in that form, matches them. The original
row is kept in `raw_json`.

**SSRF.** The URL must be https on port 443, with a public host and no
credentials (`app/services/safe_fetch.py`). Every page fetch re-resolves the
host, and redirects are not followed.

## Users: sourcing leads from the dataset

```
POST /strategies/{id}/leads/source   {"source": "dataset", "icp_criteria": {...}}
```

**The dataset is the default source for every pipeline.** The leads API,
Quickstart and Autopilot all choose the source with
`business_dataset.choose_source()`:

| `source` in the request | Source used |
|---|---|
| omitted (and every Quickstart / Autopilot / Run Pipeline / daily-job run) | the dataset, **if the criteria name something it can filter on and any record matches**; otherwise the provider (Apollo), so sourcing never stalls before an import or for an ICP the dataset does not cover |
| `"dataset"` | the dataset; 409 `DATASET_NO_MATCH` when nothing matches, or when the criteria name nothing it can filter on |
| `"provider"` | the provider (Apollo) |

Set `DEFAULT_LEAD_SOURCE=provider` to go back to Apollo as the default.

When the dataset is used:

- `industries` and `keywords` match, as substrings, the record's industry (for
  example the licence type) or its business name. Any term can match.
- `locations` match `"Austin, Texas, United States"`, `"TX"`, `"Travis County"`
  or `"78701"`. Each comma part must match the state, zip, city or county.
- `titles` and `company_size_ranges` are not in registry data and are ignored.
- **Criteria with no industry, keyword or usable location never search the
  dataset** (`business_dataset.can_filter`; GAP-OUT-17). Titles or sizes alone
  would match every record. `choose_source` uses the provider for them,
  `search` returns nothing and logs `dataset_search unfiltered_refused`, and
  the preview reports 0 matching. A location that is only a country word
  ("United States") is not a usable location.
- **Businesses only** by default. A record with no business name, such as an
  individual's own licence, is not matched.
- Records this strategy already has a lead for are skipped, so each batch
  reaches new businesses. A different strategy filters the same data afresh.
- If nothing matches, the request answers 409 `DATASET_NO_MATCH`, and no batch
  or spend forecast is created.

Helpers for choosing criteria:
`GET /datasets/facets` returns the top industries, states and cities (counts
only, no rows). `POST /strategies/{id}/leads/dataset-preview` with
`{icp_criteria}` returns how many businesses match and how many are still
available.

## Email lookup (dataset leads with no email or website)

Registry records almost never carry an email or a website, and the lead chain
finds an email only from a company domain. So at the start of the email stage,
each dataset lead with neither gets **one domain lookup by company name**
(`app/services/domain_lookup.py`):

1. Hunter Domain Search with `company=<business name>`. This costs one Hunter
   credit and is cached.
2. The domain is **used only if the organisation Hunter matched is this
   business**. Either both names reduce to the same distinctive words ("Cool
   Air Services LLC" and "Cool Air Inc." give {cool, air}), or the domain
   spells the name (`coolair.com`, `coolairservices.com`). "Texas Electric" is
   never matched to "Bright Electric".
3. An accepted domain is stored as `company_domain`, tagged *Inferred* in
   provenance, and recorded in `enrichment_json.domain_lookup` (accepted,
   rejected, not found or error).
4. The **existing** email stage then runs unchanged on that domain: the email
   finder, the suppression list, Guardrails exclusions and the duplicate check,
   then verification. The lookup never sets an email itself.

Registry names such as `SMITH, JOHN A` are written as `John A Smith`, which is
what a message greets. `DATASET_DOMAIN_LOOKUP=false` switches the step off.
Each looked-up business costs up to two Hunter credits: the domain lookup, then
the email finder.

## Compliance — nothing is bypassed

The dataset is only a lead *source*. Every sourced record goes through
`app/workers/lead_tasks.py` exactly like an Apollo lead:

- the suppression list (email, phone, LinkedIn);
- Guardrails Studio exclusions;
- plan limits and the per-strategy dedupe constraints;
- email finding and verification before any send.

The adapter never invents data. It sets no job title, and it adds no email or
domain the source did not give.

## Limitations (known)

- **The email lookup is a name match.** A business whose name does not match
  its website's name exactly ("Arctic Comfort HVAC" at arcticcomfort.com) is
  missed and dropped as `no_domain`. This is deliberate: a wrong match would
  email a stranger. A record with no contact name gets a domain but no email
  (the email finder needs a person's name) and is dropped as
  `no_person_name`. Both used to be recorded as `no_email_found`; see
  `docs/features/email-stage-visibility.md` for the full set of reasons and
  why one string for all of them hid GAP-LV-01.
- **A found domain must be in the lead's own country**
  (`docs/features/domain-geography.md`). A record with no state or country on
  file is unplaceable and is dropped as `geography_unknown`.
- Matching is deterministic substring matching. An ICP industry like
  "Construction" will not match the licence type "Electrical Contractor" unless
  that word is in the criteria. Use the facets to pick the dataset's own terms.
- A US phone number without a country code is suppressed only when the dataset
  says it is US (state is a US state, or a country column says so).
- Datasets are global to the deployment (single-tenant per P0-D), like the
  suppression list. They are not account data. They are excluded from the
  account export, and `imported_by` is cleared on erasure.
- **Needs founder/legal confirmation:** whether contacting licence holders
  from a public registry is permitted for the intended channels and
  jurisdictions (CAN-SPAM for email, TCPA for calls and texts, and the terms
  of use of the data source).
