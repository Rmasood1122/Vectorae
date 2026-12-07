# Licence registry files as a lead source (converters only)

## What it does

Two command-line scripts turn a state contractor-licence file, downloaded by a
person, into one CSV layout:

| Script | State | Input |
|---|---|---|
| `scripts/tdlr_to_vectorae.py` | Texas (TDLR) | one licence CSV |
| `scripts/cslb_to_vectorae.py` | California (CSLB) | one licence CSV, plus an optional personnel CSV joined by licence number |

Both write the same columns, in the same order: `client_name`, `email`,
`company`, `title`, `phone`, `license_type`, `license_number`,
`license_expires`, `city`, `city_state_zip`, `county`, `source`.

Both are standard library only. Neither opens a network connection, downloads
a file, calls a paid service, or imports anything into Vectorae: the output
is a file on the operator's disk. `tests/test_licence_converters.py` scans
both sources for network modules and search-vendor names.

## Fill report and refusal

Before any file is written, each script prints a fill report: the number of
converted rows; the percentage (and count) that have a phone, a name, a
title, a state and an email; and each licence type with its count. The report
holds counts, percentages and licence-type names only — never a phone, a name
or an address from a row.

If fewer than `--min-phone-fill` percent of the converted rows have a phone,
the script **refuses**: it prints
`refused: only X% of rows have a phone (minimum Y%). No file was written.` to
stderr, writes no file, leaves an existing output file untouched, and exits
with code 3.

| Exit code | Meaning |
|---|---|
| 0 | file written (also when no row matched the filters, as before) |
| 2 | usage error, missing input file, or a required column not found |
| 3 | refused for too few phones; nothing written |

- The default minimum is **50**. That is a builder's number, not a founder
  decision: the decision says only that a file with "low" phone fill is
  refused. It is `DEFAULT_MIN_PHONE_FILL` in `scripts/tdlr_to_vectorae.py`.
- `--min-phone-fill 0` switches the check off and prints
  `warning: phone check switched off`. It exists because the Texas script's
  older documented use — filling in emails by hand for Bulk Import — does not
  need phones. It is a choice a person types, never a default.
- The Texas A/C Contractor file was measured at 0% phone (measured on a
  downloaded file on 2026-12-06, recorded in the project's memory notes; not
  re-measured for this change). It is therefore refused by default. "About
  99% phone" was measured for some other Texas licence types only, not all.

## Business phones only

Founder decision, 2026-12-06: only a business phone may ever be given to
callers. Both scripts choose the phone column with one function
(`pick_phone_column` in `scripts/tdlr_to_vectorae.py`), by what the header
says:

| The header says | Examples | What happens |
|---|---|---|
| business phone and nothing else | `BUSINESS PHONE`, `Business Phone Number`, `BusinessPhone`, `Business Telephone`, `Business Main Phone`, `Business Office Phone` | used |
| owner or personal phone | `OWNER PHONE NUMBER`, `Home Phone`, `Mobile`, `Cell Phone`, `Personal Phone`, `Residence Phone`, `Business Owner Phone`, `Business Mobile`, `Business Wireless Phone`, `Business Qualifier Phone`, `Business Hm Phone`, `Business After Hours Phone`, `Business Spouse Phone`, `Business Principal Phone`, `Business Mbl Phone`, `RMO Phone`, `Business Handy` | **never used**, whatever flag is given; naming it with `--phone-column` or `--column phone=` stops with exit code 2 |
| a phone, not whose | `PHONE`, `Phone Number`, `Telephone`, `Contact Phone`, `Office Phone`, `Company Phone`, `Work Phone`, `Business Contact Phone`, `Business Phone Alt` | **not used by default**; used only when the operator names it: `--phone-column "PHONE NUMBER"` |
| not a number to call | `Phone Type`, `Business Phone Ext`, `BusinessPhoneExt`, `Business Fax` | ignored |

Changed 2026-12-07, after two holes were found:

- "business" was looked for anywhere in the header, so `Business Wireless
  Phone` or `Business Contact Phone` was taken with no flag. Now a header is
  a business phone only when every word in it is one of: business, phone,
  telephone, tel, number, no, num, main, office, line, primary. Any other
  word makes it "a phone, not whose", unless the word is a personal one.
- `--phone-column` refused a personal column only when its header also had
  a phone word, so `--phone-column "Owner Number"` was accepted. Now a named
  column is refused when its header has a personal word at all (`Owner
  Number`, `Home Number`, `Owner Ph`, `Personal Contact No`).
- Personal words: owner, personal, home, mobile, cell, cellular, residence,
  residential, private, wireless, proprietor, qualifier, individual,
  emergency anywhere in the header; mob, cel, hm, res, direct, after as a
  word of their own. The list is the builder's and is not complete: a
  header that names a person in a way not on it is "a phone, not whose".

- A personal word wins over a business word (`Business Mobile` is personal).
- A blank business phone is left blank. It is never filled from another
  column.
- `--phone-column HEADER` is the operator's own statement that the column is
  the business line. The script cannot check that statement. `--column
  phone="HEADER"`, the older spelling, goes through the same check.
- The fill report prints, under the percentages, which column was used and
  why (`phone column: "BUSINESS PHONE" (headed as a business phone)`, or
  `named with --phone-column`, or `phone column: none`), and one `not used:`
  line per phone column that was left out. Header names only, never a value.
- When no column is used every row has no phone, so the file is refused by
  the low-phone check (exit 3) unless that check is switched off.

What this is based on, and what it is not:

- Texas: the TDLR A/C Contractor file's header has both `BUSINESS PHONE` and
  a bare `PHONE NUMBER` (read from a downloaded file on 2026-12-06, recorded
  in the project's memory notes; not re-read for this change). Nothing read
  says what `PHONE NUMBER` holds, so it is not used by default. The headers
  of other TDLR files are NOT VERIFIED.
- California: the CSLB licence file is reported to include a telephone
  (secondary source). Its real header is NOT VERIFIED. If it is a bare
  `Phone`, the script uses no phone until the operator passes
  `--phone-column`, and whether that column is a business line is then the
  operator's call, not something the script established.
- **The rule reads headers, not numbers.** A sole trader may give a personal
  mobile as the business phone, and a column headed `BUSINESS PHONE` will
  carry it. No line-type check exists. This change cannot detect that.
- **The personal-word list has holes by nature.** On 2026-12-07 these words
  were added after a column headed with one of them could still be named:
  spouse, husband, wife, licensee, principal, partner, officer, member,
  applicant, guardian, relative, family, kin, handy, responsible, `mbl`,
  `rmo`, `rme`; and `ph` now counts as a phone word. A header that names a
  person's line in a word not on the list can still be named with
  `--phone-column`. None is ever taken without that flag. The words are
  looked for anywhere in the header, so `Business Membership Phone` is
  refused too: that errs towards not taking a column.
- **The dataset importer, changed 2026-12-07** (`app/services/business_dataset.py`):
  - a column headed as an owner's or a personal phone
    (`is_personal_phone_column`, the same word lists) is no longer kept in
    `business_records.raw_json`. Before, a CSV handed straight to the
    importer had its `Owner Phone` and `Owner Mobile` values stored there,
    though nothing read them as the lead's phone;
  - a column mapping that names such a column as the phone is refused
    (`DatasetError`);
  - `contact_phone` is no longer taken as the phone by itself; a mapping can
    still name it.
  It still takes `business_phone`, `phone`, `phone_number` and `telephone`
  with nobody naming them: `phone` is the column the converters write. So a
  raw registry file with a bare `Phone` column, given to the importer without
  a converter, is still read as the business phone. **Rows imported before
  this change keep what they stored**; nothing rewrites `raw_json`. A header
  made of a phone word and a personal word that is not a phone column at all
  (`Mobile Home Installer`) is dropped from `raw_json` too. Leads from other
  sources keep whatever phone the source gave.

### A behaviour change to the Texas script

Before this change `scripts/tdlr_to_vectorae.py` wrote its file whatever the
phone fill. Now a low-phone file exits 3 unless `--min-phone-fill` is lowered.
For a file that passes the check the output file is byte-for-byte what it was
(compared on a made-up five-row file, old script against new); only the
printed text gains the report above the existing `wrote N leads` line.

## Licence types and the strategy's industry words

The dataset import reads `license_type` as the record's **industry**
(`business_dataset.COLUMN_ALIASES["industry"]`), lower-cased. The fill report
prints the distinct licence types so a person can compare them with the
strategy's industry words **before** any import. If they do not match, the
industry is matched only through the company name; by the program's own
calculation from the scoring code (not run on real leads) such a lead scores
79 instead of 85 and does not pass an "above 80" cut.

For California this needs particular care. The real License Master file
(read 2026-12-07) carries classification **codes**, several in one field:
`C20`, `B| C20| C36`. No strategy industry word matches a code, so a
California lead would get the industry floor of the call score and never
reach the bar. The script has no table of what a code means. Two things were
added: `--license-type-as "Air conditioning contractor"` writes the
operator's own words as every row's `license_type`, and without it the script
prints a note that the codes will match no industry word. Which words to use
for which code is the operator's decision, to be checked against the
strategy's industry words.

## Titles

- **California**: `title` is the personnel row's own role text, whitespace
  tidied and otherwise unchanged. A licence with no personnel row, a run with
  no `--personnel` file, or a person whose role is blank gets an empty title.
  The script never writes "Owner" unless the role field says so. When a
  licence lists several named people, the first in file order is written and
  the rest are counted and printed as `skipped people: N`; the script makes no
  guess about who is senior.
- **Texas** (changed 2026-12-06, founder decision "no invented title"): the
  script no longer writes `Owner`. `title` is the row's own value in a role
  column — a header that is exactly `TITLE`, `JOB TITLE`, `CONTACT TITLE`,
  `ROLE` or `POSITION` — whitespace tidied and otherwise unchanged; a file
  with no such column, or a row whose value is blank, gets an empty title.
  A header `OWNER NAME` is **not** taken as a stated role: it names a column,
  and on a company licence the value can be the company. The TDLR A/C
  Contractor file has no role column (read 2026-12-06, memory notes), so
  every row from it has an empty title. Whether any TDLR file has one is NOT
  VERIFIED.

**What the Texas change costs.** A Texas lead from a file with no role column
now has no title, so:

- it is held at `FLAGGED` instead of reaching `VERIFIED` automatically, and
  only a `verified` lead can be enrolled in an email sequence — no email goes
  to it unless a person moves it to `verified` by hand;
- it is scored with an unknown title, which by the hand calculation in the
  call-sheet design gives 60, under the call sheet's bar of 80; and the call
  sheet lists `verified` leads only. So such a lead does not reach the call
  sheet either, unless a person verifies it and its score passes the bar;
- this is the state GAP-LV-16 described ("every dataset lead held at
  `FLAGGED`") returning for Texas files, this time because the source really
  has no title rather than because one was dropped. The earlier way out was
  the invented `Owner`, which is the thing removed.
- Rows already imported keep the `Owner` they were given, in
  `business_records.title`, in `raw_json` and on any lead made from them.
  Nothing here changes stored data.

A lead with an empty title is held at `FLAGGED` by
`gate_automatic_verification` in `app/services/lead_status.py` for a person
to review. That gate is not changed here, and must not be relaxed to let
titleless registry rows through (MEMORY.md M-52): the fix for a missing title
is a source that carries one.

## California: what was checked against the real file

**Checked (2026-12-07): the header of the License Master file.** Its 52
column names were read from the file the board publishes, and every column
the script uses is now matched with no flag: `LicenseNo`, `BusinessName`,
`BusinessPhone`, `City`, `State`, `ZIPCode`, `County`, `country`,
`Classifications(s)`, `ExpirationDate`, `PrimaryStatus`, `BusinessType`
(`tests/test_cslb_real_header.py` holds the header and made-up rows). The
script was also run over a partial copy of the file, written to a scratch
folder only; nothing was imported. On 90,965 rows, `--classification C20
--active-only` wrote 4,579 rows, 99.9% with a phone; 246 more were dropped
as not `CLEAR`.

**NOT VERIFIED:** no complete copy of the file exists (each download was cut
short), so every count is an undercount. The personnel file could not be
downloaded: **the names in `PERSONNEL_FIELDS` are still guesses**, and what
its role field contains is unknown. The script never fetches a file.

What the real file changed in the script:

| Found | Before | Now |
|---|---|---|
| The header is `Classifications(s)` | not matched: `--classification C20` dropped every row and still exited 0 | matched |
| Codes are written `C20` but `C-6`, several per field, split by a bar | a substring test: the documented `c-20` matched nothing, and `B` kept `ASB` and `B-2` | a code is matched whole (a piece, or the first word of a piece); the dash and the case are ignored |
| A filter can keep nothing | an empty file, exit 0 | exit code 4, nothing written; `--classification` with no classification column is exit code 2 |
| `PrimaryStatus` says whether the licence is suspended | `--active-only` read the expiry date only; a suspended licence passed | `--active-only` also drops a status that is not `CLEAR` when the file has the column; `--active-status TEXT` adds one to keep; with no status column the script says the date alone was read |
| `BusinessType` is `Sole Owner` for about 4 rows in 10 | not read | written in the output column `entity_type` (not `business_type`, which the importer would read as an industry); the report counts the sole owners; `--exclude-business-type "Sole Owner"` leaves them out |
| A few rows have a `country` of another country | not read | such a row is left out and counted |

Whether to leave sole owners out is not decided. The phone a sole owner
registers as the business phone may be a personal mobile; the header cannot
tell and no line-type check exists.

The safety net for a file whose headers differ:

1. `--list-columns` prints the headers the given files really have (headers
   only, no rows) and stops.
2. `--column FIELD="Header"` names a licence-file column;
   `--personnel-column FIELD="Header"` names a personnel-file column.
3. A required column that is not found stops the script with exit code 2 and
   the list of the file's columns, before anything is written. Required:
   `license_number` in the licence file; `license_number`, `name` and `role`
   in the personnel file.
4. An optional column that is not found is named in a `note:` line.
5. A header matches only when it **is** one of the candidate texts, with case
   and punctuation folded. The Texas script also accepts a header that starts
   with a candidate; the California script does not, because a file with
   `License Status` and no number column was read as if the status were the
   number: every row got the number `Active` and all but one were dropped as
   duplicates, exit 0. Such a file now stops with exit code 2.

Defaults, licence file: `license_number`, `company`, `phone`, `city`,
`state`, `zip`, `county`, `classification`, `expires`. Personnel file:
`license_number`, `name`, `role`. The candidate header texts for each are in
the script.

State handling: when the licence file has a state column, the row's own value
is used, and a row with a blank state is written with no state (not guessed).
Only when the file has **no** state column is every row written as `CA`, and
the script prints that it did so. A CSLB licensee can have an address outside
California, so the first real run should check this. A state is written
only as a two-letter code: `California` becomes `CA`, and any other value
that is not two letters is not written as a state (the rows are counted in a
`note:` line). `city_state_zip` is
written as `City ST ZIP` — the one shape the dataset import reads a state
from (`business_dataset.split_city_state_zip`) — so a row with no zip carries
no state either.

Other California behaviour:

- **The two files are joined on the licence number without leading zeros**, so
  `0012345` in one file and `12345` in the other are one licence. The number
  is written as the licence file has it.
- **The output may not be a file being read.** `-o` naming the licence file
  or the personnel file stops with exit code 2 before anything is written.
- **Text that is not UTF-8 is replaced, and the script says so.** Both scripts
  read with undecodable bytes replaced, which changes a name. The California
  script prints `warning: N rows hold text that was not UTF-8`; the file is
  still written. The Texas script prints no such warning (unchanged).
- **A file with no rows, or with every row filtered out, is written with a
  header only and exit code 0** (both scripts; the phone check needs at least
  one row). The printed `fill report: 0 rows` is the only sign. The one
  exception is California's `--classification`: when no licence holds the
  code, nothing is written and the exit code is 4.

## Importing the output (not done here)

Nothing in this change runs an import. For whoever does:

- `scripts/import_business_dataset.py` changes data. It needs the founder's
  go-ahead and a dry run first (rule R-S7). The script as it stands has no
  dry-run option of its own.
- **The import needs `--mapping '{"contact_name": "client_name"}'`.**
  `client_name` is not one of `business_dataset.COLUMN_ALIASES["contact_name"]`,
  so without the mapping the record has no person name and the lead has no
  name to greet. The mapping functions were exercised on a made-up row in
  `tests/test_licence_converters.py`; the import script itself was not run
  (NOT VERIFIED by execution).
- A made-up California row passed through `business_dataset.map_columns` and
  `normalise` comes out with state `ca`, country `US` and a `+1` phone (same
  test).

## Not decided, not built

- Whether Texas or California licence-file terms of use allow sales calls is
  an open question for a lawyer. Nothing here answers it.
- No do-not-call list check, no state calling-rule check: those are other
  parts of the call-sheet work.
- No download, no scheduled refresh, no provenance columns on
  `business_records` (licence number, status and source reach a record only
  inside `raw_json`).
- No other state.
- No header alias was added to the Texas script: no real file was read for
  this change.

## Tests

`tests/test_licence_converters.py` — made-up rows only. Texas: refusal with no
phones (exit 3, no file, existing file untouched), the report's contents, the
switch-off, the 40% case, zero matching rows. California: title only from the
role, blank role, no personnel row, several people on a licence, same header
as Texas, Bulk Import parser accepts the output, dataset normalising to
`ca`/`US`, the state column, filters, duplicate licence numbers, unknown
headers and both override flags, refusal with no phones, a status column
never taken for the licence number, whole-header matching, leading zeros in
the join, a state name, an output path that is an input, and the not-UTF-8
warning.
`tests/test_phone_column_strictness.py` — the two holes closed on 2026-12-07
(a personal column named without a phone word; a business header with
another word in it), and the personal words added the same day.
`tests/test_cslb_real_header.py` — the real header with made-up rows: every
column found with no flag, whole-code classification matching, the exit
code when a filter keeps nothing, the status read by `--active-only`, the
business type counted, written and excluded, a row abroad left out, and the
trade written in words.
`tests/test_dataset_importer_phone_columns.py` — the importer: a personal
phone column not stored in `raw_json`, refused in a mapping, `contact_phone`
only when named, and the importer and the converters agreeing on what is
personal.

`tests/test_business_phone_only.py` — both scripts: how a header is classed
(business, personal, unknown, not a number), the business column taken and
named in the report, a blank business phone never filled from another column,
owner and personal columns never written and refused when named, a bare phone
column unused until `--phone-column`, a missing named column; Texas: no title
without a role column, `OWNER NAME` not a role, the role column's own text,
whole-header matching for the role column.
`tests/test_tdlr_to_vectorae.py`: one assertion changed on 2026-12-06 (the
title of a named row is now empty, by the founder decision above); likewise
the Texas report's title line in `tests/test_licence_converters.py`.
