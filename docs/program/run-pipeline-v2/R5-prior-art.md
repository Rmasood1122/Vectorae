# R5 — Prior art and market reality: "Run Pipeline v2"

Agent R5 (RESEARCHER — PRIOR ART AND MARKET REALITY). Compiled 2026-12-13.
Scope: the owner's proposed one-button chain — source 3x target -> job posts -> open every
website and detect a problem -> solved/unsolved -> FRESH vs 3-5y stale -> deep social
enrichment -> rule gate -> AI verifies the gate and adjudicates disagreements -> AI-chosen
send time -> send -> weekly reports -> >=22,500 emails/week health rule -> inbox sweep with
auto-drafted and **auto-sent** replies -> daily audit by 7+ agents.

**Reading rules for this document.** Every claim carries a URL and a date. Each claim is
tagged:
- `[PRIMARY]` — read from the party's own page (vendor site, vendor docs, regulator, paper).
- `[VENDOR CLAIM]` — a `[PRIMARY]` read of a page where the party is marketing itself; the
  number is self-reported and has no disclosed method.
- `[SECONDARY]` — reported by a third party; the original was not read.
- `[NO EVIDENCE FOUND]` — searched, nothing credible located. Not the same as "false".

Sample sizes are stated wherever a benchmark is cited. Where a vendor's own page is silent on
a step of the chain, this document says "the page does not address it" rather than inferring.

---

## 0. Executive orientation: the two facts that reframe the whole chain

Two things happened in the market in 2026 that are upstream of every design question here, and
both are primary-sourced.

**(a) The blocklist operators have formally classified this category of mail as spam, and have
begun bulk-listing it.**

Spamhaus, 19 June 2025 `[PRIMARY]`: "From our perspective, it's simple: it's spam." The same
post lists, as a spam-enabling practice, "Using Large Language Models (LLM) and/or Artificial
Intelligence (AI) to generate personalized content", and states "Spamhaus will assess Cold
Outreach Email sent in bulk and hitting our spamtraps as candidates for listing."
(https://www.spamhaus.org/resource-hub/spam/spamhaus-take-on-cold-emailing-aka-spam/)

Spamhaus, 24 October 2026, "Cold email, one year on" `[PRIMARY]`: "regardless of any
personalization or so-called legitimate interest claims: cold email is spam." The post says
Spamhaus cross-checked "a large dataset ... of known cold-email domains" supplied by Validity
against its own research, "found a considerable overlap among the top contributors", and was
thereby able to "bulk classify a large batch of cold email domains simultaneously". It reports
"Cold email operators have purchased an estimated 1 million disposable domains at an average of
$10 each", and quotes Laura Atkins that cold email "is vulnerable to all the consequences of
spam, including a Spamhaus listing."
(https://www.spamhaus.org/resource-hub/spam/cold-email-one-year-on/)

Note what the Spamhaus page does **not** say: it gives no count of domains actually listed and
no date for the listings. The widely repeated "about one million domains listed from late
August 2026" figure is `[SECONDARY]` only and should not be cited as Spamhaus's.

**(b) Mailbox warming — the mechanism that makes 60-100 mailboxes possible — is now itself a
listable offence.**

Validity press release, 3 September 2026 `[PRIMARY, and VENDOR CLAIM for the count]`: the
Heatwave blocklist "has already listed more than 1 million domains exhibiting the behavioral
patterns of unethical email warming." It describes the listed behaviour as services that
"connect to a customer's email tenant, register lookalike domains, and generate synthetic
messages, opens, clicks, and replies between networks of fake accounts." It states Heatwave "is
used or evaluated by existing global mailbox provider partners, message security partners,
including Comcast, Proofpoint, Spamhaus, and SURBL, and ESPs", and is mirrored into Validity's
DNS reputation zones. Tom Bartel, SVP Data: "When reputation is manufactured instead of earned,
it's just plain cheating, and the whole ecosystem suffers."
(https://www.prnewswire.com/news-releases/validity-launches-heatwave-blocklist-to-combat-unethical-cold-email-practices-and-synthetic-domain-warming-302868287.html)

The release does **not** state a rule that sibling domains are listed before they send;
`[SECONDARY]` sources claim this and it is unverified. It does say that searching a primary
domain at lookup.validity.tools "can surface related domains tied to synthetic warming."

Consequence for the >=22,500/week health rule: see §3.4. The arithmetic puts the owner's target
squarely inside the behaviour Heatwave lists.

---

## 1. Who actually ships this shape, step by step

Method note: every row below was read from the vendor's own site or docs, not from reviews, as
the brief required. Where a vendor's page is silent, that is recorded as silence — several
vendors market heavily and document thinly, and the absence is itself the finding. **No vendor
examined ships the owner's full chain.** The clearest gaps across the whole market are
(i) problem/pain detection with any stated accuracy, (ii) freshness/staleness adjudication, and
(iii) an AI that audits a rule-based gate and adjudicates AI-vs-gate disagreement.

### 1.1 Clay — the enrichment and research layer
`[PRIMARY]` https://university.clay.com/ (read 2026-12-13; docs.clay.com 301-redirects here)

Does: enrichment waterfalls ("enriching companies and people"); **signals** — "monitor your
contacts and target companies and get notified when something changes"; **website scraping** —
"Extract structured data from any website, instantly and code-free"; **Claygent**, listed as
"Claygent: AI Web Scraper"; scoring ("enrich, score, and follow-up with inbound leads"); a
"Sequencer" product with an "Email Sequencer" course and "fully automated, 1:1 outbound
campaigns"; export "to spreadsheets, CRM, Slack, or custom workflows".

Does not, per the page: **inbox or reply handling is not mentioned at all** — Clay's "Inbound"
course is about inbound *lead* automation, not managing replies. The page also does not state
whether sending is native or pushed to an external sequencer. No accuracy figures for Claygent
anywhere. No freshness/staleness logic. No gate-verification concept.

Chain coverage: source, job-post-type signals, website reading, enrichment, scoring. **Not**:
problem detection with a verdict, solved/unsolved, FRESH vs stale, AI-verifies-gate, send-time
choice, reply auto-send, audit agents.

### 1.2 Unify — signal-to-sequence
`[PRIMARY]` https://www.unifygtm.com/ (read 2026-12-13)

Does: signals — "Web search, job changes, funding, hiring, web visits, tech stack", with
"40+ data sources" and "100s of signals" `[VENDOR CLAIM]`; "Multi-vendor email & phone
waterfall" and "Real time email validation"; "AI research at scale" and an Agents product ("One
agent with the whole outbound toolkit at its disposal"); multi-channel sequences with "AI
copywriting"; "Managed email deliverability" covering Google and Outlook mailbox configuration;
a Dialer. Outcome claim: "92% show rate on outbound meetings" `[VENDOR CLAIM]`, no method or
sample given.

Does not, per the page: **reply handling is not mentioned. Auto-reply is not mentioned. A human
approval step is not mentioned.** Visitor identification appears only as the signal type "web
visits", with no method or match rate. Meeting booking is not described as a feature.

Notably, Unify is the closest thing in the market to the owner's "job posts + hiring + funding
-> sequence" leg, and it still documents nothing about problem detection, staleness, or reply
autonomy.

### 1.3 Common Room — the person-resolution/context layer
`[PRIMARY]` https://www.commonroom.io/ (read 2026-12-13)

Does: "every signal across CRM, product, marketing, and engagement"; person-level resolution —
"Our context layer identifies real people"; "AI waterfall enrichment across a 400M+ contact
directory, resolved to a real person, continuously refreshed" `[VENDOR CLAIM]` for the 400M;
AI for "Account research, contact research, message personalization, and live, in-call
guidance"; governance — "Design scoring models, build plays, and govern how AI agents execute";
Engage, where "Emails pre-fill, sequences advance automatically when a prospect goes quiet".

Does not, per the page: **reply handling is not mentioned.** It does not state whether it sends
email itself or routes to a sequencer — it lists an Outreach integration and says it
"consolidates" sales engagement platforms, which settles nothing. Entry pricing around
$2,500/month is `[SECONDARY]` and was not confirmed on the site.

The "govern how AI agents execute" line is the nearest published analogue to the owner's
"manager over agents" idea, and it is a governance/scoring console, not an auditing agent.

### 1.4 Warmly — and the one explicit market position on autonomy
`[PRIMARY]` https://www.warmly.ai/ (read 2026-12-13)

Does: first-party signals (web visitor behaviour, product usage, chat, CRM), second-party (social
activity, new hires, job changes), third-party (keyword research, competitor research, lookalike
tracking); "Warmly's AI de-anonymizes website visitors at the person level"; "ML Intent
Scoring"; an Inbound Agent (AI chat, popups, meeting booking) and a TAM Agent (account scoring,
buying-committee mapping, "Runs coordinated email + ads").

The headline tagline is **"AI-Native • Human-Supervised"**. The page does not define what the
supervision consists of, and does not say whether a human approves messages before they send.

Accuracy: **none given.** The "What Teams See" figures are unfilled `0` placeholders on the live
page. The only numbers are "4.8/5 based on 200+ reviews" and "GDPR Compliant".

Does not, per the page: reply handling is not described.

### 1.5 Koala — and a market signal worth noting
`[PRIMARY]` https://www.getkoala.com/ (read 2026-12-13)

Does: visitor identification — "one pixel install away from discovering the prospects already on
your site"; "Account Fit & Intent Scoring"; "Waterfall enrichment and custom research on every
lead"; shared AI agents configured by RevOps; and native sending — **"Send emails directly from
Koala."** Reply handling is not mentioned. No identification or match rates are stated.

A banner on the live page states Koala has been **acquired by Cursor and will shut down on Sept
30.** That is a primary read of the vendor's own site and is material to any build-vs-buy
argument: one of the better-documented signal products in this category is being wound down.

### 1.6 11x — autonomy claimed, autonomy undocumented
`[PRIMARY]` https://www.11x.ai/ (read 2026-12-13)

The homepage no longer carries a self-description of Alice; product copy centres on the voice
agent Julian. Alice survives as feature names and a login label: "Outbound Prospecting, email
and Social." Feature names present: "Live Web Search and AI Prospecting", "Real-Time Company and
Lead Database", "Website Visitor Tracking", "Deep Research" (no description), "AI
Personalization", "Multi-Channel Sequences", "Sequence Builder", **"Smart Replies" (no
description)**.

Critically: **the page does not say whether Alice auto-sends replies to inbound prospect email,
and does not mention escalation for email at all.** Handoff is described only for voice ("Hand
off to an AE instead" when a buyer asks for discounts). A customer quote says "Since putting
Alice on autopilot", which is not a statement about reply review.

See §4.3 for what happened to 11x commercially.

### 1.7 Artisan — one sentence claims almost the whole chain, documents none of it
`[PRIMARY]` https://www.artisan.co/ (read 2026-12-13)

The entire claim is one sentence: "Ava, the AI BDR, finds and enriches B2B leads, writes and
sends personalized outreach, **handles replies**, and books meetings."

The page **says nothing about a human approval step before sending** and **does not say whether
Ava auto-replies to inbound email without human review.** "Handles replies" is the full extent
of the published contract. Intent signals appear only as part of the stack Artisan says it
consolidates, not as a step Ava performs.

This is the single most important observation in §1 for the owner's design: the vendor whose
marketing most closely matches "it does the whole thing, replies included" publishes no
specification of the riskiest step.

### 1.8 HubSpot Breeze / Agent Hub
`[PRIMARY]` https://www.hubspot.com/products/artificial-intelligence (read 2026-12-13)

"Breeze" is not presented as a single product; the page covers Agent Hub. The prospecting agent
"watches accounts for signals that they're ready to buy and reaches out automatically" and
"Monitor buying signals and launch personalized outreach automatically." A data agent will
"Answer custom questions about any contact or company using the signals already in your CRM."

The only approval language on the page is "Approve automatic CRM updates and follow-up drafts
after every meeting" — which applies to **post-meeting CRM updates and follow-up drafts, not to
prospecting outreach.** So the page implies autonomous first-touch sending while gating the
far less consequential CRM write. Reply handling is not mentioned. Clearbit enrichment is not
mentioned on this page.

### 1.9 Smartlead — the only vendor that documents the auto-send decision properly
`[PRIMARY]` https://helpcenter.smartlead.ai/en/articles/431-what-is-the-ai-reply-agent-and-how-does-it-work
(read 2026-12-13). Treated in full in §4.1.

### 1.10 Apollo, Instantly, Regie, Clearbit
- **Apollo**: its own documented AI reply feature is AI-drafted **follow-up** emails after
  meetings, where the user clicks Send Now
  (https://knowledge.apollo.io/hc/en-us/articles/31085954364813) `[PRIMARY]`. Apollo's docs do
  not cover inbox auto-reply. A comparison claiming "No – you initiate AI manually" for Apollo
  reply drafts is `[SECONDARY]`.
- **Instantly**: its own 2026 benchmark report is used in §3. Its product claims of a
  human-in-the-loop mode plus an "Autopilot" mode that sends when the AI is confident, and a
  5-credit charge per generated reply whether sent or not, come from Instantly's **own blog**,
  which is self-promotional — treat as `[VENDOR CLAIM]`
  (https://instantly.ai/blog/ai-reply-agent-for-sales-teams/).
- **Regie**: `[NO EVIDENCE FOUND]` — no primary page was read in this pass. Do not cite it.
- **Clearbit**: `[NO EVIDENCE FOUND]` as a standalone product. In 2026 it surfaces only as an
  identification/enrichment source inside other vendors' waterfalls (e.g. Unify), and HubSpot's
  AI page does not mention it. Any plan that assumes a standalone Clearbit product is working
  from stale information.

### 1.11 Coverage matrix — the owner's 13 steps against the market

| # | Chain step | Shipped by someone, documented | Who | Gap |
|---|---|---|---|---|
| 1 | Source 3x target | Yes | Clay, Unify, Apollo, Koala | 3x over-sourcing is a config choice, not a product feature anywhere |
| 2 | Job-post signals | Yes | Unify ("job changes, hiring"), Warmly, Clay Signals | — |
| 3 | Open every website, detect a problem | **Partially** — scraping yes, problem *verdict* no | Clay ("extract structured data from any website"), Claygent | **No vendor publishes a problem-detection capability with a stated accuracy.** See §2.4 |
| 4 | Solved vs unsolved | **No** | — | `[NO EVIDENCE FOUND]` in any vendor doc |
| 5 | FRESH vs 3-5y stale | **No** | — | `[NO EVIDENCE FOUND]` as a product feature. See §2.3 |
| 6 | Deep social enrichment with backup | Yes | Common Room (400M directory), Unify, Clay waterfalls | Legally the most exposed step. See §6.1 |
| 7 | Rule-based scoring gate | Yes | Koala, Warmly, Common Room | — |
| 8 | AI verifies the gate; adjudicates AI-vs-gate disagreement | **No** | — | `[NO EVIDENCE FOUND]`. Nearest analogue is Cognition's generator-verifier loop in *code review*, §5.3 |
| 9 | AI-chosen per-lead send time | Yes, and contested | Klaviyo, GetResponse "Perfect Timing" | Evidence is weak and partly negative. See §3.5 |
| 10 | Send | Yes | everyone | — |
| 11 | Weekly owner/manager reports | Yes, trivially | everyone | — |
| 12 | Inbox sweep, auto-draft **and auto-send** replies | Yes, one vendor documents it | Smartlead (opt-in mode) | Everyone serious defaults to preview. See §4 |
| 13 | Daily audit by 7+ agents | **No** | — | `[NO EVIDENCE FOUND]` in any GTM product. Evidence from outside GTM argues against it, §5 |

---

## 2. Accuracy of AI-detected buying signals and "pain detection"

This is the weakest-evidenced area in the entire research brief, and the weakness runs in the
owner's favour nowhere.

### 2.1 There is no peer-reviewed precision/recall figure for B2B buying signals
`[NO EVIDENCE FOUND]`. Extended searching surfaced no peer-reviewed or independently audited
precision/recall measurement for B2B intent or buying signals. Every number in circulation is
vendor-published, vendor-adjacent, or an unverifiable secondary citation.

### 2.2 What the circulating numbers actually are, and why not to lean on them
- **"Median precision 0.51 across 47 deployments"** attributed to The Starr Conspiracy's 2024
  ABM Operations Audit: **this attribution does not survive checking.** The Starr Conspiracy's
  own 2025 benchmarks page was read `[PRIMARY]`
  (https://www.thestarrconspiracy.com/insights/benchmarks/b2b-intent-data-benchmarks-2025,
  header "Published: Jan. 15, 2025", byline area showing July 3, 2026 — the page does not
  explain the discrepancy). It **cites no audit, reports no precision or recall, gives no
  false-positive rate, and presents no original data.** The page itself calls its statistics
  "directional context, not proof." The publisher is a B2B marketing agency with consulting
  calls to action; no research funder is named. **Any plan citing "0.51 median precision" is
  citing a number that is not on the page it is attributed to.** Do not use it.
- **"98.9% of B2B intent signals are false positives" (DemandScience, n=5,903 companies)**:
  `[SECONDARY]` only, via one blog (https://ivristech.com/demandscience-b2b-intent-false-positives/).
  Methodology unverified. It is also wildly inconsistent with the ~81% accuracy figures
  circulating for the same category, which means at least one of them is wrong. Do not cite
  either as fact.
- **"~81% accuracy on surge signals", i.e. one in five flagged accounts not in market**:
  `[SECONDARY]`, multiple blogs, no common primary. Directionally it is the most repeated
  figure in the category and is the only one worth carrying as a planning assumption, clearly
  labelled as unverified.
- **"Third-party topic surges resolve to the correct account 30-65% of the time"**:
  `[SECONDARY]`, no primary located.

The honest summary: **the only methodologically sound advice found in this area is to measure
it yourself.** A practitioner guide (https://www.fokals.com/blog/testing-the-accuracy-of-b2b-intent-data)
makes the point that matters for the owner's gate design: accuracy is a misleading metric when
positives are rare, so precision and recall must be computed against your own qualified
opportunities. Its illustrative back-test — precision 12.0%, recall 36.0%, **accuracy 83.6%** —
shows exactly how an 84%-"accurate" gate can be wrong about 88% of the leads it flags.
That is `[SECONDARY]` and illustrative, not measured, but the statistical point is sound and it
bears directly on step 7 and step 8 of the owner's chain.

### 2.3 Stale-signal and decay rates — the owner's named complaint
This is the owner's specific concern (FRESH vs 3-5 years stale), and it is the single largest
evidence hole found.

`[NO EVIDENCE FOUND]`: **no primary decay study from 6sense, Bombora, or any provider.** No
published half-life measurement. No published false-positive rate attributable to signal age.

What exists is unsourced vendor and blog planning numbers that **disagree with each other**:
Bombora topic surges variously given a "10-14 day active window", a "7-day half-life", and a
"21-day decay window"; 6sense intent spikes "7-10 days"; first-party pricing-page visits given
both a "48-hour active window" and a "seven day" decay in different sources; funding events "up
to 60 days"; technographic "60-180 days". All `[SECONDARY]`. The Starr Conspiracy page `[PRIMARY]`
concedes the position: teams "assume" a "7 to 14 day working window", and it advises readers to
"measure their own decay" — it validates nothing.

Two consequences the owner should absorb:
1. **The owner's premise is directionally correct and better-founded than the market's
   practice.** The market has no measured answer to "is this signal stale?", and largely does
   not ask. Building a freshness adjudicator is genuinely novel — which also means there is no
   prior art to copy and no benchmark to validate against.
2. **A 3-5 year window is two orders of magnitude outside every circulating estimate.** Every
   number above is in days to weeks, with technographics the outlier at up to 180 days. If the
   owner's leads carry signals 3-5 years old, no vendor in the market would treat them as
   signals at all. The design question is not "is it stale?" — on these figures essentially
   all of it is — but "is there any residual value in a signal two orders of magnitude past its
   assumed window?", and **no evidence was found either way.**

### 2.4 "Open every website and detect a problem" — accuracy evidence
`[NO EVIDENCE FOUND]`: no rigorous study of AI agents auditing prospect websites for outbound.

The nearest quantified, non-vendor anchors are general web-agent benchmarks, and they are
themselves unreliable here. A 2026 academic synthesis
(https://arxiv.org/pdf/2607.05775) reports that current scaffolds reach "approximately 85-90%
on filtered, still-viable task subsets" of WebVoyager — note the two qualifiers, *filtered* and
*still-viable*. A field guide notes WebVoyager scores are self-reported against a live web that
changes underneath the benchmark, "so they are not comparable across submissions"
(https://serp.fast/guides/ai-web-agent-benchmarks) `[SECONDARY]`. Sandboxed WebArena is far
lower: OpenAI's CUA reported at 58.1%, a specialised enterprise scaffold at ~61.7%. Aggregator
leaderboard entries of 97%+ and 99.19% could not be verified and should be disregarded.

The gap between ~85-90% on *filtered* live-web tasks and ~58-62% on *sandboxed* tasks is the
relevant number for the owner, because a prospect's website is unfiltered. And none of these
benchmarks measure the thing the chain actually needs, which is not navigation but **judgment**:
"is there a problem here, and has it been solved?" That has no published accuracy figure at all.

### 2.5 Hallucinated specificity is the documented failure mode
No measured rate exists `[NO EVIDENCE FOUND]`, but the qualitative direction is consistent and
matches this repository's own history. A practitioner write-up argues "the more deeply an AI
reaches for something specific to say, the more it confabulates", and warns "One wrong 'loved
your keynote' email burns territory" `[SECONDARY]`, unverified
(https://www.veilstrat.com/blog/outbound-sales-strategy-ai-vendors). A recruiting vendor
estimates unfiltered AI sourcing produces "about 35-45% false positives" — a worked example,
not measured data `[SECONDARY]`.

This is the same failure Vectorae has already shipped and caught: MEMORY.md M-86 records a
step-1 brief that banned claiming prior research and a message **sent** at 15:04:26Z claiming
"I searched that moment for your service area ... and kept the screenshots". M-78/M-85 record
emails claiming attachments the send path cannot carry. The market has no accuracy number for
problem detection; this repository has three known incidents. The internal evidence is stronger
than the external evidence, and it is negative.

---

## 3. Reply rates and outcomes: high-volume AI-personalised vs lower-volume manual

### 3.1 The headline studies, with sample sizes and denominators

| Source | Sample | Period | Denominator | Avg reply rate | Tag |
|---|---|---|---|---|---|
| Belkins | **7,530,489 emails**, 34,393 replies | Jan-Dec 2025 | unique replies / **emails sent**; auto-replies and bounces excluded | **0.45%** | `[PRIMARY]`, vendor's own client data |
| Instantly | "billions of cold email interactions across thousands of active workspaces" (no count) | 1 Jan - 18 Dec 2025 | not clearly stated; reported elsewhere as per-recipient | **3.43%** | `[PRIMARY]` page, `[VENDOR CLAIM]` number |
| Hunter | **31 million emails** | 2025 | per **recipient** ("for every 1000 recipients ... only 45 replied") | **4.5%** | `[PRIMARY]` |
| Lavender | **231,818 emails** as of 4 Feb 2026 | to Feb 2026 | excludes automated replies and bounces; includes negative replies | **3.4%** baseline | `[PRIMARY]` report, `[SECONDARY]` for figures read |

Sources: https://belkins.io/blog/cold-email-response-rates (Updated 2026-06-26);
https://instantly.ai/cold-email-benchmark-report-2026 (Updated January 12, 2026 — its own
structured data says dateModified 2026-01-15, unexplained);
https://hunter.io/state-of-cold-email (no publication date on page; "© 2015-2026");
https://lavender.ai/blog/the-cold-email-benchmark-report.

**All four are self-serving.** Belkins is an outbound agency reporting its own client campaigns.
Instantly and Hunter sell the sending and finding tools. Lavender sells the email-coaching tool
whose "A grade" is the independent variable in its own study. There is no disinterested
benchmark in this market. **No Gong or Outreach benchmark was located** `[NO EVIDENCE FOUND]`.

### 3.2 The 10x spread is a denominator artefact, and Belkins says so
Belkins is explicit `[PRIMARY]`: reply rate is "unique replies ÷ emails sent", which it calls
"a stricter and, frankly, more honest denominator", and it states that **"5% against openers and
0.45% against total sends can describe the same campaign."** It also disabled open tracking for
the whole period because the pixel "was hurting deliverability throughout the industry in 2024",
so it reports no 2025 open rates at all.

Practical consequence: **do not mix these numbers.** At 22,500 emails/week, Belkins' 0.45%
implies ~101 replies/week — including negative ones. Hunter's 4.5% per recipient implies ~1,012.
The gap between those two planning assumptions is the difference between a viable and a
non-viable business, and it is entirely a measurement convention.

### 3.3 Both large studies find volume is NEGATIVELY correlated with reply rate
This is the most important finding in §3 and it is consistent across two independent primary
datasets with disclosed samples.

Hunter (31M emails, 2025) `[PRIMARY]`:
- 21-50 recipients: **6.2%** reply rate
- 500+ recipients: **2.4%**
- average sequence size in 2025: 449 recipients

Belkins (7.53M emails, 2025) `[PRIMARY]`:
- companies 0-10 employees: **0.72%**; 11-50: **0.49%**; 10,000+: **0.22%**
- founders/owners **0.57%**, C-level 0.42%, VPs **0.32%** (lowest)
- Belkins states "Lower send volumes produce higher reply rates" — but note, fairly, that it
  **provides no volume-versus-rate analysis to support that sentence.** Its company-size and
  seniority splits are measured; the volume sentence is an assertion.

Belkins also measured a **decline within 2025**: H1 averaged 0.50%, H2 averaged 0.40%; monthly
peak February 0.54%, low December 0.35%. It treats variations below ±0.05pp as within margin of
error, so the H1-H2 move is outside its own error band. It offers no cause.

Hunter's follow-up data: three messages yield "+106% total replies (6.8% vs 3.3%)"; four or more
is *worse* than three ("last year's analysis peaked at four messages; this year's optimum is
three").

### 3.4 Per-mailbox volume: Hunter's data vs the owner's >=22,500/week rule
Hunter is the only primary source found with per-mailbox volume data `[PRIMARY]`:
- **20-49 emails per day per account: 5.7% reply rate (+27% vs the 4.5% average)**
- 50-99 per day per account: reply rates "at similar levels"
- **"Open rates are highest when sending fewer than 100 emails per account per day."**

The arithmetic against the owner's health rule:

> 22,500 emails/week ÷ 7 = **3,214 emails/day**.
> At Hunter's best-performing band (20-49/day/mailbox): **66-161 mailboxes**.
> At 50/day/mailbox: **~64 mailboxes**. At Hunter's 100/day ceiling: **~32 mailboxes minimum.**

Then read that against §0(b). Standing up and sustaining 32-161 mailboxes requires warming them,
and Validity's Heatwave lists domains for exactly "synthetic messages, opens, clicks, and
replies between networks of fake accounts" `[PRIMARY]`, with Spamhaus, Proofpoint, Comcast and
SURBL among the parties using or evaluating the list. **The owner's volume floor and the 2026
blocklist regime are in direct conflict, and the conflict is arithmetic, not opinion.**

Note also what Instantly's own report does *not* contain `[PRIMARY]`: no platform-average bounce
rate, no reply-by-list-size, **no comparison of AI-written emails to other emails**, and no
dataset figure linking per-mailbox volume to deliverability. Its "+15-20% higher replies" claim
for teams that "send consistently" does not define "consistently" or give a volume baseline, and
its "5-10 emails per day initially" warm-up line is explicitly a recommendation, not a measured
result. Its statement that "AI agents handle roughly 80% of research and sequencing work for
elite teams" carries no performance comparison whatsoever.

### 3.5 Does personalisation pay, and does AI personalisation pay?
Personalisation pays, modestly, and the better-measured the study the smaller the effect:
- Hunter `[PRIMARY]`, 31M emails: no personalisation in the body **3.6%**; two custom attributes
  in the body **5.6%**. Subject-line open rates 35.4% with one custom attribute, 40.2% with two.
  So roughly **+2pp, or ~1.5x**, for two concrete merge-level details.
- Lavender `[PRIMARY]` report, 231,818 emails: an "A grade" moves replies from a 3.4% baseline to
  4.3%, **"a 27% lift"**. Per-segment sample sizes are not published, so the department and
  seniority splits (operations 3.4% -> 5.4%, managers 4.3% -> 6.3%, C-suite 4.8%, VPs 3.4%) rest
  on unknown n. Lavender grades the emails and sells the grader.
- Woodpecker's "advanced personalization up to 18% vs ~9%" is `[SECONDARY]` and roughly 4x
  larger than Hunter's measured effect on a disclosed 31M sample. Treat as unreliable.
- "Personalized emails beat templates by 50-250%", attributed to Salesloft via Lavender, is
  `[SECONDARY]` and unverified.

**On AI personalisation specifically: `[NO EVIDENCE FOUND]`.** Not one of the four primary
benchmark reports isolates AI-written email performance. Belkins explicitly "does not measure or
discuss AI-personalized emails" `[PRIMARY]`. Instantly's report contains no such comparison
`[PRIMARY]`. The central premise of the owner's chain — that AI personalisation at volume
outperforms — **has no supporting benchmark in any of the 2026 reports examined, from vendors
who would publish it if they had it.**

The one directional read in the market is the opposite one: Belkins' own reply rate fell through
2025 while AI-personalised volume rose, and Spamhaus named LLM-generated personalised content as
a spam-enabling practice in 2025 and declared personalisation irrelevant to its classification in
2026.

### 3.6 AI-chosen per-lead send time
Weak and partly contradictory.
- **Klaviyo** is the best-designed evidence found: its Personalized Send Time "holds back a
  control group on each campaign and reports the lift for your own account", with top-performing
  campaigns reporting a **35% click-rate lift** against in-campaign controls `[SECONDARY]` report
  of a `[VENDOR CLAIM]`, 2025 beta. The in-campaign holdout design is genuinely the right method;
  the number is still the vendor's.
- **Counter-evidence**: GetResponse data reported as per-subscriber timing **underperforming**
  fixed local-time sends on opens (39.46% vs 45.07%) `[SECONDARY]`. An attempt to verify this at
  GetResponse's own pages **failed** — its help docs describe "Perfect Timing" (a 0-23 hour
  per-subscriber delay) and claim it "will boost your results", but **no GetResponse comparison
  against fixed-time sends was located** `[NO EVIDENCE FOUND]`
  (https://www.getresponse.com/help/what-is-perfect-timing-and-how-does-it-work.html). So the
  counter-evidence is unconfirmed — but so is the positive claim.
- Scale check: Omnisend's full best-to-worst **day** gap is reported at 1.6 percentage points of
  open rate `[SECONDARY]`. If the between-day spread is ~1.6pp, the recoverable gain from
  optimising *hour* is bounded well below that.
- A material design hazard, from GetResponse's own docs `[PRIMARY]`: Perfect Timing imposes "the
  delivery delay of up to 23 hours". Vectorae has just fixed the equivalent defect — STATUS.md
  records step-1 messages scheduled 71.9 hours out in pursuit of a better engagement window, now
  capped at 6 hours by `send_time_first_touch_max_delay_hours`. **An AI send-time chooser on
  first touch reintroduces exactly the latency GAP-SPEED-01 was opened to remove.**

Verdict for step 9: plausible small gain on later steps, measured only by vendors, unmeasured for
cold first touch, and in direct tension with time-to-first-contact. Lowest value-to-risk ratio of
any step in the chain.

---

## 4. Auto-sent AI replies with no human in the loop

### 4.1 One vendor documents it properly, and its own recommendation is "don't start there"
Smartlead's help centre is the only primary documentation of the auto-send decision found
`[PRIMARY]` (https://helpcenter.smartlead.ai/en/articles/431-what-is-the-ai-reply-agent-and-how-does-it-work,
read 2026-12-13):

- Two modes: "Auto Send Replies or Manual Reply preview. **You must choose one.**"
- "Auto Send Replies **sends without manual review.**"
- "In Manual Reply preview, every draft waits for you."
- Smartlead's own recommendation: **"Start with Manual Reply preview. Nothing goes out until you
  send it"**, and switch to auto-send only "after you have checked enough drafts to trust them."
- Scoping: the agent can run "across all email replies, or only to specific lead categories",
  with "up to 10 categories".
- Documented limitations: replies arriving while Agent Status is off "are not drafted later";
  the agent skips a lead "if the latest message in the thread is your reply".
- The page **does not state a default mode**, and **names no reply types excluded from
  auto-sending** — so on the published contract, auto-send mode will auto-send a reply to a legal
  threat, an unsubscribe-by-reply, or a complaint, with no documented carve-out.

So: the capability the owner wants exists, is documented, is opt-in, and its own vendor tells
customers to earn their way into it rather than start there.

### 4.2 Published accounts of what went wrong
`[NO EVIDENCE FOUND]` for a named, documented incident of an AI *sales* agent auto-sending a
wrong reply to a prospect. This is worth stating plainly: the brief asked for it, extended
searching did not produce it, and its absence is as likely to reflect that such failures are
embarrassing and unreported as that they are rare.

The adjacent evidence:
- **American Airlines, 8-10 December 2026** `[PRIMARY-adjacent, well-covered]`. A reply to a
  broken-first-class-seat complaint went out opening with the drafting instructions instead of a
  greeting, offering 15,000 miles. The airline confirmed the email's authenticity to KTLA and
  said: "The customer e-mail in question was not generated by AI, but by a customer service agent
  who erroneously pasted a template prompt into the response. American is resolving the concern
  with the customer and we regret the human error."
  (https://www.yahoo.com/news/us/articles/american-airlines-faces-backlash-over-200408219.html,
  Dec 10 2026; https://viewfromthewing.com/american-airlines-apologized-for-a-broken-first-class-seat-but-forgot-to-delete-the-ai-instructions/)
  **Read it carefully: the airline's defence is that a human did it.** Template/prompt leakage into
  a customer-facing reply does not require autonomous sending — which means removing the human
  cannot be the fix, and adding autonomous sending removes the only party who could have caught it.
- **Delivery failure, not wrong content**: a small-business account of seven *approved* sales
  replies never going out, the oldest delayed 3.5 days (https://www.lilachbullock.com/ai-sales-inbox-approved-replies-not-sent/,
  Dec 13 2026) `[SECONDARY]`, single anecdote. Relevant to Vectorae: this is M-110's shape, and
  GAP-OUT-19 means an SMTP reply or unsubscribe-by-reply was invisible until very recently.
- **The category's own outbound**: a widely read account of an AI SDR vendor's agent sending its
  author three emails in six days including one on Thanksgiving, with an invented sender persona
  (https://www.saastr.com/an-ai-sdr-vendor-sent-me-3-ai-sdr-emails-in-6-days-here-are-8-things-wrong-with-them/)
  `[SECONDARY]`, personal experience. The invented-persona detail is M-104's defect exactly.

### 4.3 What happened to the most autonomous vendor
`[SECONDARY]`, consistently reported across many outlets; the original TechCrunch article could
not be fetched (the canonical URL
https://techcrunch.com/2025/03/24/a16z-and-benchmark-backed-11x-has-been-claiming-customers-it-doesnt-have
was located via search but the alternate slug returned HTTP 404 on fetch). Treat every figure
below as secondary.

TechCrunch, **24 March 2025**, reported that 11x displayed customer logos for companies that said
they were not customers, including **ZoomInfo** (reportedly a one-month trial, and reportedly
threatened legal action) and **Airtable**. Three current and former workers said most early
customers used contract break clauses to discontinue; one former employee was quoted at
**"We were losing 70-80% of customers that came through the door"**. 11x said its retention rate
was **79%** and that it reports contracted ARR to its board. One estimate put reported ARR at
~$14M against ~$3M of contracts surviving the break-clause window. Bloomberg reported founder
Hasan Sukkar stepped down as CEO in May 2025
(https://www.bloomberg.com/news/articles/2025-05-05/ceo-of-andreessen-horowitz-backed-ai-startup-11x-steps-down).

What this is and is not evidence of: it is **not** evidence that autonomous AI outbound does not
work — it is a disclosure and governance story. It **is** evidence that the most autonomous
positioning in the category was accompanied by the worst-documented product contract (§1.6) and
customers leaving at the first contractual opportunity. For a product whose own STATUS.md
verdict is "in production and NOT production-ready", the relevant lesson is the pairing of
strong autonomy claims with thin published specifications.

### 4.4 Why the serious vendors keep a human step, in their own words
The strongest statements are structural rather than argued:
- **Smartlead** `[PRIMARY]`: manual preview first, auto-send only once drafts are trusted (§4.1).
- **Warmly** `[PRIMARY]`: the top-line positioning is literally **"AI-Native • Human-Supervised"**
  — though the page never defines the supervision, which weakens it as evidence of practice while
  strengthening it as evidence of what the market believes buyers want to hear.
- **Apollo** `[PRIMARY]`: its documented AI reply feature ends in the user clicking **Send Now**.
- **HubSpot** `[PRIMARY]`: gates "automatic CRM updates and follow-up drafts" behind approval
  while describing prospecting outreach as automatic — i.e. even the vendor most comfortable with
  autonomous first touch puts its approval gate somewhere.
- Multiple practitioner guides recommend keeping a human on prospect replies because misclassified
  replies and hallucinated commitments are the main risks `[SECONDARY]`
  (https://tomba.io/blog/ai-email-response).

`[NO EVIDENCE FOUND]`: no vendor was found publishing a *reasoned defence* of removing the human
from reply sending. The position is expressed through defaults and recommendations, not argument.

### 4.5 The compliance point nobody in the market makes, and Vectorae cannot ignore
R-L2 and CAN-SPAM make an unsubscribe-by-reply an opt-out. Smartlead's documented auto-send mode
names no excluded reply types `[PRIMARY]`. An auto-send reply agent that answers "take me off your
list" with a cheerful AI-written counter-offer is not a quality defect, it is a compliance breach —
and per GAP-OUT-19/GAP-OUT-22 in STATUS.md, Vectorae's reply classification for SMTP and Microsoft
365 mailboxes was invisible until branches merged in the last few weeks and, for Microsoft 365, is
still unverified against a live tenant. **Auto-send on top of an unverified reply classifier is
the highest-severity item in the owner's chain**, and it is the one step where the market's own
documentation and this repository's own gap register agree.

---

## 5. "7+ audit agents" and "19 agents at a time"

### 5.1 Anthropic's own guidance — the single best primary source
`[PRIMARY]` https://www.anthropic.com/engineering/multi-agent-research-system, **13 June 2025**.

Cost:
- "agents typically use about 4x more tokens than chat interactions"
- **"multi-agent systems use about 15x more tokens than chats"**

Benefit, with its condition:
- "outperformed single-agent Claude Opus 4 by **90.2%** on our internal research eval" (lead:
  Opus 4; subagents: Sonnet 4)
- "token usage by itself explains **80% of the variance**" on BrowseComp; with tool-call count and
  model choice, 95%
- parallelisation "cut research time by up to **90%** for complex queries" — attributed to parallel
  tool-calling, **not** to the multi-agent architecture as a whole

Where it says NOT to use it:
- "some domains that require all agents to share the same context" are **"not a good fit for
  multi-agent systems today"**
- "multi-agent systems require tasks where **the value of the task is high enough**" to justify
  the cost
- "most coding tasks involve fewer truly parallelizable tasks than research"
- **"LLM agents are not yet great at coordinating and delegating to other agents in real time"**

Production failure modes it reports:
- **"spawning 50 subagents for simple queries"**
- "scouring the web endlessly for nonexistent sources"
- **"distracting each other with excessive updates"**
- "minor changes cascade into large behavioral changes"; "minor system failures can be catastrophic
  for agents"
- "Agents make dynamic decisions and are non-deterministic between runs, **even with identical
  prompts**"
- synchronous execution: "the entire system can be blocked while waiting for a single subagent to
  finish searching"
- early agents "consistently chose SEO-optimized content farms" over authoritative sources

Scaling guidance, verbatim: "Simple fact-finding requires just **1 agent** with 3-10 tool calls";
"direct comparisons might need **2-4 subagents** with 10-15 calls each"; "complex research might
use **more than 10 subagents**". The lead "spins up **3-5 subagents in parallel** rather than
serially."

**The decisive methodological point, stated plainly: the article reports no experiment measuring
quality as a function of subagent count.** The 90.2% figure is the whole system versus a single
agent — it is not evidence that more agents are better. Anthropic added explicit effort-scaling
rules specifically to stop over-spawning. So the brief's question — "did more agents measurably
improve output quality" — has, from the best primary source available, the answer: **not measured,
and the one thing that *was* measured (token spend explaining 80% of variance) is a confound, not
a vindication.** Spending 15x more tokens and scoring higher does not isolate the architecture.

### 5.2 Cognition's position — the strongest published argument against
`[PRIMARY]` https://cognition.com/blog/dont-build-multi-agents, Walden Yan, **2025.06.12**.

- "running multiple agents in collaboration only results in fragile systems" (as of 2025)
- the common split-and-merge pattern: "it is very fragile"
- Two principles, verbatim: **"Share context, and share full agent traces, not just individual
  messages"**; **"Actions carry implicit decisions, and conflicting decisions carry bad results"**
- Worked example: a Flappy Bird clone split across two subagents — one builds the background, one
  the bird — produces mismatched visual styles and movement, and the final agent must reconcile
  them. Giving subagents the original task alone does not fix it, because tool calls shape the
  task's interpretation.
- On Claude Code: subagents "don't run in parallel with the main agent" because parallel subagents
  "might give conflicting responses, resulting in the reliability issues" described.
- Recommended instead: a single-threaded linear agent ("the simplest way to follow the
  principles"), or a single-threaded agent plus a dedicated history-compression model.
- The article contains **no statistics or quantitative results.** It is argument plus a worked
  example, and should be weighted as such.

### 5.3 Cognition's 2026 update — what changed, and what did not
`[PRIMARY]` https://cognition.com/blog/multi-agents-working, Walden Yan, **2026.04.22**.

Works now:
- **"multi-agent systems work best today when writes stay single-threaded and the additional
  agents contribute intelligence rather than actions"**
- generator-verifier code review: "clean context leads to a notable improvement in capabilities
  when using a generator-verifier loop" — and crucially, "we found this technique to work best
  when the coding and review agents **do not share any context beforehand**", because the reviewer
  must reason backward from the diff, and long sessions accumulate "Context Rot"
- "smart-friend works today when both models are strong" (escalating to a stronger model)
- higher-level manager/child delegation: "This is live in Devin today"
- A measured-shaped claim: Devin Review "catches an average of **2 bugs per PR**, of which roughly
  **58% are severe**" `[VENDOR CLAIM]` — no sample size or method given

Still does not work:
- **"Our original observations still hold today for parallel-writer swarms"**; "most of the sexy
  ideas in that space still don't see meaningful adoption"; unstructured swarms are "mostly a
  distraction"
- smart-friend with a weaker primary model "is still an open problem"
- On cost: "the explosion of agent usage has resulted in an explosion of costs", and "frontier
  intelligence will soon be too expensive (and perhaps slow) for most day-to-day tasks." It gives
  no agent count for Cognition's own systems.

**This is the single most directly applicable finding for the owner's step 8.** An AI that
verifies a rule-based gate and adjudicates disagreements *is* a generator-verifier loop, and
Cognition's published finding is that such a loop works **best when the verifier shares no
context with the generator** and sees only the artefact. That is a concrete, free design
constraint: the gate-verifying agent should be handed the lead's evidence and the gate's verdict,
and **not** the scoring agent's reasoning.

### 5.4 Academic evidence on multi-agent failure
`[PRIMARY]` https://arxiv.org/abs/2503.13657 — Cemri, Pan, Yang, Agrawal, Chopra, Tiwari, Keutzer,
Parameswaran, Klein, Ramchandran, Zaharia, Gonzalez, Stoica (13 authors). Submitted **17 Mar 2025**,
last revised **26 Oct 2025**. The MAST taxonomy: **"a comprehensive dataset of 1600+ annotated
traces collected across 7 popular MAS frameworks"**, taxonomy built from 150 traces, covering
coding, math and general-agent tasks. **"This process identifies 14 unique modes, clustered into
3 categories"** — system design issues, inter-agent misalignment, and task verification.
Inter-annotator agreement kappa = 0.88. Its conclusion: "identified failures require more
sophisticated solutions", with "improvement headrooms from better MAS design".

Honest caveat: **the abstract does not state the "86.7% failure rate" widely attributed to it**
`[SECONDARY]` claims notwithstanding — do not cite that figure. What is verified is the sample
(1600+ traces, 7 frameworks) and the structure (14 modes, 3 categories), and that one of the three
categories is **task verification** — precisely the owner's step 8 and step 13.

### 5.5 Cost and runaway-loop evidence
- The most-cited incident is a four-agent LangChain market-research pipeline that looped for
  **264 hours** and spent **~$47,000** in API costs "while producing no useful output", surfaced
  "by a billing dashboard threshold, not by any termination or progress mechanism within the agent
  system itself" (https://github.com/vectara/awesome-agent-failures/blob/main/docs/case-studies/langchain-a2a-47k-infinite-loop.md)
  `[SECONDARY]` — a case-study compilation; the original post-mortem was not located, so this is
  **unverified** and should be cited as illustrative only.
- The "$3.50 per run, 90% success in dev, 55% failure in production" framing is from a blog that
  **states of itself** that "the dollar figures in this post are scenario models based on published
  token pricing, not measured production data" (https://runcycles.io/blog/why-multi-agent-systems-fail-87-percent-cost-of-every-coordination-breakdown)
  `[SECONDARY]`, self-declared as modelled. Do not cite as measurement.
- A claimed Google study finding "every tested multi-agent topology degrades sequential planning
  performance by 39-70%" could not be verified `[NO EVIDENCE FOUND]` for the primary. Do not cite.

**`[NO EVIDENCE FOUND]`: no first-party engineering blog with measured per-run costs for a
7-to-19-agent production system was located.** The brief asked for it; it does not appear to exist
in public.

### 5.6 What the evidence says about 7+ and 19 agents — directly
Against, on primary sources:
1. Anthropic reserves ">10 subagents" for "complex research", and names "spawning 50 subagents for
   simple queries" as a failure it had to engineer against. A **daily audit of a pipeline run is
   not complex open-ended research** — it is a bounded check over known artefacts, which is the
   shape Anthropic assigns "just 1 agent with 3-10 tool calls".
2. Anthropic says multi-agent is "not a good fit" where "all agents share the same context." A
   daily audit of one pipeline run is exactly that case: seven auditors reading the same run.
3. Cognition's parallel-writer finding still stands in 2026; only *intelligence-contributing,
   non-writing* agents are endorsed. Audit agents that only read and report are, fortunately, on
   the right side of this line — **provided none of them writes.** The moment an audit agent fixes
   what it finds, it is a parallel writer.
4. 15x token cost is conditional on "the value of the task" being high enough. A daily audit run
   7 times over is 7x a cost that Anthropic already prices at 15x chat.
5. Non-determinism "even with identical prompts" means a daily audit by N agents produces a
   different finding set every day with no code change — the same class of problem as MEMORY.md
   M-86 (a brief's ban broken by the next render) and M-69 (a test that passes on the day written).
   An audit whose output drifts cannot be used as a regression signal.

For, on primary sources:
6. The **one** endorsed pattern that matches part of the owner's design is the generator-verifier
   loop with **unshared context** (§5.3) — which supports *one* independent verifier over an
   artefact, not seven, and supports step 8 far better than step 13.

---

## 6. Published failure cases: burned domains, blocklistings, regulator action

### 6.1 Regulator action: CNIL v. KASPR — the closest precedent to step 6
`[PRIMARY]` https://www.cnil.fr/en/data-scraping-kaspr-fined-eu240000

- **5 December 2024** (published 19 December 2024): "the CNIL imposed a fine of **240,000 euros**
  on KASPR." Adopted in cooperation with all the CNIL's European counterparts.
- Database: **~160 million contacts.**
- **Article 6 (legal basis)**: collecting contact details of LinkedIn users who had limited
  visibility to 1st- and 2nd-degree connections "exceeded what could reasonably be expected from
  people who register on a professional social network"; choosing that visibility setting did not
  authorise KASPR to collect the data.
- **Article 5(1)(e) (storage limitation)**: 5 years from each update, and because updates recur
  when someone changes jobs, this renewal keeps data "a disproportionately long time."
- **Articles 12 and 14 (transparency)**: KASPR began informing people only in **2022, four years
  after the extension launched**, and an English-language email was not "transparent and
  comprehensible."
- **Article 15 (right of access)**: answering source requests with "publicly accessible sources"
  was insufficient; the company "should provide all available information as to the source", since
  it knew some sources and listed them in its privacy policy.
- The CNIL page does not use the term "legitimate interest"; that framing is `[SECONDARY]`. The
  CNIL also reportedly received "numerous complaints from people who had been 'canvassed' by
  entities that obtained their contact details through the Kaspr extension" `[SECONDARY]`.
- `[SECONDARY]`, unverified: the CNIL reportedly closed the case in March 2026 after Kaspr deleted
  all 160 million contacts and stopped collecting from LinkedIn.

Direct relevance: the owner's **"deep social enrichment with backup"** is the same activity, and
the breaches found were not exotic — they were **legal basis, retention, transparency, and
answering a source request**. Note what maps onto Vectorae's open items: GAP-LI-04 (the privacy
policy still names Unipile and RapidAPI as subprocessors and names neither Apollo nor Hunter),
GAP-LV-17 (`basis: none` leads mailable with no country established), and R-L3 (no LinkedIn
automation). A €240,000 fine landed on a company that did one leg of step 6.

A second enforcement data point, `[SECONDARY]` and thin: a Polish authority fine on **Bisnode** of
"a little more than PLN 943,000" over B2B data, with no detail located. Do not rely on it without
checking the UODO decision.

### 6.2 Blocklisting: the Spamhaus and Validity actions of 2026
Covered in §0. To restate the parts that are failure cases rather than policy:
- Spamhaus `[PRIMARY]`, 24 Oct 2026: it used Validity's dataset to "bulk classify a large batch of
  cold email domains simultaneously." Operators have bought "an estimated 1 million disposable
  domains at an average of $10 each" — roughly $10M spent on domains that exist to be burned. This
  *is* the market's documented failure mode: the business model already assumes domain loss.
- Spamhaus `[PRIMARY]`: aggressive blocking "raises the cost but does not remove the incentive",
  pushing operators "to rotate infrastructure faster" — i.e. the response to blocklisting is more
  domain churn, which is what Heatwave then lists.
- Validity `[PRIMARY]`, 3 Sep 2026: >1M domains listed for warming patterns; Comcast, Proofpoint,
  Spamhaus, SURBL using or evaluating.
- `[SECONDARY]`, unverified and widely repeated: Spamhaus listed "about one million cold email
  domains from late August 2026". **Not stated on Spamhaus's page.** Do not cite as Spamhaus's.
- A useful mechanical point `[SECONDARY]`: domain blocklists check domains in the message **body**
  — links, tracking domains, image hosts, landing pages — so a clean sending domain with a listed
  tracking or branded-link domain still fails. Relevant to Vectorae's GAP-UI-05 branded-link work
  and to open-tracking pixels; note Belkins disabled open tracking entirely because the pixel "was
  hurting deliverability throughout the industry in 2024" `[PRIMARY]`.

### 6.3 Named companies that burned their own sending
`[NO EVIDENCE FOUND]` for a named, dated, outcome-documented case of a specific company burning its
sending domains through automated B2B outbound. Searching produced vendor "recovery playbook"
content, at least one of which **admits in its own text** that it was "reconstructed from
documentation and community threads" and "We did not run a domain reputation recovery campaign"
`[SECONDARY]`. That is not evidence and is not cited here as such.

The nearest honest statement is Spamhaus's own, quoting Laura Atkins `[PRIMARY]`: cold email "is
vulnerable to all the consequences of spam, including a Spamhaus listing." The named entity in
2026 is not a company — it is **the category**, and the listing of ~1M warming domains is the
outcome.

### 6.4 Regulator action specifically over *automated* outbound
`[NO EVIDENCE FOUND]`. No regulator decision was located that turns on the *automation* or *AI
generation* of B2B outbound, as distinct from the data collection behind it. The enforcement
surface in 2026 is **the enrichment, not the sending** — which inverts where most of the owner's
risk attention would naturally go, and makes GAP-LI-04 (subprocessor list) and GAP-OPS-04 (whose
postal address a client's campaign carries) the live legal exposures, not the send rate.

---

## 7. Where this leaves the owner's chain: step-by-step verdicts

| Step | Verdict | Strongest evidence |
|---|---|---|
| 1. Source 3x target | **Proven, trivial** | Every vendor §1 |
| 2. Job-post / hiring signals | **Proven** | Unify §1.2 `[PRIMARY]` |
| 3. Open website, detect problem | **Unproven; accuracy unmeasured anywhere** | §2.4; WebArena 58-62% sandboxed vs 85-90% *filtered* live |
| 4. Solved vs unsolved | **No prior art** | §1.11 `[NO EVIDENCE FOUND]` |
| 5. FRESH vs 3-5y stale | **No prior art, no decay study, and the window is 2 orders of magnitude outside every circulating estimate** | §2.3 |
| 6. Deep social enrichment | **Proven commercially, and the live legal exposure** | CNIL €240k, §6.1 `[PRIMARY]` |
| 7. Rule-based gate | **Proven** | §1.5, §1.3 |
| 8. AI verifies gate, adjudicates disagreement | **No GTM prior art; the ONE pattern the evidence supports** — as a clean-context verifier over the artefact, not a second opinion in the loop | Cognition 2026.04.22 `[PRIMARY]`, §5.3 |
| 9. AI-chosen send time | **Weak, partly negative, and fights time-to-first-contact** | §3.6; GAP-SPEED-01 |
| 10. Send | Proven | — |
| 11. Weekly reports | Proven, trivial | — |
| 12. >=22,500/week health rule | **Actively argued against by two primary datasets and two blocklist operators** | §3.3, §3.4, §0 |
| 13. Auto-sent replies, no human | **Capability exists; its own vendor says don't start there; no carve-out for opt-outs** | Smartlead `[PRIMARY]`, §4.1, §4.5 |
| 14. Daily audit by 7+ agents | **Argued against by the best primary source available** | Anthropic `[PRIMARY]`, §5.1, §5.6 |

### 7.1 The one thing in the chain the evidence makes *better*
Step 8 is the owner's best idea and the market's biggest gap. Nothing in §1 ships an AI that
audits a rule-based gate. Cognition's 2026 generator-verifier finding `[PRIMARY]` says such a loop
works, works best with **unshared context**, and belongs on the **read** side with writes staying
single-threaded. That is a specific, free, externally-validated design: hand the verifier the
lead's evidence and the gate's verdict and nothing else, and let it write no rows.

### 7.2 The three things the evidence makes *worse*
1. **The volume rule.** Two primary datasets (Hunter 31M, Belkins 7.53M) find reply rate falls as
   volume rises. Hunter's own best band is 20-49/day/mailbox and its ceiling for open rates is
   100/day/account — so 22,500/week needs 32-161 mailboxes, and warming that estate is the exact
   behaviour Heatwave lists `[PRIMARY]`. The rule optimises the one variable both datasets say
   costs you replies.
2. **Auto-sent replies.** The only vendor that documents it tells customers to start in preview
   `[PRIMARY]`, names no excluded reply types, and Vectorae's reply classification for its
   first-choice sender (SMTP, M-70) only became real in the last fortnight with the M365 path
   still unverified against a live tenant (GAP-OUT-19, GAP-OUT-22).
3. **The agent count.** Anthropic measured no quality gain from more agents, prices multi-agent at
   15x tokens, names over-spawning as a shipped failure, and says shared-context domains are "not
   a good fit" `[PRIMARY]`.

---

## 8. Evidence gaps — stated, not filled

`[NO EVIDENCE FOUND]` for each of the following. None should be backfilled with inference.
1. Any peer-reviewed or independently audited precision/recall for B2B buying signals (§2.1).
2. Any primary measured decay curve or half-life for an intent signal, from any provider (§2.3).
3. Any accuracy figure for AI "problem detection" or "pain detection" on a prospect website (§2.4).
4. Any benchmark report isolating AI-written cold email performance against human-written — from
   four vendors who would publish it if it favoured them (§3.5).
5. Any named, dated incident of an AI sales agent auto-sending a wrong reply to a prospect (§4.2).
6. Any vendor's reasoned published defence of removing the human from reply sending (§4.4).
7. Any first-party engineering blog with measured per-run cost for a 7-19 agent production system
   (§5.5).
8. Any experiment, anywhere, measuring output quality as a function of subagent count (§5.1).
9. Any named company whose domain burn through automated B2B outbound is documented with an
   outcome (§6.3).
10. Any regulator decision turning on the automation or AI-generation of B2B outbound, as opposed
    to the data collection behind it (§6.4).
11. GetResponse's own comparison of per-subscriber timing against fixed-time sends — the
    counter-evidence in §3.6 is secondary and could not be confirmed.
12. The original TechCrunch 11x article text (§4.3); the canonical URL was identified but not
    fetched, so every 11x figure here is secondary.
13. Regie — no primary page read in this pass (§1.10).

Also flagged, so nobody repeats them: the **"0.51 median precision / n=47 Starr Conspiracy audit"**
figure is **not on the page it is attributed to** (§2.2); the **"MAST 86.7% failure rate"** is not
in the MAST abstract (§5.4); the **"Spamhaus listed ~1M cold email domains in late August 2026"**
figure is **not on Spamhaus's page** (§6.2); the **"Google study: 39-70% planning degradation"**
has no locatable primary (§5.5). Four widely-circulated numbers, none citable.

---

## WHAT THE EVIDENCE SAYS

1. Proven in the market: sourcing, job/hiring/funding signals, waterfall enrichment, rule-based scoring, sending, reports. Every vendor in §1 does some subset; none does the whole chain.
2. Unproven, no prior art, no accuracy figure anywhere: website problem detection, solved-vs-unsolved, FRESH-vs-stale. These three are the owner's genuine differentiators and also his three blind flights.
3. The staleness instinct is right and the market has no answer — but every circulating decay estimate is days-to-weeks. A 3-5 year signal is not stale, it is not a signal, and nothing says otherwise.
4. The evidence actively argues against >=22,500/week. Hunter (31M emails) and Belkins (7.53M) both find reply rate falls as volume rises; Hunter's best band is 20-49/day/mailbox, so the target needs 32-161 mailboxes, and warming that estate is precisely what Validity's Heatwave listed >1M domains for on 3 Sep 2026.
5. Spamhaus closed the argument on 24 Oct 2026: "regardless of any personalization ... cold email is spam", having already named LLM-generated personalisation a spam-enabling practice in 2025. Personalisation is no longer a deliverability defence.
6. No 2026 benchmark — from four vendors who sell the tools — isolates AI-written email performance. The chain's core premise has zero supporting measurement and one negative indicator: Belkins' own reply rate fell 0.50% to 0.40% across 2025.
7. Auto-sent replies: the capability is real and documented by exactly one vendor, Smartlead, whose own instruction is "Start with Manual Reply preview." It names no excluded reply types, so an unsubscribe-by-reply gets auto-answered. That is R-L2, not a quality bug.
8. Every serious vendor keeps the human, by default or by tagline (Warmly: "AI-Native • Human-Supervised"). None publishes a reasoned case for removing it. No named auto-reply disaster was found — absence of evidence, not evidence of safety.
9. The evidence argues against 7+ daily audit agents. Anthropic prices multi-agent at 15x tokens, calls shared-context domains "not a good fit", shipped "spawning 50 subagents for simple queries" as a bug, and measured no quality gain from agent count — the 90.2% figure is system-vs-single, confounded by the 15x spend.
10. The one endorsed pattern is step 8: Cognition (2026-04-22) finds generator-verifier loops work, and work best when the verifier shares no context with the generator and only writes nothing. Build the gate-verifier that way; it is free, external validation of the owner's best idea.
11. Regulator risk sits on the enrichment, not the sending. CNIL fined Kaspr €240,000 (5 Dec 2024) over 160M scraped LinkedIn contacts for legal basis, retention, transparency and source disclosure — the same four duties GAP-LI-04 and GAP-LV-17 leave open here.
12. Bluntly: the owner has one novel, evidence-supported idea (AI verifying the gate), three unproven ones worth measuring, and three — volume floor, auto-sent replies, agent swarm — that the primary evidence says will cost money, deliverability and compliance standing.
