# Lead website reader

Status: built 2026-12-07, **off by default**, not merged, not deployed. No live fetch
was made while building it (R-S6); see "Not verified".

## What it does

For a lead that has a domain on record, Vectorae reads that business's own public
website once and stores a small, fixed set of plain facts on the lead. It calls no
model, changes no score, changes no send path, adds no route and no migration.

Code: `app/services/lead_website.py` (read), `app/workers/website_tasks.py`
(read_websites_impl). Tests: `tests/test_lead_website.py`.

A lead's domain is `enrichment_json["company_domain"]`; there is no domain column on
`leads`.

## What is requested

| Request | Rule |
|---|---|
| `https://<domain>/robots.txt` | one fetch per lead; one more for the host the home page redirects to, when that is another host of the same site |
| `https://<domain>/` | the home page |
| at most two more pages | same host as the home page, path contains `about` or `contact`, found in the home page's own anchors, in document order |

- Hard cap: 3 pages and 2 robots.txt fetches per lead. Each fetch may follow up to
  `safe_fetch.MAX_REDIRECTS` redirects, as every `safe_fetch` fetch does.
- The host is always the lead's own. Only a **path** is taken from the page: the
  query string and fragment are dropped, and a path with characters outside
  `A-Z a-z 0-9 / . _ ~ % -` is not followed. Neither is a path with a `.` or `..`
  segment (plain or percent-encoded) or an empty segment (`//`): an HTTP client
  resolves those before it sends, so the path robots.txt was asked about would not be
  the path requested.
- A lead whose own domain is one of the social and directory platforms below is
  refused as `social_host` with no request made.
- The stored domain must be a bare host name. Anything else (a path, a port, a user
  name, an IP address, a scheme) is refused as `unsafe_url` with no request made.
- Every request goes through `app/services/safe_fetch.py` (R-L7): https only, port 443,
  public addresses only on every hop, 512,000 bytes, HTML or plain text. Those limits
  are unchanged. The 8 seconds is `safe_fetch`'s timeout for each phase of a request
  (5 for the connection), not a ceiling on a whole fetch, and the DNS lookup before it
  has no timeout of its own; no worst-case time per lead is claimed.
- The request carries `safe_fetch`'s existing User-Agent, which begins `Vectorae/1.0`
  and still contains the word `quickstart`. It was not changed here.

## robots.txt

Parsed with the standard library's `urllib.robotparser` against the user-agent token
`Vectorae`.

| robots.txt answer | Result |
|---|---|
| 200, rules allow `/` | read; each further page is checked against the rules too |
| 200, rules disallow `/` | `robots_disallowed`, no page is requested |
| 404 or 410 | no rules exist: allowed (`robots: missing`) |
| any other failure (403, 5xx, timeout, wrong content type, redirect to another site) | **treated as disallowed** (`robots: unreadable`) |
| 200, but longer than the 512,000 bytes read | **treated as disallowed** (`robots: unreadable`): the rule that refuses us may be in the part not read |

- A byte-order mark in front of the file is removed before parsing. Left in, the
  standard parser does not recognise the first `User-agent` line and drops its rules,
  which reads as "allow everything".
- robots.txt is per host. When the home page redirects to another host of the same
  site (`example.com` to `shop.example.com`), that host's robots.txt is fetched and
  its rules govern everything read from then on. A further page that redirects to yet
  another host is skipped (`redirected_offsite`), a sibling under the lead's domain
  included.

The last row is a choice: when the rules cannot be read, the reader does not guess
that they would have let it in. It costs some readable sites; it never reads one whose
owner's rules were unavailable. `safe_fetch` itself has no robots support and was
given none.

## What is stored

`lead.enrichment_json["website"]`:

| Key | Content |
|---|---|
| `status`, `reason` | see "Statuses" |
| `fetched_at` | UTC, ISO 8601, to the second |
| `reader_version` | `1` |
| `robots` | `allowed`, `missing`, `disallowed`, `unreadable`, `not_checked` |
| `pages` | paths read, home first |
| `skipped` | `{path, reason}` for a further page that was not read |
| `title`, `description` | page title (300 chars), meta description (500) |
| `text_excerpt` | visible text of the pages read, 3,000 characters in all |
| `social_links` | URLs only, at most 10; see "Social platforms" |
| `tel_links` | numbers from `tel:` links only, at most 5 |
| `local_business` | from schema.org LocalBusiness JSON-LD (and common trade subtypes), valid JSON only: `name`, `telephone`, `address`, `openingHours`, `sameAs` |
| `phones_cleared_for_calling` | always `false` |
| `copied` | `true` when the record was copied from another lead of the same owner |

The whole `enrichment_json` is assigned as a new dict and every other key is kept
(`domain_lookup` and its geography basis among them, M-57).

## What is deliberately not stored

- **Any email address.** Every stored string has anything shaped like an address
  removed. The shapes recognised: plain, letters of any script on either side, a
  full-width `@`, spaces round the `@`, `(at)` / `[at]`, `(dot)` / `[dot]`, and a host
  with no dot after it. The match is wider than a real address on purpose; it can
  remove a few ordinary words ("9 @ 5"). A redirect target's path that holds an address
  is stored as `/[path withheld]`; `mailto:` links are ignored; the JSON-LD `email` field is not read. This
  round harvests no addresses.
- **A person's name.** JSON-LD fields about a person (`founder`, `employee`, ...) are
  not read. A `linkedin.com/in/...` link is dropped; only `/company/`, `/showcase/` and
  `/school/` LinkedIn paths are kept.
- **Form contents.** A page with a password field is skipped as a whole
  (`login_page`).
- **The page itself.** Only the excerpt above.
- A `tel:` link whose own words (anchor text, `title`, `aria-label`) say it is
  somebody's own line (cell, mobile, personal, home, owner, direct, after hours) is not
  kept in `tel_links`. A link that says nothing is kept.
- A phone found here is **never copied to `Lead.phone`**. A number published on a site
  says nothing about whose line it is; it is not cleared for any call (GAP-CALL-01).

Residual, not solved here: a business trading under a person's name ("Pat Sample
Plumbing") is stored as the business name it is; a personal Facebook or Instagram
handle cannot be told from a business one; an address written in words ("name at
domain dot com") is not recognised as an address; free text can name a person, and
`text_excerpt` keeps it, a phone number written beside the name included. "No person
is stored" is therefore true of the fields the reader picks, not of the excerpt.

## Social platforms

Links to facebook.com, instagram.com, x.com, twitter.com, youtube.com, linkedin.com,
tiktok.com, yelp.com and nextdoor.com are stored as text. **None of them is ever
requested** (R-L3), and no recent activity is read from any of them. That holds when
one of them is the lead's own domain too (a place that lists its Facebook or Yelp page
as its website): the read stops as `social_host` before robots.txt is asked for, and a
home page that redirects to one stops the same way. The dataset importer no longer
takes such a host as a business's domain at all
(`app/services/business_dataset.py` (PLATFORM_HOSTS)).

## Statuses

`ok`, `no_domain`, `unsafe_url`, `social_host`, `robots_disallowed`, `redirected_offsite`,
`login_page`, `not_html`, `fetch_failed` (reason `http_4xx`, `http_5xx` or `network`),
`error` (reason `unexpected`).

- A redirect of the home page to a host that is not the lead's domain or a name under
  it stops the read (`redirected_offsite`); `example.com` to `www.example.com` is the
  same site. There is no public-suffix list (it would be a dependency), so two sibling
  names under one registrable domain count as different sites.
- A failure never raises out of the per-lead call. No exception text is stored or
  logged. A log line carries the lead id, the status, the reason code and a page count:
  no URL, no page text.
- A failed read has a `fetched_at` too, so it is not tried again until the record is
  stale. That includes a one-off network failure: it waits the full refresh period.
- One exception: when the task runs out of time in the middle of a lead
  (`SoftTimeLimitExceeded`), nothing is stored for that lead, the run stops, and the
  next run starts with it.
- A lead the query selects whose domain value cannot be read (a number, blanks) gets a
  `no_domain` or `unsafe_url` record like any other. Before, it was skipped without a
  record and selected again first every hour, ahead of every readable lead.

## The stored text is untrusted

Whoever controls the site wrote every word. `lead_website.prompt_context(lead)` returns
the facts inside `prompt_safety.block` (R-L5), without the phones: the phone fields are
not read, and any run of seven or more digits that reads as a phone number is removed
from the title, description and excerpt it returns. **Nothing calls it
this round**: no prompt and no score reads the record, and a test fails if another
module in `app/` starts importing `lead_website`. Using these facts to score or to
write copy is a founder decision.

## The worker

Task `leadpilot.leads.read_websites`, hourly beat entry `lead-website-reader`, queue
`default` (an exact route, so it is not on `pipeline` with the other `leadpilot.leads.*`
tasks and never in front of a send). Beat still runs in the API container only (M-37).

Each run:

1. returns `{"skipped": "disabled"}` after one settings read while the flag is off;
2. selects up to `website_reader_leads_per_run` leads (never more than 200) that have a
   domain, have no fresh record, are not `dropped`, and whose strategy's
   `campaign_state` is `active`, oldest first;
3. settles one lead completely and commits before the next (M-92);
4. starts no new lead after 150 seconds. With `CELERY_CONCURRENCY=1` (production) the
   run holds the only worker for that long each hour, sends included; that is a cost
   of switching it on, not something this slice removes.

If another lead **of the same account owner** holds a fresh record for the same domain,
it is copied instead of fetched again. The owner filter is in the query; a record is
never copied across accounts (R-C4).

## Switching it on

`/admin/settings`, no deploy:

| Setting | Default | Meaning |
|---|---|---|
| `website_reader_enabled` | `false` | the switch |
| `website_reader_leads_per_run` | `25` | most leads read per hourly run; `0` = none |
| `website_reader_refresh_days` | `30` | days before a record is stale; `0` = read once, never again |

At the defaults one deployment reads at most 25 leads an hour, 600 a day.

## Residual risk

- `safe_fetch` documents a DNS-rebinding window between its own resolution and the
  HTTP client's. This reader inherits it; closing it needs an egress proxy.
- The selection reads two values out of the `enrichment_json` column for every
  candidate lead. There is no index for it; on a large `leads` table the hourly query
  scans. A column and an index would need a migration, which this slice does not add.
- Whether reading a business's public site and keeping these facts is covered by the
  privacy policy's current text was not reviewed by a lawyer.

## Not verified

- **Behaviour against real websites.** No live fetch was made. Every test replaces
  `safe_fetch.fetch_page` with canned pages.
- **PostgreSQL.** The selection and the same-owner copy use JSON path lookups
  (`enrichment_json #>> '{website,fetched_at}'`); the offline suite is SQLite.
- How real sites answer `Vectorae` in robots.txt, and how many are lost to the
  fail-closed rule.
- The memory a run uses on the production worker.

## Hardening after review (2026-12-07)

Two independent reviews ran probes against the first build. Each row below was
reproduced, has a test in `tests/test_lead_website_hardening.py` that failed before the
change (32 of its 36 cases failed on the first build), and is described in the section
it belongs to above.

| Defect | Now |
|---|---|
| robots.txt starting with a byte-order mark read as "allow everything" | mark removed before parsing |
| robots.txt longer than the byte cap trusted for the part read | treated as unreadable |
| home page redirected to another host; that host's robots.txt never asked | fetched, and it governs |
| `/about/../private/x` passed the robots check and the client requested `/private/x` | dot-segment and `//` paths never followed |
| a lead whose domain is facebook.com, yelp.com, ... was fetched | `social_host`, no request |
| `linkedin.com/company/../in/<person>` kept as a company link | dropped |
| five written address shapes stored verbatim | removed |
| an address in a redirect target's path stored in `pages` | `/[path withheld]` |
| a phone number in the page text reached `prompt_context` | removed there |
| a `tel:` link labelled as a personal line kept | left out |
| a lead with an unreadable domain value starved the hourly queue | settled with a record |
| a task time-out stored as `error` and parked for the refresh period | not stored, retried next run |
| "worst run ends near budget + 32 s" | withdrawn; no worst case is claimed |

Not changed, and still true: a person's name or number in running text stays in
`text_excerpt`; a personal social handle cannot be told from a business one; a one-off
network failure waits the full refresh period; the DNS lookup has no timeout.
