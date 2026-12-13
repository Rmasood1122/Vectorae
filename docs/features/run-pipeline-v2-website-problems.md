# Website problems, and whether each is solved — from a page already fetched

Phase **P5** of `docs/program/run-pipeline-v2/STEPS.yaml`. Module
`app/services/website_problems.py`, tests `tests/test_website_problems.py`.
**OFF by default and called by nothing**: no worker, route, connector tool or
prompt reads it this round.

The owner's words: *"find website Problem Detecting Problem solved or not
solved status Detecting"*, and of the pain a run finds, *"many time AI find
Pain in leads but those are 3 -5 years old and already fixed"*.

## The legal line

The module makes **no request of any kind**. It reads what a plain home-page
GET already returned — the record the website stage stored under
`enrichment_json["website"]`, or markup a caller already holds — and nothing
else. It tries no path, form, login, port or parameter and runs nothing against
a site. Probing a site is unauthorised access (UK Computer Misuse Act 1990
s.1 and its equivalents).

This is enforced, not promised: `tests/test_website_problems.py`
(test_the_module_imports_nothing_that_can_make_a_request) parses the module and
fails on an import of `httpx`, `requests`, `socket`, `urllib.request`,
`safe_fetch`, `plumbing` or the reader itself. The reader's record shape is
therefore duplicated as three constants (`RECORD_KEY`, `RECORD_OK`,
`EXCERPT_CAP`) and a test asserts they equal the reader's own.

## Three answers, not two

Every check answers `found`, `not_found` or `cannot_tell`, with the
observation it rests on and the stored fields it read. `cannot_tell` is
**inert**: it never records a problem and never marks one fixed. A reading
that was not a success (`status` other than `ok`: a failed fetch,
`robots_disallowed`, a login page, no record at all) makes **every** check
`cannot_tell`, so a site that went down, or shut us out, does not read as
"fixed".

No word the site wrote is copied into a finding: an observation is our own
fixed wording plus numbers (a year, a character count). A test plants a marker
in the title, description and text and asserts it reaches no observation.

## The checks (closed list: `website_problems.CHECKS`)

| kind | reads | found when | `cannot_tell` when |
|---|---|---|---|
| `no_page_title` | `title` | empty | never, on a successful reading |
| `no_meta_description` | `description` | empty | never, on a successful reading |
| `no_phone_shown` | `tel_links`, `local_business.telephone`, `text_excerpt` | no phone link, no business phone, no number in the text | none seen **and** the excerpt is at its 3,000-character cap |
| `stale_copyright_year` | `text_excerpt` | the latest year in a ©/(c)/"copyright" notice is `STALE_COPYRIGHT_YEARS` (2) or more behind `now` | no notice with a year in the text kept, or the year is in the future |
| `page_nearly_empty` | `text_excerpt` | under `NEARLY_EMPTY_CHARS` (200) of visible text | never, on a successful reading |
| `parked_or_placeholder` | `text_excerpt` | a registrar's for-sale / parking notice; or "coming soon"-type wording on a page under `PLACEHOLDER_MAX_CHARS` (600) | never, on a successful reading |
| `no_booking_or_quote_cta` | `text_excerpt` | no wording asking the visitor to book, call or request a quote | none seen **and** the excerpt is at its cap |
| `no_https` | `final_scheme` | the page was served over plain http | **always, from today's stored record** |
| `no_mobile_viewport` | `has_viewport` | no viewport meta | **always, from today's stored record** |

`now` is injected into `detect`; no clock is read.

## What the stored record does and does not make detectable

Read from `app/services/lead_website.py` (_record) before a check was designed
(R-C9). It keeps `title`, `description`, a 3,000-character `text_excerpt` of
the home page plus at most two more pages, `tel_links`, `social_links`,
`local_business`, `pages`, `status`, `reason`, `fetched_at`. It keeps **no raw
markup, no final URL and no form**, and it strips every email address.

So, honestly:

* **"No contact method" is not decidable.** The reader removes emails and
  stores no form, so the absence of either proves nothing. The check that
  shipped is the narrower `no_phone_shown`, which is.
* **`no_mobile_viewport` needs markup** the record does not keep. It is decided
  only for a page built with `page_from_html`, or once the reader stores a
  `has_viewport` boolean (see Wiring).
* **`no_https` cannot come from this reader at all.** `safe_fetch` requests
  https only, so a site with no TLS is a `fetch_failed` / `network` status,
  indistinguishable from a site that is down. It is decided only from markup
  plus the final URL of a GET some other caller made.
* A copyright notice in a footer past the 3,000-character cut is not seen:
  `cannot_tell`, never "not stale".
* `page_nearly_empty` is also what a site drawn entirely by script looks like
  to a plain GET. The observation says "in a plain read" for that reason.
* A `tel:` link the reader dropped as somebody's own line ("cell", "mobile")
  is not counted, so a site whose only number is labelled that way reads as
  `no_phone_shown` unless the number also appears in the text.
* A title or description that was *only* an email address reads as empty.

## Rows: first sighting, fixed, comes back

`reconcile` writes to `lead_evidence` through `app/services/lead_evidence.py`
(record) and (mark_fixed) only.

* **found, not yet recorded** → a new row, `kind="website_problem"`,
  `observed_at` = the record's own `fetched_at` — when the page was read, not
  when it was judged.
* **found, already live** → the **same** row refreshed (`summary`,
  `detail_json.last_seen_at`); its first-sighting date does not move.
  `last_seen_at` (`app/services/website_problems.py` (LAST_SEEN_KEY)) is the
  date the freshness reader ages the problem from, so a problem seen again
  today is a live pain however long ago it was first seen
  (`docs/features/run-pipeline-v2-pain-freshness.md`, "Which date an age is
  measured from"). Renaming the key breaks that silently; the cross-module
  test `tests/test_run_pipeline_v2_cross_module.py` catches it.
* **not_found, and a live row exists from an earlier reading** → `mark_fixed`
  at this reading's date. A later reading that still shows the fix does not
  move that date.
* **cannot_tell** → nothing.
* **found again after being fixed** → a new row; the fixed one keeps both
  dates. The history of a problem is its rows in order.
* A reading **older** than a live row cannot fix it (`stale_ignored`).

Returns `{"new", "still_open", "fixed", "cannot_tell", "stale_ignored"}`.
`check_lead` is the convenience over the stored record and adds
`"skipped": "not_read"` when there was no successful reading.

### Why the check is carried in `source`

The row's identity is `(lead_id, kind, source, observed_at)` and `kind` is a
closed set in `lead_evidence.KINDS`. Two problems found in **one** reading
share the lead, the kind and the date, so they would collapse into one row.
The check is therefore carried in `source` as `company_website:<check>`:
prefix 16 + a check kind of at most 40 = 56, under the column's `String(60)`,
counted by test_no_kind_or_source_exceeds_its_column (M-100). A consumer that
filters on `source == "company_website"` exactly will **not** see these rows;
it must use the prefix. A check kind is therefore never renamed, only added.

## Status per lead

`status_for_lead` → `unsolved` (at least one live row), `solved` (rows exist,
all fixed), `none_found`, `not_read`. With no row at all the stored record is
judged as it stands, so a lead that was never checked because the flag is off
does not read as `none_found` while its page shows a problem. Asking writes
nothing.

## Tenancy (R-C4)

Every entry point takes `owner_user_id`. The lead is resolved through
`Lead → Strategy → Product.user_id` **before** any read or write, and the row
query carries the same join, so another account's lead raises `NotOwned`
(a route turns it into 404) with nothing read and nothing written. Pinned on a
two-account fixture.

## What a finding may be used for

A row here is a dated observation, **not** a researched fact about the
prospect. Copy generation may not assert one as something we researched
without the research-claim guard — `app/services/generated_copy_guard.py`
(check_research), M-86. No prompt is touched and none reads these rows.

Reported, not changed (R-C1): M-86's premise test scans `app/` for
identifiers containing `screenshot`, `visibility_audit` or `serp_`. A module
named `website_problems` passes it while being a step towards a prospect-facing
audit, so that test staying green is **not** reassurance that the premise still
holds; it must be revisited before any prompt is given these rows (STEPS.yaml
P5.2).

## Not built

* **No model pass** (STEPS.yaml P5.3). Every check is deterministic. A later
  one must hand page text to a model only through `prompt_safety` (R-L5).
* **What counts as a "website problem" is still the owner's to define** — the
  escalation on P5 in STEPS.yaml is open. The nine checks are a deterministic
  starting list, not his answer.
* **No freshness threshold and no send rule** (P7).
* **PostgreSQL** behaviour was not run (R-G6: the suite is SQLite).
* The test file is not sealed (GAP-GATE-06's open question).

## Wiring (none of it done here)

1. **Flag — done 2026-12-13, still off.** `website_problems_enabled` is in
   `app/services/system_settings.py` (DEFAULTS) with a default of False,
   pinned by `tests/test_run_pipeline_v2_flags.py`.
2. **Call site.** In `app/workers/lead_tasks.py` (read_lead_websites_impl),
   inside the per-lead `try`, after the reader has settled the lead and before
   that lead's commit: when the flag is on, call `check_lead(session, lead,
   now=now, owner_user_id=<the batch's owner>, commit=False)`. One lead
   settled completely before the next (M-92); a same-domain copy is checked
   too, since it carries its own record.
3. **Reader, optional.** To make `no_mobile_viewport` decidable, have
   `lead_website` store one boolean, `has_viewport`, for the home page;
   `has_form` likewise. `page_from_record` already reads both (and
   `final_scheme`) when present and typed, and ignores them otherwise. This
   needs a `READER_VERSION` bump and is a change to what is kept about a site.
4. **A reference to the reader by name in `app/` breaks a test.**
   `tests/test_lead_website.py` (test_it_is_wired_into_no_prompt_and_no_score)
   lists every file under `app/` that mentions `lead_website.` — a comment
   counts. This module avoids the string for that reason.

## Wired 2026-12-13 (still off)

`app/workers/lead_tasks.py` (_WebsiteProblems) calls `check_lead` for each lead
of the website stage, right AFTER that lead's website record is committed and
in a commit of its own, only while `website_problems_enabled` is stored `true`
(default **False**, `app/services/system_settings.py` (DEFAULTS)). Off: the
module is not imported by the stage and the stage's result has no key of it.
On: the result gains `problems_checked`, `problems_new`, `problems_fixed`,
`problem_errors`. A check that raises costs neither the record nor the batch
(counted in `problem_errors`). It changes no lead status and no score. The
owner is the batch's strategy's owner (R-C4).

Still not done: `has_viewport` is not added to the reader's record, no
`pipeline_run_id` is passed (the lead chain has none), and no prompt, route or
connector tool reads a finding (M-86) -- `tests/test_website_problems.py`
(test_only_the_website_stage_calls_it) refuses any other caller.
