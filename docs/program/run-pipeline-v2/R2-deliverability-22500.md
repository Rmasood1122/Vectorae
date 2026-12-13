# R2 — Deliverability research: what 22,500 cold emails per week actually costs and requires

Agent: R2 (RESEARCHER — DELIVERABILITY). Research date: **2026-12-13**. All figures below were
read from the cited pages on 2026-12-13 unless the page carries its own later date stamp.

**Target under examination.** The owner proposes that a strategy is "healthy" only at
**>= 22,500 emails per week**. Arithmetic: 22,500 / 7 = **3,214.3 emails/day** on a 7-day
schedule; 22,500 / 5 = **4,500 emails/day** if sends are confined to business days. The product
sends cold B2B email to US HVAC/plumbing/electrical contractors from custom SMTP, Microsoft 365
and Gmail mailboxes, with a per-mailbox daily cap of 100 in `app/config.py`
(`gmail_daily_cap=100`, `microsoft365_daily_cap=100`).

## 0. Source-quality key

Every claim below is tagged so the reader can weight it:

- **[PRIMARY]** — the mailbox provider's, registry's, regulator's or blocklist operator's own page.
- **[VENDOR]** — a blog or help page published by a company that sells cold-email tooling,
  mailboxes, warm-up or deliverability services. **This is marketing with a commercial interest in
  the answer.** Vendor numbers are used here only for the questions no primary source answers
  (safe cold volume, warm-up length, per-domain ratios), because no mailbox provider publishes a
  "safe cold-email volume" at all.
- **[DERIVED]** — my arithmetic on top of cited inputs. Shown with the working.

Two fetch failures to disclose: `microsoft.com` pricing pages returned **HTTP 503** to the fetcher
on 2026-12-13 (three attempts, three different URLs), so Microsoft 365 seat prices below are
sourced from Microsoft's own pages **as surfaced in search result text, not direct read**, and are
flagged as such. `workspace.google.com/pricing.html` renders its prices client-side and returned
blank price fields; Google's own Admin Help billing page was used instead and did carry the numbers.

---

## 1. Safe cold volume per mailbox and per domain, 2026

### 1a. What the mailbox providers actually publish (hard limits, not safety limits) [PRIMARY]

No mailbox provider publishes a "safe cold-email volume". They publish **hard caps**, which are
orders of magnitude above any safe cold figure. This distinction is the single most important fact
in this document.

| Provider | Published hard limit | Source | Page date |
|---|---|---|---|
| Google Workspace | "**2,000**" messages per day per user; "**3,000**" external recipients per day; "**2,000**" unique recipients per day external; **trial accounts 500/day** | [Gmail sending limits in Google Workspace](https://knowledge.workspace.google.com/admin/gmail/gmail-sending-limits-in-google-workspace) | "Last updated 2026-12-10 UTC" |
| Exchange Online (all Business/Enterprise SKUs) | Recipient rate limit "**10,000 recipients per day**"; message rate limit "**30 messages per minute**" | [Exchange Online limits](https://learn.microsoft.com/en-us/office365/servicedescriptions/exchange-online-service-description/exchange-online-limits) | `updated_at: 2026-11-23` |
| Exchange Online tenant ceiling (TERRL) | "**500 \* (Number of Non-trial Email Licenses^0.7) + 9500**" external recipients per day, 24-hour sliding window; **trial tenants 500/day** | [Introducing Exchange Online Tenant Outbound Email Limits](https://techcommunity.microsoft.com/blog/exchange/introducing-exchange-online-tenant-outbound-email-limits/4372797) | Published 2025-02-24, last revised 2026-11-16 |

Google states its own limits are not a floor you can rely on: "Sending limits can change without
notice" ([same page](https://knowledge.workspace.google.com/admin/gmail/gmail-sending-limits-in-google-workspace),
2026-12-10). Microsoft states Exchange Online is the wrong tool for this shape of work:
"Exchange Online customers who need to send legitimate bulk commercial email (for example,
customer newsletters) should use third-party providers that specialize in these services", and
"Exchange Online isn't suited to accommodate bulk-mailing scenarios"
([Exchange Online limits](https://learn.microsoft.com/en-us/office365/servicedescriptions/exchange-online-service-description/exchange-online-limits), 2026-11-23).

### 1b. What the cold-email industry says is safe [VENDOR — no primary source exists]

There is **no consensus**. The published range across the field is roughly 2 to 150 per mailbox
per day, a 75x spread, and every source is a vendor.

| Source | Stated safe cold volume per mailbox/day | Type | Date |
|---|---|---|---|
| [Smartlead FAQ, "Daily sending limits per mailbox"](https://www.smartlead.ai/faq/daily-sending-limits) | "**25-30 cold emails per mailbox per day once warmed**"; start new mailboxes "about 15 a day"; keep cold + warm-up combined "comfortably under about 50 a day"; "Smartlead's Messages per day setting is **a stop, not a recommendation**" and advises against raising any mailbox "toward 100 a day" | [VENDOR] — Smartlead sells the sending platform | No page date; cites a Jan–Jun 2026 850M-email data window |
| [Smartlead Help Center, SmartSenders FAQ](https://helpcenter.smartlead.ai/en/articles/256-smartsenders-faqs-and-troubleshooting-everything-you-need-to-know) | Per sub-provider: Outlook/InfraInbox "**2-3 emails per mailbox per day for optimum deliverability**"; Mailreef SMTP "20 cold emails and 20 warming emails per day"; Google/InboxAutomate "15-25 emails/day"; Zapmail/Hyperinboxes "stay below 50 emails/day (combined warmup + campaigns)", exceeding 20/day "may harm deliverability" | [VENDOR] — resells those mailboxes | Published 2024-10-28, last modified **2026-12-12** |
| [Smartlead blog, "How Many Cold Emails Per Day Per Domain"](https://www.smartlead.ai/blog/how-many-cold-emails-per-day) | Up to 50/mailbox; "no more than **500 per sending domain**" | [VENDOR] | 2026 |
| [Salespipe, "Cold Email Sending Limits"](https://salespipe.co/blog/cold-email-sending-limits-safe-caps-and-scaling) | "20 to 50 true cold emails per day" for a warmed mailbox on a configured domain | [VENDOR] | 2026 |
| [Coldops](https://coldops.io/blog/how-many-cold-emails-per-day) | 20–30/mailbox/day as the 2026 safe limit; aged high-engagement mailboxes up to 50 | [VENDOR] | 2026 |
| [howmanycoldemailsperday.com](https://howmanycoldemailsperday.com/blog/cold-email-sending-limits-data/) | 50–100/day per mailbox spread across 3–5 domains ("2M study" — sample and method not independently verifiable) | [VENDOR] | 2026 |
| [Automated Client Acquisition](https://www.automatedclientacquisition.com/blog/how-many-cold-emails-per-day) | 30–50/day for first 30 days, then "100 to 150 emails a day once fully warmed" — the field's high outlier | [VENDOR] | 2026 |

**Per-sending-domain, published figures** [VENDOR]: 60–150/domain/day
([ozigi](https://ozigi.app/blog/how-many-cold-emails-per-day-without-spam)), 100–150/domain/day
([salespipe](https://salespipe.co/blog/how-many-domains-for-cold-email)), 100–250/day for a warmed
domain with 3–5 inboxes ([buzzlead](https://buzzlead.io/blogs/blogs-how-many-domains-for-cold-email)),
and a high outlier of 500/domain/day ([Smartlead blog](https://www.smartlead.ai/blog/how-many-cold-emails-per-day)).
Mailboxes per domain cluster at **2–5** across the same sources; Smartlead's own resale page lists
suppliers ranging from "Up to 5 mailboxes per domain" (Zapmail) to "50 inboxes per domain"
(InfraInbox), so even the ratio is not agreed.

### 1c. Where marketing/opt-in volume differs from cold outbound

This is the cleanest part of the picture and it is primary-sourced.

- **Opt-in marketing volume is explicitly contemplated and permitted at scale.** Google's
  requirements for senders above 5,000/day are *compliance* requirements (authentication,
  unsubscribe, spam rate), not volume prohibitions
  ([Email sender guidelines](https://support.google.com/mail/answer/81126?hl=en)). Microsoft points
  bulk senders at Azure Communication Services for "bulk or high-volume emailing"
  ([Exchange Online limits](https://learn.microsoft.com/en-us/office365/servicedescriptions/exchange-online-service-description/exchange-online-limits), 2026-11-23).
- **Cold outbound is contractually prohibited by the transactional ESPs**, at any volume.
  Resend's Acceptable Use Policy, **last updated 2026-12-09**, states: "You are prohibited from
  sending unsolicited messages of any kind, **including cold outreach**", "purchased lists, or
  scraped contact data", "All mail must be sent to recipients who have **explicitly opted in**",
  "Sending to unsolicited recipients is not permitted on Resend", and decisively: "some laws allow
  email to recipients who haven't opted in. **This policy does not.**"
  ([Resend Acceptable Use Policy](https://resend.com/legal/acceptable-use)) [PRIMARY].
  *Relevance to this product:* Resend is the configured account-mail gateway
  (`render.yaml`, `app/config.py`). Routing prospect-facing cold mail through it would breach that
  AUP as written; routing it through per-mailbox SMTP/Gmail/Graph, as the product does, does not.
- Equivalent prohibitions for Postmark and SendGrid/Twilio were reported by secondary sources only
  and **I could not verify them against the providers' own live terms**
  (Postmark's cold-email support article returned HTTP 404 on 2026-12-13). I am not asserting them.

**Consensus statement, honestly stated:** the only figure with any weight of agreement is
**20–50 cold emails per warmed mailbox per day**, and it rests entirely on vendor publication.
Mailbox providers publish nothing on the subject. Within the vendor field, the Outlook figure
(2–3/day) and the "fully warmed" figure (150/day) differ by **50x**, and both come from companies
selling mailboxes.

---

## 2. Mailboxes and domains needed for 3,214/day [DERIVED]

Working shown. Two scenarios, both on the 7-day basis (3,214/day). The 5-day basis (4,500/day)
is given in brackets.

**Conservative end** — 25 cold/mailbox/day (Smartlead's own stated recommendation,
[FAQ](https://www.smartlead.ai/faq/daily-sending-limits)); 3 mailboxes/domain; 125/domain/day
ceiling (midpoint of the 100–150 vendor range):

- Mailboxes: 3,214 / 25 = 128.6 → **129 mailboxes** [180 at 4,500/day]
- Domains by mailbox ratio: 129 / 3 = **43 domains** [60]
- Cross-check against the per-domain volume ceiling: 3,214 / 43 = **75/domain/day** — inside the
  100–150 ceiling, so the **mailbox ratio is the binding constraint**, not the domain ceiling.

**Aggressive end** — 50 cold/mailbox/day (the top of the defensible range, and Smartlead's
hard product stop); 5 mailboxes/domain; 500/domain/day ceiling (the field's high outlier):

- Mailboxes: 3,214 / 50 = 64.3 → **65 mailboxes** [90]
- Domains: 65 / 5 = **13 domains** [18]
- Cross-check: 3,214 / 13 = **247/domain/day** — under the 500 outlier, but **above** the
  100–250 range that most other vendor sources give. The aggressive scenario is only internally
  consistent if you accept the single highest per-domain figure published anywhere.

**Against the product's own configuration:** at `gmail_daily_cap=100` /
`microsoft365_daily_cap=100`, 3,214/day needs only **33 mailboxes** — but 100/mailbox/day sits at
or above the highest figure any source recommends and is 4x Smartlead's explicit advice. Those caps
are hard stops, not safe volumes, exactly as Smartlead says of its own setting.

**Summary table** [DERIVED]

| Basis | Per mailbox/day | Mailboxes | Domains | Per domain/day |
|---|---|---|---|---|
| Conservative, 7-day | 25 | 129 | 43 | 75 |
| Conservative, 5-day | 25 | 180 | 60 | 75 |
| Aggressive, 7-day | 50 | 65 | 13 | 247 |
| Aggressive, 5-day | 50 | 90 | 18 | 250 |
| Product's current caps, 7-day | 100 | 33 | — | — |

---

## 3. Cost of the estate per month

### 3a. Domains [PRIMARY]

Verisign raised the **.com wholesale price 7%, from $10.26 to $10.97 per year, effective
November 1, 2026**, announced 2026-04-23
([Domain Name Wire, 2026-04-23](https://domainnamewire.com/2026/04/23/breaking-verisign-raising-wholesale-com-prices/)).
The ICANN transaction fee is **$0.20/year** per secondary sources (one source says $0.18; the
difference is $0.02 and immaterial), giving a registrar cost of **$11.17/domain/year = $0.93/month**
at wholesale. Cloudflare Registrar "does not mark up domain prices at all" and charges "at or below
what registries and ICANN charge us" ([Cloudflare Registrar](https://www.cloudflare.com/products/registrar/)) —
but that page carries **no date and no price list**, so treat $0.93/mo as the wholesale floor, not
a quoted retail price. Maildoso's published retail is **$15/year/domain** = $1.25/month
([Maildoso pricing](https://maildoso.ai/pricing)) [VENDOR].

- Conservative (43 domains): **$40/mo** wholesale, **$54/mo** at Maildoso retail.
- Aggressive (13 domains): **$12/mo** wholesale, **$16/mo** retail.

### 3b. Mailbox licensing

| Option | Published price | Source | Date |
|---|---|---|---|
| Google Workspace Business Starter, **annual commitment** | **$7.00 USD** per user/month | [Google Admin Help, Compare Flexible and Annual/Fixed-Term plans](https://knowledge.workspace.google.com/admin/billing/compare-flexible-and-annual-fixed-term-payment-plans) [PRIMARY] | "Last updated 2026-12-10 UTC" |
| Google Workspace Business Starter, **Flexible (month-to-month)** | **$8.40 USD** per user/month | same [PRIMARY] | 2026-12-10 |
| Google Workspace Business Standard / Plus | $14 / $22 annual; $16.80 / $26.40 flexible | same [PRIMARY] | 2026-12-10 |
| Microsoft 365 Business Basic | **$7.00/user/mo annual, $8.40/user/mo monthly** on one Microsoft page; **$6.00 annual / $7.20 monthly** on another; **$5.40/mo** for the no-Teams variant | [Microsoft 365 plans and pricing](https://www.microsoft.com/en-us/microsoft-365/business/microsoft-365-plans-and-pricing) and [Business Basic](https://www.microsoft.com/en-us/microsoft-365/business/microsoft-365-business-basic) — **both returned HTTP 503 to direct fetch on 2026-12-13; figures are from Microsoft's own pages as surfaced in search text, not a direct read** | read 2026-12-13 |
| Maildoso — Google Workspace mailboxes | **$3.50**/mailbox/mo at 30; **$3.00** at 300; **$2.50** at 1,000 | [Maildoso pricing](https://maildoso.ai/pricing) [VENDOR] | read 2026-12-13 |
| Maildoso — SMTP mailboxes (domains **not** included) | **$2.99**/mailbox/mo at 30 ($89.70); **$0.99** at 300 ($297); **$0.65** at 1,000 ($650) | same [VENDOR] | 2026-12-13 |
| Maildoso — pre-warmed domains | **$19.99/domain/month** | same [VENDOR] | 2026-12-13 |
| Hypertide — Google inboxes | **$3.30**/inbox/month, no minimum | reported by [instalent roundup](https://instalent.io/blog/cold-email-infrastructure-providers) [VENDOR, second-hand — not verified against Hypertide's own page] | 2026 |

**Monthly estate cost** [DERIVED] (mailbox licensing + domains at wholesale; excludes the sending
platform, warm-up, lead data, verification and the API/worker hosting the product already pays for):

| Scenario | Google Workspace direct (annual $7) | Google Workspace direct (flexible $8.40) | Maildoso Google ($3.50) | Maildoso SMTP (30-tier $2.99) | Maildoso SMTP (300-tier $0.99) |
|---|---|---|---|---|---|
| Conservative — 129 mailboxes + 43 domains | $903 + $40 = **$943** | $1,084 + $40 = **$1,124** | $452 + $40 = **$492** | $386 + $40 = **$426** | n/a at 129 |
| Aggressive — 65 mailboxes + 13 domains | $455 + $12 = **$467** | $546 + $12 = **$558** | $228 + $12 = **$240** | $194 + $12 = **$206** | n/a at 65 |
| 300-mailbox estate (headroom for the 5-day basis) | $2,100 + ~$93 = **$2,193** | $2,520 + $93 = **$2,613** | $900 + $93 = **$993** | n/a | $297 + $93 = **$390** |

Pre-warmed domains at Maildoso's $19.99/month each would add **$860/mo** (43 domains) or
**$260/mo** (13) on top — the single largest discretionary line.

**Range: roughly $206 to $1,124 per month for the mailbox/domain estate alone**, depending entirely
on whether you buy real Google Workspace seats or bulk cold-email SMTP mailboxes. Those are not
equivalent products: the bulk SMTP mailboxes are the ones Smartlead's own resale page caps at
2–20 sends/day (§1b), which would push the mailbox count up, not down.

---

## 4. Warm-up period before a new domain/mailbox can carry volume

No primary source from Google or Microsoft states a warm-up schedule. The vendor field gives
**2 to 8 weeks**, and the sources disagree.

| Source | Stated warm-up to full volume | Type |
|---|---|---|
| [Pipefire](https://pipefire.ai/cold-email/warmup) | ~14 days warm-up, then ~14 days building cold volume; "about 4 weeks from a brand-new domain to full sending volume" | [VENDOR] |
| [Coldops](https://coldops.io/blog/how-to-warm-up-email-domain) | "3–4 weeks before real campaign volume, and 6–8 weeks to full capacity" | [VENDOR] |
| [Zeliq](https://www.zeliq.com/blog/email-warmup) | "2026 standard duration of 6 weeks for a completely new sending domain" | [VENDOR] |
| [LeadHaste](https://leadhaste.com/blog/email-warmup-how-long-does-it-take) | "six to eight weeks before full campaign volume" | [VENDOR] |
| [Holly Mack](https://hollymack.com/cold-email-infrastructure/) | "5-6 weeks total for a brand-new domain: 2-4 weeks of waiting after purchase before warmup starts, then a 2-4 week warmup ramp" | [VENDOR] |
| [Salesforge](https://www.salesforge.ai/blog/email-warm-up) | minimum 14 days on a brand-new domain or mailbox, no campaigns during that time | [VENDOR] |

**There are two hard, primary-sourced ramps that are not optional and are more binding than any
vendor schedule:**

1. **Exchange Online new-tenant throttle** [PRIMARY]: a newly created tenant gets a reduced share
   of its calculated TERRL — **10% under 31 days old, 25% at 31–60 days, 100% only after 60 days**
   ([Introducing Exchange Online Tenant Outbound Email Limits](https://techcommunity.microsoft.com/blog/exchange/introducing-exchange-online-tenant-outbound-email-limits/4372797),
   published 2025-02-24, revised 2026-11-16). A 129-license tenant's TERRL is
   500 × 129^0.7 + 9,500 = **24,510 external recipients/day** [DERIVED] — comfortably above
   3,214/day. But at 10% that is **2,451/day for the first 31 days — below the 3,214/day target**.
   Trial tenants are capped at **500 external recipients/day regardless of license count**. Mail
   from the default `onmicrosoft.com` domain is capped at **100 external recipients per
   organization per 24 hours**, with NDR `550 5.7.236` ([Exchange Online limits](https://learn.microsoft.com/en-us/office365/servicedescriptions/exchange-online-service-description/exchange-online-limits), 2026-11-23).
2. **Google Workspace new-domain throttle** [PRIMARY]: trial accounts are held at **500
   messages/day and 500 unique external recipients/day**, and those "aren't increased during the
   free trial period". After converting to paid, limits rise only once the domain "has cumulatively
   paid at least $100 USD (or equivalent)", and that increase "can take **up to 75 days** after
   meeting that threshold"
   ([Gmail sending limits](https://knowledge.workspace.google.com/admin/gmail/gmail-sending-limits-in-google-workspace), 2026-12-10).

**Planning figure:** **4 weeks minimum, 6–8 weeks conservative** per the vendor field, with a hard
floor of **~31 days on Microsoft 365** and **up to 75 days + $100 spend per Google domain** before
the provider's own caps lift. For a 43-domain / 129-mailbox estate built from scratch, nothing in
the sources supports reaching 3,214/day in under about **6 weeks**, and the Google Workspace
$100-cumulative-spend condition applied per domain is a real cost-and-time gate nobody's warm-up
blog mentions.

---

## 5. Google and Microsoft bulk-sender requirements as they stand now

### 5a. Google [PRIMARY]

[Email sender guidelines — Gmail Help](https://support.google.com/mail/answer/81126?hl=en)
(no "last updated" stamp; requirements "Starting February 1, 2024"; footer "©2026 Google"):

- **Volume trigger:** applies to "email senders who send more than **5,000 messages per day** to
  Gmail accounts".
- **Spam rate — all senders:** "Keep spam rates reported in Postmaster Tools **below 0.3%**."
- **Spam rate — 5,000+/day senders:** "Keep spam rates reported in Postmaster Tools **below 0.30%**."
- **Spam rate — monitoring guidance:** "Keep spam rates reported in Postmaster Tools **below 0.10%**
  and avoid ever reaching a spam rate of **0.30%** or higher."
- **Authentication:** "All senders: SPF or DKIM"; "**Bulk senders: SPF, DKIM, and DMARC**."
- **Alignment:** "For direct email, the domain in the sender's From: header must be aligned with
  either the SPF domain or the DKIM domain"; "The authenticating domain must be the same domain that
  appears in the message From: header."
- **DKIM key:** "Sending to personal Gmail accounts requires a DKIM key of **1024 bits or longer**."
- **One-click unsubscribe:** "Marketing messages and subscribed messages must support one-click
  unsubscribe", and must "include a clearly visible unsubscribe link in the message body", via
  `List-Unsubscribe-Post: List-Unsubscribe=One-Click` and a `List-Unsubscribe` URL.

[Bulk sender FAQ](https://support.google.com/a/answer/14229414) (no date stamp; most recent dated
change referenced is "November 2025 enforcement ramp-up"):

- "A bulk sender is any email sender that sends **close to 5,000 messages or more to personal Gmail
  accounts within a 24-hour period**."
- "Messages sent from the **same primary domain** count toward the 5,000 limit" — subdomains roll up
  to the parent (worked example: 2,500 from `solarmora.com` + 2,500 from `promotions.solarmora.com`
  = 5,000 from one primary domain).
- "Sender requirements and Google enforcement apply **only when sending email to personal Gmail
  accounts**."
- **Status is permanent:** "Senders who meet the above criteria **at least once are permanently
  considered bulk senders**"; "Bulk sender status doesn't have an expiration date"; "Changes in
  email sending practices will not affect permanent bulk sender status once it's assigned."
- **Loss of mitigation:** "Beginning June 2024, bulk senders with a user-reported spam rate greater
  than **0.3%** will be **ineligible for mitigation**", and become eligible again only "when their
  spam rates remain below 0.3% for **7 consecutive days**". Separately: "Starting in February 2024,
  we won't provide mitigation for email delivery issues to senders that don't meet the guidelines."

**Note on the 0.1% / 0.3% disagreement:** Google's own page uses both numbers for different
purposes — **0.3% is the stated requirement, 0.1% is the stated monitoring target**. Secondary
sources that present "0.1%" as the rule, or "0.3%" as the only number, are each half right. The
figure that carries a consequence is 0.3% (loss of mitigation).

**Does 3,214/day trigger Google's bulk rules?** Not necessarily, and this is a trap. The threshold
counts messages **to personal Gmail accounts, per primary domain**. Split across 43 domains,
3,214/day is ~75/domain/day — nowhere near 5,000. So the estate's *structure* keeps the sender
formally below the bulk threshold. That does not make it safe: every enforcement mechanism in §6
applies to all senders regardless of volume.

### 5b. Microsoft [PRIMARY]

[Strengthening Email Ecosystem: Outlook's New Requirements for High-Volume Senders](https://techcommunity.microsoft.com/blog/microsoftdefenderforoffice365blog/strengthening-email-ecosystem-outlook%E2%80%99s-new-requirements-for-high%E2%80%90volume-senders/4399730)
(published 2025-04-02, last updated 2025-04-30, Version 4.0):

- **Volume trigger:** "domains sending over **5,000 emails per day**".
- **SPF:** "Must Pass for the sending domain." **DKIM:** "Must Pass to validate email integrity and
  authenticity." **DMARC:** minimum "p=none", aligned with SPF or DKIM, both preferred.
- **Alignment:** the "From" domain must match the domain used by SPF and/or DKIM, including
  subdomains.
- **Unsubscribe:** "Provide an easy, clearly visible way for recipients to opt out of further
  messages."
- **Enforcement from May 5, 2025:** "Outlook will begin routing messages from high volume
  non-compliant domains to the **Junk folder**." Rejection is planned for a later, unannounced date:
  "non-compliant messages will be rejected to further protect users", with the rejection text
  "550; 5.7.515 Access denied, sending domain [SendingDomain] does not meet the required
  authentication level."
- **The post is internally inconsistent** about whether May 5 brought junking or rejection — the
  April 29 update says reject-with-550, the same update then says junk-with-rejection-later. The
  vendor field is split the same way (dmarcian says reject; Zoho's help page says junk). **I am not
  resolving this; it is genuinely ambiguous in Microsoft's own text.**

---

## 6. What actually happens at 3,214/day from an under-provisioned estate

Named failure modes, each with the primary source, and whether recovery is possible.

### 6a. Gmail rate limiting and rejection — [PRIMARY], recoverable but slow

[Gmail SMTP error codes](https://knowledge.workspace.google.com/admin/support/troubleshooting/gmail-smtp-errors-and-codes),
**last updated 2026-12-10**, lists the exact responses an over-volume cold sender gets:

- `421 4.7.28` — "Gmail has detected an **unusual rate of email**. To protect our users from spam,
  email has been **temporarily rate limited**."
- `421 4.7.28` — "Gmail has detected an unusual amount of **unsolicited email** originating from
  your IP address."
- `421 4.7.28` — "Gmail has detected an unusual rate of unsolicited email originating from your
  **DKIM domain**." (This is the one that matters for a shared-IP SMTP estate: the block attaches to
  **your signing domain**, not the provider's IP.)
- `421 4.7.28` — "Gmail has detected this sender exceeded the quota for sending messages that have
  the **same Message-ID**." (Directly relevant to a templated sender.)
- `550 5.7.1` — "This message is **likely unsolicited email**. To reduce the amount of spam sent to
  Gmail, this message has been blocked."
- `550 5.7.1` — "This message is likely suspicious due to the **very low reputation of the sending
  domain**." (and an identical variant for the sending IP)
- `550 5.7.28` — "There is an unusual rate of unsolicited email originating from your IP address."
- `550 5.7.26` / `550 5.7.30` / `550 5.7.27` / `550 5.7.40` — blocked for failing DKIM, SPF, or
  having no DMARC record.

**Recoverability:** the `4.xx` codes are temporary by definition and clear when volume drops. The
`550 5.7.1 ... very low reputation of the sending domain` class is reputational and does not clear
by retrying. Google's own remediation guidance is thin: avoid the behaviours and "wait for the
sending domain or IP address to recover"
([Postmaster Tools dashboards](https://support.google.com/a/answer/9981691)).

### 6b. Google Postmaster reputation tiers — **the monitoring tool has been removed** [PRIMARY]

This is a material 2026 change the question's premise assumes away. Google is **retiring the Domain
Reputation and IP Reputation dashboards**: the legacy interface is replaced by v2 "with the
exception of the **Domain and IP Reputation dashboards, which will be retired**", and "The current
Reputation dashboard is being replaced with a new, more intuitive version"
([Deprecation of the old Postmaster Tools interface](https://support.google.com/mail/answer/16594218), read 2026-12-13).
Google gives **no date** — the page says only "Stay tuned for more information on timing" and that
"we're postponing the deprecation of the legacy Postmaster Tools web interface". Secondary sources
disagree wildly on the actual cutover (September 2025 per
[Warmy](https://www.warmy.io/blog/google-postmaster-tools-retiring/), August/September **2026** per
[Coldops](https://coldops.io/blog/google-postmaster-domain-reputation-retired) and
[Twilio](https://www.twilio.com/en-us/blog/insights/gmail-postmaster-tools-changes)); **I could not
verify any of those dates against Google**.

Consequence: planning a 22,500/week estate on "we'll watch Postmaster reputation" is planning on an
instrument Google has announced it is removing. The surviving primary signals are **spam rate**,
**authentication pass rates** and **compliance status** — which is also what
[Mailgun](https://www.mailgun.com/blog/deliverability/gmail-reputation-data-is-dead-now-what/)
[VENDOR] recommends falling back to.

The old High/Medium/Low/Bad definitions are no longer on Google's live pages; the definitions in
circulation ("Bad: a history of sending an enormously high volume of spam. Mail coming from this
entity will almost always be rejected at SMTP or marked as spam") are **v1-era text quoted by
secondary sources** and should not be cited as current Google policy.

### 6c. Microsoft 5.7.708-class policy rejections — [PRIMARY], recovery requires Microsoft Support

[Fix NDR error codes 550 5.7.703, 550 5.7.705, 550 5.7.708, and 550 5.7.750](https://learn.microsoft.com/troubleshoot/exchange/email-delivery/ndr/fix-error-codes-550-5-7-703-550-5-7-705-550-5-7-708-550-5-7-750),
`updated_at: 2026-10-03`:

- **`550 5.7.705 Access denied, tenant has exceeded threshold.`** — "If your organization sends
  **too much spam or bulk mail**, Exchange Online blocks your outgoing mail and generates this NDR."
  Recovery: "**After you address the underlying cause of the issue, contact Microsoft Support to have
  the block removed.**" **This, not 5.7.708, is the outbound-volume code.**
- **`550 5.7.708 Access denied, traffic not accepted from this IP.`** — "This NDR is generated if you
  send an email message from an **IP address that has a low reputation**. The issue is more likely to
  affect new customers, such as those who have a Microsoft 365 trial subscription." Recovery: for a
  trial subscription, "contact Microsoft Support to request an IP address exception until you assign
  Exchange Online licenses."
- **`550 5.7.750 Client blocked from sending from unregistered domain`** — "typically generated if a
  **large volume** of email messages are sent from a domain that isn't an accepted domain."
  Recovery: add and validate the domain; then "contact Microsoft Support to have the block removed."

**Correction to a widespread belief, including in this repo's own notes.** The product classifies
`5.7.708` as a sender-reputation policy rejection (GAP-OUT-25, `docs/features/bounce-reputation-classification.md`),
and RFC 3463 class `X.7.y` is indeed Security/Policy. Microsoft's own page says `5.7.708` is
**low IP reputation, most commonly on a new or trial tenant** — i.e. a *provisioning* problem — and
that the **outbound-spam/volume** code is `5.7.705`. Treating the product's observed 102 × `5.7.708`
as "poor sender reputation caused by our volume" may be the wrong diagnosis; per Microsoft it points
at the tenant/IP being new, unlicensed or suspected compromised. **Recoverability for all three is
the same and it is not self-service: a human at Microsoft Support must lift the block.**

### 6d. Domain blocklisting — [PRIMARY], recoverable mechanically, not reputationally

[Spamhaus Domain Blocklist (DBL)](https://www.spamhaus.org/blocklists/domain-blocklist/) (no date
stamp): "The Domain Blocklist covers any domain indicating signs of spam or malicious activity";
"It **ONLY lists domains**. No IP addresses are listed in the DBL"; "unknown reputations begin as
'**poor**' by default"; "We do not discuss the specific criteria we use." Removal: "Listings will
expire without intervention after the domain stops matching the criteria that caused the listing";
a removal request through Spamhaus's form "does not guarantee removal", but once approved "the
request will be processed immediately", "should only take a few minutes", with downstream systems
lagging "up to 24 hours"; "There is never any charge or fee associated with removing any Spamhaus
listing"; a removed domain may be relisted.

So **delisting is fast and free; reputation recovery is neither.** Vendor estimates for restoring
domain reputation after a listing run from "2–4 weeks of careful sending"
([ken.so](https://ken.so/blog/spamhaus-blocklist-removal)) to "6-12 weeks"
([Tomba](https://tomba.io/blog/domain-blacklisted-recovery)) to "3 to 6 months" from Bad/Low to
stable High ([Suped](https://www.suped.com/knowledge/email-deliverability/sender-reputation/how-to-resolve-a-low-gmail-domain-reputation)) —
all [VENDOR], all unverifiable, and spanning an order of magnitude.

### 6e. The structural failure mode nobody's blog names

A 43-domain, 129-mailbox estate sending 3,214/day **is the textbook definition of snowshoe
sending** — volume spread thinly across many domains and mailboxes specifically to stay under
per-identity thresholds. Spamhaus's CSS list exists for exactly this pattern (snowshoe-style
sending; reported by [emailmarketing.net](https://emailmarketing.net/learn/reference/spamhaus-listings-deep-dive)
[VENDOR], as Spamhaus does not publish criteria). The estate that makes 22,500/week survivable at
the per-mailbox level is the same estate that makes it recognisable at the network level. **I found
no source, primary or vendor, that resolves this tension.** It should be treated as an unquantified
risk, not a solved problem.

---

## 7. Is there any credible source for 22,500 cold emails/week from a single domain?

**No. Explicitly, no.**

The highest per-sending-domain figure published by any source I found is **500 cold emails per
domain per day** ([Smartlead blog](https://www.smartlead.ai/blog/how-many-cold-emails-per-day),
2026) — and that is the field's outlier; the modal figure is 100–150/domain/day. 500/day = **3,500
per week**, which is **6.4x short** of 22,500. At the modal 125/domain/day the shortfall is **26x**.

Neither Google nor Microsoft publishes a safe single-domain cold volume at all, so there is no
primary source to appeal to in either direction. Every vendor source that addresses the question
says the opposite of the premise: one states directly that "sending 1,000 cold emails daily from a
single domain rapidly triggers spam filters due to volume concentration"
([outreign](https://outreign.io/blog/cold-email-infrastructure-guide), 2026) [VENDOR]. Google's own
counting rule reinforces the structural point: subdomains roll up to the primary domain, so a single
domain cannot be split to evade the bulk threshold
([Bulk sender FAQ](https://support.google.com/a/answer/14229414)).

**Statement for the record: no credible source — primary or vendor — supports 22,500 cold emails per
week from a single sending domain. The claim is unsupported by every source consulted.**

---

## 8. Legal exposure at this volume

- **CAN-SPAM applies and does not require opt-in.** Cold B2B email to US recipients is lawful if
  compliant. "Each separate email in violation of the CAN-SPAM Act is subject to penalties of up to
  **$53,088**" ([FTC, CAN-SPAM Act: A Compliance Guide for Business](https://www.ftc.gov/business-guidance/resources/can-spam-act-compliance-guide-business),
  dated August 2023, edited January 2024 for inflation-adjusted maxima) [PRIMARY]. The FTC announced
  on **2026-09-15** that there is **no 2026 inflation adjustment** and 2025 amounts continue
  ([91 FR 58446, Civil Penalty Inflation Adjustments](https://www.federalregister.gov/documents/2026/09/15/2026-18853/civil-penalty-inflation-adjustments)),
  per OMB Memorandum M-26-11 of 2026-04-17 [PRIMARY].
- **The per-email structure is what makes volume the multiplier.** The requirements are:
  accurate header information; "The subject line must accurately reflect the content of the
  message"; clear disclosure that the message is an advertisement; "Your message must include your
  **valid physical postal address**"; a clear opt-out; and "You must honor a recipient's opt-out
  request within **10 business days**" (FTC, same page). A single systematic defect — a wrong
  postal address, an unhonoured opt-out, a misleading subject line — is a **per-email** violation.
  At 22,500/week, one month of a systematic defect is 90,000 emails of theoretical exposure.
  *Repo link, flagged as context not research:* `STATUS.md` records **GAP-OPS-01** (the production
  CAN-SPAM postal address is still unknown) and **GAP-OPS-04** (one deployment-wide address for
  every account and client, legal review open). Those are exactly the per-email-multiplied defect
  class, and they are open at a target 7x the current send rate.
- **ESP AUP exposure is contractual, not statutory, and is stricter than the law.** Resend's AUP
  (updated 2026-12-09) bans cold outreach outright and says so in terms that anticipate this
  argument: "some laws allow email to recipients who haven't opted in. This policy does not."
  [PRIMARY].
- **Out of scope here, flagged for R-series completeness:** GDPR/CASL/PDPA do not attach to US-only
  contractor sends, but the product's geography basis can be `none`
  (`MEMORY.md` M-57, GAP-LV-17), so the "US-only" premise is not guaranteed by the code.

---

## 9. Judgement — separated from the facts above

**This section is my assessment, not sourced fact.**

**A volume floor is the wrong health metric for cold outbound, and inverting it into an alarm makes
it actively dangerous.** Four reasons:

1. **It alarms on the safe state and stays silent on the dangerous one.** A strategy sending 800/week
   with a 0.05% spam rate and 6% reply rate is in excellent health and would alarm. A strategy
   sending 23,000/week at a 0.4% spam rate — past the line where Google withdraws mitigation
   entirely ([Bulk sender FAQ](https://support.google.com/a/answer/14229414)) — would read healthy.
   The metric is **uncorrelated with every failure mode in §6**, and anti-correlated with several,
   because volume is what causes them.
2. **It creates pressure in the one direction that is irreversible.** Every §6 failure is
   asymmetric: rate limiting clears in hours, but a `550 5.7.1 ... very low reputation of the sending
   domain`, a `5.7.705` tenant block or a DBL listing costs weeks-to-months of reputation rebuild,
   or a Microsoft Support ticket a machine cannot file. An alarm that fires for sending too little
   pushes an autonomous system toward exactly the one class of mistake it cannot undo. Worse, Google
   bulk-sender status "doesn't have an expiration date" once assigned, so crossing a threshold under
   alarm pressure is permanent.
3. **The number is not reachable from the current estate, so the alarm would be permanently on.**
   At the product's own `*_daily_cap=100` the ceiling is 100 × (mailbox count) per day. §2 shows
   22,500/week needs 65–180 safely-configured mailboxes across 13–60 domains and a 4–8 week ramp
   (31-day hard floor on Microsoft, up to 75 days plus $100 cumulative spend per Google domain).
   An always-firing alarm is not a health signal; it trains its reader to ignore the alarm channel.
   This repo has that failure already documented — GAP-GATE-01, a false gate failure that "trains
   people to ignore the gate".
4. **The thing the target is a proxy for is directly measurable.** If the goal is pipeline, measure
   pipeline. `STATUS.md` records **0 attributed outcomes and 0 meetings booked, ever**, across 562
   leads and 635 messages (GAP-SPEED-01, measured 2026-12-12). At a 3.43% platform-average reply
   rate ([lemlist, citing Instantly's 2026 report](https://www.lemlist.com/blog/cold-email-benchmarks))
   [VENDOR], 635 messages should have produced ~22 replies. Nothing about that gap is a volume
   problem, and multiplying 635 by 35 would multiply the defect, not fix it.

**What I would measure instead**, in this priority order, each with its sourced threshold:

| Metric | Threshold | Source | Why it is a health metric |
|---|---|---|---|
| **Spam-complaint rate** | alarm at 0.10%, hard stop at 0.30% | [Google sender guidelines](https://support.google.com/mail/answer/81126?hl=en) [PRIMARY] | The only number with a stated, consequential provider threshold |
| **Authentication pass rate (SPF/DKIM/DMARC alignment)** | 100% | [Google sender guidelines](https://support.google.com/mail/answer/81126?hl=en), [Microsoft high-volume requirements](https://techcommunity.microsoft.com/blog/microsoftdefenderforoffice365blog/strengthening-email-ecosystem-outlook%E2%80%99s-new-requirements-for-high%E2%80%90volume-senders/4399730) [PRIMARY] | Binary, pre-send checkable, and a 100%→0% drop is the earliest warning available |
| **Hard-bounce rate** | pause and clean above 2% | [agentic-demand benchmarks](https://agentic-demand.com/blog/b2b-outbound-benchmarks/) [VENDOR] | Leading indicator of list rot, which causes spam-trap hits, which causes §6d |
| **Policy-rejection count by code** (`5.7.705`, `5.7.708`, `5.7.750`, `5.7.515`, `4.7.28`) | any non-zero is an incident | [Microsoft NDR codes](https://learn.microsoft.com/troubleshoot/exchange/email-delivery/ndr/fix-error-codes-550-5-7-703-550-5-7-705-550-5-7-708-550-5-7-750) (2026-10-03), [Gmail SMTP codes](https://knowledge.workspace.google.com/admin/support/troubleshooting/gmail-smtp-errors-and-codes) (2026-12-10) [PRIMARY] | These are the provider telling you directly; the product already reads them |
| **Reply rate** | 3.43% platform average, >10% top decile | [lemlist/Instantly 2026](https://www.lemlist.com/blog/cold-email-benchmarks) [VENDOR] | The only output metric available before a meeting exists |
| **Meetings booked** | the actual goal | — | Currently zero; everything else is a proxy for it |

**If the owner wants a volume signal at all,** the defensible form is a **per-mailbox utilisation
ceiling** (alarm when any mailbox exceeds ~30/day, or when per-domain volume exceeds ~125/day), not
a per-strategy floor. That alarms on the thing that breaks and is silent on the thing that doesn't.
A per-strategy **floor** could be defended as a *business* metric on a dashboard — "this strategy is
not working hard enough" — but it should not be called **health** and should not be wired to an
alarm, because the only action it can prompt is the one that destroys the asset.

---

## VERDICT

22,500/week = 3,214/day (7-day) or 4,500/day (5-day).
**Requires 65–180 warmed mailboxes across 13–60 sending domains** (conservative 129/43 at 25/mailbox/day, the figure Smartlead itself publishes; aggressive 65/13 at 50/day plus the field's highest per-domain outlier). The product's 100/mailbox/day caps are hard stops, not safe volumes.
**Costs ~$206–$1,124/month** for mailboxes and domains alone — Google Workspace seats at $7/mo vs bulk cold-SMTP mailboxes at $0.99–2.99 — before platform, warm-up, lead data or verification.
**Lead time 4 weeks minimum, 6–8 realistic**, with hard provider floors: 31 days on a new Microsoft tenant (10% of TERRL until then), up to 75 days plus $100 cumulative spend per Google domain.
**Legally achievable:** CAN-SPAM permits cold B2B email. But every per-email defect multiplies by 22,500/week at up to $53,088 each, and GAP-OPS-01/OPS-04 (postal address) are open.
**Technically achievable only as a multi-domain estate.** No credible source, primary or vendor, supports 22,500/week from one domain; the highest published single-domain figure is 3,500/week — 6.4x short.
Residual unquantified risk: the estate that makes this survivable per-mailbox is textbook snowshoe sending, and Google is retiring the reputation dashboard you would watch it with.
**The health rule as proposed is unsound.** A volume floor alarms on the safe state, stays silent at a 0.4% spam rate, is unreachable from the current estate so would fire permanently, and the only action it can prompt — send more — is the one whose failures are irreversible.
Measure spam rate (0.10% alarm / 0.30% stop), authentication pass rate, hard-bounce rate, policy-rejection codes, reply rate and meetings booked instead. If a volume signal is wanted, make it a per-mailbox ceiling, not a per-strategy floor.
