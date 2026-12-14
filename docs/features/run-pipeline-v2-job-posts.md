# Job posts for every lead

Phase **P4** of `docs/program/run-pipeline-v2/STEPS.yaml` (step P4.2, and the
record P4.1 asks for). The owner's words: *"then it check Job Posts for every
Lead"*.

His decisions, 2026-12-13, which this change follows and does not reinterpret:

* *"Build it But turn off in Production."*
* A hard spend cap of **$50 a month in total**, every vendor together — so
  **no paid provider may be called**.
* The freshness window is **under 90 days**.

## What this change is, and what it is not

One new module, `app/services/job_posts.py`, its tests and this page. It is
called by **nothing**: no stage, task, route, setting, migration or screen is
added, so nothing in production changes (the WIRING section at the end says
what a later change must add). It makes **no model call** and writes no row.

## What existed before

No job-post check of any kind. The only "hiring" signal in the product is
`app/services/signal_radar.py:49` (HIRING), which is Apollo's six-month
headcount growth — not a job post — and carries no date of its own. Sourcing
has been dataset-only since #399 (GAP-LV-24), so that Apollo record is not
refreshed either. `app/services/lead_website.py:97` (_FOLLOW) follows only
`about` and `contact` pages; it does not read a careers page.

## The one rule: a date, or nothing

The question is "is this company advertising a vacancy **now**". A source that
cannot date a posting cannot answer it. A careers page can sit unchanged for
years, so **"there is a jobs page" is not evidence** — it is exactly the stale
signal the owner is complaining about.

So every post (`app/services/job_posts.py` (JobPost)) carries four things:

| Field | Values |
|---|---|
| `posted_at` | an aware UTC datetime, or `None` |
| `date_basis` | `employer_posted` · `vendor_first_seen` · `none` |
| `source` | `careers_page_jsonld`, one of the six board names, or `predictleads` (the posting's own field; the evidence **row's** `source` adds a per-posting key, see "One evidence row per posting") |
| `still_open` | `True` · `False` · `None` (nobody says either way) |

`employer_posted` is the employer's own publication date. `vendor_first_seen`
is when a vendor's crawler first saw the posting, which is a later date and a
different fact; a post dated that way says so. `none` means no date.

A lead's answer (`app/services/job_posts.py` (JobPostResult)) has a
`status`:

* `dated_evidence` — at least one post has a date.
* `no_dated_evidence` — nothing dated was found. A careers page with no
  `JobPosting` markup, and a page whose postings carry no `datePosted`, both
  end here. `reason` says which: `no_careers_page` or `no_dated_posting`.
* `skipped` — the lead has no company domain and no page (`no_company`). The
  lead is not dropped or changed; there was nothing to check.

### Freshness

`app/services/job_posts.py` (is_fresh) takes `now` as an argument — the
module never reads a clock (a test fails if it does) — and returns true only
when **all** of these hold:

* the post has a date and its basis is not `none`;
* the date is **strictly under** `window_days` old (default 90,
  `app/services/job_posts.py` (WINDOW_DAYS)): 89.99 days is fresh, 90 is not;
* the date is not more than one day in the future (a date-only `datePosted` is
  midnight in the employer's zone, which can be most of a day ahead of UTC);
* `still_open` is not `False`.

An undated post is never fresh at any window, and
`app/services/job_posts.py` (evidence_fields) returns `None` for it, so it
cannot become a `lead_evidence` row either
(`app/services/lead_evidence.py:67` (record) refuses a row with no
`observed_at` in any case).

## Three layers, cheapest first

`app/services/job_posts.py` (check) runs them in order, and each runs only
for what the one above missed — "missed" meaning it produced no dated post.

### 1. The lead's own careers page

`app/services/job_posts.py` (parse_careers_page) reads schema.org
`JobPosting` JSON-LD — `title`, `datePosted`, `validThrough` — out of markup
**the caller hands in**. This module fetches no lead site. The caller fetches
through `app/services/safe_fetch.py:203` (fetch_page), which R-L7 requires and
which is how `lead_website` reads a site, and should honour `robots.txt` the
way `app/services/lead_website.py:421` (_robots) does. `FetchResult.raw` is the
markup to pass.

`still_open` here comes from `validThrough` alone: past → `False`, future →
`True`, absent → `None`.

Hostile markup is bounded: the page is cut at 600,000 characters, JSON-LD is
walked with a stack (no recursion), 12 levels deep, 5,000 nodes and 60
postings at most.

### 2. Six free applicant-tracking boards, by a discovered token only

Greenhouse, Lever, Ashby, SmartRecruiters, Workable and Recruitee publish
unauthenticated board feeds, keyed by the employer's **board token**, not by
domain. `app/services/job_posts.py` (discover_boards) finds a token only
in a link (`href` or `src`) on the careers page itself, or in the page's own
final URL, on an exact vendor host over https.

**The board must be the lead's own.** A page can link another company's
board — a parent group, a staffing agency, a "we use Greenhouse" badge, a
partner — and that company's vacancies are not this lead's hiring. So a
discovered board is kept only when `app/services/job_posts.py`
(is_leads_board) finds evidence it belongs to the lead: its token equals the
first label of the lead's own domain, or it matches the lead's company name
by the repo's existing matcher, `app/services/domain_lookup.py` (names_match)
— the same rule that decides whether a domain belongs to a business; no new
fuzzy matcher. Anything else is skipped with the note
`<provider>:not_the_leads_board` and is **not asked**. A caller that passes
neither `company_name` nor a domain gets no boards at all: with nothing to
compare against, ownership cannot be shown. `check` takes `company_name=` for
this. The cost is recall: a company whose board token is an abbreviation the
matcher does not accept is skipped.

**A token is never guessed, derived from a company name or enumerated.** The
research measured Workable answering HTTP 429 — "Too many requests for
resources that do not exist (404). Access is temporarily blocked" — after a
handful of wrong names. `BoardReader.read`
(`app/services/job_posts.py` (read)) refuses any reference that discovery
would not have produced, before any call. At most two boards are asked per
lead, each **once**: there is no retry, so a board that answers 429 or 404 is
left alone. A failure is a note on the result (`lever:rate_limited`), never an
exception, and the lead still gets its answer.

| Board | Date read | Verified |
|---|---|---|
| Greenhouse | `first_published` — **not** `updated_at`, which an edit moves | live probe, 2026-12-13 |
| Lever | `createdAt` (epoch milliseconds) | live probe; the vendor's README omits the field |
| Ashby | `publishedAt`; `isListed` gives `still_open` | live probe |
| SmartRecruiters | `releasedDate` | live probe |
| Recruitee | `published_at` | **vendor's documentation only**; both probes answered 404 |
| Workable | **none read** | the field name could not be verified, so a Workable posting is listed, undated and never fresh |

Those probes were made by the research, not by this change: nothing here has
called any board (R-S6). The tests replay synthetic answers of the documented
shapes.

**R-L7.** These calls do not go through `safe_fetch`, and that is deliberate:
`safe_fetch` exists for user-supplied URLs and accepts only HTML and plain
text (`app/services/safe_fetch.py:59` (_ALLOWED_TYPES)), while a board feed is
JSON on a fixed vendor host. The host of every board URL is a constant in
`app/services/job_posts.py` (_BOARDS); the only part a page can influence
is a token that matched `[A-Za-z0-9][A-Za-z0-9_-]{0,63}` **in full**
(`fullmatch`: the earlier `$` accepted a trailing newline, and the URL
library's error then escaped `read`), so it cannot change the host or the
path. Any failure to build or send the request — an invalid URL included,
noted as `<provider>:bad_url` — is a note on the result, never an exception;
only the worker's own time-limit signal is let through. They go through the repo's own HTTP layer,
`app/integrations/plumbing.py:167` (BaseHttpAdapter): one log line per call, a
six-hour cache so the same board is not read twice, and a circuit breaker per
vendor. An open breaker raises `app/integrations/plumbing.py:66`
(CircuitOpenError), which is **not** an `ExternalAPIError` (M-90); both are
caught.

### 3. PredictLeads — present, disabled, refusing

`app/services/job_posts.py` (PredictLeadsSource) is the only domain-keyed
option here, and it is paid: one credit per lookup, $0.04 a credit at the
smallest top-up. Under a $50 total cap it stays off. `lookup`
(`app/services/job_posts.py` (lookup)) raises `PaidLookupRefused` **before
any call** unless every one of these holds:

1. the source is enabled — the setting `job_posts_predictleads_enabled`, which
   does not exist in `app/config.py` today and so reads as off. Only the
   boolean `True` switches it on; `1` and `"true"` do not;
2. the value is a plain domain;
3. both credentials are configured (they are not);
4. the caller handed in a spend check, and it returned exactly `True` for the
   dearest price of one lookup. No check, a falsy answer, a truthy-but-not-True
   answer or a check that raises all refuse.

`app/services/job_posts.py` (fits_budget) is the arithmetic for that
check: the default budget is $0.00, which nothing fits, and a budget above the
owner's $50 cap is refused as a mistake rather than honoured.

Two facts about what the vendor returns, both encoded and both tested:

* Its `status` is `"closed"` or `null`, and `null` means **"no closure keyword
  was found"**, not "open". So `still_open` is `False` or `None` from this
  source and never `True`.
* Its `posted_at` is usually `null`. The reliable date is `first_seen_at`,
  when the vendor first saw the posting; a post dated that way is labelled
  `vendor_first_seen`.

**Not verified against the live service.** No call has been made. The header
names (`X-Api-Key`, `X-Api-Token`) and the `data[].attributes` envelope are
from the vendor's reference as the research read it, not from a recording.
Whoever switches this on must check both against one real answer first.

## One evidence row per posting

`lead_evidence`'s identity is `(lead_id, kind, source, observed_at)`. With
`source=<provider>` and `observed_at=posted_at`, two vacancies published by
one board on one date were **one** row: the second overwrote the first.
`app/services/job_posts.py` (evidence_fields) now writes
`source = "<provider>:<key>"`, where the key is the first 16 hex characters
of a SHA-256 over the posting's URL and title (`posting_key`) — stable across
runs, so the same posting seen again is still the same row. Lengths are
counted, not assumed (M-100): the longest provider name is 19 characters,
plus a colon and 16, is 36 of the column's `String(60)`; a test counts it.

**Consequence for a consumer.** `source == "greenhouse"` matches **nothing**
now. Read the provider from `detail["provider"]`, or with
`app/services/job_posts.py` (provider_of), or filter on the prefix
`"greenhouse:"`. Two postings with the same URL, title and date are one
posting and stay one row. The schema did not change.

## Excluded on purpose

Named in `app/services/job_posts.py` (EXCLUDED) so the next reader does
not add "the obvious one":

* **Indeed** — its terms require express written permission for any automated
  access.
* **Upwork** — its `robots.txt` disallows the job search and both job feeds.
* **Fiverr** — it lists freelancers selling services. No employer vacancy
  exists there, so it cannot say a company is hiring.
* **Any reseller of job-site content** (Indeed, LinkedIn and similar, bought
  through a third party) — paying a reseller does not cure the original
  site's terms.

LinkedIn job data is out under R-L3 as well. No host of any of these is in
`app/services/job_posts.py` (BOARD_HOSTS), and a test says so.

## Untrusted text (R-L5)

A job title comes from a page or a vendor. The module strips markup, control
characters and anything shaped like an email address, and caps it at 160
characters — that is tidying, not safety. **There is no model call here.**
Whoever adds one, here or downstream, must pass every title through
`app/services/prompt_safety.py:52` (block) first.

## Limitations

* **The hit rate is unmeasured and expected to be low.** These leads are HVAC,
  plumbing and electrical contractors. Small-business careers pages rarely
  emit `JobPosting` JSON-LD, and approximately none of these companies runs
  Greenhouse, Lever or Ashby. With the paid layer off, most leads will answer
  `no_dated_evidence`. That is the honest answer, not a defect — but nobody
  should expect this to light up a pipeline. Measure it on about 200 real
  leads before building the stage.
* **Nothing has been called for real**: no board, no vendor, no lead site.
* Recruitee's date field and PredictLeads' envelope and headers are unverified,
  as above; Workable is deliberately undated.
* Board hosts outside the listed ones are not discovered: Greenhouse's and
  Lever's EU hosts, a company's own domain proxying a board, a board embedded
  by script with no link. A token with a dot or a space in it is refused.
* Board ownership rests on the token resembling the lead's name or domain.
  A lead whose board token is unrelated to both is skipped, and a different
  company with a near-identical name would be accepted.
* `plumbing` has no response-size cap. One Ashby board measured 2.7 MB; on a
  512 MiB worker (M-38) that is a spike per call. Only 60 postings are kept,
  but the whole answer is parsed first.
* `still_open: True` from a board means "it is in the vendor's live feed", not
  that anyone confirmed the vacancy.
* The spend check is the **only** thing metering the paid layer:
  `app/services/spend_guard.py:60` (PRICE_SETTINGS) prices Apollo and Hunter
  only, so `app/services/spend_guard.py:714` (before_data_call) is a no-op for
  any other provider. And no ledger of this layer's month-to-date spend exists
  — `fits_budget` is handed the figure.
* PostgreSQL is not involved; the module touches no table.

## Tests

`tests/test_job_posts.py`, offline, synthetic fixtures (`example.com`,
"Northwind Heating Example"), an in-memory transport for every network layer.
The file is **not sealed** (R-G5 / GAP-GATE-06: sealing means editing
`evals/compliance_testset.yaml`, which is a gate PR).

## WIRING — what a later change must add

None of this is done here.

| What | Where | Default |
|---|---|---|
| Stage flag `job_posts_enabled` — **registered 2026-12-13; no stage reads it yet** | `app/services/system_settings.py` (DEFAULTS); default pinned by `tests/test_run_pipeline_v2_flags.py` | **False** |
| Paid flag `job_posts_predictleads_enabled` | `app/config.py`, `.env.example`, `render.yaml` (names only) | **False** |
| Paid budget `job_posts_paid_monthly_budget_usd` | same three files | **0.0** |
| `predictleads_api_key`, `predictleads_api_token` | same three files | empty |

The stage (STEPS.yaml P4.4) belongs in `app/workers/lead_tasks.py`, after the
website stage `app/workers/lead_tasks.py:1173` (read_lead_websites_impl) and
before `finalize_lead_batch`: it needs the company domain the find-emails
stage sets and the site the website stage has already opened. It must start
through `_run_stage` (M-107), settle one lead completely before the next and
hand over with `StageIncomplete` (M-92), and return `{"skipped": "disabled"}`
without a fetch while the flag is off.

Per lead it would: find a `careers` / `jobs` link on the site
(`lead_website._FOLLOW` does not follow one today, and `MAX_PAGES` is 3), fetch
it with `safe_fetch.fetch_page`, call
`job_posts.check(company_domain=..., careers_html=result.raw,
careers_url=result.final_url, now=..., boards=job_posts.BoardReader())`, and
store each dated post with
`lead_evidence.record(db, lead, **job_posts.evidence_fields(post))`. Leave
`paid=` out: that keeps layer 3 unrun whatever the settings say.

Before the paid layer may ever be passed in: a month-to-date ledger for it,
`"predictleads"` added to `spend_guard.PRICE_SETTINGS`, the vendor added to
the subprocessor list in the privacy policy (sealed; founder and lawyer,
GAP-LI-04), and one real answer checked against the parser.

## Not wired on 2026-12-13, and exactly what is missing

The lead-chain wiring of 2026-12-13 registered `job_posts_enabled` (default
False) and wired nothing, because two inputs `check` needs do not exist:

1. **The careers page.** `check` takes `careers_html`. The website reader
   follows an about/contact link only and stores an excerpt, never markup, so
   no stage holds a careers page. Getting one is a change to
   `app/services/lead_website.py` (a third kind of link to follow, inside its
   page cap and robots rules), which that wiring was told not to make.
2. **A spend ledger for the paid layer.** `fits_budget` needs month-to-date
   spend in dollars for the account. Nothing records one; the paid layer stays
   disabled and refusing.

The free layers (1 and 2) could be wired once (1) exists.
