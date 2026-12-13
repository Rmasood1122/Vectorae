# V1 — Independent verification of R2-deliverability-22500.md

Agent: V1 (RESEARCH VERIFIER). Verification date: **2026-12-13**. Target:
`docs/program/run-pipeline-v2/R2-deliverability-22500.md` (552 lines, research date 2026-12-13).

**Method.** I was given R2's sources, not its conclusion. Every primary source was re-fetched
independently — most by raw `curl` plus a local HTML-to-text extractor, so the quoted strings
below are the page bytes and not a summariser's paraphrase of them. All arithmetic was re-run in
Python, not eyeballed. I went looking for an error on the assumption one exists.

**Headline: 94 discrete claims and figures re-checked. 11 failed or returned a material defect.**

**Weighted score: 7.65 / 10 → FAIL** against the owner's >9 bar.

The document is unusually well sourced — far above the normal standard for this kind of research —
and its central conclusions survive my checks. It fails the bar on verifiability: **two quoted
sentences do not appear on the pages they are attributed to**, one of them the only direct quote in
the section carrying the headline conclusion; and the two numbers a founder would actually budget
from are understated by figures printed on pages R2 itself read and cited.

---

## 0. What I could NOT catch it out on — the checks that could have failed and didn't

A verifier that finds nothing must prove it looked. These were re-read byte-for-byte and are
**exactly right**, including dates:

| Claim | Source re-fetched | Result |
|---|---|---|
| Resend AUP bans cold outreach; 4 quotes; "last updated 2026-12-09" | `resend.com/legal/acceptable-use`, HTTP 200 | **Verbatim.** Page reads "Last update: December 9th, 2026". All four quoted strings present exactly, including "For example, some laws allow email to recipients who haven't opted in. This policy does not." |
| TERRL formula, trial cap, 10%/25%/100% at 31/31–60/60 days, dates 2025-02-24 / revised 2026-11-16 | techcommunity TERRL post | **Verbatim**, every element |
| `5.7.703` / `5.7.705` / `5.7.708` / `5.7.750` full NDR text and remediation; `updated_at: 2026-10-03` | learn.microsoft.com NDR page | **Verbatim**, all four |
| Exchange Online 10,000 recipients/day, 30 msg/min, "isn't suited to accommodate bulk-mailing scenarios", "third-party providers that specialize", Azure Communication Services, onmicrosoft 100 external + `550 5.7.236`; `updated_at: 2026-11-23` | Exchange Online limits | **Verbatim**, all seven |
| Google 2,000/day/user, 3,000 external, 2,000 unique external, 500 trial, "Sending limits can change without notice", "limits aren't increased during the free trial period", "$100 USD (or equivalent)", "up to 75 days"; "Last updated 2026-12-10 UTC" | Workspace sending limits | **Verbatim**, all eight |
| Workspace Business Starter $7.00 annual / $8.40 flexible; Standard $14/$16.80; Plus $22/$26.40; "Last updated 2026-12-10 UTC" | Admin Help billing comparison | **Verbatim.** R2's decision to use Admin Help instead of the client-rendered pricing page was correct and the page carries the figures |
| 5,000/day trigger; "below 0.3%"; "below 0.30%"; "below 0.10% and avoid ever reaching 0.30%"; From-alignment; DKIM "1024 bits or longer"; one-click unsubscribe header pair; "Starting February 1, 2024" | Email sender guidelines 81126 | **Verbatim**, all eight |
| "close to 5,000 messages or more to personal Gmail accounts within a 24-hour period"; subdomain roll-up + solarmora worked example; "only when sending email to personal Gmail accounts"; "Senders who meet the above criteria at least once are permanently considered bulk senders"; "Bulk sender status doesn't have an expiration date"; "Beginning June 2024, bulk senders with a user-reported spam rate greater than 0.3% will be ineligible for mitigation"; "below 0.3% for 7 consecutive days" | Bulk sender FAQ 14229414 | **Verbatim**, all seven. The permanence and 7-day claims the task flagged are both correct |
| Postmaster: "with the exception of the Domain and IP Reputation dashboards, which will be retired"; "Stay tuned for more information on timing"; "we're postponing the deprecation of the legacy Postmaster Tools web interface" | 16594218 | **Verbatim.** Also confirmed: the v2 API "will encompass all existing v1 functionality, except Domain and IP reputation" |
| Nine Gmail SMTP codes: `421 4.7.28` ×4 incl. same-Message-ID, `550 5.7.1` ×2 incl. "very low reputation of the sending domain", `550 5.7.28`, `5.7.26`, `5.7.27`, `5.7.30`, `5.7.40`; "Last updated 2026-12-10" | Gmail SMTP errors page | **Verbatim**, every code and every quoted string |
| Spamhaus DBL: "covers any domain indicating signs of spam or malicious activity"; "It ONLY lists domains. No IP addresses are listed in the DBL"; "unknown reputations begin as 'poor' by default"; "We do not discuss the specific criteria we use"; expiry / no-guarantee / "a few minutes" / "up to 24 hours" / "never any charge or fee" | spamhaus.org DBL | **Verbatim**, all nine |
| FTC "$53,088"; postal address; "within 10 business days"; subject-line accuracy; advertisement disclosure; dated August 2023, edited January 2024 | ftc.gov compliance guide | **Verbatim** |
| **91 FR 58446**, published 2026-09-15, no 2026 adjustment, 2025 levels continue, **OMB Memorandum M-26-11 of April 17, 2026** | Fetched via the Federal Register API and govinfo after the HTML redirected to a bot-block | **Verbatim.** The notice reads "the Federal Trade Commission ('FTC')'s civil penalty amounts will remain unchanged during 2026. The FTC will continue to apply the 2025 civil penalty levels" and names M-26-11 and its April 17, 2026 date. This is the hardest citation in the document and R2 got it exactly, down to the FR page number |
| Is `$53,088` *stale*, given the 2024-edited guide and "2025 levels continue"? | 16 CFR 1.98 / Jan 17 2025 final rule | **Not stale.** $53,088 **is** the 2025 level, carried into 2026. R2's two legal citations are internally consistent. This was my best shot at a recalled-number failure and it held |
| Verisign $10.26 → $10.97, "7%", effective November 1, announced 2026-04-23 | domainnamewire.com | **Verbatim** (see F-04 on its source class) |
| Smartlead "25-30 cold emails per mailbox per day", "around 15 a day", "comfortably under about 50 a day", "Messages per day setting is a stop, not a recommendation" | smartlead.ai FAQ | **Verbatim** |
| Smartlead "no more than 500 per sending domain" | smartlead.ai blog | **Verbatim** |
| Maildoso $3.50/$3.00/$2.50 Google; $2.99/$0.99/$0.65 SMTP; $19.99/domain/month | maildoso.ai/pricing | **Verbatim**, all seven figures |
| Microsoft high-volume: "over 5,000 emails per day", SPF/DKIM/DMARC p=none, `550; 5.7.515 Access denied, sending domain [SendingDomain] does not meet the required authentication level`, May 5 2025 junk routing; published 2025-04-02, updated 2025-04-30, Version 4.0 | techcommunity high-volume post | **Verbatim** |
| lemlist 3.43% / top performers >10%, attributed to Instantly's 2026 report | lemlist.com | **Present** (see F-05) |
| howmanycoldemailsperday "50–100/day per mailbox spread across 3–5 domains", "2M study" | the site | **Verbatim**, and the domain is real — not fabricated |
| **All 24 arithmetic steps** re-run in Python | — | **22 reproduce exactly** (see §2) |

I specifically tested for: fabricated URLs (every cited URL I tried resolved; `howmanycoldemailsperday.com`
is a real site), a recalled penalty figure (it was read, not recalled), a vendor number dressed as
consensus (§1b is honestly tagged), and the "experts agree" move (R2 explicitly refuses it:
"There is **no consensus**"). On those four, the document is clean.

---

## 1. FINDINGS

### F-01 — [HIGH] A quoted sentence does not appear on its cited page, in the headline section

**Claim.** §7, the section answering the owner's actual question, offers exactly one direct quote:
"one states directly that 'sending 1,000 cold emails daily from a single domain rapidly triggers
spam filters due to volume concentration' ([outreign](https://outreign.io/blog/cold-email-infrastructure-guide), 2026)".

**What I found.** Fetched `https://outreign.io/blog/cold-email-infrastructure-guide` — HTTP 200,
83 KB, 17,602 characters of rendered text, title *"Cold Email Infrastructure: Multiple Domains and
Inboxes (2026 Guide)"*. Occurrences of **"volume concentration": 0. "rapidly trigger": 0. "single
domain": 0.** The only "1,000" on the page is a planning table: *"a team that wants to send 1,000
cold emails per day needs roughly 25–30 active inboxes across 10–14 domains"*, with *"Effective
volume per domain per day ~60–120"*.

**Consequence.** The quotation marks assert a sentence the page does not contain. The page's real
content supports R2's *direction* (1,000/day needs 10–14 domains, so one domain cannot carry it) and
even supplies a usable per-domain figure R2 did not quote — so this was an unforced error, not a
load-bearing lie. But a reader auditing §7 will not find the sentence, and §7 is where the
document's answer lives. Under the document's own standard ("Generated code is not a fix; 'looks
right' is not evidence") a paraphrase inside quotation marks is a defect.

### F-02 — [HIGH] A second quote is absent, and its page is misdescribed by title

**Claim.** §6a: "Google's own remediation guidance is thin: avoid the behaviours and 'wait for the
sending domain or IP address to recover' ([Postmaster Tools dashboards](https://support.google.com/a/answer/9981691))".

**What I found.** `support.google.com/a/answer/9981691` is titled **"Set up Postmaster Tools"**, not
"Postmaster Tools dashboards". 7,333 characters of rendered text; occurrences of **"recover": 0**.
The quoted phrase is not on the cited page. (It may well appear on Google's *"Why has Gmail blocked
my messages?"* page, which the SMTP-codes page links to repeatedly — but that is not what is cited.)

**Consequence.** The claim "Google's own remediation guidance is thin" is the basis for §6a's
recoverability verdict and §9's asymmetry argument. It is sourced to a page that is about setting up
the tool and says nothing on the subject. The underlying point may be true; as cited it is unproven.

### F-03 — [HIGH] The two headline numbers are understated by figures on pages R2 itself read

This is the finding with the most direct effect on a decision, and it has three independent legs.

**(a) The one measured figure in the field was read and not reported.** The Smartlead FAQ R2 cites
for "25-30" also states, two sentences earlier: *"Smartlead's data (850M emails, Jan-Jun 2026) puts
the platform **median at 14 cold emails per mailbox per day**."* R2 mentions the "850M-email data
window" in its date column but never reports the median. That is the only **measurement**, as
opposed to **recommendation**, anywhere in §1b — N = 850,000,000. At 14/mailbox/day:
3,214 / 14 = **230 mailboxes across 77 domains**, versus R2's conservative 129/43, at
**~$1,682/month** on Workspace annual seats — **above the top of R2's stated $206–$1,124 range**.

**(b) The cost table's cheap end uses per-mailbox volumes the supplier does not permit.**
`maildoso.ai/pricing` states, on every SMTP tier: *"✓ Sending up to 15 emails per day"*, and its FAQ:
*"You can send up to 15 cold emails / 80 warm-up emails per day"*. The Google-mailbox tiers say
*"✓ Sending up to 30 emails per day"*. R2's §3b table prices **129 mailboxes carrying 25/day** at
Maildoso SMTP $2.99 → **$426**, and **65 mailboxes carrying 50/day** → **$206**, the published bottom
of its range and of its VERDICT. At Maildoso's own 15/day cap the conservative estate is
**215 mailboxes = ~$710/month**, and the aggressive $206 scenario is **not purchasable at all**.
R2 does flag the direction in prose — "the bulk SMTP mailboxes are the ones Smartlead's own resale
page caps at 2–20 sends/day, which would push the mailbox count up, not down" — but then carries the
uncorrected $206 into the summary range and the VERDICT. A caveat in the text does not repair a
number in the conclusion.

**(c) The annual price is a 12-month commitment and that is not said.** The same Admin Help page R2
read states the Annual/Fixed-Term plan commits to *"1 year or more of service for licenses purchased
at the start of the contract"*. The $7.00 figure therefore locks 129 seats for a year —
**$10,836 committed** — in an estate whose whole premise (§6e) is that domains and mailboxes get
burned and replaced. The $8.40 flexible rate is the only one compatible with a disposable estate,
so the honest conservative figure is $1,124/month, not $943.

**Consequence.** "Requires 65–180 warmed mailboxes" and "Costs ~$206–$1,124/month" are the two
sentences a founder budgets from. Both are low, and the corrections come from pages already in the
bibliography. Note the direction: every correction **strengthens** R2's conclusion that the target is
unreachable. The document is wrong in its own favour, which is the easiest kind of error to miss.

### F-04 — [MEDIUM] §7's absolute claim is contradicted by a page R2 cited the same day

**Claim.** §7: "The highest per-sending-domain figure published by any source I found is **500 cold
emails per domain per day**." VERDICT: "the highest published single-domain figure is 3,500/week —
6.4x short."

**What I found.** `maildoso.ai/pricing` — cited four times in §3 and read on 2026-12-13 — advertises,
on its pre-warmed-domain tiers: *"1 pre-warmed domain … Register up to 50 mailboxes … **Send up to
750 emails per day**"*, *"5 pre-warmed domains … Send up to 3,750 emails per day"*, *"10 pre-warmed
domains … Send up to 7,500 emails per day"* — a consistent **750 per domain per day = 5,250/week**.
Its FAQ adds *"Up to 99 mailboxes per domain, but we recommend no more than 50"*, against §1b's
"Mailboxes per domain cluster at 2–5".

**In fairness to R2**, and stated plainly because it matters: 750 is a vendor's *advertised plan
capacity*, not a *safety recommendation*, and my own independent search for any source recommending
750–1,000/domain/day found **none** — the recommendation field tops out at 500, exactly as R2 says.
So R2's judgement is right and its sentence is wrong: it says "figure published by any source",
and a 750/day figure was published, on a page it read.

**Consequence.** The VERDICT's "6.4x short" becomes **4.3x short** if the highest published figure is
taken literally. The conclusion survives; the specific multiplier does not. Anyone who checks §7
against the bibliography finds the contradiction in one page.

### F-05 — [MEDIUM] The reply-rate argument takes the high end of a range its own source calls 7.6x wide

**Claim.** §9 point 4: "At a 3.43% platform-average reply rate ([lemlist, citing Instantly's 2026
report]) [VENDOR], 635 messages should have produced ~22 replies."

**What I found.** The arithmetic is right (635 × 3.43% = 21.78). But the lemlist page, in the very
paragraph the 3.43% comes from, reads: *"Instantly's 2026 Cold Email Benchmark Report puts the
average reply rate at 3.43%… **Belkins, measuring the same thing with auto-replies stripped out,
reports 0.45%. Both numbers are real. They just count different things.**"* and in its key
takeaways: *"**Published benchmarks vary by as much as 7.6x depending on methodology.**"*
At 0.45%, 635 messages predict **2.9 replies**, not 22.

**Consequence.** R2's own §1b methodology — show the spread, name the disagreement, refuse the
consensus — is abandoned here, in the section that drives its recommendation. The expected-reply
figure is 3 to 24 depending on whether auto-replies count, and the source says so on the page.
The gap R2 reads as proof of a defect may be substantially an artefact of counting method.
(Related and smaller: the lemlist page carries "August 17, 2026 … Last update: Nov 17, 2026" and R2
cites it with no date — a source cited without a date, which the document's own key implies it
should carry.)

### F-06 — [MEDIUM] **The repo spec is NOT wrong.** R2's "correction" overstates a real but narrower point

The task asked me to settle this, because it touches shipped code. I read both sides.

**Microsoft's page (verbatim, confirmed above).** `5.7.708 Access denied, traffic not accepted from
this IP` — *"This NDR is generated if you send an email message from an IP address that has a low
reputation. The issue is more likely to affect new customers, such as those who have a Microsoft 365
trial subscription."* `5.7.705 Access denied, tenant has exceeded threshold` — *"If your organization
sends too much spam or bulk mail, Exchange Online blocks your outgoing mail and generates this NDR."*
So R2's reading of Microsoft's text is **correct and verbatim**.

**What the repo actually says.** `docs/features/bounce-reputation-classification.md` does not claim
5.7.708 is caused by our volume. It claims 5.7.708 is *"**our sending reputation**, not the
recipient's mailbox"*, and the fix classifies on the RFC 3463 **subject digit `7`** = Security/Policy
= **"never the recipient's fault"**, routing to `record_policy_rejection` so the lead is not dropped
and the bounce-rate pause is not fed. Microsoft's "an IP address that has a low reputation" is a
**sender-side** fault by Microsoft's own words. **The repo's classification is correct under
Microsoft's reading, not in conflict with it.** The shipped behaviour needs no change.

What R2 is actually right about is narrower, and is worth keeping: the **gloss** "poor sender
reputation" in `app/services/sequence_engine.py:810`, `app/workers/outreach_tasks.py:2300` and the
STATUS.md GAP-OUT-25 row invites the inference that *our volume* caused it, when Microsoft points at
a new/trial/unlicensed tenant on a shared outbound IP pool — and the remediation Microsoft gives is
*"request an IP address exception **until you assign Exchange Online licenses**"*. That is a genuinely
useful operational lead on the observed 102 messages: check licensing and tenant age first, not
volume. R2 found something real.

**Consequence of the overstatement.** §6c is headed *"Correction to a widespread belief, including in
this repo's own notes"*, and the register row for GAP-OUT-25 reads `closed-pending-merge` on an
unmerged branch. A reader taking §6c at face value could reopen a fix that is right. R2 does hedge
("**may** be the wrong diagnosis"), which is why this is MEDIUM and not HIGH. **Recommended wording
if this is acted on: amend the code comments and the STATUS.md gloss; do not touch
`is_policy_class_bounce` or `record_policy_rejection`.**

Two smaller defects in the same neighbourhood: (i) R2 calls `5.7.705` "the outbound-volume code", but
the only causes Microsoft names for it are *a compromised on-premises server*, *a compromised admin
account creating connectors*, and *subscription renewal* — not legitimate volume; the code Microsoft
ties explicitly to *"a large volume of email messages"* is `5.7.750`. (ii) §9's metrics table sources
`5.7.515` to the NDR page; `5.7.515` is not on that page, it is on the high-volume-senders blog.

### F-07 — [MEDIUM] Two independent failures to read Microsoft's price, and the flagged "conflict" is resolvable

**R2's disclosure.** microsoft.com returned HTTP 503 on three attempts; prices taken from search
text; Microsoft's pages conflict ($7.00/$8.40 vs $6.00/$7.20 vs $5.40 no-Teams).

**What I found — the disclosure is honest and reproducible.** `curl` with a browser UA to three
Microsoft pricing URLs returned **HTTP 200 with an identical 201,253-byte body** on all three,
titled *"Your request has been blocked. This could be due to several reasons."* An independent
fetcher on different egress returned **HTTP 503**. **Two independent tools, five URLs, zero reads.**
Per the task's instruction I record that as a finding in itself: **Microsoft's seat price cannot
currently be verified at source by any automated means available here. Any M365 line in a cost model
must be marked unverified until a human opens the page in a browser.**

**But the conflict R2 declined to resolve is resolvable, and R2 missed the fact that resolves it.**
My independent search found consistent third-party reporting that **Microsoft raised Business Basic
from $6.00 to $7.00 per user/month on 1 July 2026**, with monthly billing 20% higher ($8.40), and the
no-Teams variant at $5.40 annual / $6.48 monthly. On that reading the $6.00/$7.20 page is not a
contradiction — it is a **stale pre-July-2026 page**, and $7.00/$8.40 is current. R2 presents the two
as an unresolved conflict in Microsoft's own text and never mentions the price increase, which is
both the resolution and a material 2026 cost event (+16.7%) in a document about cost.

**Consequence.** A reader cannot tell which figure to budget. The answer — use $7.00/$8.40, the
other page is old — was obtainable without reading microsoft.com at all.

### F-08 — [LOW/MEDIUM] Primary thresholds that were read and not carried into the recommendations

§9 recommends metrics with thresholds, and sources the hard-bounce threshold ("pause and clean above
2%") to **a vendor blog** — while two primary pages R2 read carry stricter, consequential,
contractual numbers it does not report:

- **Resend AUP, the same page as the cold-outreach quote:** *"Your complaint rate must be lower than
  **0.08%**. Your bounce rate must be lower than **4%**. If complaint or bounce rates go above these
  thresholds, **your account may be shut down without warning**."* That is a harder complaint
  threshold than Google's 0.10% and it is the AUP of **this product's configured gateway**.
- **Google Bulk sender FAQ:** *"Even today, user-reported spam rates **greater than 0.1%** have a
  negative impact on email inbox delivery for bulk senders"*, and the impact *"is graduated"*.
  R2 characterises 0.1% as a "monitoring target" and says "the figure that carries a consequence is
  0.3%". Google states 0.1% already carries a delivery consequence. The smoothing runs toward
  permissiveness.

Also unreported from pages read: Workspace's **10,000 total recipients/day** (the largest hard cap on
the page R2 used to argue hard caps are far above safe caps); and
howmanycoldemailsperday's only quantified dose-response claim, *"Mailboxes pushed above 150 sends
per day record a 43% higher spam rate than mailboxes held under 100"* — the single most on-point
number in the vendor field for a document about volume safety.

### F-09 — [LOW] A source mis-tagged under the document's own taxonomy

§3a tags **domainnamewire.com** `[PRIMARY]`. R2's own key defines PRIMARY as *"the mailbox
provider's, registry's, regulator's or blocklist operator's own page."* Domain Name Wire is a
third-party trade blog reporting Verisign's announcement; it is none of those. Verisign's own notice
is the primary source and was not fetched. The figures are right — I confirmed them verbatim — but
the tag is wrong, and the tag is the mechanism the whole document asks the reader to weight by. The
ICANN transaction fee ($0.20 vs $0.18) is likewise taken from unnamed secondary sources when ICANN
publishes it; R2 flags this honestly but did not check the primary.

### F-10 — [LOW] A heading asserts more than its own body

§6b is headed **"the monitoring tool has been removed"**. The body correctly reports that Google has
*announced* the retirement, gives **no date**, says *"Stay tuned for more information on timing"*, and
that Google is *"postponing the deprecation"* — i.e. **not removed**. A reader skimming headings
takes away a false operational fact about a tool that still works today. The body is honest; the
heading is not. R2's refusal to endorse any of the secondary cutover dates (Sept 2025 / Aug-Sept
2026) was correct and I could not verify any of them against Google either.

### F-11 — [LOW] Arithmetic and freshness residue

- **§3b, 300-mailbox row.** The column is headed "Maildoso Google (**$3.50**)" and the cell reads
  "$900 + ~$93 = **$993**". 300 × $3.50 = **$1,050**, not $900. $900 is 300 × **$3.00** — the correct
  tier for 300 mailboxes, under the wrong header. The number is right and the label is wrong; a
  reader reproducing the row gets $1,143.
- **§3a, "7%".** (10.97 − 10.26) / 10.26 = **6.92%**, not 7%. This is Domain Name Wire's own rounding
  ("the price will increase 7% from $10.26 to $10.97"), so R2 reproduced its source faithfully. No
  fault; recorded because I re-ran it.
- **Freshness, §5b.** Microsoft's entire high-volume-sender regime rests on a post **last updated
  2025-04-30 — 19.5 months stale**. The post says rejection is planned for *"a later, unannounced
  date"*. Whether that date has since arrived is the single question a December-2026 reader needs
  answered and R2 does not ask it. Separately, my read of that post is that it is **sequenced, not
  contradictory** — junk from May 5 2025, rejection later, with the future rejection's `5.7.515`
  wording published in advance — so R2's "genuinely ambiguous in Microsoft's own text" may be
  over-cautious. I hold this one loosely: my fetch of that page was a summariser's read, not raw
  bytes, so I do not assert it.
- **§1b dates.** howmanycoldemailsperday is dated **January 28, 2026** on its own page; R2's table
  says "2026". Several other vendor rows likewise say "2026" where the page carries a full date.

### F-12 — [LOW] Scope widened between body and verdict on the Google 75-day gate

§4 correctly conditions the $100/75-day rule on trial conversion: *"After converting to paid…"*. The
page agrees — the clause sits under *"Limits increase for paid accounts"* and begins *"When you
**convert from a free trial account** to a paid subscription…"*. The VERDICT drops the condition:
"up to 75 days plus $100 cumulative spend **per Google domain**". A domain bought straight onto a
paid plan may never enter that gate. This inflates the stated lead time for the most likely
purchase path.

---

## 2. Arithmetic re-run (Python, `/tmp/claude-0/s/763426076208/scratchpad/arith.py`)

**22 of 24 computations reproduce exactly.** The two defects are in F-11 (the $900/$3.50 header) and
F-03 (inputs that conflict with supplier caps — an input-validity fault, not a computation fault).

| Figure | R2 | Mine | |
|---|---|---|---|
| 22,500 / 7 | 3,214.3 | 3,214.286 | ✓ |
| 22,500 / 5 | 4,500 | 4,500 | ✓ |
| 3,214 / 25 → mailboxes | 129 | 128.56 → ceil 129 | ✓ |
| 129 / 3 → domains | 43 | 43.0 | ✓ |
| 3,214 / 43 per domain | 75 | 74.74 | ✓ |
| 3,214 / 50 → mailboxes | 65 | 64.28 → ceil 65 | ✓ |
| 65 / 5 → domains | 13 | 13.0 | ✓ |
| 3,214 / 13 per domain | 247 | 247.23 | ✓ |
| 5-day rows 180/60/75 and 90/18/250 | — | all exact | ✓ |
| 3,214 / 100 at product caps | 33 | 32.14 → ceil 33 | ✓ |
| $10.97 + $0.20 = $11.17 /12 | $0.93/mo | $0.9308 | ✓ |
| 43 domains wholesale | $40 | $40.03 | ✓ |
| 43 at $15/yr retail | $54 | $53.75 | ✓ |
| 13 wholesale / retail | $12 / $16 | $12.10 / $16.25 | ✓ |
| 129 × $7.00 + $40 | $943 | $942.5 | ✓ |
| 129 × $8.40 + $40 | $1,124 | $1,123.6 | ✓ |
| 129 × $3.50 + $40 | $492 | $491.5 | ✓ |
| 129 × $2.99 + $40 | $426 | $425.7 | ✓ |
| 65 × $7.00 / $8.40 / $3.50 / $2.99 + $12 | $467/$558/$240/$206 | $467/$558/$240/$206 | ✓ |
| 300-mailbox Maildoso-Google cell | $900 + $93 = $993 | **300 × $3.50 = $1,050**; $900 is the $3.00 tier | ✗ **label/figure mismatch** |
| 43 / 13 × $19.99 pre-warmed | $860 / $260 | $859.57 / $259.87 | ✓ |
| **500 × 129^0.7 + 9,500** | **24,510** | **24,510.07** | ✓ |
| **10% of TERRL** | **2,451/day** | **2,451.01** | ✓ **and below 3,214 — the rule and the arithmetic both hold** |
| 500 × 7 = 3,500/wk; 22,500 / 3,500 | 6.4x | 6.4286 | ✓ |
| 22,500 / 875 (at 125/domain/day) | 26x | 25.71 | ✓ |
| **635 × 3.43%** | **~22 replies** | **21.78** | ✓ (see F-05 on the input) |

Two things the TERRL arithmetic invites and R2 did not compute: the **aggressive** 65-licence estate
has TERRL 18,790, so **10% = 1,879/day** — also below target, and 25% = 4,697 is above it, so the
31-day gate binds in both scenarios; and **233 licences** are needed before 10% of TERRL alone clears
3,214/day. Both strengthen §4.

---

## 3. RUBRIC

| Dimension | Weight | Score | Reasoning |
|---|---:|---:|---|
| **SOURCE PRIMACY** | 20% | **8** | Genuinely excellent where it counts: Google, Microsoft, Spamhaus, the FTC and the Federal Register are all the real primary pages and all quoted verbatim, and the `[PRIMARY]`/`[VENDOR]`/`[DERIVED]` key is a real methodological contribution that most research of this kind lacks. Deductions: a trade blog tagged PRIMARY (F-09); ICANN's fee taken second-hand when ICANN publishes it; outreign treated as quotable (F-01); the vendor field is honestly labelled but is still 7 of the document's load-bearing volume figures. |
| **VERIFIABILITY** | 25% | **6** | ~91% of figures resolve to their cited page exactly, which is high. But **two quoted sentences are not on their pages** and one page is misdescribed by title (F-01, F-02), and both sit under load-bearing claims — one of them the only quote in §7. One vendor price is unreadable at source by two independent tools (F-07). The failures cluster where a reader is least likely to check and most likely to rely. |
| **ARITHMETIC CORRECTNESS** | 15% | **9** | 22 of 24 reproduce exactly, including the TERRL exponent and the 10% derivation the task singled out. One label/figure mismatch (F-11). The working is shown throughout, which is what made checking cheap. |
| **HONESTY ABOUT UNCERTAINTY** | 15% | **8** | A real strength and better than most: fetch failures declared up front, "There is **no consensus**", "I am not resolving this", Postmark/SendGrid explicitly not asserted, snowshoe risk left "unquantified", §9 fenced off as "my assessment, not sourced fact". Deductions: the 3.43% cherry-pick with the 0.45% counter-figure on the same page (F-05); 0.1% recast as consequence-free against Google's own text (F-08); a heading asserting "removed" over a body saying "postponed" (F-10); a resolvable conflict left unresolved (F-07); scope widened between body and verdict (F-12). |
| **FRESHNESS** | 10% | **8** | Most primary pages genuinely carry 2026-10 to 2026-12 dates and were re-confirmed at those dates today. Deductions: the Microsoft high-volume regime rests on a 19.5-month-old post whose central open question ("rejection later") is not re-checked; the 1 July 2026 M365 price increase — the resolving fact for its own flagged conflict — is absent; several vendor rows give "2026" where the page carries a full date. |
| **DECISION USEFULNESS** | 15% | **8** | Genuinely changes what gets built, which is the point. The §9 case for a per-mailbox utilisation ceiling over a per-strategy floor is well argued and directly actionable; the TERRL 10%-for-31-days finding is a real, non-obvious, primary-sourced blocker nobody would have guessed; the Resend AUP finding is correct, verbatim and materially affects routing. Deductions: the two numbers a founder budgets from are both understated (F-03); the annual price's 12-month lock is omitted from a disposable-estate model; §6c risks reopening a correct fix (F-06); the recommended thresholds under-use primary numbers already in hand (F-08). |

**Weighted total** = 0.20(8) + 0.25(6) + 0.15(9) + 0.15(8) + 0.10(8) + 0.15(8)
= 1.60 + 1.50 + 1.35 + 1.20 + 0.80 + 1.20 = **7.65 / 10**

### **VERDICT: FAIL** (7.65 ≤ 9)

Against the owner's bar of "100% correct verified from real sources, no fluff, no lie" and >9/10,
this fails on a specific and fixable ground: **two sentences presented as quotations are not on the
pages cited, and the document's two headline numbers are understated by figures printed on pages it
read.** Every one of its substantive conclusions survived my checks — the 22,500/week target is
genuinely unsupported, the health rule is genuinely unsound, Resend's AUP genuinely bans this, and
the TERRL gate is genuinely binding. This is not a document that fabricated a thesis; it is a good
document with a verifiability defect in its citation layer.

**Fixes that would take it over 9, in order of cost:** (1) delete or correct the two absent quotes
and re-cite F-02 to the page that carries the text; (2) add Smartlead's measured 14/mailbox/day
median beside its 25-30 recommendation and restate the mailbox/cost ranges as 65–230 mailboxes and
~$206–$1,682/month, noting the Maildoso 15/day cap makes the $206 end unpurchasable; (3) add the
Resend 0.08%/4% thresholds to the §9 metrics table, replacing a vendor blog with the gateway's own
contract; (4) soften §6c to "the gloss is misleading, the classification is right"; (5) record the
1 July 2026 M365 increase as the resolution of the pricing conflict; (6) re-tag domainnamewire as
secondary. None requires new research.

---

## 4. SWOT — on the research, not the subject

### Strengths
- **The `[PRIMARY]` / `[VENDOR]` / `[DERIVED]` key is the document's best idea** and is mostly applied
  honestly. It is what let me audit 94 claims in a session; an unlabelled document of this length
  would have been unauditable.
- **The hardest citations are the most accurate.** 91 FR 58446, OMB M-26-11, the TERRL exponent and
  the Exchange NDR texts are exactly right to the page number and the date. Nothing was recalled.
- **Arithmetic is shown, not asserted**, and 22 of 24 steps reproduce. The TERRL derivation — the one
  genuinely novel quantitative finding — is exact.
- **It argues against its own convenience.** §1b could have picked 50/mailbox/day and produced a
  cheap, comfortable answer; it leads with 25 and names the 75x spread.
- **It knows the difference between a hard cap and a safe volume** and says so in the first section.
  That single distinction is worth more than any number in the document.
- **§9 is fenced off as judgement** and §1c's opt-in/cold-outbound separation is clean and primary-
  sourced — the exact conflation the task warned about is explicitly avoided.

### Weaknesses
- **Quotation discipline breaks down in the vendor layer.** Primary quotes are byte-exact; two
  vendor/secondary quotes are paraphrases in quotation marks or attributed to the wrong page. The
  care was not applied uniformly, and the failures are where checking is least likely.
- **Pages were read for one number and not mined.** Resend's 0.08%/4%, Smartlead's 14/day median,
  Maildoso's 15/day cap and 750/domain capacity, Google's 10,000/day and "0.1% already hurts" — all
  on pages already fetched, all material, all absent. The bibliography is richer than the document.
- **Range endpoints are stated without saying which end the sources bear.** $206 and 65 mailboxes are
  carried into the VERDICT after a caveat in §3 says they are not purchasable.
- **One conflict declared unresolvable was resolvable** (M365 pricing) and one declared ambiguous may
  be sequenced rather than contradictory (§5b), so "I am not resolving this" does some work it
  hasn't earned — the admirable habit of refusing to over-claim occasionally substitutes for a check.
- **§6c overstates a contradiction with shipped code** that, read carefully, is not one.

### Opportunities — the cheapest checks that would most raise confidence
1. **Re-grep every already-fetched page for the numbers not taken.** Zero new sources, ~20 minutes,
   and it closes F-03, F-04 and F-08 — the three findings that move the headline figures. This is by
   far the highest-yield action available.
2. **Verify every quoted sentence by substring match against the page it names.** Mechanical,
   scriptable, catches F-01 and F-02 and any future instance of the same defect. Given this repo
   already machine-checks `path:line` doc citations (M-33, `scripts/agent/check_doc_citations.py`),
   the same discipline for external URLs is a natural extension.
3. **Open microsoft.com in a human browser once** and write down the Business Basic price with the
   date. Two automated tools cannot read it; a person can in ten seconds, and it ends F-07.
4. **Ask whether Microsoft's rejection date has arrived** — one search against a 19.5-month-old post
   whose own text defers the answer. It is the difference between junking and `550` rejection on
   every non-compliant domain.
5. **Price the estate at Smartlead's measured 14/day as a third scenario**, alongside the 25 and 50
   recommendations. Measurement beside advice, with N=850M stated, is more persuasive than either.

### Threats — what, if wrong, would most damage a decision made on this document
1. **The understated cost and mailbox count (F-03).** A founder provisions 129 mailboxes and a
   ~$500/month budget, discovers at 14–15 sends/mailbox/day that 215–230 are needed, and either
   overspends by ~3x or — far worse — raises per-mailbox volume to make the original estate reach
   the target. That is precisely the irreversible mistake §9 point 2 warns against, reached by
   trusting §2 and §3. **This is the single most consequential finding in this verification.**
2. **§6c reopening a correct fix (F-06).** GAP-OUT-25 is unmerged. If §6c is read as "the repo got
   5.7.708 wrong", someone may unwind `is_policy_class_bounce` and restore the behaviour where 102
   good leads are dropped and fed to an auto-pause they did not earn. The repo is right; only its
   comments are misleading.
3. **The Resend finding being under-acted-on rather than over-acted-on.** This one claim I confirmed
   verbatim and it is the highest-consequence fact in the document: the configured account-mail
   gateway's AUP bans cold outreach outright and pre-empts the "but CAN-SPAM allows it" argument in
   terms. R2 correctly notes prospect mail does not route through Resend today. The threat is a
   future change that consolidates sending onto Resend — the AUP, not the law, is the binding
   constraint, and it carries "shut down without warning".
4. **The 0.1% / 0.3% smoothing (F-08).** If a spam-rate alarm is built at 0.3% because §5a says that
   is "the figure that carries a consequence", the product sits at a rate Google states is already
   degrading delivery for bulk senders, and 0.3% is where *mitigation* is lost — the point past
   recovery, not the point to act. An alarm set at the cliff edge is not an alarm.
5. **Vendor-field dependence on questions no primary source answers.** R2 says this plainly and it
   remains true: 20–50/mailbox/day is the load-bearing number for the whole estate sizing, and it is
   published entirely by companies that sell mailboxes. No amount of verification fixes that; it is
   a structural limit on how good this research can be, and the document is right to say so.

---

## 5. Sources re-fetched independently (2026-12-13)

[Resend AUP](https://resend.com/legal/acceptable-use) ·
[Exchange Online TERRL](https://techcommunity.microsoft.com/blog/exchange/introducing-exchange-online-tenant-outbound-email-limits/4372797) ·
[Exchange Online limits](https://learn.microsoft.com/en-us/office365/servicedescriptions/exchange-online-service-description/exchange-online-limits) ·
[Microsoft NDR 5.7.703/705/708/750](https://learn.microsoft.com/troubleshoot/exchange/email-delivery/ndr/fix-error-codes-550-5-7-703-550-5-7-705-550-5-7-708-550-5-7-750) ·
[Outlook high-volume sender requirements](https://techcommunity.microsoft.com/blog/microsoftdefenderforoffice365blog/strengthening-email-ecosystem-outlook%E2%80%99s-new-requirements-for-high%E2%80%90volume-senders/4399730) ·
[Gmail sending limits](https://knowledge.workspace.google.com/admin/gmail/gmail-sending-limits-in-google-workspace) ·
[Workspace payment plans](https://knowledge.workspace.google.com/admin/billing/compare-flexible-and-annual-fixed-term-payment-plans) ·
[Email sender guidelines](https://support.google.com/mail/answer/81126?hl=en) ·
[Bulk sender FAQ](https://support.google.com/a/answer/14229414) ·
[Postmaster deprecation](https://support.google.com/mail/answer/16594218) ·
[Gmail SMTP error codes](https://knowledge.workspace.google.com/admin/support/troubleshooting/gmail-smtp-errors-and-codes) ·
[Set up Postmaster Tools](https://support.google.com/a/answer/9981691) ·
[Spamhaus DBL](https://www.spamhaus.org/blocklists/domain-blocklist/) ·
[FTC CAN-SPAM guide](https://www.ftc.gov/business-guidance/resources/can-spam-act-compliance-guide-business) ·
[91 FR 58446](https://www.govinfo.gov/content/pkg/FR-2026-09-15/html/2026-18853.htm) (via govinfo and the Federal Register API; the HTML URL redirects to a bot-block) ·
[Domain Name Wire](https://domainnamewire.com/2026/04/23/breaking-verisign-raising-wholesale-com-prices/) ·
[Smartlead FAQ](https://www.smartlead.ai/faq/daily-sending-limits) ·
[Smartlead blog](https://www.smartlead.ai/blog/how-many-cold-emails-per-day) ·
[Maildoso pricing](https://maildoso.ai/pricing) ·
[lemlist benchmarks](https://www.lemlist.com/blog/cold-email-benchmarks) ·
[howmanycoldemailsperday](https://howmanycoldemailsperday.com/blog/cold-email-sending-limits-data/) ·
[OutReign infrastructure guide](https://outreign.io/blog/cold-email-infrastructure-guide) ·
[agentic-demand benchmarks](https://agentic-demand.com/blog/b2b-outbound-benchmarks/) ·
microsoft.com Business Basic and plans-and-pricing (**blocked / 503 — not read**).

Repo files read for F-06: `docs/features/bounce-reputation-classification.md`,
`app/services/sequence_engine.py:810`, `app/workers/outreach_tasks.py:2300`,
`tests/test_microsoft365_inbox.py:86`, `STATUS.md` GAP-OUT-25 / GAP-OUT-22.
