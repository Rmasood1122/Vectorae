# R4 — Technical feasibility: per-lead enrichment for Run Pipeline v2

**Agent:** R4 (Researcher — Technical Feasibility)
**Date of research:** 2026-12-13. Every price, quota and API status below was read from the
named URL on 2026-12-13 unless the line says otherwise.
**Scope:** can Vectorae, for every lead it sources (target 3x normal volume, so 1,000–10,000
leads per run), automatically do (a) job posts, (b) open the website and detect a problem,
(c) decide solved/unsolved, (d) decide fresh vs. 3–5 years old, (e) find a domain when there
is none, (f) deep-enrich social profiles **and** activity.

## 0. How to read this document

Three labels are used throughout and they are not interchangeable.

| Label | Meaning |
|---|---|
| **MEASURED** | I read it off the vendor's own page or ran it. The URL and the date are given. |
| **VENDOR CLAIM** | The vendor asserts it in marketing copy. Not independently verified. |
| **JUDGEMENT** | My engineering opinion. Argued, not cited. |

Two hard constraints from this repository frame everything:

- **R-L3 / M-7 / M-42:** LinkedIn automation and scraping are forbidden outright. Any provider
  whose data comes from LinkedIn scraping is excluded, not discounted. The precedent is not
  theoretical: LinkedIn sued Proxycurl on 2025-01-24, Proxycurl shut down 2025-07-04 and
  accepted a permanent injunction requiring it to delete LinkedIn data and notify its customers
  (founder's own account, <https://nubela.co/blog/what-is-proxycurl-api-now-in-2026-im-the-founder/>;
  read 2026-12-13 — this is the vendor's own post, so VENDOR CLAIM as to motive, but the
  shutdown itself is not in dispute across nine independent write-ups).
- **M-37 / M-38:** production runs one Celery worker at `CELERY_CONCURRENCY=1` on 512 MiB /
  0.5 CPU, which was being OOM-killed eleven times in twenty hours before the November fix. The
  latency section is scored against *that* machine, not against an imaginary fleet.

**One environment fact measured today:** `web.archive.org` is **not reachable from this
session's egress proxy** — `curl` to `https://web.archive.org/cdx/search/cdx?...` returned
`curl: (35) Recv failure: Connection reset by peer` after 12.6 s, twice, and `WebFetch`
returned "unable to fetch from web.archive.org". So the single most important freshness
mechanism in section 1 is, today, **blocked at the network layer** for Vectorae's cloud
environment and would need an allowlist entry before a line of code could use it.

---

## 1. PAIN FRESHNESS — the hard one

The owner's complaint is exact and correct: *"many times AI finds Pain in leads but those are
3-5 years old and already fixed."* This section answers whether any mechanism can refute that.

### 1.1 The mechanisms, scored

#### (i) Wayback Machine / Internet Archive CDX Server API

**What it is.** `http://web.archive.org/cdx/search/cdx?url=<domain>&from=<yyyy>&to=<yyyy>&output=json`
returns one row per capture with `timestamp`, `original`, `mimetype`, `statuscode`, `digest`,
`length`. `collapse=timestamp:6` reduces to one capture per month; `collapse=digest` reduces to
one row per *content change*. MEASURED from the canonical docs at
<https://github.com/internetarchive/wayback/blob/master/wayback-cdx-server/README.md> (read
2026-12-13).

**What it proves.** Exactly one thing, and it is the single strongest freshness signal available:
**the content hash (`digest`) of a page at dated points in time.** If `digest` at 2021-03 equals
`digest` today, the page has not changed in five years — which is itself a defensible, dated,
objective "problem is unsolved" fact. If the digest changed in 2023 and the 2023 capture already
has a `<meta name="viewport">`, the problem was fixed in 2023 and the pain is stale.

**What it does NOT prove.**
- **Absence of a capture is not absence of a page.** Small-business sites are captured sparsely
  or never. A contractor site with no captures tells you nothing.
- **A digest change is not a problem fix.** Digest changes on every dynamic timestamp, rotating
  testimonial, visitor counter, cache-buster query string or CMS version bump. JUDGEMENT: for a
  WordPress site the digest changes on most captures regardless of whether anything a human would
  call a problem changed. Digest equality is strong evidence; digest inequality is near-worthless.
- **A capture is not what the user saw.** The archive rewrites URLs, frequently fails to capture
  CSS/JS, and renders differently. Lighthouse-style performance checks against an archived
  snapshot are meaningless.
- **Robots exclusions and owner takedowns** remove sites retroactively
  (<https://help.archive.org/help/wayback-machine-general-information/>, read 2026-12-13).

**False-positive modes.** (1) "Unchanged for 5 years" when in fact the site was replaced, the old
domain parked, and the new site lives elsewhere. (2) "Fixed in 2023" when the 2023 capture is a
hosting-provider holding page. (3) "Still broken" read off a capture that merely failed to fetch
the stylesheet that contained the fix.

**Cost.** $0 in fees. There is no paid tier, no API key and no commercial licence to buy.

**Rate limits.** **MEASURED: Internet Archive publishes none.** The CDX README documents a
150,000-row result cap and warns that negative `limit` and `offset` scale badly, but states no
request rate (same URL as above). The general help page states no acceptable-use policy for
programmatic access. Community-reported figures, all of which are **unverified third-party
claims, not vendor statements**: ~60 req/min with a 1-hour IP ban for ignoring 429s
(bellingcat issue #21, <https://github.com/bellingcat/wayback-google-analytics/issues/21>);
"community consensus ~1 req/s" (<https://maxintel.org/wayback-osint-guide-2026.html>); the
`wayback` Python library lowering its CDX default to 24 req/min in v0.5.1 (2026-06). Several
reports say datacenter IPs get 429 on the *first* call, i.e. IP reputation matters more than
rate. **JUDGEMENT: design for 1 req/s and assume a datacenter IP may be refused outright.**

**Verdict on this mechanism: it is the only one that can genuinely distinguish "fixed 3 years
ago" from "still broken" — and only via `digest` equality, only for sites the archive actually
captured, and only at roughly 1 request per second, from an IP the archive tolerates, over a host
this environment currently blocks.**

#### (ii) HTTP `Last-Modified`

**What it proves.** Almost nothing, for this purpose. For a static file served by nginx/Apache it
is the filesystem mtime and is real. For every CMS (WordPress, Wix, Squarespace, GoDaddy Website
Builder — i.e. essentially the entire contractor long tail) the HTML is generated per request and
the header is either absent, equal to `Date`, or driven by a cache layer.

**False-positive modes.** A CDN purge, a plugin update or a theme change moves it; the *content*
did not. Conversely a genuinely abandoned WordPress site returns a fresh `Last-Modified` on every
request. JUDGEMENT: using `Last-Modified` as a freshness signal would systematically mark
abandoned sites as fresh — the exact inversion of what is wanted.

**Cost / limits.** Free; one HEAD request.

#### (iii) Sitemap `<lastmod>`

**What Google says about it, verbatim** (MEASURED,
<https://developers.google.com/search/docs/crawling-indexing/sitemaps/build-sitemap>, read
2026-12-13): Google "uses the `<lastmod>` value if it's consistently and verifiably (for example
by comparing to the last modification of the page) accurate." The page further notes the value
"should reflect the date and time of the last significant update to the page," and that changes
"like copyright-date updates are generally not significant."

**Reading that honestly:** the owner of the index is telling you it does not trust the field
without independent verification. **JUDGEMENT: if Google will not trust `<lastmod>` unverified,
neither should a system that puts a dated factual claim about a stranger's business into a cold
email.** Worse, most sitemap plugins emit `lastmod` = plugin run time for every URL at once.

**Cost / limits.** Free; one or two GETs. Many SMB sites have no sitemap at all.

#### (iv) Dated sources — job posts, reviews, news, GBP posts

This is the **only category that carries a real, provider-asserted date on the signal itself**,
and it is therefore the honest core of any freshness feature.

- **Job posts.** PredictLeads job-opening records carry `first_seen_at` and `last_seen_at`
  (ISO-8601) and, per the vendor's own blog, a status set to `closed` when the posting
  disappears, with a ~36-hour refresh. MEASURED from the field reference at
  <https://deepline.com/docs/providers/predictleads/predictleads-job-opening> (read 2026-12-13);
  the `closed` status and the `first_seen_at_from` filter are **VENDOR CLAIM** from
  <https://predictleads.com/blog/job-openings-data-api-hiring-signals-products-crms/> — I could
  not confirm the field name in the v3 reference because
  `https://docs.predictleads.com/v3/data_models/job_openings_dataset` exceeded the fetch size
  limit twice. **This should be verified against a live key before anyone builds on it.**
- **Google Jobs via SerpApi.** `posted_at` is returned as **relative text — "4 days ago" — not an
  absolute timestamp.** MEASURED from <https://serpapi.com/google-jobs-api> (read 2026-12-13).
  Good enough to separate "this week" from "last quarter"; useless beyond a few months, and Google
  Jobs drops expired postings entirely.
- **Reviews.** Google Places API returns review time. Place Details **Enterprise** (Atmosphere)
  SKU: **$20.00 per 1,000** in the 0–100k band, 1,000 free events/month. MEASURED,
  <https://developers.google.com/maps/billing-and-pricing/pricing> (read 2026-12-13).
- **Technology change.** See (v).
- **Google Business Profile posts.** See the hard blocker in §2.

**What dated sources prove:** that *a specific observable event* happened on a specific date.
**What they do NOT prove:** that the *website problem* is current. A job post from last week does
not tell you the mobile site was fixed in 2023. These are a different signal, not a freshness test
for a website problem.

#### (v) Technology-change detection over time

- **BuiltWith.** Historical data **is** sold, on every plan. "Advanced Lookup: Access historical
  information about technology usage for an entire business" and "Trends and Technology History:
  Access to 41+ years of web technology trends usage history" are listed under "All Plans
  Include." Plans: **Basic $295/mo ($2,950/yr), Pro $495/mo ($4,950/yr), Team $995/mo
  ($9,950/yr)**; a "Team Ultra" tier is named with no price. MEASURED,
  <https://builtwith.com/plans> (read 2026-12-13). The Domain API "provides current and historical
  website technologies with confidence scores" and a separate **Change API** reports technology
  additions and removals; **neither API's per-lookup price is public** — api.builtwith.com links
  out to per-API docs rather than printing rates (MEASURED, <https://api.builtwith.com/>, read
  2026-12-13). **Stated as not public rather than guessed.**
- **Wappalyzer.** Historical data is tier-gated: **Free keeps 12 months of history; Pro ($250/mo)
  and Business ($450/mo) include full history**; Business includes 20,000 API credits/month.
  Free and Pro **do not include API access at all**. MEASURED,
  <https://www.wappalyzer.com/pricing/> (read 2026-12-13). Per-credit price is not published.
  At Business that is $450 / 20,000 = **$0.0225 per credit** (my arithmetic).
- **PredictLeads** carries `first_seen_at` / `last_seen_at` on technology detections and sells a
  `website_evolution` dataset; see §3 for pricing.

**What it proves.** That a *technology* was added or removed on a date. "Added Calendly in
2024-06" is a real, dated fact.

**What it does NOT prove.** That the *pain* changed. A site can switch from Wix to WordPress and
still have no mobile viewport. Technology change is a proxy two steps removed from the thing
being asserted. **False-positive mode: a detector's own coverage changing looks exactly like the
site changing.** A technology that "appeared" in 2023 may simply have become detectable in 2023.

### 1.2 The blunt answer on freshness

**Only one mechanism can distinguish "fixed 3 years ago" from "still broken": Wayback `digest`
equality across dated captures. Everything else either dates a different event (job posts,
reviews, tech change) or is a field the publisher controls and Google itself declines to trust
(`Last-Modified`, `lastmod`).**

And Wayback fails on the exact population this product sells to. JUDGEMENT, and the strongest
claim in this document: a US HVAC/plumbing/electrical contractor's site is the *least* archived
class of site on the web — low inbound links, no news coverage, not in any seed list. For a
meaningful share of the licence-registry leads Vectorae now sources (STATUS.md: 2.19M rows across
24 open-government sources), there will be **zero or one** captures, and one capture cannot
establish a change.

**Therefore: "pain freshness" as specified — a reliable automatic verdict that a detected problem
is live rather than historical — is NOT ACHIEVABLE for the general case.** It is achievable for
the subset of leads with two or more dated captures spanning the claim window, which is a minority
of the pool and cannot be known in advance.

### 1.3 The honest degraded version

Do not ship a freshness *verdict*. Ship a freshness *basis*, the way M-57 made geography
auditable by writing `basis: lead | strategy | none` onto the row instead of guessing:

1. **Observe the problem on the live page, now, at a recorded instant.** A problem detected by
   fetching the page thirty seconds ago is by construction not three years old. This alone
   dissolves most of the owner's complaint — the complaint is really about *inferred* pain
   (a model reading a stale third-party summary), not about *observed* pain.
2. **Never assert a duration.** The email may say "your site doesn't load a mobile layout" — a
   fact observed at a timestamp. It may not say "for years" unless `digest` equality proves it.
   This is M-86 and M-85 again: a prohibition in a prompt is advisory, so it needs a deterministic
   guard. The existing `generated_copy_guard` family is the place for a `check_duration_claim`
   that holds any body asserting a time span the row has no evidence for.
3. **Record the basis on the row.** `freshness_basis: observed_live | wayback_digest_stable |
   wayback_insufficient_captures | none`, with the capture timestamps compared. Auditable, exactly
   as `enrichment_json["domain_lookup"]["geography"]["basis"]` is.
4. **Only `wayback_digest_stable` unlocks duration language.** Everything else is restricted to
   present-tense observation.

JUDGEMENT: this is both cheaper and more defensible than what was asked for, and it is the only
version that survives a prospect replying "we fixed that in 2023."

---

## 2. WEBSITE PROBLEM DETECTION

### 2.1 Objective facts vs. AI judgement calls

| Check | Objective fact or AI judgement | How measured | Tool | Cost at 10,000 pages | False-positive mode |
|---|---|---|---|---|---|
| **No `<meta name="viewport">`** | **OBJECTIVE** | parse the HTML head | own fetch + parser | ~$0 (compute) | JS-injected viewport; AMP variant; a viewport that exists but is `width=1024` (present ≠ responsive) |
| **No HTTPS / expired cert** | **OBJECTIVE** | TLS handshake, read `notAfter` | own `ssl` module, or Apify bulk actors from **$0.30/1,000** (<https://apify.com/netaudit-labs/bulk-ssl-certificate-checker/api>, read 2026-12-13; marketplace listing, price per "domain check") | ~$0 own; $3–$50 via Apify | Valid cert on `www` but not apex, or vice versa; a redirect to a working HTTPS host; captive-portal / Cloudflare interstitial |
| **Stale copyright year** | **OBJECTIVE** | regex `©\s*(19|20)\d\d` in footer | own parser | ~$0 | Very high. Hard-coded founding year ("© 2004 Acme"), year ranges, images of text, no footer at all. **JUDGEMENT: the single worst-precision check on this list — many deliberate, correct footers show an old year.** |
| **Missing schema.org markup** | **OBJECTIVE** | look for JSON-LD / microdata | own parser | ~$0 | Markup injected by JS after load; markup on inner pages only |
| **Broken links** | **OBJECTIVE** per link | HEAD each in-page link | own fetch, ~20 links/page | ~$0 fees, **200,000 extra requests** | Enormous. 403 to datacenter IPs, bot walls, rate limits on the target, `HEAD` unsupported (405 on a live link), soft-404s returning 200 |
| **No booking form / no contact form** | **JUDGEMENT** | "is there a `<form>` that books something" | LLM over extracted HTML | model cost, §6 | A phone-only business is not broken; a Calendly link in a modal; a form behind a cookie wall |
| **Dead phone number** | **JUDGEMENT at best; usually undecidable** | nothing public and lawful verifies a US business line is answered | — | — | **Carrier HLR lookups prove the number is assigned, not that anyone picks up.** Dialling it to find out is a telephonic-seller act — see GAP-CALL-01 in STATUS.md, already blocked on do-not-call law and telephonic-seller registration. **Treat as NOT ACHIEVABLE.** |
| **Core Web Vitals (field)** | **OBJECTIVE where it exists** | CrUX API | CrUX API, **free, 150 queries/min per Cloud project, "increased quota cannot be purchased"** (<https://developer.chrome.com/docs/crux/api>, read 2026-12-13) | $0 | **The decisive limitation:** a page/origin appears in CrUX only if "sufficiently popular … a minimum number of visitors"; Google states "An exact number is not disclosed" (<https://developer.chrome.com/docs/crux/methodology>, read 2026-12-13). **A small contractor site is not in CrUX.** So the common case is *no data*, which is not evidence of slowness. |
| **Lighthouse (lab) score** | **OBJECTIVE but non-deterministic** | PSI API or self-hosted Lighthouse | PSI API free; quota is **not published by Google** — community figures of 25,000/day and 240/min, traced to a Lighthouse GitHub comment, are **unverified third-party claims** (<https://busyless.space/seo-apis/pagespeed-insights>, read 2026-12-13, which states Google's docs do not print the quota) | $0 fees, see §7 for time | Scores vary run to run; mobile throttling is simulated; a score of 42 is not a *problem* a business owner recognises |
| **Missing Google Business Profile** | **OBJECTIVE but gated** | **not via the GBP API** | see below | see below | Name/address mismatch between registry and GBP; duplicate listings; service-area businesses with hidden addresses |

### 2.2 The Google Business Profile blocker — stated plainly

**MEASURED** from Google's own prerequisites page
(<https://developers.google.com/my-business/content/prereqs>, read 2026-12-13): access requires
"a verified, active Business Profile … active for 60+ days. It can be your own or a client's that
you manage," and the application must be submitted "using an email address listed as an owner or
manager on the profile." A quota of 0 QPM means not approved; 300 QPM means approved.

**So the Google Business Profile API cannot read a prospect's profile.** It is an API for managing
profiles you already control. "Missing GBP" and "GBP has no recent posts" are **not obtainable
through the official API for a cold prospect, at any price.**

The lawful substitute is the **Places API**, which does cover third-party businesses:
Text Search Pro **$32.00/1,000** (0–100k band, 5,000 free events/mo); Place Details Essentials
**$5.00/1,000** (10,000 free/mo); Place Details Pro **$17.00/1,000** (5,000 free/mo); Place
Details Enterprise **$20.00/1,000** (1,000 free/mo). Text Search Essentials (IDs Only) is free and
unlimited. MEASURED, <https://developers.google.com/maps/billing-and-pricing/pricing> and
<https://developers.google.com/maps/documentation/places/web-service/usage-and-billing>
(both read 2026-12-13). Places tells you the listing exists, its rating and review count — **it
does not expose GBP posts**, so "no recent GBP post" stays out of reach.

At 10,000 leads: one Text Search Pro + one Place Details Pro each = $320 + $170 = **$490 per
run**, less the free tiers. That is the second-largest line in the whole stack.

### 2.3 What I would actually ship

JUDGEMENT. Three objective checks, done on the live page, in one fetch, with no third party:
**(1) viewport present and not pinned to a desktop width; (2) HTTPS resolves with a cert valid
today; (3) a contact path exists at all (tel: link, mailto:, or a form).** All three are facts a
business owner recognises as problems, all three are observable in one request, all three cost
nothing, and all three are present-tense by construction. Everything else on the list is either
high-false-positive (copyright year), undecidable (dead phone), unavailable for the ICP (CrUX,
GBP posts) or expensive per lead (Places, broken-link crawling).

---

## 3. JOB POSTS — what lawfully returns a named company's current postings in 2026

| Provider | By company name or domain? | Posting date? | Price | Terms | Status read 2026-12-13 |
|---|---|---|---|---|---|
| **Indeed Publisher API** | — | — | — | — | **Dead.** No official retirement notice found; nine third-party write-ups agree the public job-search API is retired (endpoints 404/410, host no longer resolving), and Indeed's remaining APIs (Job Sync, Hiring Lab) are employer/ATS-facing and partner-gated. Indeed's terms forbid scraping. **All third-party claims; several sources sell competing APIs — treat as VENDOR-ADJACENT.** Primary sources: <https://rolesapi.com/blog/does-indeed-have-an-api/>, <https://dev.to/pikacho/indeed-api-in-2026-what-indeed-offers-developers-and-how-to-get-job-postings-data-4m3>. **Do not plan on Indeed.** |
| **ZipRecruiter** | Partner API = **posting**, not searching | n/a | not public | Partner agreement required; ATS/HRIS/staffing partners only | The documented `https://api.ziprecruiter.com/partner/v0/job` endpoint is CRUD on *your own* listings (<https://www.ziprecruiter.com/partner/documentation/job-api/>). A publisher search endpoint is described only by third parties and its 2026 status is unconfirmed. **Not usable without a signed partnership.** |
| **Adzuna** | Keyword + location documented; **no company filter documented** on the search page; "many query parameters" are deferred to `/activedocs` | **Yes — `created`, ISO-8601 UTC** | Not published. Free key on registration, "intended for evaluating the API" | **This is the blocker.** MEASURED from <https://developer.adzuna.com/docs/terms_of_service> (read 2026-12-13): permitted use is personal job search, publishing Adzuna listings, Jobsworth estimates, and personal/academic research. "Other uses, including commercial analysis, data resale, and **sales prospecting or lead generation**, require written agreement." Commercial organisations get a **14-day trial** only to assess coverage. Attribution is mandatory (an "Adzuna" label ≥116×23 px, hyperlinked, on every advert). | **Explicitly excludes this use case without a licence.** Rate limits are not published; the ToS says limits appear in your account and Adzuna may vary them. |
| **SerpApi (Google Jobs)** | Free-text `q` only. **Company-name filtering is not documented** — you can put the name in `q`, but the docs do not promise it filters. 10 results/page; Google killed the `start` offset; `chips`/`ltype` deprecated | **Relative text only** — `detected_extensions.posted_at: "4 days ago"` | **$0.025/search (Starter, $25/1,000) down to $0.0055/search (Infrastructure, $2,750/500,000).** Mid-tier: Production $150/15,000 = **$0.010/search**. Hourly throughput is the stated limit: 50/hr (Free) to 640,000/hr | Cached results expire after 1 hour and don't count against the quota | MEASURED: <https://serpapi.com/pricing> and <https://serpapi.com/google-jobs-api> (read 2026-12-13) |
| **Coresignal** | Jobs dataset, queryable; company/employee/job share one credit pool | Job records carry dates (dataset-level; not verified field-by-field) | **1 credit per job posting.** Credit price $0.0196 (Mini $49/2,500) → $0.0015 (Premium $1,500/1,000,000) → $0.0005 (Elite $5,000/10,000,000). 482M+ job postings claimed | Monthly cancellable; annual prepaid | MEASURED: <https://coresignal.com/pricing/> (read 2026-12-13). **Caveat: Coresignal's employee dataset (907M profiles) is substantially professional-network-derived. The job-postings dataset is the defensible half; the employee half is the one to avoid under R-L3.** |
| **PredictLeads** | **By company domain** — this is its native key, and it is the right shape for Vectorae | **`first_seen_at`, `last_seen_at`, plus a `closed` status; ~36h refresh; `first_seen_at_from` filter** (dates MEASURED at <https://deepline.com/docs/providers/predictleads/predictleads-job-opening>; `closed` and the filter are VENDOR CLAIM, unverified against the v3 reference) | **Enrich: 1 credit per page, up to 1,000 results per page** — so *all* of one company's job openings cost **one credit**. Credit price by top-up band: $0.04 (**$10–149**), $0.03 ($150–499), $0.01667 ($500–999), $0.0125 ($1,000–1,999), $0.00625 ($2,000–4,999), $0.003125 ($5,000–9,999), **$0.0025 ($10,000+)**. $20 free trial credit; no subscription; credits last 12 months | Pay-as-you-go, no minimum | MEASURED: <https://predictleads.com/pricing> (read 2026-12-13). **An independent-looking 282-company benchmark reports PredictLeads resolving 100% of domains at ~$0.04/credit (<https://openbenchmarks.com/company-enrichment/best-company-lookup-api>) — directional, methodology unverified.** |
| **People Data Labs** | Person/company enrichment; **Job Posting data is listed as a beta dataset with no published price** | unknown | Person: Free 100 credits/mo (contact data obfuscated); **Pro from $98/mo for as few as 350 credits**; Enterprise custom. **No per-unit rate is published.** | — | MEASURED: <https://www.peopledatalabs.com/pricing> (read 2026-12-13). $98/350 = **$0.28/credit** at entry (my arithmetic), consistent with a third-party roundup's "~$0.28 per person record". |
| **Apify job-board actors** | Varies by actor | Varies | Platform: Free $5/mo usage, Starter $19, Scale $199, Business $999. Actors are pay-per-event (e.g. $2.30/1,000 results) and/or compute units ($0.20/CU on Starter → $0.13 on Business; 1 CU = 1 GB-hour) | **Each actor inherits the target board's terms.** A job-board scraper is a scraper. | MEASURED: <https://apify.com/pricing> (read 2026-12-13). JUDGEMENT: this is the path that re-creates the Proxycurl exposure in a new jurisdiction. Not for a zero-tolerance-compliance product. |

**The pick, with reasons.** **PredictLeads.** It keys on **domain** (what Vectorae has), it
returns **every** opening for a company for **one credit**, and it is the only option carrying
`first_seen_at`/`last_seen_at` — the dates freshness actually needs. At $0.01667–$0.03/credit for
realistic volumes it is also the cheapest per *company* once you account for the 1,000-results-
per-credit page. SerpApi is the fallback and costs 1–5x more per company for a relative date.
**Adzuna is excluded by its own terms** and Indeed and ZipRecruiter are not available.

---

## 4. DOMAIN DISCOVERY (no website on record)

This matters more for Vectorae than for a typical outbound product: STATUS.md records that none
of the 24 open-government sources carries a job title and that Texas TDLR carries a
city/state/zip on only 13.07% of rows. **JUDGEMENT: a licence-registry row frequently has a
business name, a phone and nothing else, so (e) is not an edge case here — it is the main path.**

| Method | Accuracy | Price per lookup | Terms / status (read 2026-12-13) |
|---|---|---|---|
| **Clearbit Name-to-Domain** | was the reference implementation | — | **Gone.** The free Name-to-Domain tier ended **2025-04-30** and **no successor is named** in HubSpot's transition table. Breeze Intelligence is not a substitute for name→domain lookup; its branding was reportedly retired in June 2025 into generic HubSpot Credits. All of this is from vendor and competitor blogs (<https://www.uplead.com/clearbit-pricing/>, <https://frontal.so/gtm-apis/enrichment-apis/clearbit-api-review>) — **confirm against HubSpot before quoting a price.** |
| **Hunter Domain Search** | n/a — **wrong direction.** It is domain → emails, not name → domain | 1 credit **per email found**; bulk = 1 credit per up to 10 emails; **no result = no credit**; repeating a search in the same billing period is free | Plans: Free $0/50 credits, **Starter $49/mo ($34 annual) / 2,000**, **Growth $149 ($104) / 10,000**, **Scale $299 ($209) / 25,000**. Rate limits **MEASURED**: Domain Search 15/s and 500/min; Discover 5/s and 50/min; Verifier 10/s and 300/min. 403 = rate limit, 429 = usage limit. <https://hunter.io/pricing>, <https://hunter.io/api-documentation/v2>. Hunter's **Discover** endpoint is the name→company direction, and at 50/min it is the slowest thing in Hunter's catalogue. Note the repo's own measurement (project memory, 2026-12-06): domain search bills **1 credit per resolving domain regardless of limit**. |
| **Apollo** | — | **Not public.** The pricing page names Free / Basic / Professional / Custom and states "API access is available on Custom plans," with **no per-plan prices, credit counts or export-credit definitions printed.** <https://www.apollo.io/pricing> | **Stated as not public rather than guessed.** API access appears to require a sales-negotiated Custom plan. |
| **Google Custom Search JSON API** | good for a distinctive name | 100 free/day, then **$5 per 1,000, capped at 10,000/day** | **Do not build on it.** MEASURED, <https://developers.google.com/custom-search/v1/overview>: "This API is not available for new customers" and the service "is being discontinued on **January 1, 2027**." |
| **Brave Search API** | good | **$5 per 1,000 = $0.005/query**, $5 free credits/month, **50 QPS** | MEASURED, <https://brave.com/search/api/>. **Constraint that matters:** you may store results or train on them **only with a custom plan** — standard plans direct you to sales for "search with storage rights." JUDGEMENT: storing the one domain you resolved is arguably a derived fact, not stored results, but this is exactly the kind of ambiguity a zero-tolerance posture should resolve with the vendor, not with an agent's reading. |
| **Serper.dev** | good | **2,500 free queries, no card.** Per-credit price **not read** — `serper.dev/pricing` returned 404 twice and the homepage (110k chars) does not print rates in its first 100k. Jobs is **not** in its listed search types. | **Stated as not read.** |
| **CompanyEnrich / CUFinder / Company URL Finder** | third-party benchmarks report 71–96% accuracy across nine tools on 2,000 names, and 98.9–100% resolution with 250 ms median latency on a 282-company test | ~**$0.0098/credit** (CompanyEnrich), ~$0.069/domain (CUFinder at $69/1,000) | **All of these benchmarks are published by vendors who appear in their own rankings** (<https://cufinder.io/blog/api/best-company-name-to-domain-apis/>, <https://b2bbench.com/benchmarks/company-name-to-domain>, <https://openbenchmarks.com/company-enrichment/best-company-lookup-api>). **VENDOR CLAIM throughout.** No neutral single-methodology 2026 benchmark exists. |

**Accuracy reality, as JUDGEMENT.** Name→domain is a *matching* problem, and matching accuracy
collapses on exactly the population here: "Smith Plumbing LLC" in Dallas has fifty namesakes, no
distinctive token, and may trade under a different name than the licence holds. The published
71–96% range is measured on recognisable companies. **For a licence-registry contractor I would
not plan on better than 50–70%, and every wrong match is a cold email to the wrong business —
which is a compliance event, not a data-quality event.** Any domain resolved this way must carry
a confidence and a basis on the row (the M-57 pattern), and a low-confidence match must not be
mailable.

**The pick:** Brave at $0.005/query for the search, plus a deterministic verifier (fetch the
candidate domain, check the business name and the city appear on the page) before the domain is
written. The verifier is what turns a 60% match rate into a usable one, and it costs a page fetch.

---

## 5. SOCIAL PROFILE **AND ACTIVITY** ENRICHMENT

### 5.1 What is excluded, and why, first

**R-L3 forbids LinkedIn automation and scraping. M-7 records that Unipile and the RapidAPI
scraper were removed from this codebase. M-42 records that automated LinkedIn via a held member
session or scraping was rejected as a breach of LinkedIn's terms that risks users' accounts.**

That removes, by name, every provider path whose "activity" product is LinkedIn posts:

- **Proxycurl** — shut down 2025-07-04 under a LinkedIn injunction (§0).
- **Crustdata's** `/person/professional_network/enrich/live` (7 credits), `/social_post/professional_network/enrich/live`
  (1 credit/post, +5 per 100 reactors, +5 per 100 comments) and `/job/professional_network/search/live`
  (2 credits/result) — MEASURED from <https://docs.crustdata.com/general/pricing> (read 2026-12-13).
  The naming is a euphemism; these are LinkedIn. **Excluded.** Crustdata's non-network endpoints
  remain interesting: `/social_post/search` at **0.5 credits per post**, `/job/search` at **0.03
  credits per result**, `/person/enrich` at 1 base credit (+5 for social posts, max 14),
  `/company/enrich` at 2–9. **Crustdata does not publish a dollar price per credit** — the pricing
  page says plan pricing varies and defers to the dashboard. **Stated as not public.**
- **Coresignal's employee dataset** (907M profiles, 20 credits/full record, "Employee contact
  enrichment 10 credits per email found") — the company and job datasets are defensible; the
  employee-profile half is the exposure. JUDGEMENT: use Coresignal for jobs, not for people.
- Any **Apify** social-profile actor (e.g. the $0.15-per-enriched-person actor, or the Instagram
  scraper at $2.30/1,000 results) — inherits the target platform's terms.

### 5.2 What is actually left

| Provider | Profiles? | **Activity?** | Price | Read 2026-12-13 |
|---|---|---|---|---|
| **People Data Labs** | Yes — returns profile URLs across networks | **No.** PDL is a static profile dataset; it does not return recent posts | Free 100 credits/mo (contact data obfuscated); Pro **from $98/mo for as few as 350 credits** = **~$0.28/credit**; Enterprise custom. No per-unit rate published | <https://www.peopledatalabs.com/pricing> |
| **Coresignal (company + social posts)** | Company yes | **Social posts: 1 credit each** — but the post corpus is professional-network-derived | $0.0005–$0.0196/credit by plan | <https://coresignal.com/pricing/> |
| **Crustdata `/social_post/search`** | — | **0.5 credits/post** over an indexed corpus | credit→dollar rate **not public** | <https://docs.crustdata.com/general/pricing> |
| **Meta / Instagram / Facebook Pages** | Business pages exist for essentially every contractor | Posts exist | Graph API requires page ownership or App Review; scrapers breach terms | — |
| **X / Twitter API** | — | — | Paid tiers; not researched here | **Not read.** |

### 5.3 The blunt answer on (f)

**For a B2B software buyer with a LinkedIn presence, profiles are purchasable (~$0.28/record via
PDL, less at Coresignal volume) and activity is purchasable only through LinkedIn-derived
corpora this repository forbids.**

**For Vectorae's actual ICP — an HVAC, plumbing or electrical contractor named on a state licence
register — "deep social activity enrichment" is NOT ACHIEVABLE as specified, at any price, and
not primarily because of law. It is because the data does not exist.** These owners do not post on
professional networks. They have a Facebook business page, maybe an Instagram, and the lawful
route to either requires page ownership. The repo already knows this shape: STATUS.md records
that none of the 24 sources carries a job title, that the registrant is frequently the business
rather than a person, and M-55 records company names landing in the greeting ("Hi Mccarthy",
"Hi Solar2sk"). **A pipeline step that asks for a named individual's recent social activity will
return nothing for most of the pool, and the risk is not an empty field — it is a model filling
the gap, which M-104 records happening already with sender identity and M-86 records happening
with research claims.**

Honest degraded version: resolve **company** social presence (does a Facebook business page exist;
is there an Instagram) as a binary, from the website's own outbound links — free, objective,
present-tense. Drop person-level activity entirely.

---

## 6. UNIT COST

### 6.1 Assumptions, stated so they can be attacked

- "Per lead" means per lead that reaches the enrichment stage, i.e. after sourcing.
- Model work is priced on **Claude Haiku 5.5** ($0.10/MTok in, $0.50/MTok out, for prompts under
  100k tokens) for the cheap stack and **Claude Sonnet 5.5** ($2/MTok in, $10/MTok out) for the
  realistic stack. Batch API is **−50% on both** and is applicable here because none of this is
  interactive. MEASURED: <https://platform.claude.com/docs/en/about-claude/pricing> (read
  2026-12-13).
- Token budget per judgement call: **4,000 input + 400 output** (extracted page text, the detected
  signals, the rubric). Two calls per lead — one for (c) solved/unsolved, one for (d) freshness —
  so **8,000 in + 800 out**. Prompt caching is assumed on the rubric prefix but not credited, to
  stay conservative.
- Vectorae's own compute is treated as $0 at the margin, which is **wrong but small** — see §7,
  where it is the binding constraint instead.
- Prices used: PredictLeads $0.01667/credit ($500–999 band) cheap, $0.03 ($150–499) realistic;
  Brave $0.005/query; Firecrawl Standard $99/100,000 = **$0.00099/page**; Places Text Search Pro
  $0.032 + Place Details Pro $0.017 = $0.049/lead when used.

### 6.2 Cheapest credible stack

| Step | Mechanism | Unit price | Applied to | Cost per lead |
|---|---|---|---|---|
| (a) Job posts | PredictLeads Enrich, 1 credit/company | $0.01667 | 100% | **$0.01667** |
| (b) Website fetch + objective checks | own HTTP fetch, own parser, own TLS handshake | $0 | 100% | **$0** |
| (b) CWV | CrUX API | $0 (150 qpm) | ~10% have data | **$0** |
| (c)+(d) Judgement | Haiku 5.5, batch: 8,000 × $0.05/MTok + 800 × $0.25/MTok | $0.0006 | 100% | **$0.0006** |
| (d) Freshness evidence | Wayback CDX (1 query) + 1 archived fetch | $0 | 100% | **$0** |
| (e) Domain discovery | Brave Search | $0.005 | 40% of leads | **$0.0020** |
| (f) Social | outbound-link detection from the fetched page | $0 | 100% | **$0** |
| **Total** | | | | **$0.0193 per lead** |

Arithmetic: 0.01667 + 0 + 0 + 0.0006 + 0 + (0.005 × 0.40) + 0 = 0.01667 + 0.0006 + 0.0020 =
**$0.01927**.

| Volume | Cost |
|---|---|
| 1,000 leads | 1,000 × $0.01927 = **$19.27** |
| 5,000 leads | 5,000 × $0.01927 = **$96.35** |
| 10,000 leads | 10,000 × $0.01927 = **$192.70** |

### 6.3 Realistic stack

Why it is more expensive: Haiku is not trustworthy for a judgement that becomes a factual claim in
a cold email to a stranger (M-86: a prompt rule is advisory; M-104: a model fills a gap it is told
to write to). Firecrawl replaces own-fetch because a Wix/Squarespace contractor site renders its
viewport and contact form in JS, so a raw-HTML parse produces false "no form" positives. Places is
added because "is there a Google listing" is one of the few problems an owner recognises.

| Step | Mechanism | Unit price | Applied to | Cost per lead |
|---|---|---|---|---|
| (a) Job posts | PredictLeads Enrich | $0.03 | 100% | **$0.03** |
| (b) Website fetch (rendered) | Firecrawl Standard, 1 credit/page | $0.00099 | 100% | **$0.00099** |
| (b) Archived page for comparison | Firecrawl, 1 page | $0.00099 | 100% | **$0.00099** |
| (b) Google listing | Places Text Search Pro + Place Details Pro | $0.049 | 100% | **$0.049** |
| (c)+(d) Judgement | Sonnet 5.5, batch: 8,000 × $1/MTok + 800 × $5/MTok | $0.012 | 100% | **$0.012** |
| (d) Freshness evidence | Wayback CDX | $0 | 100% | **$0** |
| (e) Domain discovery | Brave + verifier fetch ($0.00099) | $0.00599 | 40% | **$0.0024** |
| (f) Social profiles | People Data Labs Pro | $0.28 | 100% | **$0.28** |
| **Total with (f)** | | | | **$0.3754 per lead** |
| **Total without person-level (f)** | | | | **$0.0954 per lead** |

Arithmetic, without (f): 0.03 + 0.00099 + 0.00099 + 0.049 + 0.012 + 0 + 0.0024 = **$0.09538**.
With PDL: 0.09538 + 0.28 = **$0.37538**.

| Volume | Realistic, no person-level social | Realistic, with PDL social |
|---|---|---|
| 1,000 | **$95.38** | **$375.38** |
| 5,000 | **$476.90** | **$1,876.90** |
| 10,000 | **$953.80** | **$3,753.80** |

### 6.4 The number that matters

Read against the repo's own economics (M-87: Growth $749/mo, Scale $1,799/mo; M-49: the AI-spend
cap rule is cap × 30 ≤ the tier's monthly price, giving Growth 18 and Scale 53 USD/day):

**A single 10,000-lead run on the realistic stack without person-level social costs $953.80. The
Scale tier's entire 30-day model-spend allowance is $1,590. One run consumes 60% of a month's cap
— and most of that $953.80 is not model spend at all, so it is not even covered by that cap.
There is no spend ceiling in this codebase that bounds it.** GAP-PRICE-03 already records that
lead-data cost is bounded per *strategy*, not per account per month. This enrichment stack makes
that gap an order of magnitude worse.

The cheapest stack at $192.70 per 10,000 is affordable. **JUDGEMENT: the difference between
$192.70 and $953.80 is almost entirely PDL ($2,800/10k), Places ($490/10k) and Sonnet-over-Haiku
($114/10k). Cutting person-level social and Places alone takes the realistic stack to
$0.0464/lead = $464 per 10,000. Cutting to Haiku with a Sonnet escalation only for leads that pass
the objective checks — maybe 25% — gives roughly $0.0196/lead for the model layer's share.**

---

## 7. LATENCY AND VOLUME

### 7.1 Per-lead, serial, with real latencies

| Step | Latency | Source |
|---|---|---|
| (e) Brave search | ~0.3–1 s | not measured; 50 QPS limit is MEASURED |
| (e) verifier fetch | 0.5–3 s | JUDGEMENT |
| (a) PredictLeads enrich | ~0.25–1.1 s | third-party benchmark reports 250 ms median for CompanyEnrich, 1,132 ms for ZoomInfo (<https://openbenchmarks.com/company-enrichment/best-company-lookup-api>) — VENDOR-ADJACENT |
| (b) live page fetch | 0.5–3 s; contractor sites on shared hosting are the slow end | JUDGEMENT |
| (b) Lighthouse, self-hosted | **15–40 s per page**, and concurrency should be capped at ~(cores / 2) or scores degrade | third-party; one vendor measured 15–19 s mobile on 2026-11-23 (<https://www.lighthouse-aimetrics.com/blog/bulk-lighthouse-audits>) — VENDOR CLAIM |
| (b) PSI API | ~10–30 s (it runs Lighthouse server-side) | JUDGEMENT |
| (d) Wayback CDX query | 1–5 s | not measurable — **host blocked from this environment today (§0)** |
| (d) archived page fetch | 2–10 s; archived pages are slow | JUDGEMENT |
| (c)+(d) model calls | 2–8 s interactive; **minutes-to-hours asynchronously under the Batch API** | Batch is documented as asynchronous |
| (f) PDL enrich | ~0.3–1 s | JUDGEMENT |

**Serial total per lead: roughly 7–25 s without Lighthouse, 22–65 s with it.**

### 7.2 What that means for a run of thousands

**The bottleneck is not money. It is two hard throughput ceilings and one machine.**

**Ceiling 1 — Wayback, ~1 request/second.** There is no paid tier to buy out of it and no
published limit to plan against. Each lead needs one CDX query plus one or two archived page
fetches. At a self-imposed 1 req/s that is **2.8 hours of CDX queries alone for 10,000 leads**,
plus 10,000–20,000 archived fetches. Even at an aggressive 5 concurrent — which the field reports
say earns a 1-hour IP ban — **6–12 hours per 10,000-lead run** is the realistic figure, and a
datacenter IP may be refused on the first call regardless. **JUDGEMENT: the freshness step cannot
run inline in a pipeline stage. It must be a separate, resumable, rate-limited, lead-at-a-time
queue — and M-92 is the exact lesson: a stage that makes one pass over a whole batch before the
next pass "cannot be resumed and cannot finish a large batch," and the fix was to settle one lead
completely so the status change *is* the cursor. Any Wayback step built as a batch pass will
reproduce GAP-LV-19 exactly.**

**Ceiling 2 — Lighthouse / PSI.** Self-hosted at 15–40 s/page is **42–111 hours serially for
10,000 pages**. Via the PSI API, the community-reported 240/min cap gives a floor of **42 minutes
for 10,000**, but the community-reported 25,000/day cap means one 10,000-lead run consumes 40% of
a day's quota for one strategy, for a single mobile run — and neither figure is published by
Google, so neither can be relied on. **JUDGEMENT: drop Lighthouse. The three objective checks in
§2.3 cost one fetch and give a problem an owner recognises; a performance score of 42 does not.**

**Ceiling 3 — the machine.** M-37/M-38: beat runs in the API container, the worker is
`CELERY_CONCURRENCY=1` on 512 MiB / 0.5 CPU, `worker_max_memory_per_child=120_000`, and it sat at
508 of 512 MiB before the fix. M-90: lead stages retry 3 × 30 s against a 300 s circuit-breaker
cooldown, so a provider wobble kills the chain in ~90 s. **A 10,000-lead enrichment run at 7–25 s
per lead serial is 19–69 hours on one worker at concurrency 1.** The Celery soft time limit
already killed `find_emails` on ~140 dataset leads (GAP-LV-19). **This stack does not fit the
current infrastructure by one to two orders of magnitude.**

### 7.3 Ranked bottlenecks

1. **Wayback rate limit** — unbuyable, unpublished, and the host is currently blocked.
2. **Worker concurrency of 1 on half a CPU** — buyable; Render Standard is 1 CPU / 2 GB at ~$25/mo
   (M-38), but that is still one CPU.
3. **Lighthouse/PSI** — avoidable by dropping the check.
4. **Hunter Discover at 50/min** — if name→company goes through Hunter, that alone is **3.3 hours
   per 10,000 leads**. Brave at 50 QPS is not a constraint; Hunter Discover is.
5. **Everything else** — not binding.

---

## VERDICT

Blunt, per the brief. Costs are **per 1,000 leads** on the realistic stack.

| | Verdict | One-line reason | Cost / 1,000 leads |
|---|---|---|---|
| **(a) Job posts** | **ACHIEVABLE** | PredictLeads keys on domain, returns all of a company's openings for one credit, and carries `first_seen_at`/`last_seen_at` — the only priced option that dates the signal. Adzuna's terms forbid lead generation; Indeed and ZipRecruiter are closed. | **$30** (PredictLeads at $0.03/credit); $17 at the $500 top-up band |
| **(b) Website problem detection** | **ACHIEVABLE for three objective checks; NOT ACHIEVABLE AS SPECIFIED for the rest** | Viewport, TLS and contact-path are facts observable in one fetch for ~$0.001. Core Web Vitals is absent from CrUX for small sites by design; "missing Google Business Profile" cannot be read through the GBP API for a prospect you don't manage; "dead phone number" is undecidable without dialling, which GAP-CALL-01 already blocks; "stale copyright year" has an unacceptable false-positive rate. | **$2** (three checks, rendered fetch) / **$51** if Google Places is added for listing presence |
| **(c) Solved vs. unsolved** | **ACHIEVABLE BUT EXPENSIVE, and it is an AI judgement call, not a fact** | Re-observing the live page answers it for the three objective checks at near-zero cost. Anything subtler is a model verdict that becomes a factual claim in a cold email, which per M-86 and M-104 needs a deterministic guard behind it, not a better prompt. | **$6** (Sonnet 5.5, batch) / **$0.30** (Haiku 5.5, batch) |
| **(d) Pain freshness — fresh vs. 3–5 years old** | **NOT ACHIEVABLE AS SPECIFIED** | **Only Wayback `digest` equality across dated captures can distinguish "fixed three years ago" from "still broken." `Last-Modified` and sitemap `lastmod` are publisher-controlled and Google itself declines to trust `lastmod` unverified. Job posts, reviews and technology change date a *different event*, not the website problem. And Wayback fails hardest on exactly this ICP — a licence-register contractor's site has zero or one captures, and one capture cannot establish a change. The API is free and unpublished-rate-limited at ~1 req/s, with no paid tier to escape it, and `web.archive.org` is blocked from this environment today.** | **$0 in fees; 0.3–1.2 hours of rate-limited wall clock per 1,000 leads** |
| **(e) Domain discovery for a website-less lead** | **ACHIEVABLE BUT EXPENSIVE in accuracy, not in dollars** | Brave at $0.005/query is cheap; the published 71–96% name→domain accuracy is measured on recognisable companies and will not hold for "Smith Plumbing LLC". Clearbit's free name-to-domain ended 2025-04-30 with no named successor; Google Custom Search is closed to new customers and dies 2027-01-01. A wrong match is a cold email to the wrong business — a compliance event. A deterministic name-and-city verifier against the candidate page is mandatory, not optional. | **$6** for 40% hit rate including the verifier fetch ($15 if applied to 100%) |
| **(f) Social profiles + activity** | **NOT ACHIEVABLE AS SPECIFIED** | **Every provider that sells person-level *activity* sources it from LinkedIn, which R-L3 forbids outright and which killed Proxycurl under injunction in July 2025. Crustdata's `professional_network` endpoints and Coresignal's 907M-profile employee dataset are that data under other names. And for this ICP the point is moot: a licence-register contractor has no professional-network activity to enrich — the lawful corpora are empty for them, and an empty field in front of a model is how M-104's invented sender names happened.** Static profiles alone are purchasable at ~$0.28/record via PDL, which buys URLs and no activity. | **$280** via PDL for profiles with **no activity**; **$0** for the honest version (company social presence from the website's own outbound links) |

### The two sentences the owner should read

**Pain freshness cannot be done reliably by any mechanism available in 2026.** The honest degraded
version is to stop inferring pain from stale third-party summaries and instead **observe the
problem on the live page at a recorded instant, never assert a duration, and write the basis onto
the row** (`observed_live` / `wayback_digest_stable` / `wayback_insufficient_captures` / `none`) so
that only `wayback_digest_stable` unlocks any "for years" language — enforced by a deterministic
copy guard in the `generated_copy_guard` family, because M-86 proves a prompt rule is advisory.

**That version costs about $0.02–0.10 per lead, runs in one page fetch, and is defensible when a
prospect replies "we fixed that in 2023" — which the specified version is not.**

---

## Appendix — every price and limit, with URL and date

All URLs read **2026-12-13**.

| Fact | Value | URL |
|---|---|---|
| Wayback CDX API params, 150,000-row cap, no published rate limit | — | <https://github.com/internetarchive/wayback/blob/master/wayback-cdx-server/README.md> |
| Internet Archive publishes no programmatic-access policy | — | <https://help.archive.org/help/wayback-machine-general-information/> |
| Google on sitemap `<lastmod>`: used "if it's consistently and verifiably … accurate" | — | <https://developers.google.com/search/docs/crawling-indexing/sitemaps/build-sitemap> |
| BuiltWith plans | Basic $295/mo ($2,950/yr), Pro $495 ($4,950), Team $995 ($9,950); historical + Trends on all plans | <https://builtwith.com/plans> |
| BuiltWith API per-lookup price | **not public** | <https://api.builtwith.com/> |
| Wappalyzer | Free (12-mo history, no API), Pro $250/mo (full history, no API), Business $450/mo + 20,000 credits = $0.0225/credit | <https://www.wappalyzer.com/pricing/> |
| SerpApi | Free 250; Starter $25/1,000; Developer $75/5,000; Production $150/15,000; Big Data $275/30,000; Searcher $725/100,000; Volume $1,475/250,000; Infrastructure $2,750/500,000. Hourly throughput 50/hr → 640,000/hr. 2× / 4× speed multipliers | <https://serpapi.com/pricing> |
| SerpApi Google Jobs `posted_at` is relative text ("4 days ago"); 10 results/page; `start` discontinued | — | <https://serpapi.com/google-jobs-api> |
| Adzuna ToS: commercial analysis, data resale, **sales prospecting or lead generation** require written agreement; 14-day commercial trial; mandatory 116×23 px attribution | — | <https://developer.adzuna.com/docs/terms_of_service> |
| Adzuna `created` is ISO-8601 UTC; no documented company filter | — | <https://developer.adzuna.com/docs/search> |
| Coresignal | Mini $49/2,500 → Elite $5,000/10,000,000. Job posting 1 credit; social post 1; employee/company full record 20; contact enrichment 10/email | <https://coresignal.com/pricing/> |
| PredictLeads | $20 trial; top-ups $0.04 → $0.0025/credit by band; Enrich 1 credit/page up to 1,000 results; Discover 1 credit/company; Track 1 credit/signal | <https://predictleads.com/pricing> |
| PredictLeads job openings carry `first_seen_at`, `last_seen_at` (ISO-8601) | — | <https://deepline.com/docs/providers/predictleads/predictleads-job-opening> |
| People Data Labs | Free 100 credits/mo (obfuscated contact); Pro from $98/mo for ≥350 credits (≈$0.28/credit); job postings = beta, no price | <https://www.peopledatalabs.com/pricing> |
| Apify | Free $5/mo usage; Starter $19; Scale $199; Business $999. CU $0.20/$0.20/$0.16/$0.13. Pay-per-event e.g. $2.30/1,000 results | <https://apify.com/pricing> |
| Bulk SSL check actors | from $0.30/1,000 domain checks | <https://apify.com/netaudit-labs/bulk-ssl-certificate-checker/api> |
| Hunter | Free 50; Starter $49/mo ($34 ann.)/2,000; Growth $149 ($104)/10,000; Scale $299 ($209)/25,000. Domain Search 15/s, 500/min; **Discover 5/s, 50/min**; Verifier 10/s, 300/min. No result = no credit | <https://hunter.io/pricing>, <https://hunter.io/api-documentation/v2> |
| Apollo pricing | **not public**; "API access is available on Custom plans" | <https://www.apollo.io/pricing> |
| Google Custom Search JSON API | **closed to new customers; discontinued 2027-01-01**; 100 free/day, $5/1,000, 10,000/day cap | <https://developers.google.com/custom-search/v1/overview> |
| Brave Search API | **$5/1,000 = $0.005/query**, $5 free credits/mo, 50 QPS. Storage/training rights **only on a custom plan** | <https://brave.com/search/api/> |
| Serper.dev | 2,500 free queries; per-credit price **not read** (pricing page 404) | <https://serper.dev/> |
| Firecrawl | Free 1,000 credits (10 req/min); Hobby $19/5,000 (100/min); Standard $99/100,000 (500/min); Growth $399/500,000; Scale $749/1,000,000. 1 credit/page = **$0.00099/page** at Standard | <https://www.firecrawl.dev/pricing> |
| CrUX API | **free, 150 queries/min per project, quota cannot be purchased** | <https://developer.chrome.com/docs/crux/api> |
| CrUX eligibility: publicly discoverable **and** "sufficiently popular … a minimum number of visitors"; "An exact number is not disclosed" | — | <https://developer.chrome.com/docs/crux/methodology> |
| PSI API quota | **not published by Google**; 25,000/day and 240/min are unverified community figures traced to a 2022 GitHub comment | <https://busyless.space/seo-apis/pagespeed-insights> |
| Google Places API | Text Search Pro $32.00/1,000 (5,000 free/mo); Place Details Essentials $5.00/1,000 (10,000 free); Place Details Pro $17.00/1,000 (5,000 free); Place Details Enterprise $20.00/1,000 (1,000 free); Text Search Essentials IDs-Only free & unlimited | <https://developers.google.com/maps/billing-and-pricing/pricing>, <https://developers.google.com/maps/documentation/places/web-service/usage-and-billing> |
| Google Business Profile API | requires a **verified profile you own or manage, active 60+ days**, applied for from an owner/manager email; 300 QPM when approved, 0 when not. **Cannot read a prospect's profile.** | <https://developers.google.com/my-business/content/prereqs> |
| Crustdata credit costs | `/person/enrich` 1 base (+5 social posts, max 14); `/social_post/search` 0.5/post; `/job/search` 0.03/result; `/person/search` 0.03/result; `/web/search/live` 1 per 10 results. **professional_network endpoints = LinkedIn, excluded.** Dollar-per-credit **not public** | <https://docs.crustdata.com/general/pricing> |
| Claude API | Haiku 5.5 $0.10/$0.50 per MTok (<100k prompt); Sonnet 5.5 $2/$10; Opus 5.5 $4/$20. **Batch API −50% on input and output.** Web search $10/1,000 searches; web fetch no surcharge | <https://platform.claude.com/docs/en/about-claude/pricing> |
| ZipRecruiter Partner API is job **posting** CRUD, partner-gated | — | <https://www.ziprecruiter.com/partner/documentation/job-api/> |
| Proxycurl shut down 2025-07-04 after LinkedIn's 2025-01-24 suit; permanent injunction | — | <https://nubela.co/blog/what-is-proxycurl-api-now-in-2026-im-the-founder/> |
| Clearbit free Name-to-Domain tier ended 2025-04-30, no named successor | — | <https://www.uplead.com/clearbit-pricing/>, <https://frontal.so/gtm-apis/enrichment-apis/clearbit-api-review> |
| Indeed Publisher API retired (no official notice located; nine third-party reports agree) | — | <https://rolesapi.com/blog/does-indeed-have-an-api/> |
| Lighthouse 15–40 s/page; cap concurrency at ~cores/2 | — | <https://www.lighthouse-aimetrics.com/blog/bulk-lighthouse-audits> |
| Wayback CDX community rate reports (60/min with 1-hour ban; ~1 req/s consensus) | **unverified third-party** | <https://github.com/bellingcat/wayback-google-analytics/issues/21>, <https://maxintel.org/wayback-osint-guide-2026.html> |
| Name→domain accuracy 71–96% / resolution 98.2–100% | **vendor-published benchmarks; vendors appear in their own rankings** | <https://cufinder.io/blog/api/best-company-name-to-domain-apis/>, <https://openbenchmarks.com/company-enrichment/best-company-lookup-api>, <https://b2bbench.com/benchmarks/company-name-to-domain> |

### Prices I could not read, stated rather than guessed

- **BuiltWith** per-API and per-lookup rates (Domain API, Change API) — not on api.builtwith.com.
- **Wappalyzer** per-credit price — only the Business bundle is published.
- **Apollo** all plan prices, credit counts and API-tier gating.
- **Crustdata** dollar value of a credit.
- **Serper.dev** per-credit price — pricing page returned 404 twice.
- **PredictLeads** `job_openings` v3 field reference — exceeded the fetch size limit twice; the
  `closed` status field is vendor-blog-sourced only and **must be verified against a live key.**
- **Adzuna** rate limits and any licensed commercial rate card.
- **X / Twitter API** — not researched.
- **Wayback CDX** empirical latency and rate behaviour — **host blocked from this environment.**
