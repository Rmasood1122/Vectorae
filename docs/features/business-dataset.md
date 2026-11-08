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
| omitted (and every Quickstart / Autopilot run) | the dataset, **if any record matches the ICP**; otherwise the provider (Apollo), so sourcing never stalls before an import or for an ICP the dataset does not cover |
| `"dataset"` | the dataset; 409 `DATASET_NO_MATCH` when nothing matches |
| `"provider"` | the provider (Apollo) |

Set `DEFAULT_LEAD_SOURCE=provider` to go back to Apollo as the default.

When the dataset is used:

- `industries` and `keywords` match, as substrings, the record's industry (for
  example the licence type) or its business name. Any term can match.
- `locations` match `"Austin, Texas, United States"`, `"TX"`, `"Travis County"`
  or `"78701"`. Each comma part must match the state, zip, city or county.
- `titles` and `company_size_ranges` are not in registry data and are ignored.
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

- **Registry data usually has no email and no website.** The lead chain finds
  an email only from a company domain, so a record with neither is dropped at
  that stage as `no_email_found`, the same as any provider's lead. TDLR records
  give a phone and an address. To turn them into emailable leads, a
  company-domain lookup (a paid provider) would have to run between sourcing
  and email finding. That is not built.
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
