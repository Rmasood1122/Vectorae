# R3 — Legal and platform-policy exposure of Run Pipeline v2 (behaviours A–G)

**Status: RESEARCH, NOT LEGAL ADVICE. I am not a lawyer. Every conclusion in this
document requires review and sign-off by qualified counsel in each of the EU/EEA, the UK,
the US, Canada and Singapore before any of A–G is built or switched on.** Where a
conclusion would gate a send or a collection, it is a **blocking question for a lawyer**,
not a finding.

Author: agent R3 (researcher, legal and compliance). Date of research: **2026-12-13**.
All sources were read on 2026-12-13 unless stated. Dates in brackets after a source are
that source's own effective/adoption/last-updated date, not the date I read it.

## How to read this document

Every claim is tagged:

- **(a) SETTLED** — black-letter statute, regulation, or a final regulator decision /
  binding judgment that says this in terms. Cited to the primary text.
- **(b) CONTESTED** — the law exists but its application to this fact pattern is
  genuinely unsettled, or authorities conflict.
- **(c) JUDGEMENT** — my own reasoning from (a) and (b) to Vectorae's facts. Not law.
  This is the category a lawyer must overturn or confirm.
- **UNVERIFIED** — I could not read the primary source; I name the source that settles it.

Repo rules referenced: `R-L1` (no send path bypassing compliance checks), `R-L2`
(working unsubscribe + RFC 8058 one-click in every commercial email), `R-L3` (no
automated LinkedIn actions or scraping), `R-L4` (no consumer cold outreach), `R-L5`
(untrusted text through `prompt_safety`), `R-L7` (user-supplied URLs only through
`safe_fetch`), `R-S5` (no real customer data in code/tests/docs), `R-C4` (owner-filtered
queries). Rule text: `/home/user/Vectorae/.claude/rules/30-compliance.md`.

---

## 0. The three cross-cutting findings that drive everything below

### 0.1 "Publicly accessible" is not a lawful basis, and in several regimes it is not even consent

**(a) SETTLED.** Singapore legislates the point directly: Spam Control Act 2007 s.5(2) —
"a recipient is **not** to be treated as having requested to receive the message or
consented to the receipt of the message **merely because the electronic address of the
recipient was given or published by or on behalf of the recipient**"
([Singapore Statutes Online, Spam Control Act 2007, current version as at 14 Dec 2026](https://sso.agc.gov.sg/Act/SCA2007)).

**(a) SETTLED.** The CNIL's final sanction against **KASPR** — restricted committee
deliberation **no. SAN-2024-020, 5 December 2024, €240,000** — found breaches of GDPR
**Art. 6** (no lawful basis), **Art. 5(1)(e)** (storage limitation — retention renewed for
five years on each data update), **Arts. 12 and 14** (transparency; KASPR began notifying
people only in 2022, four years after launch, and did so in English to non-English
speakers) and **Art. 15**. The CNIL held that collecting contact details which LinkedIn
users had restricted to 1st- and 2nd-degree connections "exceeded what could reasonably be
expected from people who register on a professional social network", and that a user's
visibility choice "didn't mean that KASPR was authorized to access and collect their
contact details". Injunction: stop the collection, delete the data, inform people in a
language they understand, answer access requests with the actual sources; compliance
deadline **18 June 2025**
([CNIL, "Data scraping: KASPR fined €240,000"](https://www.cnil.fr/en/data-scraping-kaspr-fined-eu240000);
[EDPB news item](https://www.edpb.europa.eu/news/data-scraping-french-supervisory-authority-fined-kaspr-eu240-000_en)).
KASPR's database was ~160 million contacts; the fine was adopted in cooperation with every
other EU supervisory authority, so it is not a French idiosyncrasy.

**(a) SETTLED.** EDPB Guidelines 1/2024 on Art. 6(1)(f), Example 6 (p. 17): a company
printing marketing flyers using faces published online by the data subjects themselves —
"even when the photos were made public by the data subjects themselves, they could not
reasonably expect that their photos would be processed and published by a third party"
([EDPB Guidelines 1/2024, Version 1.0, adopted 8 October 2024](https://www.edpb.europa.eu/system/files/2024-10/edpb_guidelines_202401_legitimateinterest_en.pdf)).
Para. 52: "The fact that certain types of personal data are commonly processed in a given
sector does not necessarily mean that the data subject can reasonably expect such
processing." Para. 53: "the mere fulfilment of the information obligations set out in
Articles 12, 13 and 14 GDPR is not sufficient in itself to consider that the data subjects
can reasonably expect a given processing."

**UNVERIFIED (version):** the PDF I read is headed "Version 1.0, Adopted on 8 October
2024" but every page footer reads "Adopted – version for public consultation". Secondary
commentary refers to a later final "version 2.0". **Source that settles it:** the EDPB's
own guidelines register at edpb.europa.eu (the direct document page returned HTTP 404 on
2026-12-13). Paragraph numbers cited above should be re-checked against the final text
before any of them is relied on in a DPIA.

### 0.2 Legitimate interest is available for B2B prospecting, but it is a three-limb test and limb 2 kills volume

**(a) SETTLED.** CJEU **C-621/22, Koninklijke Nederlandse Lawn Tennisbond, 4 October 2024**
(ECLI:EU:C:2024:857) held that a purely commercial interest can be a legitimate interest
under Art. 6(1)(f), provided it is not contrary to law. I was unable to read the operative
part in primary (curia.europa.eu and EUR-Lex both returned empty bodies or bot challenges
on 2026-12-13 — **UNVERIFIED as to the exact operative wording**; the source that settles
it is EUR-Lex CELEX 62022CJ0621). The ruling is cited as authority for the reasonable-
expectations limb at **para. 55** by the EDPB itself (Guidelines 1/2024, footnotes 59 and
148), which is a verified secondary-of-primary citation.

**(a) SETTLED.** EDPB Guidelines 1/2024 executive summary and paras. 109–121 set the
operative test for marketing:

1. Three **cumulative** conditions: a legitimate interest; **necessity**; and the balance
   not being overridden by the data subject's rights.
2. Para. 110: Recital 47's mention of direct marketing "does not mean that direct
   marketing always constitutes a legitimate interest".
3. Para. 119 (the one that bites on "3x the target"): the controller must ascertain
   "whether the marketing interest pursued cannot reasonably be achieved just as
   effectively by **other means less restrictive**" and "make sure to respect the 'data
   minimisation' principle enshrined in Article 5(1)(c) GDPR".
4. Para. 120: "the balancing test would hardly yield po[s]itive results for intrusive
   profiling and tracking practices for marketing purposes, for example those that involve
   tracking individuals across multiple websites, locations, devices or services."
5. Para. 122: the Art. 21(2) right to object to direct marketing is **unconditional and
   irrespective of the legal basis** — no balancing, no reason required, and the controller
   "should always comply with the objections it receives".

**(a) SETTLED — and this is the one most often missed.** The ePrivacy Directive is *lex
specialis* over the GDPR for electronic marketing, and consent under it **precludes**
reliance on Art. 6(1)(f) entirely (Guidelines 1/2024, paras. 113–117). Para. 117 adds the
sting for B2B: national implementations "may occasionally impose consent requirements that
go beyond those laid down in that Directive (e.g., with respect to direct marketing
**towards professionals**)."

So the lawful-basis question for cold email is **not** answered EU-wide. It is answered
member state by member state.

- **UK:** PECR reg. 22 applies only to "**individual subscribers**" (reg. 22(1), verified in
  primary: [legislation.gov.uk, SI 2003/2426 reg. 22, as made](https://www.legislation.gov.uk/uksi/2003/2426/regulation/22/made)).
  The ICO states you "can email or text any corporate body" but that "**Sole traders and
  some partnerships are treated as individuals**" and need consent or soft opt-in, and that
  soft opt-in "does not apply to prospective customers or new contacts (eg from bought-in
  lists)" ([ICO, Guide to PECR, electronic mail marketing](https://ico.org.uk/for-organisations/direct-marketing-and-privacy-and-electronic-communications/guide-to-pecr/electronic-and-telephone-marketing/electronic-mail-marketing/)).
  The ICO also warns you "may also need to consider data protection implications if you are
  emailing employees at a corporate body who have personal corporate email addresses" — i.e.
  UK GDPR still applies to `firstname.lastname@company.com` even where PECR does not.
- **France:** Art. L.34-5 CPCE requires prior consent for electronic prospecting, **with a
  B2B exception**. The CNIL frames it as: prior consent is **always** required where the
  electronic prospecting is "**sans lien direct avec la profession de la personne
  concernée**" (without a direct link to the person's profession)
  ([CNIL, *Recommandations pour les réutilisateurs de données publiées sur Internet*, June 2024](https://www.cnil.fr/sites/default/files/2024-06/recommandations_reutilisateurs_donnees_publiees_sur_internet.pdf), pp. 43–48 and p. 10).
  So the French B2B carve-out is **content-scoped**, not audience-scoped: emailing an HVAC
  owner about HVAC software may fall in it; emailing the same person about anything else
  does not.

**(c) JUDGEMENT.** Vectorae's existing posture (R-L4: no consumer cold outreach; dataset
leads are licensed contractors) sits inside the narrowest defensible corridor today. Every
one of A–G widens the processing *without* widening the basis. A, C, E and F each
independently threaten limb 2 (necessity) and para. 120 (intrusiveness) of the same
balancing test the current product already depends on. **The risk is not that A–G each add
a new breach; it is that they retrospectively break the balancing test that makes the
*existing* sends lawful.** That is the single most important sentence in this document.

### 0.3 Article 14 is the obligation that enrichment cannot engineer around

**(a) SETTLED — the text.** GDPR Art. 14 applies where personal data "have not been
obtained from the data subject". Verified in primary
([Art. 14 GDPR](https://gdpr-info.eu/art-14-gdpr/)):

- **Art. 14(3)(a):** "within a reasonable period after obtaining the personal data, but at
  the latest within one month".
- **Art. 14(3)(b):** "if the personal data are to be used for communication with the data
  subject, at the latest at the time of the **first communication** to that data subject".
- **Art. 14(3)(c):** "if a disclosure to another recipient is envisaged, at the latest when
  the personal data are first disclosed."
- **Art. 14(2)(f):** the notice must state "from which source the personal data originate,
  and if applicable, whether it came from publicly accessible sources".
- **Art. 14(5)(b)** (the exemption everyone reaches for): the duty does not apply where
  "the provision of such information proves impossible or would involve a **disproportionate
  effort**", and even then "the controller shall take appropriate measures to protect the
  data subject's rights and freedoms and legitimate interests, **including making the
  information publicly available**."

**(a) SETTLED — how regulators actually apply 14(5)(b).** The CNIL's reuser
recommendations (June 2024, pp. 17–18) state the test and then close the door on the
cheap reading:

- "Il faut se garder de tout raisonnement automatique : ce n'est pas parce que les
  personnes sont très nombreuses que le responsable de traitement est systématiquement
  dispensé de l'obligation d'informer" — volume alone never exempts you; intrusiveness is
  the other parameter.
- Worked example, with the authority: extracting social-network profile data (photos,
  schools, employers) to enrich a directory service "ne peut légalement intervenir sans une
  information individuelle préalable" — and **25 million people is not a disproportionate
  effort** given the intrusiveness and the fact that the controller holds contact details
  (**Conseil d'État, arrêt du 12 mars 2014, n° 353193**).
- Recruitment firms recording professional-social-network data to enrich candidate
  databases must give **individual** notice to each person.
- If individual notice is expensive and 14(5)(b) is unavailable, the reuser may have to
  **buy email addresses solely in order to send the Art. 14 notice** — and that purchase
  must itself be lawful, limited to professional contact details, and the data deleted once
  the notice is delivered.
- In all cases the reuser "doit également procéder **systématiquement** à la délivrance
  d'une information publique générale et complète".

**(b) CONTESTED, but trending restrictive — Bisnode (Poland).** UODO fined Bisnode ~€220,000
in March 2019 for declining to send Art. 14 notices to people for whom it had no email
address, holding that a website notice was too passive and that Bisnode should have acted
"in an active manner". The Provincial Administrative Court in Warsaw (December 2019)
**upheld the duty to inform** — "the high cost of sending the information by mail could not
mean that there was a disproportionate effort" — while annulling the fine amount over how
the affected population was counted
([Lexology summary](https://www.lexology.com/library/detail.aspx?g=a10fbec0-8234-41da-9ddb-9cac58c360c6);
[Blake Morgan](https://www.blakemorgan.co.uk/digital-marketing-agency-bisnode-fined-by-the-polish-dpa-for-failing-to-be-transparent-with-data-subjects/)).
**UNVERIFIED:** a single secondary source reports the Supreme Administrative Court
dismissed Bisnode's appeal on 19 September 2023 (III OSK 2538/21), reading 14(5)(b)
restrictively. **Source that settles it:** the NSA judgment on orzeczenia.nsa.gov.pl. I
would not cite the appeal without reading it.

**(c) JUDGEMENT.** The combination of Art. 14(3)(b) and R-L2 gives Vectorae one cheap, real
mitigation that it should take whatever else happens: **the first cold email is itself the
Art. 14 notice deadline**, so the Art. 14 content (identity, purposes, legitimate interest
relied on, categories of data, recipients, **the actual source sites**, profiling logic,
rights, retention) must be reachable from every first-touch email, not just from a privacy
page. Today's footer carries a postal line and an unsubscribe link (`compliance_footer`,
`sequence_engine`) — it does not carry an Art. 14 source disclosure. That is a gap on
`master` already, before any of A–G. It is also the *only* Art. 14 mitigation that scales,
because the notice rides on a message you were sending anyway.

---

## A. Source 3× the lead target

### Exposure

**(a) SETTLED.** Collecting three times as many people's data for the same number of
intended contacts is a direct data-minimisation question under **GDPR Art. 5(1)(c)**
(adequate, relevant and **limited to what is necessary**) and a necessity question under
Art. 6(1)(f) limb 2. EDPB Guidelines 1/2024 para. 119 is explicit that the controller must
ask whether the marketing interest "cannot reasonably be achieved just as effectively by
other means less restrictive" and "make sure to respect the 'data minimisation' principle".

**(c) JUDGEMENT.** 3× over-sourcing is the textbook failure of limb 2: by construction, the
same outcome *is* achievable with 1× (that is what the system does today), so the extra 2×
is processing whose necessity cannot be shown. The usual defence — "we need the surplus
because enrichment fails on most rows" — is an argument that the *pipeline* is inefficient,
not that the *processing* is necessary, and it is contradicted by the repo's own measured
figures (GAP-LV-01: 451 of 542 leads dropped `no_email_found`, which was a provider fault,
not a reason to triple intake).

**(a) SETTLED — the Art. 14 cost scales with it.** Art. 14 attaches on **obtaining**, not
on contacting (Art. 14(3)(a), one month). So 3× sourcing creates 3× Art. 14 notice
obligations, of which only the contacted third can be discharged by the first-touch email
under Art. 14(3)(b). The uncontacted 2× are bare one-month obligations with no outbound
message to ride on — exactly the Bisnode fact pattern.

**(a) SETTLED — DPIA.** Art. 35(1) requires a DPIA where processing is "likely to result in
a high risk", and Art. 35(3)(a) names systematic and extensive evaluation of personal
aspects based on automated processing, including profiling, on which decisions are based.
Vectorae scores every lead (F-P-T-A) and the score gates enrolment. **(c) JUDGEMENT:** at
3× volume plus B/C/E enrichment this is squarely in Art. 35(3)(a) territory and a DPIA
is not optional; the CNIL's reuser recommendations list "la nécessité potentielle d'une
AIPD" for exactly this activity (p. 43).

**(b) CONTESTED.** Whether volume alone can tip an otherwise-passing balancing test. EDPB
para. 119 says "The scale of the processing at issue, as well as its impact on the data
subject … must also be taken into account", which is a factor, not a threshold. No
authority I found gives a number.

### Primary sources (with dates)

- GDPR Arts. 5(1)(c), 6(1)(f), 14(3), 35(1), 35(3)(a) — Regulation (EU) 2016/679
  (applicable 25 May 2018). [Art. 14 text](https://gdpr-info.eu/art-14-gdpr/).
- EDPB Guidelines 1/2024, paras. 110, 119, 120 — adopted 8 October 2024 (version caveat at
  §0.1). [PDF](https://www.edpb.europa.eu/system/files/2024-10/edpb_guidelines_202401_legitimateinterest_en.pdf).
- CNIL, *Recommandations pour les réutilisateurs de données publiées sur Internet*, June
  2024, pp. 17–18, 43–48. [PDF](https://www.cnil.fr/sites/default/files/2024-06/recommandations_reutilisateurs_donnees_publiees_sur_internet.pdf).
- CNIL SAN-2024-020 (KASPR), 5 December 2024 — Art. 5(1)(e) finding on retention.
  [CNIL](https://www.cnil.fr/en/data-scraping-kaspr-fined-eu240000).
- Conseil d'État, 12 March 2014, n° 353193 — cited by the CNIL for the proposition that 25M
  data subjects is not a disproportionate effort. **(Cited via the CNIL document; I did not
  read the arrêt in primary. UNVERIFIED as to its own reasoning.)**

### Lawful path if any

A multiplier is lawful only if the surplus is **never stored as identifiable lead rows**.
Concretely: source a wider candidate set, evaluate it in-memory or pseudonymised, persist
**only** the rows that pass to contactable status, and delete the rest within the same run
with a logged count. That keeps Art. 5(1)(c) defensible and keeps the Art. 14 population
equal to the contacted population. **A 3× multiplier that writes 3× rows to `leads` has no
lawful path I can identify under Art. 6(1)(f); it would need consent, which cold outbound
does not have.**

### Blocking question for a lawyer

> Can a 3× over-source be justified under Art. 6(1)(f) limb 2 (necessity) and Art. 5(1)(c)
> where the business outcome is demonstrably achievable at 1×, if the surplus rows are
> persisted? If not, is the in-memory / delete-within-run design above sufficient, and does
> transient processing of the surplus still trigger Art. 14(3)(a) for those individuals?

---

## B. Check job posts for every lead (job-board scraping or API reading)

### Exposure

**Two separate exposures: data protection, and contract/ToS.**

**(a) SETTLED — contract.** LinkedIn's User Agreement (**effective 3 November 2025**)
§8.2 forbids, in terms: "Develop, support or use software, devices, scripts, robots or any
other means or processes … to scrape or copy the Services, including profiles and other
data from the Services"; "Use bots or other unauthorized automated methods to access the
Services"; and "Copy, use, display or distribute any information (including content)
obtained from the Services"
([LinkedIn User Agreement](https://www.linkedin.com/legal/user-agreement)). This covers
LinkedIn **Jobs** as part of "the Services". **Vectorae's own R-L3 forbids this
independently of LinkedIn's terms** — so LinkedIn Jobs is out by repo rule, not merely by
risk appetite.

**(a) SETTLED — contract, Indeed.** Indeed's Developer Agreement §3.1(xi) forbids
"scrape, build databases or otherwise create permanent copies of any content of End Users
or Job Seekers" except as the Documentation expressly permits; §3.1(xvii) forbids
retrieving "more information than as a minimum required through a call" and making calls
"not expressly permitted in the Documentation"; §3.1(xii) forbids generating "algorithmic
queries or calls to replace human input"; §2.1: "The decision to grant you API access or
access to an API Key is entirely in Indeed's sole discretion"
([Indeed Developer Agreement](https://docs.indeed.com/legal-terms/developer-agreement), no
stated effective date; footer "©2026 Indeed"). Indeed's public legal terms (**Last Updated:
29 September 2026**) that I could read restrict automation for the Apply flow (§A.3.5) but
the document is ~349k characters and I read only the first 100k — **UNVERIFIED** whether a
general anti-scraping clause sits later in it. **Source that settles it:** indeed.com/legal
read in full, or the regional terms. Multiple secondary monitors report such a clause.

**(c) JUDGEMENT on §3.1(xii):** "algorithmic queries or calls to replace human input" is
precisely what "check job posts for every lead" is. Even with an approved Indeed API key,
this feature as specified appears to breach the agreement it would be built on.

**UNVERIFIED — ZipRecruiter.** ziprecruiter.com/terms returned HTTP 403 on 2026-12-13. I
have **no** verified ZipRecruiter term and will not characterise one. **Source that settles
it:** ziprecruiter.com/terms, read directly or via counsel.

**(a) SETTLED — Greenhouse and Lever are different.** Greenhouse publishes a documented,
**unauthenticated** Job Board API: `GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs`;
only the application-submission endpoint requires Basic Auth; "Requests may be rate limited
for security and traffic reasons"
([Greenhouse Job Board API docs](https://docs.greenhouse.io/job-board.html)).
**(b) CONTESTED / UNVERIFIED — Lever:** the public postings feed
`GET https://api.lever.co/v0/postings/{slug}` is consistently described as keyless and
intended for displaying a company's own jobs, but I could not read Lever's own
`lever/postings-api` documentation or its terms in primary. **Source that settles it:** the
`lever/postings-api` repository and Lever's developer terms.

**(a) SETTLED — robots.txt is not authorisation.** RFC 9309 (Standards Track, **September
2022**) is explicit that the rules are ones "crawlers are requested to honor" and that
"These rules are **not a form of access authorization**"; it also requires that where
robots.txt is unreachable the crawler "assume complete disallow"
([RFC 9309](https://www.rfc-editor.org/rfc/rfc9309.html)). **(c) JUDGEMENT:** so
compliance with robots.txt is necessary hygiene and evidence of good faith, and is **not** a
defence to a ToS claim or a GDPR claim.

**(a) SETTLED — data protection.** A job post tied to a named company is often not personal
data; but the inference Vectorae wants from it — "this company is hiring, therefore this
*named person* is a better prospect, therefore score them higher and mail them" — attaches
the signal to an identifiable individual and becomes profiling of that individual
(Art. 4(4)). Art. 14(2)(f) then requires the notice to name job boards as a source, and
Art. 14(2)(g)/Art. 13(2)(f) require meaningful information about the profiling logic.

### Primary sources (with dates)

- LinkedIn User Agreement §8.2, effective 3 November 2025. [linkedin.com/legal/user-agreement](https://www.linkedin.com/legal/user-agreement).
- Indeed Developer Agreement §§2.1, 3.1(xi), (xii), (xvii), ©2026. [docs.indeed.com](https://docs.indeed.com/legal-terms/developer-agreement).
- Indeed legal terms, Last Updated 29 September 2026 (partially read). [indeed.com/legal](https://www.indeed.com/legal?hl=en).
- Greenhouse Job Board API documentation (undated page, read 2026-12-13). [docs.greenhouse.io/job-board.html](https://docs.greenhouse.io/job-board.html).
- RFC 9309, Robots Exclusion Protocol, Standards Track, September 2022. [rfc-editor.org](https://www.rfc-editor.org/rfc/rfc9309.html).
- CNIL reuser recommendations, June 2024, p. 42: API access is preferred over scraping
  precisely because it targets the data and respects publisher opposition.

### Lawful path if any

**Yes, a narrow one.** Restrict B to **ATS-hosted public job boards that publish a
documented unauthenticated read API** — Greenhouse confirmed; Lever pending verification —
plus a company's **own careers page** fetched through `safe_fetch` (R-L7) with robots.txt
honoured, conditional requests, a declared User-Agent, and a hard per-host rate limit.
Explicitly exclude LinkedIn (R-L3), Indeed, and ZipRecruiter unless and until a written,
signed API agreement exists that permits per-lead lookups and does not forbid "algorithmic
queries … to replace human input". Treat the job-post signal as **company-level** and keep
it off the individual's profile row where you can.

Note two repo-specific constraints: a job post reaching a copy prompt is untrusted text and
must pass `prompt_safety` (R-L5); and a job-post-derived claim in an email body is exactly
the shape `generated_copy_guard.check_research` exists to catch (M-86, GAP-OUT-07) — "I saw
you're hiring a service manager" is a *true* research claim only if the system actually
read it, and a *false* one if the lookup failed and the model filled the gap.

### Blocking question for a lawyer

> Does reading a company's Greenhouse/Lever public job feed and attaching the result to a
> named individual's prospect record constitute profiling requiring disclosure under
> Art. 14(2)(f)–(g), and does Indeed Developer Agreement §3.1(xii) ("algorithmic queries or
> calls to replace human input") prohibit per-lead automated job lookups even under an
> approved API key?

---

## C. Open every lead's website and detect "website problems"

**This is the behaviour whose legal character changes most sharply depending on one
unspecified word: what "detect problems" means.** Fetching a homepage and measuring its
load time is ordinary crawling. Probing for software versions, open paths, misconfigured
endpoints or known CVEs is a **vulnerability scan of a third party's system without
authorisation**. The request as written does not say which, and the two sit on opposite
sides of a criminal statute.

### Exposure

**(a) SETTLED — US, CFAA, for *public page reading*.** *Van Buren v. United States*, 593
U.S. 374 (2021) narrowed "exceeds authorized access"; on remand the Ninth Circuit in
*hiQ Labs v. LinkedIn* (**April 2022**) held that scraping publicly accessible data is
likely not access "without authorization" under the CFAA, reasoning that no authorisation
is required to visit a public website
([EFF](https://www.eff.org/deeplinks/2022/04/scraping-public-websites-still-isnt-crime-court-appeals-declares);
[Proskauer](https://newmedialaw.proskauer.com/2022/04/21/taking-cue-from-the-supreme-courts-van-buren-decision-ninth-circuit-releases-new-opinion-holding-scraping-of-publicly-available-website-data-falls-outside-of-cfaa/)).

**(a) SETTLED — and the sting in the tail.** hiQ then **lost**: in November 2022 the
district court found hiQ had breached LinkedIn's User Agreement, and in December 2022 the
parties entered a consent judgment with a permanent injunction against hiQ scraping
LinkedIn, a **$500,000 judgment**, and hiQ's agreement to liability for **trespass to
chattels** and misappropriation
([Wikipedia, HiQ Labs v. LinkedIn](https://en.wikipedia.org/wiki/HiQ_Labs_v._LinkedIn),
secondary; [Privacy World](https://www.privacyworld.blog/2022/04/hiq-labs-v-linkedin/)).
**(c) JUDGEMENT:** "not a federal crime" is not "lawful". Contract and tort remain fully
live, and trespass to chattels is the tort that attaches to *volume and burden* — which is
exactly what a per-lead scan at 3× sourcing creates.

**(b) CONTESTED, and the most serious finding in this section — UK Computer Misuse Act
1990 s.1.** Section 1 requires (i) causing a computer to perform a function with intent to
secure access, (ii) that the access is unauthorised, and (iii) knowledge of that. No
security measure need be bypassed and no harm need follow. A peer-reviewed analysis in
*SCRIPT-ed* (University of Edinburgh) concludes that scanning "to determine whether or not
a computer is vulnerable probably does constitute 'access'" and for an external computer
"is unlikely to be explicitly 'authorised'", distinguishing passive checks from active
probes — its tentative conclusion is that NTP-reflection scanning should be lawful but
Heartbleed testing "probably is not"
([Can CSIRTs Lawfully Scan for Vulnerabilities?, SCRIPT-ed](https://journals.ed.ac.uk/script-ed/article/view/11458)).
It also notes *R v Cuthbert*, where a **single** directory-traversal request (`../`) was
held unauthorised and produced a s.1 conviction, and that there is **no statutory
good-faith research defence** in the Act. **(c) JUDGEMENT:** a feature that sends `../`,
`/wp-admin`, `/.env`, `/.git/config` or a version probe to 22,500 strangers' servers a week
is, on this analysis, 22,500 potential s.1 offences a week. The CyberUp campaign exists
because this is a real and unreformed problem, not a theoretical one.

**UNVERIFIED — EU.** Directive 2013/40/EU on attacks against information systems
(illegal access, Art. 3) has an equivalent "without right" element implemented in each
member state's criminal code; my searches returned nothing on its application to scanning.
**Source that settles it:** Directive 2013/40/EU Art. 3 and the implementing provision in
each target member state (e.g. §202a StGB in Germany, Art. 323-1 Code pénal in France).
This is a question for local criminal counsel, not for me.

**(a) SETTLED — data protection, small but real.** Fetching a sole trader's site returns
personal data (the trader is the business). More importantly, storing a verdict such as
"this person's website is broken / insecure" is an **evaluation of an identifiable
individual** and feeds the score that gates the send — profiling again, and a negative
judgement held about a person who never asked for it and does not know it exists.

**(a) SETTLED — repo rule.** R-L7 requires user-supplied URLs to be fetched only through
`app/services/safe_fetch.py`. A per-lead website opener is the single largest SSRF surface
the product would have. Lead-supplied and page-returned text is untrusted and must pass
`prompt_safety` (R-L5) before reaching any model that writes copy about it.

### Primary sources (with dates)

- *Van Buren v. United States*, 593 U.S. 374 (3 June 2021).
- *hiQ Labs, Inc. v. LinkedIn Corp.*, 9th Cir., 18 April 2022 (CFAA holding); N.D. Cal.
  November 2022 (breach of contract); consent judgment December 2022. Secondary citations
  above; **UNVERIFIED in primary** — source that settles it: 31 F.4th 1180 (9th Cir. 2022)
  and the N.D. Cal. docket.
- Computer Misuse Act 1990 s.1 (UK). Academic analysis: *SCRIPT-ed* (Edinburgh), undated on
  the pages read. [script-ed.org](https://journals.ed.ac.uk/script-ed/article/view/11458).
- RFC 9309 §"not a form of access authorization", September 2022.
- Directive 2013/40/EU Art. 3 — **not read**.

### Lawful path if any

A **narrow, non-invasive, consented-by-design** version exists:

1. **Only** `GET /` and documents the site itself links or serves publicly (`robots.txt`,
   `sitemap.xml`), through `safe_fetch`, honouring robots.txt per RFC 9309, with a declared
   User-Agent naming the product and a contact URL, conditional requests, one concurrent
   request per host, and a per-host daily cap.
2. **Only** observations derivable from that one response: HTTPS present/absent, certificate
   validity and expiry, HTTP status, redirect chain, response time, `<title>`/`meta
   viewport` presence, mobile-viewport tag, page weight. These are properties of a document
   the server volunteered.
3. **Never** path enumeration, version fingerprinting, CVE matching, form submission, login
   attempts, admin-path probing, port scanning, or anything that would appear in the target's
   logs as an attack signature.
4. An **allowlist of checks in code**, structurally incapable of expansion by configuration
   — because the failure mode here is someone adding "and check for an exposed .env" in a
   later sprint.
5. Keep the verdict at **company** level and out of the individual's profile row.

**The specified behaviour — "detect website problems" with no bound — has no lawful path.
The bounded version above does.** The difference is not a matter of degree.

### Blocking question for a lawyer

> Does an automated, unsolicited check of a third party's web server go beyond "access …
> authorised" for the purposes of Computer Misuse Act 1990 s.1 and the equivalent
> "without right" element in Directive 2013/40/EU as implemented in our target member
> states, if it is limited to `GET /` and publicly served documents? Where exactly is the
> line, and does telling the recipient about the result in a cold email change the analysis?

---

## D. Search for a domain where the lead has no website

### Exposure

**(a) SETTLED — this is the lowest-risk item of the seven.** Resolving a business name to a
domain uses a search engine or a public registry and produces a company attribute, not
usually a new personal-data category.

**(c) JUDGEMENT — but two real risks, both already in the repo's own history.**

1. **False attribution.** Attaching the wrong domain to a person and then mailing them at
   an address derived from it processes **inaccurate** personal data (Art. 5(1)(d),
   accuracy) and can mail a stranger. The repo has already lived this: GAP-LV-04 —
   `jandmelectrical.co.uk` was accepted for a Dallas contractor because name matching ran
   without any geography check. The fix (M-57, `geography_allows`) made the lead's own
   geography authoritative, then the strategy's ICP, **then nothing — and nothing ALLOWS**,
   writing `basis: "none"` to the row. GAP-LV-17 records the residual in the repo's own
   words: a lead can become mailable "with no country established anywhere, so no
   GDPR/CASL basis can be shown for it after the fact", and the chosen option's own
   description called it the weakest compliance position. **Scaling D to every
   website-less lead multiplies the `basis: "none"` population.**
2. **Guessed addresses.** If domain discovery feeds pattern-guessed mailboxes
   (`firstname@domain`), that edges toward **15 U.S.C. §7704(b)(1)(A)(ii)** — aggravated
   violation where the address was "generated by an automated means that generates possible
   electronic mail addresses by combining names, letters, or numbers into numerous
   permutations"
   ([15 U.S.C. §7704](https://www.law.cornell.edu/uscode/text/15/7704)) — and Singapore's
   Spam Control Act Part 2 (dictionary attack and address-harvesting software), where
   "dictionary attack" is defined in s.2 in materially identical terms
   ([SSO, SCA 2007](https://sso.agc.gov.sg/Act/SCA2007)). **(b) CONTESTED** whether a single
   pattern guess verified by an email-verification provider is a "dictionary attack"; the
   statutory words are "numerous permutations", which a one-shot guess is not, but a
   waterfall that tries several patterns per lead is harder to defend.

Also note §7704(b)(1)(A)(i): aggravated liability where the sender knew or fairly should
have known the address "was obtained using an automated means from an Internet website …
operated by another person" where that site posted a notice barring such transfers. **That
is a US statutory hook onto the terms-of-service question** — it makes a site's
anti-harvesting notice legally operative under CAN-SPAM, not merely contractual.

### Primary sources (with dates)

- 15 U.S.C. §7704(b)(1)(A)(i)–(ii) (CAN-SPAM Act of 2003). [Cornell LII](https://www.law.cornell.edu/uscode/text/15/7704).
- Spam Control Act 2007 (Singapore) s.2 ("dictionary attack", "address-harvesting
  software"), Part 2 s.9; current version as at 14 December 2026. [SSO](https://sso.agc.gov.sg/Act/SCA2007).
- GDPR Art. 5(1)(d) (accuracy).
- Repo: GAP-LV-04, GAP-LV-17, M-57, `docs/features/domain-geography.md`.

### Lawful path if any

**Yes.** Require a corroborating signal before a discovered domain becomes mailable — the
existing `names_match` plus `geography_allows` chain is the right shape. Two changes:
(i) refuse to mail where `enrichment_json["domain_lookup"]["geography"]["basis"] == "none"`
rather than merely recording it, which closes GAP-LV-17 instead of auditing it; (ii) never
pattern-generate more than one candidate mailbox per lead, and verify every candidate
before use.

### Blocking question for a lawyer

> Is a lead whose geography basis is recorded as `"none"` mailable at all, given that no
> GDPR Art. 6 territorial analysis and no CASL/PDPA applicability analysis can be performed
> for it? And does a multi-pattern email-address waterfall constitute generating addresses
> "by combining names, letters, or numbers into numerous permutations" under
> §7704(b)(1)(A)(ii)?

---

## E. Deep enrichment of social-media profiles AND activity, for every lead, stored with a backup

**This is the single highest-exposure item in A–G on data-protection grounds, and it is the
one with a named, recent, cooperated-on EU fine for materially the same conduct.**

### Exposure

**(a) SETTLED — there is a decided case on exactly this.** CNIL SAN-2024-020 (KASPR,
5 December 2024, €240,000) — see §0.1. The conduct fined was: a browser extension and
service that collected professional-network contact details and sold them for B2B
prospecting, with a ~160M-contact database. Findings: **Art. 6** (collection exceeded the
reasonable expectations of people who register on a professional social network),
**Art. 5(1)(e)** (retention auto-renewed five years on each update, so people who changed
jobs had data kept disproportionately long), **Arts. 12 and 14** (notification began four
years late, in a language the recipients did not necessarily read), **Art. 15** (telling
access requesters only that data came from "publicly accessible sources").
Behaviour E is this, inside Vectorae, at the direction of the operator.

**(a) SETTLED — "activity" is worse than "profile".** EDPB Guidelines 1/2024 para. 120:
the balancing test "would hardly yield po[s]itive results for intrusive profiling and
tracking practices for marketing purposes, for example those that involve **tracking
individuals across multiple websites, locations, devices or services**". Collecting a named
prospect's posts, likes and comments across platforms is, on the face of it, the described
conduct.

**(a) SETTLED — special category risk.** Art. 9(1) prohibits processing data revealing
racial or ethnic origin, political opinions, religious or philosophical beliefs, trade
union membership, health, sex life or sexual orientation, absent an Art. 9(2) condition.
Social-media **activity** is, empirically, where those revelations live. Art. 9(2)(e)
("manifestly made public by the data subject") is the only candidate condition, and
**(b) CONTESTED** whether a public post can be "manifestly made public" for the purpose of
a third party's commercial database — the CJEU has read Art. 9 broadly (e.g. the indirect-
revelation reasoning in C-184/20 *Vyriausioji tarnybinės etikos komisija*, 1 August 2022;
**UNVERIFIED in primary**, source that settles it: ECLI:EU:C:2022:601). The CNIL's own
scraping guidance requires controllers to "limiter le risque de recueil de données
sensibles" at keyword/category selection and to "supprimer toute donnée non pertinente,
quel que soit son niveau de sensibilité, dès qu'elle est identifiée comme telle" — i.e. an
affirmative duty to design against it and purge it (June 2024 recommendations, pp. 42–43).

**(a) SETTLED — platform terms, and there is no lawful API for the specified behaviour.**

| Platform | Term | Lawful read API for a *named third party's* profile + activity? |
|---|---|---|
| LinkedIn | UA §8.2 (eff. 3 Nov 2025): no software/scripts/robots to scrape or copy "profiles and other data"; no bots; no copying information obtained from the Services | **No.** And forbidden to Vectorae by R-L3 regardless |
| Facebook / Instagram | Meta Terms of Service §3.2 (eff. 1 January 2025): "You may not access or collect data from our Products using automated means (without our prior permission)"; also no circumventing technological measures | **Partial, and not for this.** `business_discovery` returns data on **Business or Creator** accounts only, excludes personal accounts and age-gated accounts, requires a Facebook User access token with `instagram_basic`, `instagram_manage_insights`, `pages_read_engagement` tied to **your own** professional account, and returns counts rather than content |
| X / Twitter | **UNVERIFIED** — x.com/en/tos returned HTTP 402 and help.x.com 403 on 2026-12-13. Secondary sources consistently report the current terms (reported effective 9 October 2026) prohibit crawling or scraping "in any form" without prior written consent, and that the former robots.txt carve-out was removed in the 29 September 2023 terms | **UNVERIFIED.** Source that settles it: x.com/en/tos and the X Developer Agreement |

Sources: [LinkedIn UA](https://www.linkedin.com/legal/user-agreement);
[Meta Terms of Service](https://www.facebook.com/terms.php);
[Instagram `business_discovery` reference](https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/business_discovery).

**(c) JUDGEMENT.** Taking the three together: **there is no lawful API path for "check
social media profiles and activity of all leads".** Meta's only third-party read endpoint
covers professional accounts, is keyed to a token the *operator* holds for their *own*
account, and returns metrics rather than the activity stream the feature wants. LinkedIn
offers nothing and is barred by R-L3. X is unverified but reported closed. The remaining
route is scraping, which every one of the three forbids by contract — and which the CNIL
has now fined, in cooperation with every other EU authority, for precisely this commercial
purpose.

**(a) SETTLED — "stored with a backup" is a separate, additive problem.** Art. 5(1)(e)
(storage limitation) and Art. 17 (erasure) reach backups. The ICO: where a valid erasure
request is received and no exemption applies, "you must erase data from backup systems as
well as live systems"; "The key issue is to put the backup data 'beyond use', even if it
cannot be immediately overwritten"; and you "must be absolutely clear with individuals as
to what will happen to their data when their erasure request is fulfilled, **including in
respect of backup systems**"
([ICO, right to erasure](https://ico.org.uk/for-organisations/uk-gdpr-guidance-and-resources/individual-rights/individual-rights/right-to-erasure/)).
**(c) JUDGEMENT:** a *purpose-built* enrichment backup — as opposed to ordinary disaster-
recovery snapshots on a documented rotation — is the worst possible shape, because it has
no rotation schedule to put data beyond use and no stated retention period. KASPR's
Art. 5(1)(e) finding was about retention renewal; a permanent enrichment archive is that
defect made structural. **Note also GAP-SEC-04 (unmerged):** retired encryption keys must
be kept for unsubscribe links in delivered mail, so Vectorae already has an unresolved
"how long must we keep key material" question; adding a permanent activity archive
compounds it.

**(a) SETTLED — Art. 22.** If the enrichment feeds an automated score that *alone*
determines whether a person is contacted, Art. 22(1) is in play. The CNIL's reuser
recommendations list Art. 22 alongside L.34-5 CPCE as a provision that **mandates consent**
(June 2024, p. 10). **(b) CONTESTED** whether receiving a cold email is a decision
producing "legal effects … or similarly significantly affects" the person — my own view is
probably not, but the F-P-T-A score also gates nothing else today, so the question is live
only if enrichment-driven scoring ever gates something consequential.

### Primary sources (with dates)

- CNIL deliberation SAN-2024-020 (KASPR), 5 December 2024; compliance deadline 18 June
  2025; €10,000/day penalty for delay. [CNIL (EN)](https://www.cnil.fr/en/data-scraping-kaspr-fined-eu240000) ·
  [EDPB](https://www.edpb.europa.eu/news/data-scraping-french-supervisory-authority-fined-kaspr-eu240-000_en).
- EDPB Guidelines 1/2024, paras. 52, 53, 120, Example 6 — adopted 8 October 2024 (version
  caveat). [PDF](https://www.edpb.europa.eu/system/files/2024-10/edpb_guidelines_202401_legitimateinterest_en.pdf).
- CNIL reuser recommendations, June 2024, pp. 10, 17–18, 42–43, 48. [PDF](https://www.cnil.fr/sites/default/files/2024-06/recommandations_reutilisateurs_donnees_publiees_sur_internet.pdf).
- GDPR Arts. 5(1)(e), 9(1), 9(2)(e), 14(2)(f), 17, 22.
- ICO, right to erasure guidance (backups). [ico.org.uk](https://ico.org.uk/for-organisations/uk-gdpr-guidance-and-resources/individual-rights/individual-rights/right-to-erasure/).
- LinkedIn User Agreement §8.2, effective 3 November 2025.
- Meta Terms of Service §3.2, effective 1 January 2025.
- Instagram Platform `business_discovery` reference (read 2026-12-13).

### Lawful path if any

**For "activity": none that I can identify.** Not by API (no platform offers one for a
named third party's activity stream), not by scraping (contractually forbidden on all three;
fined by the CNIL for this exact commercial purpose), and not by consent (cold prospects
have given none).

**For "profile": one narrow path exists, and it is not what was asked for.** A lead's
**own** public company page or professional profile *URL*, recorded as an identifier without
copying content, plus whatever the lead's own website states about them, is defensible.
Vectorae already has a lawful LinkedIn posture (R-L3 / M-7: L0 assisted human tasks and L3
consent import) and should not widen it.

**For "backup": delete the word.** Enrichment data should live in the ordinary database
under a stated retention period with a documented deletion job, covered by ordinary
disaster-recovery snapshots on a published rotation, with the erasure path tested against
those snapshots and the rotation window disclosed to data subjects per the ICO guidance.

### Blocking questions for a lawyer

> 1. In light of CNIL SAN-2024-020, is there **any** Art. 6(1)(f) basis on which a cold-
>    outbound product may collect and store a named prospect's social-media activity, given
>    that the EDPB treats cross-service tracking for marketing as hardly ever passing the
>    balancing test?
> 2. Can Art. 9(2)(e) ("manifestly made public") ever ground a commercial prospecting
>    database's retention of public posts that incidentally reveal Art. 9(1) categories, and
>    what purge duty attaches if not?
> 3. Does a purpose-built enrichment backup satisfy Art. 5(1)(e) and the Art. 17 erasure
>    duty as the ICO construes it, and what retention period would counsel defend?

---

## F. Send ≥ 22,500 cold emails per week

22,500/week is ~3,214/day, or ~5,357/day on a five-day week. That is the scale at which
every per-message obligation becomes a systems requirement and every per-recipient
jurisdictional question becomes unanswerable by hand.

### Exposure

**(a) SETTLED — CAN-SPAM, per message.** 15 U.S.C. §7704 requires of **every** commercial
electronic mail message
([Cornell LII, 15 U.S.C. §7704](https://www.law.cornell.edu/uscode/text/15/7704)):

- **§7704(a)(1):** header information must not be "materially false or materially
  misleading".
- **§7704(a)(2):** no subject heading the sender knows "would be likely to mislead a
  recipient".
- **§7704(a)(3)(A):** "a functioning return electronic mail address or other Internet-based
  mechanism, clearly and conspicuously displayed", which under (a)(3)(A)(ii) must remain
  "capable of receiving such messages or communications for no less than **30 days** after
  the transmission of the original message".
- **§7704(a)(4)(A):** unlawful to send more than **10 business days** after receipt of an
  opt-out request; (a)(4)(A)(iv) also forbids selling, leasing or exchanging that address.
- **§7704(a)(5)(A):** clear and conspicuous identification that the message is an
  advertisement or solicitation; clear and conspicuous notice of the opportunity to decline;
  and "**a valid physical postal address of the sender**".
- **§7704(a)(5)(B):** the consent exception disapplies **only (A)(i)** — the
  advertisement identifier — "if the recipient has given prior affirmative consent to
  receipt of the message". **The opt-out notice and the postal address are never excused.**

FTC guidance confirms the 10-business-day and 30-day mechanics and that a sender may not
require a fee, extra information beyond the address and opt-out preference, or more than a
reply or a single web page
([FTC, CAN-SPAM Act: A Compliance Guide for Business](https://www.ftc.gov/business-guidance/resources/can-spam-act-compliance-guide-business);
[16 CFR Part 316 rulemaking, 73 FR 29654, 21 May 2008](https://www.federalregister.gov/documents/2008/05/21/E8-11394/definitions-and-implementation-under-the-can-spam-act)).

**(a) SETTLED — repo status on the postal address.** GAP-OPS-01 and GAP-OPS-04 are open:
the postal line in every footer is one deployment-wide `settings.sender_identity` string,
the production address itself is recorded as unknown, and no lawyer has reviewed whose
address a client campaign must carry. A live example is in the register: one agency's mail
went out under **two different** addresses (New York on 2026-11-26, Atlanta on 2026-12-09).
**(c) JUDGEMENT:** §7704(a)(5)(A)(iii) says "a valid physical postal address **of the
sender**". Shipping 22,500/week against an address that has not been confirmed valid, and
which may not be the sender's, is a per-message statutory violation multiplied by 22,500.
**This blocks F on its own, before any new behaviour is built.**

**(a) SETTLED — EU/UK, the volume makes the territorial question unanswerable.** ePrivacy
Art. 13 as implemented: UK PECR reg. 22 protects "individual subscribers" only, so sole
traders and some partnerships need consent or soft opt-in (ICO, above) — and the repo's
own dataset is **licensed trade contractors**, among whom sole proprietors are common. The
call-sheet work on the unmerged branch measured roughly **4 rows in 10** as `Sole Owner`
(GAP-CALL-01). **(c) JUDGEMENT:** at 22,500/week nobody is checking entity type per
recipient, so the system would be mailing a large population of UK/EU sole traders who are
legally individuals, without consent. Combine that with GAP-LV-17's `basis: "none"` leads,
for whom no country is established at all, and the exposure is not theoretical.

**(a) SETTLED — Singapore.** The Spam Control Act's bulk threshold is **more than 100
messages with the same or similar subject matter in 24 hours** (s.6(1)(a)), or 1,000 in 30
days, or 10,000 in a year. 22,500/week clears all three by orders of magnitude. The Second
Schedule then requires, for every unsolicited commercial electronic message: an unsubscribe
facility, and specifically for email "an email address to which the recipient may submit an
unsubscribe request" (para. 2(2)); a clear and conspicuous statement about it, **in
English** (para. 2(4)); and that the address be valid and capable of receiving requests "at
all times during a period of at least **30 days**" and be "**legitimately obtained**"
(para. 2(5)). The Act bites on any message with a "Singapore link" (s.7(2)), which includes
the recipient being physically in Singapore when the message is accessed — so a single
Singapore-resident recipient brings the Act in
([SSO, Spam Control Act 2007, current version as at 14 December 2026](https://sso.agc.gov.sg/Act/SCA2007)).
**UNVERIFIED:** whether the Second Schedule still requires an `<ADV>` subject-line label and
what the header-accuracy paragraph says — the page truncated and the PDPC advisory
guidelines page returned empty on 2026-12-13. **Source that settles it:** Second Schedule
paras. 3–5, and the PDPC's Advisory Guidelines on the Spam Control Act.

**(a) SETTLED — CASL is the strictest of the four and 22,500/week makes it acute.** CASL
s.6 prohibits sending a commercial electronic message to an electronic address without
consent (express or implied) and without the prescribed identification and unsubscribe
mechanism. The implied-consent route Vectorae would rely on is **conspicuous publication**
(s.10(9)(b)), and the CRTC has narrowed it in terms: the exemption "does **not** provide
persons sending CEMs with a broad licence to contact any electronic address they find
online"; rather it "provides for circumstances in which consent can be implied by such
publication, to be evaluated on a **case-by-case basis**"; and a third party reposting or
selling the address does not create implied consent, "because in that instance neither the
account holder nor the message recipient would be publishing the address, or be causing it
to be published"
([CRTC, FAQs about Canada's Anti-Spam Legislation](https://crtc.gc.ca/eng/com500/faq500.htm)
— **quoted via search-result extraction; the page returned HTTP 403 to direct fetch on
2026-12-13. UNVERIFIED as to full context; source that settles it is that CRTC page**).
The statutory conditions are reported as: the address was published by the recipient or at
their direction; the publication carries no statement refusing unsolicited messages; and the
message is relevant to the person's business role. **UNVERIFIED in primary** —
laws-lois.justice.gc.ca and canlii.org both refused automated fetch on 2026-12-13.
**Source that settles it:** S.C. 2010, c. 23, ss. 6 and 10(9).

**(c) JUDGEMENT on CASL.** "Case-by-case" and "relevant to the person's business role" are
not satisfiable at 3,214 messages a day by a system that cannot show, per recipient, that
*that* person published *that* address, that the page carried no refusal statement, and
that the offer relates to their role. A dataset-sourced licence-registry address almost
certainly fails the first limb — the licensing authority published it, not the licensee.
CASL also carries administrative monetary penalties up to CAD $1,000,000 for individuals
and $10,000,000 for organisations (**UNVERIFIED in primary**, s. 20(4)).

**(a) SETTLED — deliverability is a compliance control, not just an ops metric.** Google's
sender requirements apply to anyone sending **more than 5,000 messages per day to Gmail
accounts**; bulk senders must authenticate with SPF, DKIM **and** DMARC, keep the Postmaster
Tools spam rate **below 0.30%** (Google advises staying under 0.10%), publish valid forward
and reverse DNS, use TLS, and support **one-click unsubscribe** with `List-Unsubscribe-Post:
List-Unsubscribe=One-Click` and a `List-Unsubscribe` URL per **RFC 8058** and RFC 2369.
Requirements took effect **1 February 2024**; TLS was added December 2023
([Google, Email sender guidelines](https://support.google.com/a/answer/81126)). **(c)
JUDGEMENT:** 22,500/week will routinely exceed 5,000/day to Gmail during catch-up sweeps
even if the weekly average does not. R-L2 already mandates RFC 8058 one-click, so that half
is covered; the 0.30% spam-rate ceiling is the binding constraint, and at this volume a
single bad cohort of ~68 complaints in a day breaches it.

**(a) SETTLED — and the repo cannot currently see the complaints.** The sender picker is
custom SMTP first, then Microsoft 365, then Gmail (M-70, GAP-OUT-19, microsoft365-send).
Reply/bounce reading for custom SMTP (GAP-OUT-19) and Microsoft 365 (GAP-OUT-22) is built
but **unmerged**. The Microsoft 365 work also found 102 messages recorded as `sent`, `0`
failed, whose `550 5.7.708` "poor sender reputation" notices sat unread — i.e. the system
reported success on mail the receiving side refused. **(c) JUDGEMENT:** you cannot operate
a 0.30% complaint ceiling, a 10-business-day opt-out clock, or an R-L2 unsubscribe-by-reply
path on channels whose inbound mail you do not read. **F is not shippable until GAP-OUT-19
and GAP-OUT-22 are merged and verified live.**

### Primary sources (with dates)

- 15 U.S.C. §§7702(2)(A), 7702(17)(A), 7704(a)(1)–(5), 7704(b)(1) — CAN-SPAM Act of 2003.
  [LII §7702](https://www.law.cornell.edu/uscode/text/15/7702) ·
  [LII §7704](https://www.law.cornell.edu/uscode/text/15/7704).
- 16 CFR §§316.2–316.3 (primary-purpose rule). [LII 16 CFR 316.3](https://www.law.cornell.edu/cfr/text/16/316.3) ·
  [73 FR 29654, 21 May 2008](https://www.federalregister.gov/documents/2008/05/21/E8-11394/definitions-and-implementation-under-the-can-spam-act).
- FTC, *CAN-SPAM Act: A Compliance Guide for Business*. [ftc.gov](https://www.ftc.gov/business-guidance/resources/can-spam-act-compliance-guide-business).
- PECR 2003 (SI 2003/2426) reg. 22. [legislation.gov.uk](https://www.legislation.gov.uk/uksi/2003/2426/regulation/22/made).
  ICO Guide to PECR, electronic mail marketing. [ico.org.uk](https://ico.org.uk/for-organisations/direct-marketing-and-privacy-and-electronic-communications/guide-to-pecr/electronic-and-telephone-marketing/electronic-mail-marketing/).
- Directive 2002/58/EC Art. 13 — **not read in primary** (EUR-Lex refused automated fetch
  2026-12-13); relied on via EDPB Guidelines 1/2024 paras. 114–117 and the UK/French
  implementations. Source that settles it: CELEX 32002L0058.
- Spam Control Act 2007 (Singapore) ss. 2, 5(2), 6, 7, Second Schedule para. 2; current
  version as at 14 December 2026. [SSO](https://sso.agc.gov.sg/Act/SCA2007).
- CASL, S.C. 2010, c. 23 ss. 6, 10(9) — **not read in primary**. CRTC FAQ — quoted via
  search extraction, direct fetch 403. [crtc.gc.ca](https://crtc.gc.ca/eng/com500/faq500.htm).
- Google, Email sender guidelines (requirements effective 1 February 2024). [support.google.com](https://support.google.com/a/answer/81126).
- RFC 8058 (one-click unsubscribe), RFC 2369.
- Repo: GAP-OPS-01, GAP-OPS-04, GAP-OUT-19, GAP-OUT-22, GAP-CALL-01, GAP-LV-17, R-L2.

### Lawful path if any

A volume increase is lawful only behind **per-jurisdiction gating that the system can
actually evaluate**, which means:

1. **GAP-OPS-01 closed first.** A confirmed, valid postal address per sending account and
   per client, with a lawyer's answer on whose address a client campaign carries. Today's
   single deployment-wide string fails §7704(a)(5)(A)(iii) for every account but one.
2. **Inbound reading merged and verified** for every channel that sends (GAP-OUT-19,
   GAP-OUT-22) — otherwise opt-outs, bounces and complaints are invisible and the 10-day
   clock cannot start.
3. **A per-recipient jurisdiction gate.** Refuse to send where the country is unknown
   (`basis: "none"`), and where the country is CA, refuse unless a per-recipient
   conspicuous-publication record exists naming the page the recipient published. Where the
   country is UK/EU, refuse where the entity is a sole trader or natural person unless
   consent or soft opt-in is on file.
4. **Deliverability as a hard gate, not a dashboard.** Automatic campaign suspension at a
   complaint rate approaching 0.30%, per sending domain.
5. **Volume ramped, not stepped.** The Microsoft 365 work already notes a warm-up ramp as an
   open item (GAP-OUT-22).

### Blocking questions for a lawyer

> 1. Does a single deployment-wide postal address satisfy §7704(a)(5)(A)(iii) ("a valid
>    physical postal address **of the sender**") where the sending account is a different
>    legal person from the deployment operator, and where the campaign is run for an agency's
>    client? (This is GAP-OPS-04, still unanswered.)
> 2. Can implied consent by conspicuous publication under CASL s.10(9)(b) ever be
>    established for an address published by a **licensing authority** rather than by the
>    licensee, given the CRTC's position that a third-party republication does not create it?
> 3. For UK/EU recipients, what per-recipient evidence must the system hold before mailing,
>    given PECR reg. 22 covers sole traders and some partnerships as individuals?

---

## G. Sweep Inbox/Spam/Junk/Sent, read every strategy-related mail, auto-draft a reply specified to "look human written with no AI", have an AI score it, and send automatically if the score passes

**This is the highest-severity item in A–G overall. It combines three separate failures:
a deception instruction written into the product, removal of the human from the send path,
and a mailbox sweep that reads mail the product has no basis to read.**

### G.1 The "look human written with no AI" instruction

#### Exposure

**(a) SETTLED — EU AI Act Art. 50(1) is in force and was not delayed.** Providers must
ensure that AI systems intended to interact directly with natural persons are designed so
that "the natural persons concerned **are informed that they are interacting with an AI
system**", unless that is "obvious from the point of view of a natural person who is
reasonably well-informed, observant and circumspect". Art. 50(5): the information must be
given "at the latest at the time of the first interaction or exposure", "in a clear and
distinguishable manner"
([Article 50, EU AI Act](https://artificialintelligenceact.eu/article/50/)). Art. 50
obligations applied from **2 August 2026** and were **not** postponed by the AI Digital
Omnibus, which moved only the Annex III high-risk deadlines (to 2 December 2027) and Annex I
(to 2 August 2028); the single Art. 50 carve-out is machine-readable marking under
Art. 50(2) for generative systems already on the market, deferred to 2 December 2026
([Jones Walker](https://www.joneswalker.com/en/insights/blogs/ai-law-blog/yes-august-2-still-matters-the-eu-approved-a-high-risk-ai-delay-but-most-trans.html);
[Morgan Lewis, August 2026](https://www.morganlewis.com/blogs/sourcingatmorganlewis/2026/08/eu-ai-acts-transparency-rules-what-went-into-effect-on-2-august);
[Gibson Dunn](https://www.gibsondunn.com/eu-ai-act-omnibus-agreement-postponed-high-risk-deadlines-and-other-key-changes/)).
**UNVERIFIED:** the Omnibus is reported as Regulation (EU) 2026/1744, in force 27 July
2026; I did not read the Official Journal text. **Source that settles it:** the OJ
publication of that regulation.

**(a) SETTLED — the penalty.** Non-compliance with Art. 50 falls under **Art. 99(4)(g)**:
up to **EUR 15,000,000 or 3% of total worldwide annual turnover** for the preceding
financial year, whichever is higher (for SMEs and start-ups, Art. 99(6) applies the lower of
the two) ([Article 99](https://artificialintelligenceact.eu/article/99/)).

**(b) CONTESTED — does a cold email engine "interact directly with natural persons"?** A
one-way generated email is arguably content, not interaction, and Art. 50(4)'s text duty is
scoped to text "published with the purpose of informing the public on matters of public
interest", which marketing is not. **(c) JUDGEMENT:** that argument may hold for behaviour
F's one-way cold emails. **It collapses for G.** An auto-drafting, auto-scoring,
auto-sending reply loop that holds a back-and-forth conversation with a prospect *is* a
system interacting directly with a natural person, in substance identical to a chatbot that
happens to use SMTP as its transport. And the Art. 50(1) exemption — that it is "obvious …
to a reasonably well-informed, observant and circumspect" person — is not merely
unavailable here: the product specification **instructs the system to defeat it**. A
requirement that output "look human written with no AI" is the inverse of the statutory duty
written into the backlog.

**(a) SETTLED — FTC Act §5.** Unfair or deceptive acts or practices in or affecting
commerce are unlawful; liability turns on whether a representation was likely to mislead a
reasonable consumer acting reasonably, **not on intent to deceive**
([ABA Business Lawyer, Winter 2026](https://www.americanbar.org/groups/business_law/resources/business-lawyer/2026-winter/consumer-protection-ftc/);
[Holland & Knight, August 2026](https://www.hklaw.com/en/insights/publications/2026/08/a-look-at-the-ftcs-current-approach-to-ai-regulation)).

**(a) SETTLED, but NARROWER than it first looks — the Impersonation Rule.** The FTC's Trade
Regulation Rule on Impersonation of Government and Businesses, **16 CFR Part 461**, 89 FR
15017 (1 March 2024), **effective 1 April 2024**, permits the Commission to seek civil
penalties and consumer redress directly
([Federal Register doc. 2024-04335](https://www.govinfo.gov/content/pkg/FR-2024-03-01/html/2024-04335.htm);
[eCFR Part 461](https://www.ecfr.gov/current/title-16/chapter-I/subchapter-D/part-461)).
**But as finalised it covers impersonating a government entity or a *business*, and their
officers or agents — not private individuals.** The FTC's supplemental proposal to extend it
to individuals was **proposed and, as far as I can establish, not finalised**
([FTC SNPRM](https://www.ftc.gov/system/files/ftc_gov/pdf/r207000_impersonation_snprm.pdf)).
**(c) JUDGEMENT:** so Part 461 is **not** the hook for signing an AI reply with the
operator's own real name — that is not impersonating another business. It *would* bite if a
reply ever named a company or a person it was not sent by. **The live hook for G.1 is FTC
Act §5 deception, not Part 461**, and I state that correction explicitly because the
secondary commentary I read overstates Part 461's reach.

**(c) JUDGEMENT:** the live exposure is not "we used AI" — it is **signing a machine-written
reply with a human's name**. Vectorae already does this: `sender_identity.prompt_block`
supplies "the mailbox display name, else `User.full_name`" and the copy prompt writes
"in first-person as that individual" (GAP-OUT-11, M-104). A named human's signature on an
auto-sent AI reply is a representation about who is speaking, made to a person deciding
whether to engage. The repo's own M-104 is blunt about the mechanism: the prompt invented
names until a source was stated, and "a prompt rule is advisory" (M-86).

**(b) CONTESTED — US state AI-disclosure law.** California SB 243's companion-chatbot
disclosure duties took effect **1 January 2026** but exclude customer-service-only bots and
are scoped to companion chatbots; Utah's AI Policy Act (Utah Code 13-77-103, reported in
force since 7 May 2025) requires disclosure on a clear request by the user in a consumer
transaction; Texas TRAIGA (1 January 2026) is mostly scoped to government and healthcare.
Oregon SB 1546 and Washington HB 2225 take effect 1 January 2027. Colorado's AI Act is
reported non-enforced under a stipulated order and replaced by SB 26-189
([Orrick, 2026 State Chatbot Laws](https://www.orrick.com/en/Insights/2026/04/2026-State-Chatbot-Laws-Key-Provisions-and-Regulatory-Trends)).
**UNVERIFIED:** these dates come from secondary trackers that conflict with one another on
Colorado and on California AB 1609. **Source that settles it:** each state's enacted text on
its own legislature site. **(c) JUDGEMENT:** none of the state statutes I found clearly
reaches B2B cold outbound today; the exposure is primarily FTC §5 and EU AI Act Art. 50,
with the state position changing on 1 January 2027.

**(a) SETTLED — repo rule.** `R-L1` names "AI-disclosure on calls" as one of the send-path
checks a new path must not bypass. A product requirement to make AI output indistinguishable
from human writing is in direct tension with the compliance posture the rule encodes, and
with M-4 (website copy must describe what the code does; on conflict, fix the copy).

#### Blocking question for a lawyer

> Does an AI-generated, auto-sent email reply in a two-way exchange with a prospect
> constitute an "AI system intended to interact directly with natural persons" under EU AI
> Act Art. 50(1), such that the recipient must be informed at the first interaction? And
> does signing such a reply with a named human's name, under an explicit instruction that it
> "look human written with no AI", constitute a deceptive practice under FTC Act §5? (Note
> 16 CFR Part 461 as finalised reaches business, not individual, impersonation, so it is
> probably not in play unless a reply names a party it was not sent by.)

### G.2 Auto-sending with no human in the loop

#### Exposure

**(a) SETTLED — an auto-reply can itself be a commercial message.** The primary-purpose test
in **16 CFR §316.3** is applied per message. Where a message mixes commercial promotion with
transactional or relationship content, its primary purpose is commercial if a recipient
reading the **subject line** would likely conclude it promotes a product or service, or if
the transactional content does not appear "in whole or in substantial part, at the beginning
of the body of the message" (§316.3(a)(2)); where it mixes commercial content with content
that is neither, §316.3(a)(3) adds a body test weighing placement, proportion and the use of
"color, graphics, type size, and style … to highlight commercial content"
([16 CFR §316.3](https://www.law.cornell.edu/cfr/text/16/316.3)). A reply whose job is to
move a prospect toward a booking is commercial.
**(c) JUDGEMENT:** therefore every auto-sent reply needs §7704(a)(5) treatment — the opt-out
notice and the valid physical postal address — because §7704(a)(5)(B) excuses **only** the
advertisement identifier, and only on prior affirmative consent, which a cold prospect has
not given. **A reply path that does not run the compliance footer is a per-message CAN-SPAM
violation.** In repo terms: an auto-reply that does not go through the channel adapter's
checks is an R-L1 and R-L2 breach, and `OUTBOUND_POLICY` must apply to it (M-70 records that
`SmtpChannel` once did not).

**(a) SETTLED — Art. 21(2) objection is unconditional and does not have to be a link click.**
EDPB Guidelines 1/2024 para. 122: the right to object to direct marketing "is unconditional
and irrespective of the legal basis", requires no reasoning, admits of no balancing, and
"It is enough that the data subject puts forth an objection for the objection to be
successful"; Art. 12(2) requires the controller to facilitate it "at any time in an easy way
and free of charge". **(c) JUDGEMENT:** a prospect who replies "take me off your list" has
objected, full stop. The system must honour the objection in the *reply*, not only via the
footer link.

**(a) SETTLED — Singapore's unsubscribe definition is reply-shaped.** Spam Control Act s.2
defines "unsubscribe request" as "a request by a recipient of an electronic message,
requesting the sender to stop sending any further electronic messages to the recipient's
electronic address" — no prescribed form — and Second Schedule para. 2(2) requires an email
address capable of receiving it. s.5(3) then deems messages sent more than 10 business days
after an unsubscribe request to be unsolicited (SSO, as above).

**(a) SETTLED — CAN-SPAM's clock starts on receipt of the request, not on processing it.**
§7704(a)(4)(A): unlawful to send "more than 10 business days after the **receipt** of such
request". The request does not have to arrive via the stated mechanism for the clock to
have consequences in practice, because §7704(a)(4) is framed on "the recipient … has made
such a request".

#### What auto-reply specifically defeats

**(c) JUDGEMENT, but mechanically demonstrable.** The compliance controls that normally
catch a "stop" are:

| Control | How auto-reply defeats it |
|---|---|
| Unsubscribe-by-reply / STOP handling | An AI that *answers* "please stop emailing me" has (i) not suppressed the lead and (ii) sent one more commercial message after the objection — the §7704(a)(4) breach and the Art. 21(2) breach in the same action |
| Bounce handling and the bounce-rate pause | Replying to an NDR mails a postmaster/null address, inflates the bounce count, and — per GAP-OUT-25 — a policy-class `5.7.708` is about *our* reputation, not the recipient's; an AI reply to it is a reply to a machine |
| Complaint handling | A reply to a complaint ("I'm reporting this as spam") is an additional unsolicited message to someone who just complained, at the exact moment the Gmail 0.30% ceiling is at risk |
| Legal notice handling | A reply to a cease-and-desist, a GDPR Art. 15/17 request, a DPA enquiry or a litigation hold is a substantive communication on a legal matter, sent by a machine, signed with a human's name, in a thread that will be exhibited |
| Human review queue (`send_review`) | The whole point of G is to bypass it. The repo's measured state: 354 messages sat held across two workspaces because `send_review_vip_titles` defaults ON and this account's ICP *is* owners and founders (GAP-OUT-26 branch note). G removes the control that caught those |
| Out-of-office / auto-responder loops | Two auto-responders in a thread is a mail loop; RFC 3834 exists for this reason. **UNVERIFIED** whether the planned reader would honour `Auto-Submitted:` and `Precedence:` headers. Source that settles it: RFC 3834 §5 |

**(a) SETTLED — the repo cannot do this safely today.** The inbound readers for the
first-choice channels (custom SMTP, GAP-OUT-19; Microsoft 365, GAP-OUT-22) are **built but
unmerged and not verified against a live tenant**. The register's own words for GAP-OUT-22
are that "nothing answers a reply" and that acting on a tenant-wide block is still open.
**(c) JUDGEMENT:** building an auto-*sender* on top of a reader that is not merged, not
live-verified, and cannot yet classify a tenant-wide block is the exact inversion of safe
order. Read first, classify correctly, suppress correctly, *then* — if ever — draft.

**(a) SETTLED — the repo's own evidence that a model instruction is not a control.** M-86:
a step-1 brief said "NEVER say we have already run, pulled, searched or checked this
prospect's area", and the very next render broke it — message `a67c52f1` **sent** at
15:04:26Z saying "I searched that moment for your service area … and kept the screenshots",
while a sibling render on the same brief obeyed. **(c) JUDGEMENT:** an AI scorer gating an
AI drafter is two instances of the thing that just failed, checking each other. It is not a
compliance control, and presenting it as one in a DPIA or to a regulator would be worse than
having none, because it documents that the operator believed a gate existed.

### G.3 Reading Inbox, Spam, Junk and Sent

#### Exposure

**(a) SETTLED — minimisation applies to reading, not only to storing.** "Read every mail
related to a strategy" across four folders will read mail from people who are not leads,
including the mailbox owner's unrelated correspondence, their customers' and their
employees' mail. Art. 5(1)(c) and Art. 6 apply to that processing, and the operator is
controller for it.

**(a) SETTLED — the repo already solved this correctly, and G would undo it.** The merged
design for GAP-OUT-19/GAP-OUT-22 triages **on headers alone**, and downloads a body only
where the sender is a lead this owner emailed or the message is a delivery-status
notification; a notice naming nobody's lead is dropped unstored; on Microsoft 365 `$select`
is described as "the privacy control, not an optimisation", because without it Graph returns
`bodyPreview` for every message in the folder; and the reader deliberately excludes
`sentitems`, `drafts`, `notes` and `conversationhistory` as folders that hold no inbound
mail about our sends, with **both lists asserted by test**. The privacy policy section 3 is
cited as the thing that constrains it. **G's "sweep Sent" and "read every mail" reverse two
specific, tested, policy-anchored decisions** — and `docs/PRIVACY_POLICY.md` is sealed, so
the statement those tests protect cannot be changed in a feature task (R-G1, and the sealed
`tests/test_privacy_docs_truth.py` precedent at M-11).

**(b) CONTESTED — confidentiality of third-party mail.** Reading mail in an operator's
mailbox from people who never contacted Vectorae raises questions under ePrivacy Art. 5(1)
(confidentiality of communications) and member-state telecommunications-secrecy law.
**UNVERIFIED** — I did not read Art. 5(1) in primary (EUR-Lex refused automated fetch).
**Source that settles it:** CELEX 32002L0058 Art. 5(1) and the national implementation.

**(a) SETTLED — prompt injection.** Every mail body is untrusted text authored by a third
party and must pass `prompt_safety` (R-L5) before reaching a model. In G that text reaches a
model **that can send mail**, which converts prompt injection from a content-quality problem
into a send-path vulnerability: a crafted inbound mail could induce the drafter to write
whatever the attacker wants, to whoever the attacker names, signed with the operator's name.

#### Blocking questions for a lawyer

> 1. What lawful basis covers reading the *non-lead* mail in an operator's or their client's
>    mailbox — including Spam/Junk and Sent — and does ePrivacy Art. 5(1) or national
>    telecommunications-secrecy law prohibit it outright for third-party correspondents who
>    never contacted us?
> 2. Where a prospect replies asking to stop, does an AI-generated reply sent before the
>    suppression takes effect constitute a further commercial message under §7704(a)(4) and a
>    failure to comply with the Art. 21(2) objection?
> 3. Does any professional-conduct, contractual or evidentiary rule prohibit an automated
>    system from replying to a legal notice, a data-subject request or a regulator enquiry on
>    the operator's behalf?

### Primary sources for G (with dates)

- EU AI Act Arts. 50(1), 50(2), 50(4), 50(5), 99(4)(g), 99(6); Art. 50 applicable
  2 August 2026. [Art. 50](https://artificialintelligenceact.eu/article/50/) ·
  [Art. 99](https://artificialintelligenceact.eu/article/99/). Omnibus scope:
  [Jones Walker](https://www.joneswalker.com/en/insights/blogs/ai-law-blog/yes-august-2-still-matters-the-eu-approved-a-high-risk-ai-delay-but-most-trans.html) ·
  [Morgan Lewis, Aug 2026](https://www.morganlewis.com/blogs/sourcingatmorganlewis/2026/08/eu-ai-acts-transparency-rules-what-went-into-effect-on-2-august).
- 15 U.S.C. §7704(a)(4)(A), (a)(5)(A)–(B); 16 CFR §316.3(a)(2)–(3), (b)–(c).
  [LII §7704](https://www.law.cornell.edu/uscode/text/15/7704) ·
  [LII 16 CFR 316.3](https://www.law.cornell.edu/cfr/text/16/316.3).
- GDPR Arts. 5(1)(c), 12(2), 21(2); EDPB Guidelines 1/2024 para. 122 (8 October 2024).
- Spam Control Act 2007 (Singapore) ss. 2 ("unsubscribe request"), 5(3), Second Schedule
  para. 2; current as at 14 December 2026. [SSO](https://sso.agc.gov.sg/Act/SCA2007).
- FTC Act §5 —
  [ABA](https://www.americanbar.org/groups/business_law/resources/business-lawyer/2026-winter/consumer-protection-ftc/) ·
  [Holland & Knight](https://www.hklaw.com/en/insights/publications/2026/08/a-look-at-the-ftcs-current-approach-to-ai-regulation).
- 16 CFR Part 461, 89 FR 15017 (1 March 2024), effective 1 April 2024 — government and
  **business** impersonation only; extension to individuals proposed, not final.
  [GovInfo](https://www.govinfo.gov/content/pkg/FR-2024-03-01/html/2024-04335.htm) ·
  [eCFR](https://www.ecfr.gov/current/title-16/chapter-I/subchapter-D/part-461).
- State chatbot laws — [Orrick, April 2026](https://www.orrick.com/en/Insights/2026/04/2026-State-Chatbot-Laws-Regulatory-Trends) (secondary; dates conflict).
- Repo: R-L1, R-L2, R-L5, R-G1; GAP-OUT-11, GAP-OUT-19, GAP-OUT-22, GAP-OUT-25; M-11, M-70,
  M-86, M-104; `docs/features/microsoft365-inbox.md`, `docs/features/research-claim-guard.md`.

### Lawful path if any

**For the drafting half: yes, with the human kept in.** Draft, never send. Route every draft
into the existing `send_review` queue. Keep the AI scorer as a *ranking* aid for the human
reviewer, never as a gate. Have the reply go out through the ordinary channel adapter so
R-L1/R-L2 and `OUTBOUND_POLICY` apply, including the compliance footer, since the reply is a
commercial message on the §316.3 test.

**For the reading half: yes, exactly as already designed.** Keep header-first triage, keep
the `$select` discipline, keep the four-folder allowlist, and keep `sentitems` out. If Sent
is genuinely needed (e.g. for threading), read **headers only** and never bodies, and say so
in the privacy policy via a gate PR.

**For "look human written with no AI": no lawful path.** Delete the requirement. It is a
specification to deceive, it is adverse to the operator in any regulator conversation, and —
under EU AI Act Art. 50(1) read with Art. 99(4)(g) — it is the most expensive sentence in the
backlog.

**For auto-send: no lawful path as specified.** Not because replying is unlawful, but
because the one control that reliably catches a stop request, a legal notice and a complaint
is a person reading the inbound message, and G's purpose is to remove that person.

---

## RED LINES

Ranked by severity. "Cannot ship as specified" means: on the sources above, I believe the
behaviour as described would breach a statute, a regulation, a binding platform contract, or
a repo rule, and could not be defended — not that it is merely risky.

### 1. G's "look human written with no AI" instruction — **cannot ship. Delete the requirement, do not build it.**
EU AI Act Art. 50(1) has required since **2 August 2026** that people be told they are
interacting with an AI system, with an exemption only where that is obvious to a reasonably
well-informed person. The instruction is a specification to destroy that exemption.
Art. 99(4)(g): up to **EUR 15,000,000 or 3% of worldwide turnover**. Independently, signing
a machine-written reply with a named human's name is a representation to a person deciding
whether to engage, and FTC Act §5 liability does not require intent (16 CFR Part 461 is
probably *not* engaged — see §G.1). **No lawyer sign-off can
rescue this one, because it is not a risk to be papered — it is an instruction to deceive.**
It should be struck from the backlog rather than referred.

### 2. G's auto-SEND with no human in the loop — **cannot ship as specified. Lawyer sign-off would not be sufficient; the control it removes is the control.**
Auto-replying defeats, in one action, unsubscribe-by-reply (§7704(a)(4), 10 business days
from receipt), the unconditional GDPR Art. 21(2) objection (EDPB Guidelines 1/2024
para. 122), Singapore's form-free "unsubscribe request" (SCA s.2, s.5(3)), bounce and
complaint handling at the exact moment the Gmail 0.30% ceiling is at risk, and replies to
legal notices. Each auto-reply is itself a commercial message under 16 CFR §316.3(a)(2) and
so needs §7704(a)(5) treatment. And the reader it would sit on (GAP-OUT-19, GAP-OUT-22) is
**unmerged and not live-verified**. The repo's own M-86 proves an AI instruction is not a
control; an AI scorer gating an AI drafter is two instances of the failure checking each
other. **Draft-only, into `send_review`, is shippable. Auto-send is not.**

### 3. E's social-media *activity* collection — **cannot ship. No lawful path exists; lawyer sign-off is needed to confirm there is none, not to permit it.**
CNIL SAN-2024-020 (5 December 2024, €240,000, adopted in cooperation with every EU
authority) fined materially this conduct for materially this purpose, under Arts. 6,
5(1)(e), 12, 14 and 15. EDPB Guidelines 1/2024 para. 120 says cross-service tracking for
marketing hardly ever passes the balancing test. There is **no API** for a named third
party's activity stream on LinkedIn (also barred by R-L3), Meta (`business_discovery` is
professional accounts only, metrics not content, keyed to your own token) or, on report, X.
The only remaining route is scraping, which all three forbid by contract. Art. 9(1) risk is
unmanaged. **"Stored with a backup" independently breaks Art. 5(1)(e) and the Art. 17
erasure duty as the ICO construes it.**

### 4. C's unbounded "detect website problems" — **cannot ship as specified. The bounded version can, with sign-off.**
Active probing of 22,500 strangers' servers a week is, on the SCRIPT-ed analysis of
Computer Misuse Act 1990 s.1 and the *Cuthbert* precedent (a single `../` sufficed for a
conviction), potentially tens of thousands of UK criminal offences a week, with no statutory
good-faith research defence. hiQ shows the US CFAA position is narrow but that trespass to
chattels and breach of contract are fully live — hiQ ended with a $500,000 judgment and a
permanent injunction. **The `GET /` + publicly-served-documents version in §C is
shippable, with the check list hard-coded and structurally non-extensible by configuration.
The unbounded version must not be built, and the ambiguity in the words "detect website
problems" must be resolved in code and in the spec before a line is written.**

### 5. F at 22,500/week — **cannot ship until GAP-OPS-01, GAP-OUT-19 and GAP-OUT-22 are closed. Then needs sign-off.**
§7704(a)(5)(A)(iii) requires "a valid physical postal address **of the sender**" in every
commercial message; the production address is recorded as **unknown** (GAP-OPS-01) and one
deployment-wide string serves every account and every agency client (GAP-OPS-04) — with a
measured instance of one agency's mail going out under two different addresses. The inbound
readers for the first-choice send channels are unmerged, so opt-outs, bounces and complaints
are invisible and the 10-business-day clock cannot start. Per-recipient CASL
conspicuous-publication evidence does not exist and, for licence-registry addresses, probably
cannot (the authority published them, not the licensee). A large share of the dataset are
sole owners, whom PECR reg. 22 treats as individuals. **The volume increase is the last
thing to build, not the first.**

### 6. A's 3× sourcing where the surplus is persisted — **cannot ship as specified. The in-memory/delete-within-run variant can, with sign-off.**
Art. 5(1)(c) and the necessity limb of Art. 6(1)(f) (EDPB Guidelines 1/2024 para. 119): the
same outcome is demonstrably achievable at 1×, which is what the product does today. 3×
persisted rows means 3× Art. 14 obligations, of which two thirds have no outbound message to
ride on — the Bisnode fact pattern, where the Warsaw court held that even high postal cost
was not "disproportionate effort", and where the CNIL says 25 million people was not either.

### 7. B via LinkedIn Jobs, Indeed or ZipRecruiter — **cannot ship. Greenhouse/Lever/own-careers-page can, with sign-off.**
LinkedIn UA §8.2 forbids it and **R-L3 forbids it to Vectorae outright**. Indeed's Developer
Agreement §3.1(xii) forbids "algorithmic queries or calls to replace human input", which is
what per-lead job checking is, and §3.1(xi) forbids building databases from its content.
ZipRecruiter's terms are unread and must not be assumed either way.

### 8. G's "sweep Sent" and "read every mail" — **cannot ship as specified. The existing header-first, four-folder design is the shippable version.**
It reverses two specific, tested, privacy-policy-anchored decisions already on the branch,
and `docs/PRIVACY_POLICY.md` is sealed (R-G1), so widening the read would need a gate PR and
a policy rewrite that no lawyer has reviewed. It also feeds untrusted third-party text into a
model **that can send mail**, turning prompt injection into a send-path vulnerability.

### Shippable with ordinary care
**D (domain discovery)** is the only item of the seven that is substantially fine as
specified — subject to two conditions: close GAP-LV-17 by *refusing* to mail where the
geography basis is `"none"` rather than merely recording it, and never generate more than one
candidate mailbox pattern per lead (§7704(b)(1)(A)(ii), SCA Part 2).

---

## Plainly, without hedging: which of A–G cannot be shipped as specified

**G cannot be shipped as specified, in all three of its parts.** The "look human written
with no AI" instruction should be deleted outright rather than referred to counsel.
Auto-sending without a human must become draft-into-`send_review`. The four-folder sweep
must stay header-first and must not include Sent bodies.

**E cannot be shipped as specified.** Activity collection has no lawful path on any
platform. "Stored with a backup" must become a stated retention period with a tested
deletion path and ordinary DR snapshots on a published rotation.

**C cannot be shipped as specified.** "Detect website problems" must be narrowed, in code, to
`GET /` and publicly served documents, or not built.

**A cannot be shipped as specified.** A 3× multiplier may not persist the surplus as
identifiable lead rows.

**F cannot be shipped as specified today**, because the postal address required by
§7704(a)(5)(A)(iii) is not established and the system cannot read its own opt-outs, bounces
or complaints on its first-choice channels. It may be shippable after GAP-OPS-01,
GAP-OUT-19 and GAP-OUT-22 close, behind per-recipient jurisdiction gating.

**B can be shipped only on ATS-hosted public job APIs and a company's own careers page.**
LinkedIn Jobs, Indeed and ZipRecruiter are out.

**D can be shipped**, with the two conditions above.

One closing observation that is my own judgement and not law. Vectorae's stated posture is
zero-tolerance legal compliance. A–G collectively convert the product from "cold B2B email
to licensed trade businesses, with guards" into "automated surveillance of individuals plus
automated unsupervised correspondence that is specified to conceal its own nature". The
second product is not the first product with more features; it is a different product with a
different, and far worse, legal profile — and the balancing test that makes the *current*
sends lawful is assessed on the whole of the processing, so shipping A–G puts the existing
business at risk, not merely the new features.
