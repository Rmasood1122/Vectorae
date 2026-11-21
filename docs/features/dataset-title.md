# The shared dataset carries a contact's title

## What it does

A business dataset row's contact title is detected at import, stored on
`business_records.title`, and copied onto the lead
(`dataset_lead_source.record_to_raw`). A source that gives no title still
produces no title: it is never guessed.

Column aliases (`business_dataset.COLUMN_ALIASES["title"]`):
`title`, `job_title`, `contact_title`, `owner_title`, `position`.
A dataset whose column means something else can be re-pointed with
`column_mapping` at import, like any other field.

## Why

`#282` made a non-empty `Lead.title` a precondition of an automatic
`VERIFIED` (`app/services/lead_status.py` `gate_automatic_verification`), and
`VERIFIED` is the send gate: `sequence_engine.ENROLLABLE_STATUSES` is exactly
`{VERIFIED}` (`app/services/sequence_engine.py:91`).

The dataset path could not satisfy that rule at all:

| Step | Before |
|---|---|
| `scripts/tdlr_to_vectorae.py` | *writes* `"title": "Owner"` into the CSV |
| `business_dataset.COLUMN_ALIASES` | no `title` field — the column was dropped |
| `business_records` | no `title` column — it survived only inside `raw_json` |
| `dataset_lead_source.record_to_raw` | `title=None`, hard-coded |

So every shared-dataset lead reached `FLAGGED` and stopped there, for ever,
with no automatic path out — while the title the gate wanted was being
generated upstream and thrown away two layers later. The dataset source is
the only live lead source, so in practice nothing could be mailed.

This change does not relax the gate. It supplies the evidence the gate asks
for, from the source data, where the source data has it.

## The rule

- A title is read only from a mapped title column, cleaned and truncated to
  200 characters (`TITLE_LIMIT`, the width of both `business_records.title`
  and `Lead.title`).
- An empty, whitespace-only or absent title stays `None`. Such a lead still
  holds at `FLAGGED` for a person to judge — `#282` is unchanged.
- Nothing here promotes a lead. It only makes the existing gate satisfiable.

## Rows imported before this existed

`normalise` keeps every non-empty source column in `raw_json`, so a title
imported earlier is still recoverable without re-importing:

```bash
python -m scripts.backfill_business_record_title
```

```bash
python -m scripts.backfill_business_record_title --apply
```

Dry run by default (R-S7); `--apply` needs a founder decision and a backup.
`business_dataset.backfill_titles` fills an empty title only, from
`title_from_raw` (the same aliases and cleaning as a live import, so a
backfilled value equals a re-imported one). It never overwrites a title and
never guesses one.

**It does not touch the `leads` table.** Leads already created keep
`title=None` and stay `FLAGGED`; the `flagged -> verified` move is
deliberately manual (`ALLOWED_TRANSITIONS`). Re-deriving a title onto
existing lead rows, and what should then happen to their status, is a
separate decision and is not done here.

## Schema

`0115_business_record_title` — adds `business_records.title`
`String(200) NULL`. Schema only, no data step, reversible.

## Tests

`tests/test_dataset_title.py` (28 cases): the mapping and every alias,
normalisation and truncation, the import, the `record_to_raw` line that was
hard-coded, the backfill (dry run, apply, no-overwrite, no-guess, paging),
and both directions of the send gate — a titled dataset lead reaches
`VERIFIED`, an untitled one still holds at `FLAGGED`.
