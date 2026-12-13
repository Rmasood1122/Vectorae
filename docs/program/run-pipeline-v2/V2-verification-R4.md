# V2 — Independent verification of R4 (technical feasibility)

**Verifier:** V2 (Research Verifier, one of three independent verifiers)
**Target:** `docs/program/run-pipeline-v2/R4-technical-feasibility.md`
**Date of verification:** 2026-12-13. Every re-fetch below was made today from this session.
**Method:** re-fetch each cited primary page independently; re-run every cost and latency
calculation in Python; open every cited repository file rather than trust the citation; and
attack the central verdict by hunting for a mechanism R4 did not consider.

**Verdict: 6.90 / 10 — FAIL against the owner's bar of >9.**

| | |
|---|---|
| Claims re-checked | **47** |
| Confirmed exactly | **37** |
| Failed or materially wrong | **10** (2 critical, 5 material, 3 minor) |
| `web.archive.org` genuinely unreachable? | **Yes — reproduced exactly, and the block is explicit** |
| Most consequential finding | **Common Crawl's dated `digest` index was missed, and it is reachable from this environment while `web.archive.org` is not** |

R4 is an unusually honest document. Its labelling scheme is real, its uncertainty section is
exemplary, and 37 of 47 re-checked figures reproduced verbatim from the exact page cited,
including every Claude price, every Hunter rate limit and the two legal blockers (Adzuna, GBP)
word for word. It fails the owner's bar on two things only: it missed an available mechanism
that its central verdict's *reasoning* depends on, and it missed an implementation of the same
feature already committed in this repository. Two arithmetic defects sit in the two paragraphs an
owner actually reads.

---

## 1. What was confirmed (37 claims)

### 1.1 The environment fact — confirmed and strengthened

R4: "`curl` to `https://web.archive.org/cdx/search/cdx?...` returned `curl: (35) Recv failure:
Connection reset by peer` after 12.6 s, twice."

**Reproduced exactly.** `curl -m 40 "https://web.archive.org/cdx/search/cdx?url=example.com&limit=5&output=json"`
→ `curl: (35) Recv failure: Connection reset by peer`, **12.675 s**. A second request to
`https://web.archive.org/web/2021/http://example.com/` failed identically. R4's figure is not
approximately right, it is the same number.

**Strengthened:** over plain HTTP the proxy answers `HTTP 403` with the body
`Blocked by egress policy`. The block is a deliberate egress rule, not a transient fault, so
R4's conclusion that an allowlist entry is needed before a line of code can use Wayback is
correct and now has a named cause.

**But the Internet Archive is only partly blocked, which R4 does not say.**
`https://archive.org/` returns **200**, and the Wayback **Availability JSON API** on that host
works:

```
curl "https://archive.org/wayback/available?url=example.com&timestamp=20210301"
→ HTTP 200
{"url":"example.com","archived_snapshots":{"closest":{"status":"200","available":true,
 "url":"http://web.archive.org/web/20210301232151/https://www.example.com/",
 "timestamp":"20210301232151"}},"timestamp":"20210301"}
```

So "is this domain archived, and on what dates" is answerable **today, with no allowlist change**.
It does not return `digest`, so it cannot do R4's comparison — but R4's §0 reads as though the
whole archive is out of reach, and the capture-existence half of its own §1.2 population argument
is in fact measurable right now.

### 1.2 Rate limits — confirmed, and R4's judgement is if anything optimistic

R4: Internet Archive publishes no rate limit and no programmatic-access policy; 60/min and
1 req/s are unverified community reports; "design for 1 req/s and assume a datacenter IP may be
refused outright."

**Confirmed as to publication,** and I can now replace the hearsay with a measurement R4 could
not take. Querying `archive.org/wayback/available` at roughly one request per 2.5 s from this
datacenter IP, the **second** call returned:

```
HTTP 429
<h1>429 Too Many Requests</h1> You have sent too many requests in a given amount of time.
```

That is the Internet Archive itself, measured, at well under 1 req/s. R4's "design for 1 req/s"
is therefore not conservative enough, and its Ceiling-1 wall-clock estimates (2.8 h of CDX
queries per 10,000; 6–12 h per run) are floors, not ceilings. This is a point **in R4's favour**
on the substance and a gap in its evidence only.

### 1.3 Everything re-fetched that matched verbatim

| Claim | Source re-fetched | Result |
|---|---|---|
| GBP API needs a profile verified and active **60+ days**, your own **or a client's you manage**, applied for from an owner/manager email; 0 QPM = not approved, 300 QPM = approved | `developers.google.com/my-business/content/prereqs` | **Exact.** "Manage a Google Business Profile that is verified and active for 60+ days"; "If your quota is 0 QPM … your project has not yet been approved." R4's "cannot read a prospect's profile, at any price" follows correctly. |
| Adzuna ToS excludes "sales prospecting or lead generation" without written agreement; 116×23 px attribution; 14-day commercial trial | `developer.adzuna.com/docs/terms_of_service` | **Exact,** including the pixel dimensions and the trial. "Any other use, including commercial analysis, resale of data, and sales prospecting or lead generation … requires our written agreement." |
| Google Custom Search JSON API closed to new customers; discontinued 2027-01-01; 100 free/day, $5/1,000, 10k/day cap | `developers.google.com/custom-search/v1/overview` | **Exact.** "The Custom Search JSON API is closed to new customers"; "until January 1, 2027 to transition." |
| Hunter: Discover **5/s and 50/min**; Domain Search 15/s and 500/min; Verifier 10/s and 300/min; 403 = rate limit, 429 = usage limit | `hunter.io/api-documentation/v2` | **Exact, all four.** Email Finder is also 15/s, 500/min (R4 omits it, harmlessly). |
| CrUX API free, **150 queries/min per Google Cloud project**, increased quota cannot be purchased | `developer.chrome.com/docs/crux/api` | **Exact.** "it is not possible to pay for an increased quota." |
| PSI API quota is **not published by Google** | `developers.google.com/speed/docs/insights/v5/get-started` | **Confirmed.** The official get-started page states no quota of any kind. R4's refusal to rely on 25,000/day and 240/min is correct. |
| Haiku 5.5 $0.10 / $0.50 per MTok (<100k prompt); Sonnet 5.5 $2 / $10; Opus 5.5 $4 / $20; **Batch −50% on both**; web search $10/1,000; web fetch no surcharge | `platform.claude.com/docs/en/about-claude/pricing` | **Exact, every figure.** Batch table confirms Haiku $0.05/$0.25 and Sonnet $1/$5, which are the rates R4's maths uses. |
| Places: Text Search Pro **$32.00**/1,000 (5,000 free/mo); Place Details Pro **$17.00** (5,000 free); Place Details Essentials **$5.00** (10,000 free); Text Search Essentials IDs-Only free and unlimited | `developers.google.com/maps/billing-and-pricing/pricing` | **Exact** — except the Enterprise SKU, see **F5**. |
| Proxycurl shut down 2025-07-04 after LinkedIn's 2025-01-24 suit, permanent injunction | multiple independent write-ups | **Confirmed** across independent sources. Dates are right; one source puts the injunction entry at 28 July, so "accepted a permanent injunction" is sound but the injunction's own date varies by source. |
| Clearbit free Name-to-Domain tier ended **2025-04-30** | Clearbit help centre | **Date confirmed** — see **F10** on primacy. |
| Scale tier's 30-day model allowance is **$1,590** | `app/core/plans.py:135` | **Confirmed.** `"max_ai_spend_usd_per_day": 53.0`; 53 × 30 = 1590. |
| 512 MiB worker; Render Starter is the same 512 MiB | `render.yaml:75`, `:244` (`plan: starter`), `app/workers/celery_app.py:279` (`worker_max_memory_per_child=120_000`) | **Confirmed.** |
| R-L3 forbids automated LinkedIn actions / held sessions / scraping | `.claude/rules/30-compliance.md:19` | **Text confirmed** — see **F8** on how far R4 stretches it. |

### 1.4 The gap R4 named as its own biggest risk — I closed it, and it holds

R4's recommendation rests on PredictLeads, and R4 flags that `status: "closed"` and the
`first_seen_at_from` filter are **vendor-blog-sourced only** because
`docs.predictleads.com/v3/data_models/job_openings_dataset` "exceeded the fetch size limit
twice," adding: "**This should be verified against a live key before anyone builds on it.**"

**I read that reference.** `WebFetch` fails on it the same way (the page is 19.9 MB of HTML,
2.53 M characters of text), but plain `curl` retrieves it and the fields grep out of the
embedded JSON schema:

```json
"first_seen_at": { "description": "Date & time (ISO 8601) of when the `JobOpening` was first seen.",
                   "type": "string", "format": "date-time", "example": "2024-09-25T16:09:53Z" },
"last_seen_at":  { "description": "Date & time (ISO 8601) of when the `JobOpening` was last seen.", ... },
"status":        { "description": "null or \"closed\" if keyword \"job no longer available\",
                    \"vacancy listing expired\", \"position filled\", etc. is found on `JobOpening` site.",
                   "enum": [ "closed", null ] }
```

and the query parameter, on an endpoint keyed `company_id_or_domain`:

```
Path Parameters   company_id_or_domain  string  Company's ID or domain.
Query Parameters  first_seen_at_from [optional] string  Format: date  Example: "2024-09-25"
```

**So all three vendor claims are real,** the domain key is real, and R4's pick survives the check
it asked for. A live sample record on the page shows `"first_seen_at": "2025-10-17T19:11:22Z",
"last_seen_at": "2026-12-13T08:13:42Z"` — a last-seen stamp from **today**, which also confirms
the refresh cadence is live. This is the single most load-bearing claim in the document and it
stands. Two caveats fall out of the primary text and are filed as **F7**.

---

## 2. Findings

### F1 — CRITICAL. Common Crawl was missed, carries `digest`, and is reachable here

**Claim.** §1.2, the document's stated strongest claim, and the VERDICT (d) row:
"**Only one mechanism can distinguish 'fixed 3 years ago' from 'still broken': Wayback `digest`
equality across dated captures.**" §7.2 Ceiling 1 and §7.3 rank 1 then build on it: "There is no
paid tier to buy out of it and no published limit to plan against."

**Cited source.** The Wayback CDX README, read correctly.

**What I found.** Common Crawl is a second, free, dated, content-hash corpus of exactly the same
shape, and R4 does not mention it once.

- **It is reachable from this environment.** `https://index.commoncrawl.org/collinfo.json`
  returned **HTTP 200**, 35,777 bytes, while `web.archive.org` was returning `403 Blocked by
  egress policy` in the same shell.
- **It is dated, and deep.** 130 crawl indexes, from `CC-MAIN-2008-2009` to `CC-MAIN-2026-47`
  (`"from": "2026-11-06T12:17:38"`, `"to": "2026-11-19T07:53:09"`), each with its own
  `cdx-api` endpoint.
- **It carries `digest`** — the same base32 SHA-1 content hash R4's whole mechanism depends on.
  Measured:

```
GET https://index.commoncrawl.org/CC-MAIN-2026-47-index?url=example.com%2F&output=json&limit=2
→ HTTP 200
{"urlkey":"com,example)/","timestamp":"20261106154953","url":"https://www.example.com/",
 "mime":"text/html","status":"200","digest":"7R2CIN6GF6Q6ESDIBYADLOX3YVMSGQR3","length":"998", ...}
```

- **There is no 1 req/s ceiling on the production route.** Common Crawl publishes a columnar
  (Parquet) index of every crawl on AWS Open Data, which is read in bulk rather than queried
  per lead. R4's Ceiling 1 — "unbuyable, unpublished, and the host is currently blocked", ranked
  the single worst bottleneck in the stack — does not apply to it at all.

**Consequence if wrong.** §0, §1.2, §7.2 Ceiling 1, §7.3 rank 1 and the VERDICT (d) row are all
written as a single-mechanism, blocked-host story. A build decision taken on R4 would request an
allowlist change for `web.archive.org` without evaluating the dated digest corpus it can already
query, and would accept "cannot run inline, 6–12 h per 10,000 leads" as a property of the
problem when it is a property of one vendor's unpublished throttle.

**What survives, stated fairly.** R4's *verdict* is probably still right, for a reason R4 gave
and I can partly corroborate: coverage, not mechanism. Common Crawl samples a ranked host list
rather than archiving everything, so the contractor long tail is sparse there too, and possibly
sparser than in Wayback (which also accumulates user-initiated Save Page Now captures). And the
live index server is not production-grade: **4 of my 5 queries to it returned `504 Gateway
Time-out`** from nginx. A coverage probe is consistent with R4's population claim — of four real
US HVAC/plumbing contractor domains tested against the Wayback availability API,
`berkeysair.com` returned `"archived_snapshots": {}` for 2021, i.e. **no capture at all**, while
`jonwayne.com` and `christianbrothersac.com` had captures (the latter's closest to 2021 is from
**2014**, which is itself the "one capture cannot establish a change" problem in the flesh).

So: **R4's conclusion stands; its reasoning does not.** A feasibility document whose
single strongest claim is "only X can do this" is wrong if a free, dated, reachable Y does the
same thing, even when Y fails for the same downstream reason. The owner is entitled to be told
the verdict rests on *coverage of this ICP*, which is measurable, and not on *mechanism
scarcity*, which is false.

### F2 — CRITICAL. This repository has already built most of §2 and §5's recommendation

**Claim.** §2.3 "What I would actually ship" proposes, as new design, three objective checks on
the live page "with no third party". §5.3's honest degraded version proposes resolving "company
social presence … from the website's own outbound links — free, objective, present-tense."
§2.1 lists a "missing schema.org markup" check as an own-parser job.

**What I found.** `docs/features/lead-website-reader.md` — **"Status: built 2026-12-07, off by
default, not merged"** — plus `app/services/lead_website.py`, `app/workers/website_tasks.py`
and `tests/test_lead_website.py`. It already fetches a lead's own site (home page plus up to two
`about`/`contact` pages, hard cap 3 pages) through `app/services/safe_fetch.py`, and already
stores `social_links` (up to 10), `tel_links` (up to 5) and schema.org `LocalBusiness` JSON-LD
(`name`, `telephone`, `address`, `openingHours`, `sameAs`).

That is R4's contact-path check, R4's schema.org check, and R4's entire §5.3 degraded social
recommendation — shipped, tested, and sitting behind a default-off flag.
`grep -c "lead-website-reader\|website_reader\|website reader" R4-technical-feasibility.md` → **0**.

**Two rules R4 never cites also bind its design.**
- **R-L7** (`.claude/rules/30-compliance.md:22`): "MUST fetch user-supplied URLs only through
  `app/services/safe_fetch.py`." The existing reader records what that costs: https only, port
  443, public addresses on every hop, 512,000 bytes, HTML or plain text, and — the expensive one
  — robots.txt that is unreadable for any reason (403, 5xx, timeout, oversized) is **treated as
  disallowed**. R4's §2.1 broken-link check ("HEAD each in-page link, ~20 links/page, 200,000
  extra requests") is not reachable under that rule as written, and R4 never says so.
- **R-L5** (`:21`): fetched pages must pass through `app/services/prompt_safety.py` before they
  reach a model. §6 feeds "extracted page text" to Haiku and Sonnet with no mention of it.

**Consequence if wrong.** A plan built on R4 prices a Firecrawl rendered fetch at $0.00099 per
page, twice per lead, for work the repo already does for $0; re-derives a design whose hard-won
constraints are already written down; and omits two compliance rules from a §2 whose whole
subject is fetching strangers' websites. For a document whose question is "can this be built",
in a repo whose R-C9 says "MUST inspect the repository before modifying it: open the file, the
model and the test you are about to change," missing an existing implementation of the same
feature is the heaviest completeness failure available.

### F3 — MATERIAL. §6.4's cost attribution is wrong, and names the wrong thing to cut

**Claim.** §6.4: "the difference between $192.70 and $953.80 is almost entirely PDL
($2,800/10k), Places ($490/10k) and Sonnet-over-Haiku ($114/10k). Cutting person-level social
and Places alone takes the realistic stack to $0.0464/lead = $464 per 10,000."

**What I found.** $953.80 is R4's own **"Total without person-level (f)"** figure. PDL is
excluded from it by construction and contributes **$0** to that gap. Recomputed:

| Driver of the $192.70 → $953.76 gap | Amount per 10,000 |
|---|---|
| Google Places (Text Search Pro + Details Pro) | $490.00 |
| Sonnet over Haiku | $114.00 |
| **PredictLeads top-up band, $0.03 vs $0.01667** | **$133.30** |
| Firecrawl, two pages per lead | $19.80 |
| Domain-discovery verifier fetch delta | $3.96 |
| **Total** | **$761.06** (= $953.76 − $192.70, exact) |

The largest item R4 names is not in the number at all, and the **third-largest real driver —
the PredictLeads price band, $133 — is unnamed**. "Cutting person-level social and Places" is
only true of Places; cutting person-level social from a total that excludes it changes nothing.

**Consequence if wrong.** This is the paragraph headed "The number that matters". An owner
following it would cut PDL expecting to save $2,800 against the $953.80 figure and save nothing,
while leaving a $133 line that is a one-field change to a top-up band.

### F4 — MATERIAL. The VERDICT row for (e) does not reproduce from the document's own prices

**Claim.** VERDICT, (e) domain discovery, in a table whose header says "Costs are **per 1,000
leads**": "**$6** for 40% hit rate including the verifier fetch (**$15** if applied to 100%)."

**What I found.** §6.3 gives (e) as Brave $0.005 + verifier fetch $0.00099 = **$0.00599/lead**,
applied at 40% = $0.0024/lead. Per 1,000 leads:

- at 40%: **$2.40**, not $6.
- at 100%: **$5.99 ≈ $6**, not $15.

The "$6" is the 100% figure mislabelled as the 40% figure — **2.5× overstated** — and **$15
corresponds to no unit price anywhere in the document** ($15/1,000 implies $0.015/lead; no
combination of Brave $0.005, Firecrawl $0.00099 or any other quoted rate produces it).

**Consequence if wrong.** Every other row of that table reproduces to the cent — (a) $30 and
$17, (b) $2 and $51, (c) $6 Sonnet and $0.30 Haiku, (f) $280 — so the one wrong row is
invisible. It is also the row most likely to be lifted into a budget, and it overstates the
cheapest step in the stack.

### F5 — MATERIAL. A price labelled MEASURED is 25% wrong

**Claim.** §1.1(iv): "Place Details **Enterprise** (Atmosphere) SKU: **$20.00 per 1,000** in the
0–100k band, 1,000 free events/month. **MEASURED**,
`developers.google.com/maps/billing-and-pricing/pricing`." Repeated in the Appendix.

**What I found.** That page, read today: **Places API Place Details Enterprise + Atmosphere =
$25.00 per 1,000** in the 0–100,000 band, free monthly allowance 1,000. The allowance is right;
the price is **25% low**, on a line carrying the document's strongest evidence label, citing the
exact page I read.

**Consequence if wrong.** The Enterprise SKU is not used in either cost stack, so no total
moves — but it is precisely the failure mode "a price recalled rather than read," on a line that
claims to have been read. Its real cost is to the **MEASURED label itself**: having found one
figure in the appendix that does not match its own URL, a reader cannot treat the other
MEASURED rows as uniformly checked.

### F6 — MATERIAL. `CELERY_CONCURRENCY` is committed as 2, not 1

**Claim.** §0: "production runs one Celery worker at `CELERY_CONCURRENCY=1` … The latency section
is scored against *that* machine." Repeated in §7.2 Ceiling 3 and used for the 19–69 hour figure.

**Cited source.** M-37 / M-38.

**What I found, by opening the file R4 did not:**

- `render.yaml:270-271` — `- key: CELERY_CONCURRENCY` / `value: "2"`, with the committed
  comment "Each Celery child is a full Python process with the app imported; **2 is what fits
  with headroom**."
- `scripts/render_worker_entrypoint.sh:85` — `CONCURRENCY="${CELERY_CONCURRENCY:-2}"`.
- `DEPLOY_RENDER_FREE.md:220` — "`CELERY_CONCURRENCY=2` (already in `render.yaml`)".

Against that, MEMORY.md M-37, STATUS.md's GAP-LV-07 and GAP-OUT-21, migration
`0124_first_touch_race` and four test files all assert 1. **The repository contradicts itself**,
and R4 inherited the number from MEMORY.md without opening `render.yaml` — the exact R-C9 failure
its own framing claims to avoid.

**Consequence if wrong.** Bounded but real. At concurrency 2 the Ceiling-3 figure halves to
~10–35 hours for 10,000 leads, which does not overturn "does not fit the current infrastructure
by one to two orders of magnitude." The live dashboard value cannot be read from here (R-S2), so
neither R4 nor I can settle it. It matters beyond latency: GAP-OUT-21 records that the
first-touch race was closed "by CONFIGURATION" at concurrency 1, so which value is live is a
compliance question, not only a throughput one.

### F7 — MATERIAL. `closed` means something different from what R4 says

**Claim.** §1.1(iv): PredictLeads job openings carry "a status set to `closed` **when the posting
disappears**, with a ~36-hour refresh" (correctly flagged VENDOR CLAIM).

**What I found in the v3 reference** (§1.4 above): `closed` is set "if keyword 'job no longer
available', 'vacancy listing expired', 'position filled', etc. **is found on `JobOpening`
site**." That is a keyword match on a page that **still exists**. A posting that is silently
deleted gets **no** `closed` status — only a `last_seen_at` that stops advancing.

**Consequence if wrong.** A freshness rule written as "treat `status == closed` as the hiring
pain being gone" would miss every quietly-removed posting, which is the majority case for small
employers. The correct staleness test is the **age of `last_seen_at`**, which R4 has in hand and
does not single out.

**Second caveat from the same page.** R4: "Enrich: 1 credit per page, up to 1,000 results per
page — so **all** of one company's job openings cost **one credit**." The documented page
parameter is `limit [optional] integer Default: 100 Maximum: 1000` on one endpoint and
`Default: 30` on another. The one-credit claim therefore holds **only if `limit=1000` is set
explicitly**; at the default a company with 150 openings costs 2–5 credits. R4's $30/1,000 line
is unaffected for the contractor ICP (few openings), but the claim as written is conditional and
labelled MEASURED.

### F8 — MODERATE. R-L3 is stretched past its text, and this repo contradicts the stretched version

**Claim.** §0 and §5.1: "**R-L3 / M-7 / M-42:** LinkedIn automation and scraping are forbidden
outright. **Any provider whose data comes from LinkedIn scraping is excluded, not discounted.**"
On that basis §5.1 excludes Crustdata's `professional_network` endpoints and Coresignal's
907M-profile employee dataset **by name**, and (f) is returned NOT ACHIEVABLE.

**What the rule actually says** (`.claude/rules/30-compliance.md:19`): "R-L3 MUST NOT **add
automated LinkedIn actions, held member sessions or scraping**. LinkedIn is L0 tasks and L3
consent import only." That forbids *this codebase acting on LinkedIn*. It does not, on its face,
forbid purchasing a licensed dataset from a third party.

**And the stretched reading is not this repo's operative standard.** STATUS.md's own GAP-LI-04
records that **Apollo and Hunter "now process LinkedIn-connection data"** — and both are in
production use today, with `docs/features/linkedin-connection-enrichment.md` in the tree.

**Consequence if wrong.** §5's "NOT ACHIEVABLE" partly rests on a rule reading the owner may not
share, presented as the rule itself. Presenting an interpretation as a constraint can write off a
lawfully licensable capability without a decision being taken. R4's **second** reason for the same
verdict — that a licence-register contractor has no professional-network activity for any corpus
to hold, so the field would be empty and a model would fill it (M-104, M-86) — is independent,
much stronger, and needs no rule reading at all. The document would be more robust with the legal
argument demoted to second.

### F9 — MINOR. The tokenizer note was read and not carried

The Claude pricing page R4 cites states that "Claude 4.7 and later models … use a newer tokenizer
… approximately 30% more tokens for the same text." R4's §6.1 asserts a 4,000-in / 400-out budget
per judgement call with no derivation. At +30% the Sonnet (c)+(d) line moves $0.012 → ~$0.0156
and the realistic stack to ~$0.099/lead. No verdict changes; the sensitivity is unstated.

### F10 — MINOR. Source primacy on Clearbit and Indeed

The Clearbit sunset date is right, but R4 sources it from two competitor marketing pages
(`uplead.com`, `frontal.so`) and tells the reader to "confirm against HubSpot", when Clearbit's
own help centre carries an article titled "Clearbit Free Tools Sunset April 30th, 2025".
A primary source existed and was unused. Indeed rests entirely on nine third-party write-ups —
which R4 labels honestly as VENDOR-ADJACENT, so this is a limitation disclosed rather than a
defect. One nuance R4 does not carry: Name-to-Domain remained available to existing **paying**
Clearbit customers; it is the free tier that ended.

---

## 3. What I tried to break and could not

Stated so the owner can judge how hard this was looked at.

- **Every price in the cheapest and realistic stacks, recomputed in Python.** $0.01927/lead;
  $19.27 / $96.35 / $192.70; Haiku batch $0.0006; Sonnet batch $0.012; Places $0.049; realistic
  $0.095376 and $0.375376. All reproduce. The only slip is rounding: the tables print $476.90 /
  $953.80 / $1,876.90 / $3,753.80 where the stated unit prices give $476.88 / $953.76 / $1,876.88
  / $3,753.76 — R4 multiplied the rounded $0.09538 rather than the exact figure. Two to four
  cents; not a finding, but the tables are not literally reproducible from the units.
- **Every latency figure.** 10,000 s = 2.78 h ✓ ("2.8 hours"); 15–40 s × 10,000 = 41.7–111.1 h ✓
  ("42–111 hours"); 10,000 / 240 per min = 41.7 min ✓ ("42 minutes"); 10,000 / 25,000 = 40% ✓;
  7–25 s × 10,000 = 19.4–69.4 h ✓ ("19–69 hours"); 10,000 / 50 per min = 200 min = 3.33 h ✓
  ("3.3 hours", and 50/min is correctly the binding limit over Discover's 5/s = 300/min).
- **The derived rates.** Wappalyzer $450/20,000 = $0.0225/credit ✓; PDL $98/350 = $0.28/credit ✓;
  Firecrawl $99/100,000 = $0.00099/page ✓; Brave $5/1,000 = $0.005 ✓.
- **A dated review, permit or licence corpus as a missed freshness mechanism.** R4's categorical
  answer holds: these date *a different event*. A licence expiry proves the business trades; it
  says nothing about a mobile viewport. I could not break the distinction. (See Opportunities —
  the repo's own 24 sources are a free dated corpus for the *business-level* question, which R4
  does not mention but which its own §1.1(iv) reasoning correctly rules out of the *website*
  question.)
- **A dated GBP signal.** Confirmed closed: the GBP API needs a profile you own or manage, and
  Places does not expose posts. Both verified above.
- **A paid historical-snapshot vendor.** BuiltWith and Wappalyzer are the ones that exist and R4
  found both, correctly stating that neither prints a per-lookup rate.
- **A vendor benchmark presented as neutral.** R4 pre-empts this itself — it names
  `cufinder.io`, `b2bbench.com` and `openbenchmarks.com` as "published by vendors who appear in
  their own rankings" and labels the 71–96% range VENDOR CLAIM throughout. This is the failure
  mode the brief told me to hunt, and R4 had already caught it.

---

## 4. Rubric

| Dimension | Weight | Score | Weighted | Why |
|---|---|---|---|---|
| **Source primacy** | 0.15 | **8** | 1.20 | Nearly everything is from the vendor's own page and re-confirmed exactly. Docked for the $25/$20 Places error on a MEASURED line (F5), Clearbit via competitor blogs when a primary existed (F10), and the PredictLeads reference given up on when plain `curl` retrieves it (§1.4). |
| **Verifiability** | 0.15 | **9** | 1.35 | Every claim carries a URL and a read date; the MEASURED / VENDOR CLAIM / JUDGEMENT scheme is real and applied consistently; 37 of 47 re-checks reproduced verbatim. The document's strongest dimension. |
| **Arithmetic correctness** | 0.20 | **6** | 1.20 | Every unit price, per-lead total and latency figure reproduces to the cent. But the VERDICT (e) row is 2.5× wrong with an underived $15 (F4) and §6.4's attribution is materially wrong and names the wrong cut (F3) — both in the two paragraphs the owner is told to read. |
| **Completeness** | 0.25 | **4** | 1.00 | Two mechanism-level misses. Common Crawl — dated, free, carries `digest`, reachable here while Wayback is not, with a bulk index under no rate limit — falsifies the document's single strongest claim (F1). And the repo's own `lead-website-reader`, built six days ago, already implements most of §2.3 and all of §5.3, cited zero times, alongside two uncited binding rules R-L5 and R-L7 (F2). |
| **Honesty about uncertainty** | 0.10 | **9** | 0.90 | Exemplary and rare. A standing "Prices I could not read" section; "stated as not public rather than guessed" four times; VENDOR CLAIM on its own recommendation's weakest field; and it named the one thing that had to be verified against a live key — which was exactly the right thing to name. Short of 10 only because the Places error shows the labels are not uniformly earned. |
| **Freshness** | 0.05 | **9** | 0.45 | Every page re-fetched today matched today. No stale pricing found except F5. |
| **Decision usefulness** | 0.10 | **8** | 0.80 | Blunt, ranked, actionable; the degraded design maps onto the repo's own M-57 basis pattern and names both the field values and the guard (`check_duration_claim`). Docked for the two arithmetic defects and for not telling the owner that half of what it recommends is already written. |
| **Total** | **1.00** | | **6.90** | |

**6.90 / 10 — FAIL** against the owner's bar of >9.

The failure is not sloppiness. On source discipline, uncertainty labelling and freshness this is
better work than the bar usually sees. It fails because a feasibility document's job is to
enumerate the mechanisms, and it missed one that is free, dated, reachable from this very
environment and does the exact thing the document says only one blocked mechanism can do — and
because it researched from scratch a capability this repository shipped six days earlier.

---

## 5. SWOT on the research

### Strengths
1. **The labelling scheme is real and load-bearing.** MEASURED / VENDOR CLAIM / JUDGEMENT is
   applied consistently enough that I could target the weak claims directly. Most research does
   not let a verifier do that.
2. **It names its own biggest risk, correctly.** "The `closed` status is vendor-blog-sourced only
   and must be verified against a live key" was the right thing to flag, and it was the right
   field. I checked it and the recommendation held.
3. **The legal blockers are read, not recalled.** Adzuna's "sales prospecting or lead generation"
   clause, the 116×23 px attribution, and GBP's 60-day owner/manager prerequisite are all
   verbatim correct. These are the two findings that actually close options, and both are solid.
4. **Four "I could not read this" admissions** where a weaker document would have guessed:
   BuiltWith per-lookup, Crustdata dollars-per-credit, Apollo plan prices, Serper per-credit.
5. **It pre-empted the vendor-benchmark trap** before I could spring it, naming the conflict of
   interest in the name→domain accuracy figures it quotes.
6. **It reasons from this repo's scar tissue** — M-92's cursor lesson applied to a Wayback queue,
   M-86's "a prompt rule is advisory" applied to duration claims, M-57's auditable `basis`
   pattern applied to freshness. The degraded design is better engineering than the thing asked
   for.

### Weaknesses
1. **A single-mechanism claim that is false** (F1). Everything downstream of "only Wayback
   `digest`" — the blocked-host framing, Ceiling 1, bottleneck rank 1 — inherits it.
2. **It did not read its own repository** (F2). An implementation of §2.3 and §5.3 is committed,
   tested and default-off, and is cited zero times; R-L5 and R-L7 bind its design and are not
   mentioned.
3. **The two arithmetic defects sit in the two places an owner reads** — the verdict table and
   "The number that matters" (F3, F4) — while the twenty figures nobody checks are all correct.
4. **A repo fact taken from MEMORY.md rather than the file** (F6), in a document that explicitly
   claims to be scored "against *that* machine".
5. **One MEASURED price that its own cited page contradicts** (F5), which costs the label its
   uniform credibility.
6. **A rule extended past its text and presented as the rule** (F8), on the exact point where
   this repo's own gap register shows the stretched version is not being applied.

### Opportunities — the cheapest check that would most raise confidence
1. **Probe Common Crawl's columnar index for 50 real licence-registry domains across three dated
   crawls and count how many have two or more dated digests.** This costs zero dollars, needs no
   allowlist change, no API key and no vendor contact, and it converts the entire (d) verdict
   from judgement to measurement. R4's population argument — the one thing its verdict actually
   rests on — is currently a JUDGEMENT about "the least archived class of site on the web" with
   no sample behind it. One afternoon with a free dated corpus settles it. This is the single
   highest-value action in this review.
2. **Size the allowlist ask correctly before making it.** `archive.org` is already reachable and
   its availability API answers "is this domain archived, on what dates" today (measured, §1.1);
   only `web.archive.org` is blocked. The ask is for one host, and the capture-existence half of
   the question can be answered before it is granted.
3. **Open `docs/features/lead-website-reader.md` and re-price (b) against it.** The $2/1,000
   rendered-fetch line is probably $0, and the JS-rendering argument for Firecrawl can be tested
   against a build that already exists rather than assumed.
4. **Read `last_seen_at` age, not `status`, as the job-post staleness test** (F7) — a one-line
   design change, from the primary reference, before anything is built on PredictLeads.
5. **Settle `CELERY_CONCURRENCY` from the live Render environment** and fix whichever of
   `render.yaml` or MEMORY.md is wrong. It is one read and it is a compliance fact as well as a
   throughput one.

### Threats — what, if wrong, most damages a decision taken on this
1. **F1.** If the owner accepts "pain freshness cannot be done by any 2026 mechanism" as a
   property of the world, the one reachable dated corpus is never tested and an allowlist is
   requested for the wrong host. The verdict is probably still right — but it would be right by
   luck, and it would be unfalsifiable, which for a claim the owner specifically wants verified
   is the worst property it could have.
2. **F2.** A build plan that re-implements and re-prices a shipped feature, under a vendor rate,
   without the robots and `safe_fetch` constraints that build already discovered — and with R-L5
   missing from a path that feeds stranger-controlled page text to a model.
3. **F4.** The VERDICT table is the artefact that gets copied into a budget. Its (e) row is wrong
   by 2.5× and carries one figure derivable from nothing in the document.
4. **F3.** The cost-control paragraph points at the wrong line item; acting on it saves nothing
   and leaves $133 per 10,000 leads on a one-field price band.
5. **F8.** A compliance verdict resting on a rule reading the repo itself does not apply could
   either over-restrict (an available capability written off without a decision) or, worse, be
   discovered to be an over-reach and discredit the §5 verdict's *real* and much stronger ground.
6. **Shared across all of it:** F5 proves at least one MEASURED label was not earned. The
   appendix has 30 rows; I re-checked 14. A reader cannot assume the other 16 are clean.
