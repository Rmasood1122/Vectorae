# V3 — Adversarial verification of R3-legal-exposure.md

**Status: VERIFICATION OF RESEARCH, NOT LEGAL ADVICE. I am not a lawyer, and neither is
R3.** This document checks only one thing: **whether each cited instrument says what R3
says it says.** It does not check whether R3's legal conclusions are correct. Every
conclusion in R3, and every finding here, still requires sign-off by qualified counsel in
the EU/EEA, the UK, the US, Canada and Singapore before any of behaviours A–G is built or
switched on.

Author: agent V3 (research verifier). Verification date: **2026-12-13**. Target:
`/home/user/Vectorae/docs/program/run-pipeline-v2/R3-legal-exposure.md` (1,272 lines).
I touched no other file.

**Method.** I was given R3's citations, not its conclusions. I re-read each primary
instrument myself rather than re-reading R3's extracts; where I used R3's scratchpad
extracts at all it is stated (I did not — every quotation below was re-fetched
independently). Where I failed to reach a source I say so, because two independent
failures is itself a finding about which conclusions rest on secondary reading.

## Verdict in one paragraph

R3 is a strong document with **no fabricated authority** — I hunted specifically for
invented case names, docket numbers, statute sections and recitals and found none, and the
two citations most likely to be inventions (Conseil d'État n° 353193 and CNIL SAN-2024-020)
are both real, correctly numbered, correctly dated and on-point. Its verbatim quotation is
unusually accurate: of 20 direct quotations I re-checked against primary text, 19 are
exact. Its honesty about its own gaps is the best I have verified. **But its single most
load-bearing source is the wrong version of that source**, and that one root cause produces
the most consequential finding in this report. **Score 6.25 / 10 — FAIL** (pass bar >9).
The Art. 50(1) deletion recommendation **survives verification and is strengthened**. The
Computer Misuse Act criminal claim **survives on the statute but is mis-attributed and
rests on a mis-dated 2014 source**.

---

## 1. Claims re-checked and outcome

**63 discrete checkable claims re-checked. 48 verified clean. 15 failed** (listed in §3).
Zero fabrications. Zero findings where a verified source contradicts R3's conclusion.
Of the 15 failures, **2 lean permissive** (toward false clearance) and the rest are
conservative or cosmetic — but 5 of the 15 are in the document's most load-bearing
citation set.

---

## 2. THE SINGLE MOST CONSEQUENTIAL FINDING

### R3 relied on the superseded consultation draft of EDPB Guidelines 1/2024. The final version has existed since 10 November 2026 — 33 days before R3's research date.

**The claim.** R3 cites EDPB Guidelines 1/2024 at paras. 52, 53, 109–121, 110, 113–117,
119, 120, 121, 122, footnotes 59 and 148, and Example 6 at p. 17, as "(a) SETTLED", and
flags an "UNVERIFIED (version)" caveat: the PDF is headed "Version 1.0, Adopted on 8 October
2024" but every footer reads "Adopted – version for public consultation"; secondary
commentary refers to a final "version 2.0"; the EDPB document page returned 404.

**Cited source.** `edpb_guidelines_202401_legitimateinterest_en.pdf` (the `/2024-10/` file).

**What I found.** The final text exists and I downloaded it:
`https://www.edpb.europa.eu/system/files/2026-11/edpb_guidelines_202401_legitimateinterest_v2_en.pdf`
(43 pp.). Its internal version history resolves R3's ambiguity exactly:

| Version | Date | Adoption information (the PDF's own words) |
|---|---|---|
| version 1.0 | 08 October 2024 | "adoption of the guidelines **for public consultation**" |
| version 2.0 | 10 November 2026 | "adoption of the guidelines **after public consultation**" |

So R3's suspicion was right, its caveat was right, and it stopped one search short of the
answer. The consequences are four, and they compound:

**(a) Every paragraph pin-cite in R3 is wrong against the operative instrument.**
Numbering shifted by roughly +45 to +60. Verified by diffing both PDFs:

| Proposition | R3's cite (v1.0) | Where it actually is in v2.0 | Text at R3's number in v2.0 |
|---|---|---|---|
| reasonable expectations in the balancing test | para. 52 | ~para. 47–48 | necessity / less-intrusive alternatives |
| "mere fulfilment of the information obligations … is not sufficient" | para. 53 | ~para. 50 | *(no para. 53 in that sense)* |
| Recital 47 "does not mean that direct marketing always constitutes a legitimate interest" | para. 110 | **para. 157** | — |
| "other means less restrictive" + data minimisation | para. 119 | ~para. 3 / §4.4.3 | Art. 22(2) prohibition in principle |
| intrusive profiling / cross-service tracking | para. 120 | **para. 179** | — |
| ePrivacy consent precludes Art. 6(1)(f); "towards professionals" | paras. 113–117 | **paras. 110–116, 174 (fn.)** | partially |
| Art. 21(2) objection unconditional; "enough that the data subject puts forth an objection" | para. 122 | **paras. 183–184** | — |

A reviewer or counsel following R3's pin-cites into the operative text will land on
different propositions. That is the failure mode that discredits a legal memo regardless of
whether its conclusions are right.

**(b) One verbatim quotation does not appear in the operative instrument at all.**
R3 quotes, twice and in quotation marks, "the balancing test would hardly yield po[s]itive
results for intrusive profiling and tracking practices". The final version rewrote it:

> v1.0 (draft): "the balancing test **would hardly yield** po[s]itive results for intrusive
> profiling and tracking practices for marketing purposes, for example those that involve
> tracking individuals across multiple websites, locations, devices or services."
>
> v2.0 (final, para. 179): "the balancing test **would be very unlikely to** yield positive
> results for the use of marketing practices which involve intrusive profiling and tracking
> practices, **e.g. those based on large volumes of data for marketing purposes**, including
> those which involve tracking individuals across multiple websites, locations, devices or
> services."

**Direction: this cuts R3's way.** The final wording expressly adds *large volumes of data*
as an example of an intrusive practice — which is precisely the authority R3 says it could
not find for behaviour A. R3's "(b) CONTESTED … No authority I found gives a number"
on volume is, on the final text, **under-stated**. R3 would have been *more* right had it
read the current version.

**(c) R3 missed two CJEU judgments that the final guidelines add, one of which opens an
exposure R3's document does not raise at all.** Verified in the v2.0 footnotes:

- **CJEU C-484/24, *NTH Haustechnik*, judgment of 18 June 2026 (ECLI:EU:C:2026:496), para.
  112** — the final guidelines cite it for the proposition that "the fact that a controller
  knew, or ought to have known, that certain personal data transmitted to them had been
  collected or stored unlawfully by the entity transmitting said data **precludes the
  receiving controller from collecting this data in the pursuit of a legitimate interest**".
  Vectorae's model is ingesting third-party-sourced lead data (Apollo, Hunter, licence
  registries, purchased datasets), and R3's own §E conclusion is that scraped social data is
  unlawfully collected. On *NTH Haustechnik*, a receiving controller who knew or should have
  known loses Art. 6(1)(f) **for the received data**. This is binding CJEU authority,
  decided six months before R3's research date, more directly adverse to A, B and E than
  anything R3 cites — and it raises a supplier-due-diligence duty that appears **nowhere** in
  R3's 1,272 lines.
- **CJEU C-654/23, *Inteligo Media SA*, judgment of 13 November 2025 (ECLI:EU:C:2025:871),
  paras. 64–69** — cited in the final guidelines for ePrivacy Art. 13 imposing "specific
  obligations" within the meaning of Art. 95 GDPR. This is a binding judgment squarely on
  the *lex specialis* question R3 built §0.2 on and flagged UNVERIFIED because it could not
  read ePrivacy Art. 13 in primary.

**(d) The EDPB itself corrected the ECLI of C-621/22 between versions**, from
`ECLI:EU:C:2024:857` (draft) to `ECLI:EU:C:2024:858` (final). R3 cites 857.
**I am NOT scoring this as an R3 error**: EUR-Lex's own English case page still carries 857
while InfoCuria and the Dutch text carry 858, so the official EU sources conflict. Flagged
for counsel, not against R3.

**What survives.** I checked every proposition R3 quotes against the final text. **All of
them survive, verbatim or near-verbatim**, including "always constitutes a legitimate
interest", "other means less restrictive", "tracking individuals across multiple websites,
locations, devices or services", "unconditional and irrespective of the legal basis", "It is
enough that the data subject puts forth an objection", "towards professionals", "mere
fulfilment of the information obligations", and Example 6's "even when the photos were made
public by the data subjects themselves". **So R3's reasoning is sound and its conclusions
stand. Its citations do not.**

**Consequence if wrong.** A DPIA, a regulator response or a counsel brief built on these
pin-cites fails on inspection. More seriously, the two CJEU judgments R3 missed both
*tighten* the position, so a decision taken on R3 as written under-reads the exposure —
false clearance, in the document's own highest-stakes section.

**Cheapest fix.** Re-anchor every EDPB citation to version 2.0 (10 November 2026), and add
*NTH Haustechnik* as a new exposure line for every behaviour that ingests third-party data.

---

## 3. Findings, by the brief's eight check items

### 3.1 The Art. 50(1) deletion recommendation — **VERIFIED. R3 is right on every element I could test, and I read the primary source R3 could not.**

R3 claims: Art. 50(1) applied from 2 August 2026; was not delayed by the Digital Omnibus,
which touched only Annex III and Annex I; its sole exemption is that the AI-ness be
"obvious"; Art. 99(4)(g) carries up to EUR 15M or 3% of worldwide turnover; and the Omnibus
is "reported as Regulation (EU) 2026/1744, in force 27 July 2026 — I did not read the
Official Journal text."

**I read the Official Journal text.** EUR-Lex refused me exactly as it refused R3 (HTTP 202,
empty body; the PDF endpoint returned 0 bytes). I obtained the full OJ PDF from an
independent mirror and extracted it (41 pp., `ELI: http://data.europa.eu/eli/reg/2026/1744/oj`).

| R3's element | Primary finding | Verdict |
|---|---|---|
| Omnibus is Regulation (EU) 2026/1744 | "REGULATION (EU) 2026/1744 … of 8 July 2026 amending Regulations (EU) 2024/1689, (EU) 2018/1139 and (EU) 2023/1230 … (Digital Omnibus on AI)", OJ 24.7.2026 | **CONFIRMED** |
| in force 27 July 2026 | Art. 4: "shall enter into force on the third day following that of its publication" — published 24.7.2026 → 27.7.2026 | **CONFIRMED** |
| Art. 50 applies from 2 August 2026 | Amending point (40) rewrites Art. 113 third para. points (a) and (c) and adds (d). **Point (b) is untouched, and Chapter IV (Art. 50) is not carved out of the general 2 August 2026 date at all.** Art. 50 therefore still applies from 2 August 2026 | **CONFIRMED in primary** |
| high-risk moved to 2 Dec 2027 / 2 Aug 2028 | Point (40)(b): "(i) 2 December 2027 as regards … Annex III; and (ii) 2 August 2028 as regards … Annex I" | **CONFIRMED verbatim** |
| sole Art. 50 relief is 50(2) marking, deferred to 2 Dec 2026 | Point (39)(b) adds Art. 111(4): providers of generative systems "placed on the market before 2 August 2026 shall take the necessary steps in order to comply with Article 50(2) by 2 December 2026" | **CONFIRMED verbatim** (it is a transitional in Art. 111(4), not a carve-out inside Art. 50) |
| Art. 99(4)(g) is the right tier for an Art. 50 breach | Art. 99(4)(g) = "transparency obligations for providers and deployers pursuant to Article 50"; tier is EUR 15 000 000 or 3% of total worldwide annual turnover, **whichever is higher**. Art. 99(3) (35M/7%) is Art. 5 only; Art. 99(5) (7.5M/1%) is misleading information | **CONFIRMED — correct tier** |
| Art. 99(6) gives SMEs the lower of the two | Confirmed; the Omnibus adds a parallel 99(6a) for SMCs | **CONFIRMED** |

**Non-obvious check that matters:** the Omnibus **amends Art. 99(4) itself**, inserting a
new point "(da)". An insertion mid-list is exactly the kind of change that silently
renumbers a pin-cite. It does **not**: "(da)" is inserted, nothing is re-lettered, and (g)
remains Article 50. **R3's penalty citation survives the Omnibus.** I checked this because
it is the one way a correct-looking penalty cite goes stale.

**Two defects, neither material:**

- **"touched only Annex III and Annex I" is literally inaccurate.** The Omnibus also
  **replaces Article 50(7)** (codes of practice — amending point (20)), amends Article 99,
  amends Article 111(2) and adds 111(4), amends Article 113, and adds new Article 5
  prohibitions applying from 2 December 2026. None of this changes R3's conclusion, and
  R3's substantive point — that *the Art. 50(1) duty itself was not postponed* — is right.
- **"the single Art. 50 carve-out" / "sole exemption" omits a second carve-out.** Art. 50(1)
  second sentence: "This obligation shall not apply to AI systems authorised by law to
  detect, prevent, investigate or prosecute criminal offences…". Inapplicable to Vectorae,
  but a lawyer reading "sole exemption" would find a second one in the first line of text.

**Verified exemption wording (Art. 50(1), verbatim):** "unless this is obvious from the
point of view of a natural person who is reasonably well-informed, observant and
circumspect, taking into account the circumstances and the context of use." R3's quotation
is exact, including the duty resting on **providers**.

**V3's verdict on the deletion recommendation.** **Sound, and I would state it more
strongly than R3 does.** Every date, scope and penalty element checks out in the Official
Journal. R3's own "(b) CONTESTED" on whether a cold-email engine "interacts directly with
natural persons" is honest and correctly placed, and the argument it builds for G (a
two-way auto-reply loop is substantively a chatbot over SMTP) does not depend on resolving
that contest in R3's favour, because:

> **R3 missed a second, per-message EU prohibition that is directly on point and is not
> contested.** ePrivacy Directive Art. 13(4), which I read in primary via the
> legislation.gov.uk retained-EU-law text, prohibits electronic mail for direct marketing
> that would "disguise or conceal the identity of the sender on whose behalf the
> communication is made". That is implemented in every member state and in the UK (PECR
> reg. 23). It attaches to the **email channel specifically**, needs no finding that the
> system "interacts directly", and bites on exactly what R3 identifies as the live wrong —
> signing a machine-written reply with a named human's name. R3 built G.1 on EU AI Act
> Art. 50 and FTC Act §5 and did not cite it.

So: delete the requirement. The recommendation is right, and it has a third independent leg
R3 did not find.

### 3.2 CNIL SAN-2024-020 (KASPR) — **fine, date, articles and both quotations VERIFIED. The analogy to feature E is stretched, and R3 states it two different ways in two places.**

| Element | Finding |
|---|---|
| Deliberation no. SAN-2024-020 | **Confirmed** (CNIL; Légifrance CNILTEXT000050791828) |
| 5 December 2024 | **Confirmed** |
| €240,000 | **Confirmed.** One secondary (globalsecuritymag) says €200,000 and is wrong against the CNIL's own figure |
| Arts. 6, 5(1)(e), 12, 14, 15 | **Confirmed, all five** |
| "exceeded what could reasonably be expected from people who register on a professional social network" | **Confirmed verbatim** |
| "didn't mean that KASPR was authorized to access and collect their contact details" | **Confirmed verbatim** |
| Injunction terms; deadline 18 June 2025 | **Confirmed** |
| ~160 million contacts | **Confirmed** |
| €10,000/day astreinte | **Corroborated** via Légifrance-sourced reporting. **It is not in either source R3 cites.** Légifrance itself returned HTTP 403 to me, as to R3 |
| "began notifying people only in 2022, four years after launch" | **NOT SUPPORTED by any source R3 cites**, and I could not verify it. It sits inside an "(a) SETTLED" block |
| "adopted in cooperation with **every** other EU supervisory authority" | The EDPB record shows France as lead and "CSAs: all". Defensible, but it is a one-stop-shop record, not a statement that every authority endorsed the reasoning |

**Freshness gap R3 missed, which strengthens R3's conclusion.** By deliberation of
**4 March 2026** the CNIL **closed the injunction**: KASPR **deleted its database and
stopped collecting data from LinkedIn altogether**, removed the automatic renewal of
retention, began informing people in all EU official languages, and answered the access
requests — and the restricted committee decided **not to liquidate** the €10,000/day
penalty. R3's document, dated 2026-12-13, presents SAN-2024-020 as live authority without
noting the closure. The outcome is the strongest possible fact for red line #3: when ordered
to comply, the company's answer was to destroy the database and exit the activity.

**Does the analogy to E hold?** **Partly. R3 overstates it in the section that drives the
red line, having stated it correctly earlier.**

- In §0.1 R3 states the ratio correctly: the CNIL fined collection of "contact details which
  LinkedIn users had **restricted to 1st- and 2nd-degree connections**".
- In §E — the section the red line is built on — R3 restates it as "a browser extension and
  service that collected professional-network **contact details** and **sold** them for B2B
  prospecting", and says "Behaviour E is this, inside Vectorae".

Three distinctions a lawyer will press, and which R3's §E restatement erases:

1. **Restricted vs public.** KASPR's Art. 6 finding turned on data the user had *restricted*
   to connections. Feature E as specified concerns profile and activity data that is
   *public*. KASPR is the *a fortiori* case, not the same case; the reasonable-expectations
   reasoning transfers, the Art. 6 holding does not transfer on all fours.
2. **Resale vs first-party use.** KASPR was a data broker selling to third parties.
   Feature E is first-party enrichment for the operator's own outreach. Resale was material
   to the intrusiveness assessment.
3. **Contact details vs activity stream.** KASPR collected emails and phone numbers.
   Feature E wants posts, likes and comments — different data, and on the *final* EDPB text
   a *worse* position, not a comparable one.

**Net:** the Arts. 12, 14, 15 and 5(1)(e) limbs of KASPR transfer to E essentially
unchanged, and those alone support "cannot ship as specified". The Art. 6 limb is an
*a fortiori* argument, not an identity. R3's §E should say what R3's §0.1 already says.
**Consequence if wrong: false alarm** — a red line resting on an overstated analogy is the
one counsel is most likely to break, and if it breaks on the Art. 6 limb the Art. 14 limb is
left doing work R3 has not separately costed.

### 3.3 The criminal claim — **the statute VERIFIED in primary. The academic source is mis-attributed, mis-dated and mis-described. hiQ VERIFIED.**

**Computer Misuse Act 1990 s.1 — read in primary at legislation.gov.uk.** R3's three
elements are accurate:

- s.1(1)(a) "causes a computer to perform any function with intent to secure access to any
  program or data held in any computer" (+ 2007 insertion "or to enable any such access to
  be secured");
- s.1(1)(b) "the access he intends to secure … is unauthorised";
- s.1(1)(c) "he knows at the time when he causes the computer to perform the function that
  that is the case."

**No circumvention of a security measure is required. No damage or harm is required. There
is no good-faith or research defence in the section.** All three **CONFIRMED** against the
current consolidated text. R3's tier label "(b) CONTESTED" for the *application* to scanning
is correct and conservative.

**R3 omits s.17(5)**, which is the provision that *defines* "unauthorised" ("not himself
entitled to control access of the kind in question … and … does not have consent to access
by him of the kind in question"). The words "of the kind in question" are the whole hinge of
the scanning analysis, and of R3's own bounded `GET /` lawful path. A statement of s.1's
elements that omits s.17(5) is incomplete in the direction that matters.

***R v Cuthbert* — real, correctly characterised as to outcome.** Daniel Cuthbert,
Horseferry Road Magistrates' Court, 7 October 2005, convicted under s.1, fined £400 plus
£600 costs. District Judge Purdy: "Unauthorised access, however praiseworthy the motives, is
an offence." The Crown accepted there was no malicious motive. **R3 has the facts and the
outcome right.** On "a **single** `../`": the cited article's own words are "Although there
were no unusual characters in his request, the particular directory traversal sequence '../'
was considered to be unauthorised" — so R3 is faithful to its source. Contemporaneous
reporting says he "carried out two tests" and used `../../../`. R3 should note that; the
case is widely mis-cited and "single" is the word most likely to be challenged.

**Three defects in the academic source, all checkable in ten seconds:**

1. **"undated on the pages read" is wrong.** The article is Andrew Cormack, *Can CSIRTs
   Lawfully Scan for Vulnerabilities?*, **SCRIPTed Vol. 11 No. 3 (2014), published
   01-Dec-2014, DOI 10.2966/scrip.110314.308**. The journal page states the date plainly.
   It matters: R3's "most serious finding in this section" rests on a **12-year-old**
   analysis of a statute with an active, unsuccessful reform campaign (CyberUp), and a
   reader is entitled to know that.
2. **"peer-reviewed" is doubtful.** The galley's own metadata gives **Section: Analysis**.
   SCRIPTed peer-reviews its *Articles*; *Analysis* pieces are editorially reviewed.
   R3 should not have claimed peer review it did not check.
3. **"there is no statutory good-faith research defence in the Act" is attributed to the
   article, which does not say it.** I read the full 12-page PDF. The only adjacent passage
   is "the motive for access is irrelevant" (citing Clough and Sommer). **The proposition is
   TRUE** — I verified it against the statute — but it is R3's own, not the article's.

**And R3 under-reports the article's actual thesis, in the direction against itself.**
The paper's conclusion is not simply that scanning is an offence. It is that **authorisation
may be implicit**, and that on a *Morris*/Goldman "intended function" reading, connecting a
service to the Internet implicitly authorises actions related to that service's intended
function — "something less than a technical barrier can negate presumed authorisation", and
Cuthbert's `../` fell outside the intended function. That reasoning is the *legal basis for
R3's own bounded `GET /` path*, and R3 cites the source only for the half that alarms.

***hiQ v. LinkedIn* — VERIFIED.** Ninth Circuit 18 April 2022, **31 F.4th 1180** (R3's
reporter cite is correct), holding on a preliminary-injunction posture that scraping public
data is *likely* not access "without authorization". N.D. Cal. summary judgment for LinkedIn
on breach of contract, 4 November 2022. **Consent judgment: stipulation filed 6 December
2022 (docket no. 405), $500,000 judgment entered against hiQ in LinkedIn's favour,
permanent injunction, hiQ to cease scraping and delete all source code, data and algorithms
derived from LinkedIn, and stipulated liability for California-common-law trespass to
chattels and misappropriation.** R3's "$500,000 judgment plus permanent injunction" is
**CONFIRMED**, and R3 correctly labels it a *consent* judgment and an *agreement* to
liability rather than a merits ruling. Minor tier point: labelling the Ninth Circuit CFAA
holding "(a) SETTLED" overstates a "likely not" on interlocutory review; R3's own prose
("likely not") is more careful than its label.

**V3's verdict on the criminal claim.** **Sound on the statute, over-sold in its sourcing.**
s.1 really does have no circumvention element, no harm element and no research defence;
Cuthbert really was convicted on a directory-traversal request; and the practical conclusion
— that unbounded probing of 22,500 third-party servers a week is criminal exposure in the UK
with no defence available — follows from the statute itself without needing the article at
all. Fix the attribution, date the source, add s.17(5), and the finding is stronger, not
weaker.

### 3.4 CAN-SPAM — **three of four claims VERIFIED verbatim. One is a misreading of the statute, inside a SETTLED tier.**

Read in primary at Cornell LII.

- **§7704(a)(5)(A)(iii)** — "a valid physical postal address of the sender."
  **CONFIRMED verbatim.** R3's emphasis on "of the sender" is the statute's own word, and
  the GAP-OPS-01/OPS-04 argument built on it is sound.
- **§7704(a)(5)(B)** — "Subparagraph (A)(i) does not apply to the transmission of a
  commercial electronic mail message if the recipient has given prior affirmative consent to
  receipt of the message." **CONFIRMED verbatim.** R3's claim that the consent exception
  excuses **only** the advertisement identifier, and never the opt-out notice or the postal
  address, is **exactly right** and is the kind of thing routinely got wrong.
- **§7704(a)(4)(A)(i)** — "more than 10 business days after the **receipt** of such request".
  **CONFIRMED verbatim.** Also confirmed: (a)(3)(A)(ii)'s 30 days, and (a)(4)(A)(iv)'s bar on
  selling, leasing, exchanging or transferring the address.
- **16 CFR §316.3** — I expected an off-by-one here and found none. **(a)(2)** is the
  commercial + transactional/relationship paragraph and does contain both the subject-line
  test **and** the "does not appear, in whole or in substantial part, at the beginning of
  the body of the message" test; **(a)(3)** is the commercial + neither paragraph and does
  contain the body test weighing "color, graphics, type size, and style". **R3's
  subparagraph attributions are correct.** Credit: this is a provision almost always
  mis-cited, and R3 has it right.

**FAILED — §7704(a)(4) mechanism.** R3 writes: "The request does not have to arrive via the
stated mechanism for the clock to have consequences in practice, because §7704(a)(4) is
framed on 'the recipient … has made such a request'." **The statute is framed the other
way.** (a)(4)(A) opens: "**If a recipient makes a request using a mechanism provided
pursuant to paragraph (3)** not to receive some or any commercial electronic mail messages
from such sender, then it is unlawful—". The fragment R3 quotes appears only in clause
**(iv)** — the address-transfer prohibition — where "such request" refers back to that very
chapeau. R3 has lifted a back-reference out of a different clause and used it to argue the
chapeau's mechanism requirement does not bind.

**Consequence if wrong: this leans permissive in presentation but conservative in effect.**
It makes a reply-channel "stop" look as if it starts the federal 10-business-day clock when
the text may not reach it. R3's operative conclusion — that a reply-based "stop" must be
honoured — is independently and correctly supported by GDPR Art. 21(2) (verified) and
Singapore SCA s.2/s.5(3) (verified verbatim, form-free), so the recommendation survives. But
it is a misreading of a statute inside an "(a) SETTLED" block, and counsel will find it.

**§7704(b)(1)(A)(i)–(ii)** (behaviour D) — **CONFIRMED verbatim**, including "by combining
names, letters, or numbers into numerous permutations". One precision R3 blurs: the (b)(1)
chapeau requires the message to be "**unlawful under subsection (a)**" *and* actual or
fairly-implied knowledge, so the anti-harvesting notice becomes "legally operative under
CAN-SPAM" only where there is already a subsection (a) breach. R3 does say "aggravated
violation", which is right; the later gloss drops the predicate.

### 3.5 Article 14 and the two "25 million" authorities — **VERIFIED, including the quotations, in primary French. One under-citation costs R3 its own mitigation.**

**GDPR Art. 14 and Art. 21(2) — re-read in the official EUR-Lex text**, not on
`gdpr-info.eu` (which is what R3 cites and calls "verified in primary"; it is a well-made
unofficial site, and the source-primacy point stands even though the text is right). Every
R3 quotation is **EXACT**: 14(2)(f) "from which source the personal data originate, and if
applicable, whether it came from publicly accessible sources"; 14(3)(a) "within a reasonable
period after obtaining the personal data, but at the latest within one month"; 14(3)(b) "at
the latest at the time of the first communication to that data subject"; 14(3)(c); 14(5)(b)
"proves impossible or would involve a disproportionate effort" plus the duty to take
appropriate measures "including making the information publicly available". **Art. 21(2) is
exact**, and R3 correctly attributes "unconditional / no balancing / no reason required" to
the EDPB rather than to the Article itself — good tier discipline on that specific point.

**CNIL June 2024 reuser recommendations — I downloaded the PDF and checked the French.**

- "Il faut se garder de tout raisonnement automatique : ce n'est pas parce que les personnes
  sont très nombreuses que le responsable de traitement est systématiquement dispensé de
  l'obligation d'informer" — **verbatim**, and the continuation names "l'intrusivité du
  traitement", which R3 renders correctly.
- The worked example: extraction of "données de profils de réseaux sociaux (photos,
  établissements scolaires, employeurs, etc.) pour enrichir un service d'annuaire
  téléphonique ne peut légalement intervenir sans une information individuelle préalable
  (si 25 millions de personnes sont concernées, celle-ci ne constitue pas un « effort
  disproportionné » compte tenu du caractère intrusif du traitement et de la détention des
  coordonnées, **a jugé le Conseil d'État** – arrêt du 12 mars 2014, n° 353193)" —
  **verbatim**. So the CNIL itself makes the attribution R3 reports. **R3's citation is
  faithful to its source and correctly flagged as not read in the arrêt.**
- Recruitment firms must give notice "à chacune des personnes concernées" — **verbatim**.
- Buying email addresses solely to deliver the notice, limited to "coordonnées
  professionnelles", deleted "une fois l'information délivrée" — **verbatim**.
- "doit également procéder **systématiquement** à la délivrance d'une information publique
  générale et complète" — **verbatim**.
- "sans lien direct avec la profession de la personne concernée … est systématiquement
  soumise au recueil d'un consentement préalable", and L. 34-5 CPCE — **verbatim**. R3's
  "content-scoped, not audience-scoped" gloss on the French B2B carve-out is **correct**.
- Page numbers: the passage sits on printed pp. **16–17**; R3 cites pp. 17–18. Trivial.

**Conseil d'État, 12 March 2014, n° 353193 — the case is REAL and R3 did not invent it.**
*Société Pages Jaunes Groupe*, 10ème et 9ème SSR, 12 March 2014, rejecting the company's
challenge to the CNIL's public warning (deliberation 2011-203, 21 September 2011) over
harvesting social-network data to enrich its directory without informing people. Subject
matter matches the CNIL's use of it exactly. I could **not** find a "25 million" figure in
the reporting, and the decision's own reasoning as reported is about *collecte déloyale* and
the *droit d'opposition* rather than Art. 14(5)(b)-equivalent disproportionate effort — so
the CNIL's gloss may be doing more work than the arrêt does. **Neither R3 nor I read the
arrêt in primary. R3 flags this correctly. Flagged for counsel.**

**Bisnode — VERIFIED, and R3's UNVERIFIED on the appeal can be upgraded.** UODO's first
GDPR fine, PLN 943,000 (~€220,000), March 2019, for not informing people whose data was
taken from public registers; the Warsaw Provincial Administrative Court upheld the duty to
inform for persons actively running or having suspended a business, annulling the part
covering those who had ceased and with it the penalty amount. **The Supreme Administrative
Court dismissed Bisnode's cassation appeal, III OSK 2538/21, 19 September 2023** — this is
confirmed on **UODO's own English-language site** ("The Supreme Administrative Court upheld
the decision of the Personal Data Protection Office"), a regulator source R3 did not find.
R3's "(b) CONTESTED, but trending restrictive" is, if anything, now conservative.

**Under-citation that costs R3 its own fix.** The same CNIL pages carry an "À l'inverse"
list of cases where the disproportionate-effort exception *can* be relied on — notably
where "les données ne sont pas conservées sous une forme permettant l'identification directe
des personnes concernées", and for "pour comprendre" processing whose object is not to
contact anyone. That is direct regulator support for **R3's own §A lawful path**
(in-memory / pseudonymised evaluation, persist only what passes). R3 reports only the
closing half of the door and not the opening half, and so presents its own mitigation as
unsupported when the cited document supports it.

### 3.6 Art. 21(2) and Singapore — **VERIFIED verbatim. And R3's one UNVERIFIED here resolves against it: a hard subject-line requirement it does not list.**

**Art. 21(2) / EDPB.** Confirmed in the **final** v2.0 at paras. 183–184: the right "is
unconditional and irrespective of the legal basis relied on by the controller", "there is no
need for any 'balancing of interests'", "**It is enough that the data subject puts forth an
objection for the objection to be successful**", and "the controller should always comply
with the objections it receives". **R3's quotation is exact and its attribution to the EDPB
is correct.**

**Spam Control Act 2007 (Singapore) — read in primary at SSO, current version as at
14 December 2026.** Every R3 claim confirmed, most of them verbatim:

- **s.5(2)** — "a recipient is not to be treated as having requested to receive the message
  or consented to the receipt of the message merely because the electronic address of the
  recipient was given or published by or on behalf of the recipient." **EXACT MATCH.**
  *Precision for counsel:* this is a definitional provision fixing when a message is
  "unsolicited" *under this Act*; it is not a general consent or lawful-basis rule. R3's
  §0.1 framing ("in several regimes it is not even consent") is defensible on the words but
  broader than the provision's reach.
- **s.2 "unsubscribe request"** — "a request by a recipient of an electronic message,
  requesting the sender to stop sending any further electronic messages to the recipient's
  electronic address." **EXACT MATCH**, and R3's "no prescribed form" gloss is right.
- **s.5(3)** — 10 business days, running from "the day on which the unsubscribe request is
  **submitted**". **Confirmed** (R3 says "after an unsubscribe request"; the clock runs from
  submission, not receipt — the opposite of CAN-SPAM, and worth stating).
- **s.6(1)(a)–(c)** — more than 100 in 24 hours / 1,000 in 30 days / 10,000 in a year.
  **EXACT.**
- **s.7(2)(d)(i)** — a Singapore link arises where the recipient is "an individual who is
  physically present in Singapore when the message is **accessed**". **EXACT.**
- **Second Schedule para. 2(2), 2(4), 2(5)** — email address for unsubscribe requests;
  statement "in a clear and conspicuous manner" and "in the English language"; the address
  must be "valid and capable of receiving … at all times during a period of at least 30 days
  after the unsolicited commercial electronic message is sent" and "**legitimately
  obtained**". **ALL EXACT.**

**R3's UNVERIFIED on `<ADV>` resolves — and it resolves against the product.**
I read Second Schedule **paragraph 3**, which R3 could not. It is current as at
14 December 2026 and it requires of **every** unsolicited commercial electronic message
sent in bulk:

> "( a ) where there is a subject field — a title in the subject field that is not false or
> misleading as to the content of the message; **( b ) the letters "&lt;ADV&gt;" with a space
> before the title in the subject field**, or if there is no subject field, in the words
> first appearing in the message, to clearly identify that the message is an advertisement;
> ( c ) header information that is not false or misleading; and ( d ) an accurate and
> functional email address or telephone number by which the sender can be readily
> contacted."

(Para. 3(3) disapplies it only for instant-messaging accounts.)

**This is the cheapest-to-verify and most mechanically breachable requirement in R3's entire
document, and it is the one R3 left open.** It is a literal string in the subject line. It
is triggered by a single Singapore-resident recipient (s.7(2)(d)(i)) once the bulk
thresholds are crossed, which 22,500/week clears by orders of magnitude. R3's §F lists the
Singapore obligations and omits it. **Direction: false clearance, in the highest-volume
feature.** Both halves of R3's other open question — "what the header-accuracy paragraph
says" — are also answered above.

### 3.7 R3's admitted gaps — I tried every one. **Four independent failures, four successes.**

| R3 could not read | I tried | Result |
|---|---|---|
| Digital Omnibus OJ text | eur-lex PDF + HTML; independent mirror | **SUCCESS** — EUR-Lex returned HTTP 202 with an empty body and 0-byte PDF, exactly as for R3. Obtained via mirror. R3's secondary reading was **faithful** (see §3.1) |
| EDPB Guidelines 1/2024 final version | guessed the `/2026-11/…_v2_en.pdf` path | **SUCCESS** — and it changes the picture (§2) |
| ePrivacy Art. 13 | eur-lex (HTTP 202, empty); **legislation.gov.uk retained-EU-law text** | **SUCCESS.** Art. 13(5): "Paragraphs 1 and 3 shall apply to subscribers who are natural persons", with member states to protect the legitimate interests of others — this **confirms** R3's "answered member state by member state" conclusion in primary. R3's secondary reading via EDPB paras. 114–117 + UK/FR implementations was **faithful**. And Art. 13(4)'s sender-concealment prohibition is the authority R3 missed (§3.1) |
| ePrivacy Art. 5(1) | eur-lex; legislation.gov.uk article page | **FAILED** — Art. 5 not on the page I reached. **Two independent failures.** R3's §G.3 confidentiality point remains unread in primary by both of us; R3 labels it "(b) CONTESTED / UNVERIFIED", which is correct |
| CJEU C-621/22 operative part | — | **NOT READ in primary by me either.** But I verified the EDPB's own citations of it across both versions: paras. 40, 42–43, 49, 51–52, 55 and 56 are cited, and **para. 55 is cited for reasonable expectations in the footnote R3 names (148)**. R3's "verified secondary-of-primary citation" claim **holds** |
| CASL ss. 6 and 10(9) | laws-lois.justice.gc.ca (**403**), canlii.org (**403**) | **FAILED — two independent failures.** R3's honesty stands. However the three statutory conditions R3 reports for s.10(9)(b) are **corroborated** by independent sources, and the CRTC's restrictive reading is confirmed by authority **stronger than the FAQ R3 relied on**: Compliance and Enforcement Decision **CRTC 2016-428 (Blackstone Learning Corp.)** — a published employee database does not imply consent, a third party collecting and selling addresses creates none, and the onus is on the sender — and the **Federal Court of Appeal in CompuFinder**, upholding the CRTC on both conspicuous publication and relevance. R3's conclusion that a licence-registry address "almost certainly fails the first limb" is well supported |
| CRTC FAQ page | crtc.gc.ca (**403**) | **FAILED — two independent failures.** I could **not** corroborate the exact phrase R3 quotes, "does not provide persons sending CEMs with a broad licence to contact any electronic address they find online". It may well be there; the page refuses both of us. **Treat it as an unverified quotation whose substance is independently established by CRTC 2016-428** |
| CASL s. 20(4) AMPs ($1M / $10M) | — | **NOT verified in primary by me either.** R3's UNVERIFIED flag stands |
| ZipRecruiter terms | ziprecruiter.com/terms (**403**) | **FAILED — two independent failures.** R3's refusal to characterise them either way is the right call and I repeat it |
| CNIL SAN-2024-020 deliberation | legifrance.gouv.fr (**403**) | **FAILED — two independent failures.** Both of us rely on the CNIL's own news item |

**What this table is for.** The owner asked which conclusions rest on secondary reading.
After two independent attempts: **CASL (all of red line #5's Canadian limb), ePrivacy
Art. 5(1) (§G.3's confidentiality point), ZipRecruiter (red line #7's third platform), and
the KASPR deliberation's internal reasoning (red line #3's Art. 6 limb) remain unread in
primary by anyone on this programme.** Those four are where counsel's time is worth most.
Everything else in R3 I was able to put on primary text.

**Gap R3 did not admit, and should have.** R3's §F/CASL analysis does not mention CASL's
**business-to-business exemption**, which takes certain CEMs outside the Act altogether and
is a different route from conspicuous publication. A Canadian lawyer's first question about
a B2B cold-email product will be whether that exemption applies. Red line #5's CASL limb is
one-sided as written. **Direction: false alarm.**

### 3.8 Failure-mode hunt — results

| Failure mode | Searched for | Result |
|---|---|---|
| Fabricated case name | every case named | **NONE.** Van Buren, hiQ (9th Cir. and N.D. Cal.), Cuthbert, Lennon, Pages Jaunes Groupe, Bisnode, C-621/22, C-184/20, SAN-2024-020 — all real |
| Fabricated docket / citation number | every number | **NONE.** n° 353193 ✓, SAN-2024-020 ✓, III OSK 2538/21 ✓, 31 F.4th 1180 ✓, 89 FR 15017 ✓, 73 FR 29654 ✓, Reg. (EU) 2026/1744 ✓, ECLI:EU:C:2024:857 — **official EU sources conflict (857 vs 858), not R3's error** |
| Fabricated statute section | every section | **NONE.** 15 U.S.C. §7704(a)(1)–(5), (b)(1)(A)(i)–(ii); 16 CFR §316.3(a)(2)–(3); 16 CFR Part 461; SCA ss. 2, 5(2), 5(3), 6(1)(a), 7(2), 9, Sch. 2 para. 2; PECR reg. 22; CMA s.1; AI Act Arts. 50, 99(4)(g), 99(6); GDPR Arts. 5(1)(c)–(e), 6(1)(f), 9, 14, 17, 21(2), 22, 35 — all exist and all say what is claimed |
| Quote not in the cited instrument | 20 verbatim quotations | **ONE: "would hardly yield po[s]itive results"** is not in the operative EDPB text (§2(b)). **ONE unverifiable: the CRTC "broad licence" phrase** (§3.7). Plus the misread §7704(a)(4) fragment (§3.4) |
| Proposed rule cited as final | Part 461, SNPRM, Omnibus, state AI laws | **R3 caught the big one and caught it correctly.** Verified in primary: 16 CFR Part 461 final rule, **89 FR 15017–15031, 1 March 2024, effective 1 April 2024**, reaches **government entities and their officers, and businesses (including nonprofits) and their officers — not individuals**; the means-and-instrumentalities provision (proposed §461.4) was **not finalised**; the extension to individuals (SNPRM, 89 FR 15072) remains **pending, neither finalised nor withdrawn** as of this date. **R3's self-correction against the secondary commentary is right.** *It did not catch all of them:* R3's §G.1 presents the EDPB propositions as settled law when they come from a consultation draft (§2) — the same error class, one instrument over |
| Repealed / amended provision cited as current | CMA s.1, PECR 22, SCA, Art. 50, Art. 99 | **NONE in the operative direction.** CMA s.1 checked against the consolidated text with 2007/2008/2015/2023 amendments noted; Art. 99(4)(g) checked against the Omnibus's own amending points; SCA checked at "current version as at 14 Dec 2026". **But see §2: the EDPB guidelines are cited in a superseded version** |
| Single jurisdiction generalised to "the law" | throughout | **R3 is good at this** — it explicitly refuses to answer the EU lawful-basis question EU-wide and routes it member state by member state, which ePrivacy Art. 13(5) vindicates. Two slips: "the ePrivacy Directive is lex specialis over the GDPR for electronic marketing" is broader than the EDPB's careful "Article 13(2) … is to be considered as lex specialis to the extent that it governs such processing"; and §C's UK criminal analysis is appropriately flagged as needing local criminal counsel for the EU |
| Regulator's guidance cited as binding law | every tier-(a) label | **SYSTEMATIC. See below.** |
| Tier label on the wrong tier | all labels | **See below.** |

**Tier discipline — the systematic defect.** R3's own definition of tier (a) is
"black-letter statute, regulation, or a **final regulator decision / binding judgment**".
By that definition, non-binding guidance does not qualify. R3 nonetheless places in tier (a):
EDPB Guidelines 1/2024 (§0.1 Example 6 and paras. 52–53; §0.2 items 1–5; §A para. 119;
§E para. 120; §G.2 para. 122), the CNIL reuser recommendations (§0.3 "how regulators
actually apply 14(5)(b)"), the ICO PECR guide (§0.2), the ICO erasure guidance (§E), the FTC
compliance guide (§F) and Google's sender guidelines (§F). Several of these are the exact
propositions the red lines rest on. **The substance is in most cases well-founded** —
Art. 21(2)'s unconditionality follows from the Article's own structure, the CNIL's reading
of 14(5)(b) is orthodox, and Google's requirements are contractual rather than legal but
operationally binding. **But a document whose whole method is tiering should not break its
own tier definition in the places that carry the decisions**, and the one place where it
matters most is also the place where the "guidance" turned out to be a draft.

**No contested point is labelled SETTLED in a way that flips a red line.** I looked hard for
that error class, because the brief identifies it as the most expensive. The genuinely
contested criminal point is correctly "(b)". The genuinely contested "does a cold email
engine interact directly" point is correctly "(b)". The Art. 9(2)(e) point is correctly
"(b)". The volume-tipping point is correctly "(b)" — and, as it turns out, conservatively so.
**The one loose SETTLED is the hiQ/Van Buren CFAA holding**, which is a preliminary-injunction
"likely not", and R3's prose is more careful than its label.

**Arithmetic error, permissive direction.** §F: "at this volume a single bad cohort of ~68
complaints in a day breaches it." 68 is 0.30% of **22,500 (a week)**. Google's spam rate is
measured and reported **per day**. At 22,500/week = ~3,214/day, the 0.30% ceiling is breached
at roughly **10 complaints in a day**, not 68. R3 overstates the headroom by about 7×, in the
direction of false clearance, in the one paragraph that quantifies the deliverability gate.

**Facts R3 states that no cited source supports.** The KASPR €10,000/day astreinte (real, but
sourced to neither cited page) and "KASPR began notifying people only in 2022, four years
after launch, and did so in English to non-English speakers" (I could not verify it at all).
Both sit inside "(a) SETTLED" blocks.

### Where I could not catch R3 out, and looked hard

To show the hunt was real, these are the places I expected an error and found none:

- **16 CFR §316.3 subparagraph numbering.** I predicted R3 had swapped (a)(1)/(a)(2)/(a)(3).
  It has not. Correct.
- **Art. 99(4)(g) surviving the Omnibus's insertion of a new point into Art. 99(4).** It does;
  "(da)" is inserted without re-lettering.
- **ECLI:EU:C:2024:857.** Looked like a transposition error. The official EU sources
  themselves disagree.
- **Conseil d'État n° 353193.** Looked like the kind of citation that is invented. It is real,
  correctly dated, correctly numbered, and the CNIL makes the attribution R3 reports.
- **CNIL French quotations.** Four long French passages checked character by character against
  the PDF. All verbatim.
- **Singapore s.5(2) and s.2.** Both verbatim.
- **Google's figures.** >5,000/day, SPF+DKIM+DMARC, 0.30% hard / 0.10% advised, RFC 8058 and
  RFC 2369, TLS added Dec 2023, effective 1 February 2024 — every figure exact.
- **LinkedIn User Agreement.** Effective date 3 November 2025 confirmed; all three §8.2
  quotations verbatim.
- **GDPR Art. 14 and 21(2).** Every quotation exact against the official OJ text.
- **CMA s.1 elements.** Exact.
- **Part 461 scope.** R3's correction against the secondary consensus is right, including the
  FR pages and the effective date.

---

## 4. Rubric and score

Dimensions, weights and marks are mine; weights sum to 1.00. Pass bar set by the owner at
**>9**.

| Dimension | Weight | Mark | Why |
|---|---|---|---|
| **Source primacy** | 0.12 | **6** | Many primaries genuinely read (SSO, legislation.gov.uk, Cornell LII, eCFR/FR, LinkedIn UA, Indeed, Greenhouse, RFC 9309, the CNIL PDF in French). Against that: `gdpr-info.eu` described as "verified in primary"; the Omnibus, hiQ and the state AI laws rest on law-firm blogs and Wikipedia where primary text was obtainable (I obtained the Omnibus OJ text and the hiQ docket entry); the EDPB document read was a draft |
| **Citation accuracy** | 0.25 | **6** | 19 of 20 verbatim quotations exact; no fabrications of any kind; §316.3 and Art. 99(4)(g) both right where they are usually wrong. Against that: every EDPB pin-cite wrong against the operative text; one quotation absent from the operative text; §7704(a)(4) misread; "no good-faith defence" mis-attributed; SCRIPT-ed mis-dated and mis-described; the KASPR §E restatement contradicts §0.1; two unsourced KASPR facts; the 68/10 arithmetic |
| **Tier discipline** | 0.18 | **6** | No contested point labelled SETTLED in a way that flips a decision, and the three hardest judgement calls are correctly tiered (b) — genuinely good. But non-binding guidance is placed in tier (a) systematically, against R3's own definition, in exactly the paragraphs the red lines rest on; and one tier-(a) "regulator guidance" was a consultation draft |
| **Completeness** | 0.15 | **5** | Missing: Second Schedule para. 3's `<ADV>` and header requirements (left UNVERIFIED, resolvable in minutes, unmet by the product); ePrivacy Art. 13(4) sender-concealment; CJEU C-484/24 *NTH Haustechnik*; CJEU C-654/23 *Inteligo Media*; CMA s.17(5); the CASL B2B exemption; CRTC 2016-428 and CompuFinder; the KASPR injunction closure; the CNIL's own "À l'inverse" list supporting R3's §A mitigation; Art. 50(1)'s second carve-out |
| **Honesty about uncertainty** | 0.08 | **9** | The document's best dimension and a genuine credit. Every gap flagged, every "source that settles it" named, the Part 461 overreach self-corrected against the commentary it read, "not a federal crime" expressly distinguished from "lawful", the EDPB version problem raised by R3 itself. It told me where to look, and where I looked it was mostly right |
| **Freshness** | 0.10 | **4** | The central EU instrument is a superseded draft while the final had existed 33 days; the KASPR injunction closure (9 months old) is missed; the criminal analysis rests on a 2014 paper described as undated. Offsetting: the Omnibus, LinkedIn UA, Meta ToS, SCA ("as at 14 Dec 2026") and Google dates are all current and correct |
| **Decision usefulness** | 0.12 | **9** | Per-behaviour "lawful path if any", ranked red lines, blocking questions drafted for counsel, a clear "cannot ship as specified" list, and tight integration with the repo's own GAP register. A founder and a lawyer can both act on it tomorrow. The closing observation — that A–G threaten the balancing test underpinning the *existing* sends — is the most valuable sentence in the programme and I did not find it wrong |

**Weighted total: (6×0.12) + (6×0.25) + (6×0.18) + (5×0.15) + (9×0.08) + (4×0.10) + (9×0.12)
= 0.72 + 1.50 + 1.08 + 0.75 + 0.72 + 0.40 + 1.08 = 6.25 / 10.**

### **6.25 / 10 — FAIL** (bar: >9)

**What FAIL means here.** It does not mean the document is wrong. Its conclusions survived an
adversarial check that found no fabrication and no reversed finding, and two of its red lines
came out *stronger* than it states them. It means the document does not meet the owner's
stated standard of "100% correct verified from real sources" — because its most load-bearing
citations point at a superseded draft, one of its quotations is not in the operative text, and
one statute is misread inside a SETTLED tier. **Those are repairable in a day**, and the
repair would raise the score materially without changing a single recommendation.

---

## 5. SWOT — on the research, not on the law

### Strengths
- **No fabricated authority.** Checked deliberately and exhaustively. For a 1,272-line legal
  memo produced by an agent, this is the finding that matters most, and it is clean.
- **Verbatim fidelity.** 19/20 direct quotations exact, across four languages of instrument
  (English statute, French regulator text, EU regulation, platform contract).
- **It is right where consensus is wrong, twice.** Part 461's reach (caught against the
  commentary) and 16 CFR §316.3's subparagraph structure (almost universally mis-cited).
- **Honesty that is operationally useful.** Every UNVERIFIED names the source that settles it.
  I used that list as my work plan and it was accurate: four of the sources it named as
  refusing automated access refused me too.
- **It distinguishes "not criminal" from "lawful".** The hiQ treatment — CFAA narrow, contract
  and trespass fully live, $500,000 and a permanent injunction — is the single most useful
  correction in the document for an engineering audience.
- **The bounded-version method.** For C and G it does not merely refuse; it specifies the
  shippable variant in code-level terms ("an allowlist of checks in code, structurally
  incapable of expansion by configuration"). That is the difference between a memo and a spec.

### Weaknesses
- **One root cause produces most of the damage.** Not resolving the EDPB version question cost
  R3 its pin-cites, one quotation, two CJEU judgments and a strengthening of its own §A.
- **Tiering breaks its own definition** in the paragraphs the red lines rest on.
- **Secondary-source dating is careless** where primary dating is careful: a 2014 journal
  article called "undated", and "peer-reviewed" asserted without checking the section.
- **Quantification is weaker than the prose.** The 68-vs-10 complaint figure is the only number
  in §F and it is wrong by 7×, permissively.
- **One-sidedness in two places**: the CASL limb omits the B2B exemption, and the CNIL
  citation omits the half of the page that supports R3's own mitigation. Both lean alarm.
- **Internal inconsistency on KASPR**: §0.1 states the ratio correctly, §E states it broadly,
  and the red line is built on §E.

### Opportunities — cheapest checks that would most raise confidence
Ranked by confidence gained per hour:

1. **Re-anchor every EDPB citation to version 2.0 (10 November 2026)** and re-read §§4.4.1–4.4.4.
   One download, one afternoon. Fixes the largest single defect, and will *strengthen* §A.
   **Highest value by a wide margin.**
2. **Add CJEU C-484/24 *NTH Haustechnik* (18 June 2026) as a new exposure line.** Tainted
   upstream data defeats legitimate interest for the receiving controller. One paragraph.
   Opens a supplier-due-diligence question the document currently does not ask at all.
3. **Implement and test the Singapore `<ADV>` subject-line prefix, or geo-exclude Singapore
   recipients.** Primary text is above and is unambiguous. It is a string in a subject line.
   Closes a hard statutory requirement R3 left open, in the highest-volume feature.
4. **Add ePrivacy Art. 13(4) to §G.1.** A per-message EU prohibition on concealing the
   sender's identity, implemented everywhere, that does not depend on winning the "interacts
   directly" argument. Three lines. Gives the deletion recommendation a third leg.
5. **Fix the §7704(a)(4) sentence** to state the mechanism requirement the statute actually
   contains, and rest the reply-stop conclusion on Art. 21(2) and SCA s.2/5(3), which carry it.
6. **Correct the complaint arithmetic to a daily denominator** and re-derive the automatic
   suspension threshold for §F's control #4.
7. **Note the KASPR injunction closure of 4 March 2026** — it is the strongest fact available
   for red line #3 and R3 does not have it.
8. **Instruct counsel on the four sources neither agent could reach**: CASL ss. 6 and 10(9)
   (and the B2B exemption), ePrivacy Art. 5(1), SAN-2024-020's own reasoning, and
   ZipRecruiter's terms. Everything else is now on primary text.

### Threats — what, if wrong, would most damage a decision made on this document

**False alarm (a lawful feature killed):**
- **Red line #3 (E) is the most breakable.** Its Art. 6 leg rests on an analogy that §E states
  more broadly than §0.1 does, and the three distinctions in §3.2 are the first things counsel
  will raise. If the Art. 6 leg breaks, the Arts. 12/14/15/5(1)(e) legs still hold — but R3
  has not costed them separately, so a partial break reads as a total one and the *profile*
  half of E (which R3 says has a narrow lawful path) could be killed with the *activity* half.
- **Red line #5's Canadian limb** is argued without the CASL B2B exemption. If that exemption
  applies to Vectorae's messages, a material part of the CASL objection falls away and the
  surrounding argument loses credibility with it.
- **Red line #4's criminal framing** carries "22,500 potential s.1 offences a week" on a 2014
  paper described as undated and whose actual thesis is that in-function access *is* implicitly
  authorised. The conclusion is right; if the sourcing is attacked first, the bounded version
  R3 proposes may be rejected along with the unbounded one — which would be the worst outcome,
  because the bounded version is the one that should ship.

**False clearance (an unlawful feature shipped):**
- **The Singapore `<ADV>` requirement is the clearest.** It is live law today, it is unmet, it
  is triggered by one recipient, and R3's document reads as though the Singapore requirements
  have been enumerated. **A reader who implements R3's §F list in full still breaches the Act.**
- ***NTH Haustechnik* is the largest unknown.** If any upstream provider in Vectorae's chain
  collected unlawfully and Vectorae knew or ought to have known, Art. 6(1)(f) is unavailable
  for that data — for the *existing* product, not just A–G. R3's closing warning is that A–G
  threaten the balancing test behind today's sends; this judgment says something sharper and
  R3 does not have it.
- **The complaint arithmetic** could cause the §F deliverability gate to be built with a
  threshold 7× too loose.
- **The §7704(a)(4) gloss** could lead someone to believe a reply-channel "stop" is federally
  sufficient when the statute's mechanism requirement may not reach it.

**The meta-threat, and the reason this verification exists:** R3's document is persuasive,
well-structured and mostly right, which is exactly what makes its superseded pin-cites
dangerous. A reader who spot-checks two citations at random has a high chance of hitting two
that verify perfectly, and will then trust the EDPB paragraph numbers that do not. The
document's accuracy in the easy places buys unearned credit in the hard ones.

---

## 6. Summary for the decision-maker

- **Build nothing on R3's EDPB paragraph numbers until they are re-anchored to version 2.0.**
  The propositions survive; the pin-cites do not.
- **The G.1 deletion recommendation stands, verified in the Official Journal**, and has a
  third independent legal basis R3 did not find (ePrivacy Art. 13(4)).
- **The Computer Misuse Act criminal claim stands on the statute**, read in primary, with no
  circumvention element, no harm element and no research defence. Fix its attribution and its
  dating; do not weaken its conclusion.
- **Add the Singapore `<ADV>` requirement to the F blocker list.** It is live, unmet, and R3
  left it open.
- **Give counsel the four sources neither agent could reach**, and ask specifically about
  CASL's B2B exemption and about *NTH Haustechnik*.
- **This remains research, not legal advice, and so does R3.**
