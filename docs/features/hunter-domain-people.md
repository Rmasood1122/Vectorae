# Hunter domain-search people: a job title from a call we already pay for

Status: built 2026-12-06. Code: `app/integrations/hunter.py` (`find_domain`,
`_candidates`), `app/integrations/base.py` (`PersonCandidate`, `DomainMatch`),
`app/services/domain_lookup.py` ("The people the same domain search
returned"). Tests: `tests/test_hunter_people_candidates.py`.
Related: GAP-LV-16, GAP-LV-01, MEMORY M-52, M-53, M-55, M-57.

## 1. The problem

A lead needs a non-empty `Lead.title` to reach an automatic `VERIFIED`:
`lead_status.gate_automatic_verification` holds a verified lead at `FLAGGED`
when `has_named_role` is false. Registry rows (TDLR, CSLB, Sunbiz) almost
never carry a job title, so the title is the pipeline's binding constraint —
that is GAP-LV-16, and M-52's rule for it is **supply the evidence, never
relax the gate**.

`domain_lookup.resolve_domains` was already paying Hunter for one domain
search per dataset lead, and `find_domain` read exactly two fields off the
answer — `domain` and `organization` — while discarding the response's
`emails[]` array. That array carries, per person: `value`, `first_name`,
`last_name`, `position`, `position_raw`, `seniority`, `department`,
`decision_maker`, `confidence`, `type` (personal | generic), `provenance`,
`verification.status`, `linkedin` and `sources[].uri`.

## 2. The measurement this rests on

Measured on this account on **2026-12-06**, over 50 US trade-contractor
domains taken from this account's own leads, by diffing the account's credit
counter around the run:

- 50 domains attempted, **29 resolved**, 136 emails returned, and the counter
  moved **exactly 29**, with `X-Credits-Used: 1` per call. The billing unit is
  therefore **one credit per domain that RESOLVES** — not per email, not per
  request. A domain that resolves to nothing costs nothing (21 of 50 here).
- So **raising `limit` from 1 to 10 is free.** Hunter's own published credit
  models (per-email on all-in-one plans, per-10 on the Data Platform) both
  disagree with this; the counter is the measurement and the docs are not.
- **Yield:** 58% of domains returned at least one named person with a job
  title; 56% carried `decision_maker: true`; 88% of the 136 returned emails
  carried a non-empty `position`.
- **Owner match: only 26% (13/50)** returned the person we already knew to be
  the owner, by exact full-name match. A further 5/50 returned someone with
  the owner's surname and a different first name. 16/50 returned a titled
  person who is not the known owner at all.

Sampling bias to respect: those 50 were `bulk_import` leads that already
carried a name, a title and an email — comparatively well-documented firms
with live websites. Registry rows include many tiny firms with no website, so
**the yield on registry rows will be lower than 58%** and must be re-measured
there before any volume is planned off this figure.

The measurement run sent `type=personal`; this code does **not** send a `type`
filter, so the domain/organization part of the response stays byte-identical
to the call it replaces and the change cannot move which domains resolve. The
personal/generic split is applied locally, where it is testable offline.

## 3. What changed

`find_domain` asks for `DOMAIN_SEARCH_LIMIT = 10` people and returns a
`DomainMatch(domain, organization, candidates)` — a `NamedTuple`, so the two
fields it has always returned keep their positions. `DomainMatch.coerce`
accepts a bare `(domain, organization)` pair, because an adapter or an
injected fake that predates the people is still a valid implementation: **the
domain path must never depend on the people.**

After `resolve_domains` has accepted a domain — and only then — the same
response's people are passed to `apply_person`, which may write `Lead.title`.

## 4. The filter, and why each rule exists

A title the gate accepts but nobody can stand behind is **worse than no
title**, because the lead is then mailed. Each rule in
`domain_lookup.candidate_usable` / `choose_person`:

| Rule | Why |
|---|---|
| `type == "personal"` | A generic mailbox (`info@`, `sales@`) has no human behind it, so there is no role to address. Hunter often gives it high confidence and no name; accepting it writes a department as a person's title. |
| non-empty `first_name` | The `lead.first_name` merge token is derived as `full_name.split(" ")[0]` (M-55 — there is no column), so a nameless person renders "Hi ,". |
| non-empty `position` | The position **is** the evidence being supplied. Defaulting or inventing one ("Owner") is the defect this guard exists to stop (M-52). |
| the names must agree, **or** the lead has no person on file | Measured: 74% of the time Hunter names somebody else at that company. Putting their position on this lead's name is a fabricated attribution, not evidence. |
| an existing `Lead.title` is never overwritten | What is already on record wins; Hunter is the fallback, not the authority. |

Name agreement: both of the candidate's name parts must appear among the
lead's own name words, so "John Smith" matches "John A Smith" while "John
Smithson" and "Bob Smith" do not. A missed match costs one title; a wrong one
puts somebody else's job on this person's name.

**Name adoption.** Where the lead has no person on file, the name and the
position are adopted **together, as one claim from one source** — splitting
them is exactly what produces a title on the wrong person. "No person on
file" includes a `full_name` that is the firm itself ("Texadia Home
Technologies LLC", M-55): `person_names.greeting_name` already returns `""`
for those, so the system does not treat them as a person either, and the
replaced string is recorded as `replaced_name`.

**Ranking** (`rank_candidates`): `decision_maker`, then `seniority`
(executive > senior > junior), then `confidence`. An unknown seniority ranks
**last** — missing data must not outrank known data, which is the M-53
mistake. Ties keep the provider's order (`sorted` is stable).

## 5. Provenance: INFERRED, and said so on the row

A position returned for a company domain is an inference about whoever Hunter
named, never a source fact. Both `title` and (where adopted) `full_name` are
tagged `provenance.INFERRED`, and the audit record under
`enrichment_json["domain_lookup"]["people"]` carries `returned`, `usable`,
`limit`, `chosen` (name, title, seniority, decision_maker, confidence,
`name_adopted`), `refused` (`title_on_file` | `no_usable_candidate` |
`another_person`), `provenance: "inferred"` and `replaced_name` where a name
was adopted. "Hunter named nobody" and "Hunter named a stranger" are
different answers on the row rather than one silent absence — the GAP-LV-01
lesson. The stage's counters gain `titled`.

## 6. What this deliberately does not do

- **It writes nothing to `business_records`.** That table is shared by every
  strategy that sources the row; a Hunter guess written there would be
  attributed to the registry record for everybody, for ever.
- **It sets no email.** An address still comes through the finder chain and
  the independent verifier; no send path or compliance check is touched
  (R-L1).
- **It does not relax the gate.** A lead whose domain returned only generic
  mailboxes still holds at `FLAGGED`, exactly as before.
- **It does not run for provider (Apollo) leads.** `resolve_domains` filters
  to `source == "dataset"`, `status == ENRICHED`, `email IS NULL` and no
  stored `company_domain`.

`Lead.title` and `Lead.full_name` are both `String(200)` and are truncated
here: SQLite does not enforce a length and PostgreSQL does, so an untruncated
value passes the whole offline suite and fails on the first production insert
(the M-100 shape).

## 7. How much this can help today

Nothing, on this account's current rows, until dataset leads are sourced.
`resolve_domains` touches only dataset-sourced leads that are `ENRICHED` with
no email and no stored domain; the leads the measurement was taken from are
`bulk_import` rows that already carry a name, a title and an email, so the
lookup never reaches them. The change pays off on the next registry-sourced
batch, where the yield must be re-measured (section 2).

## 8. Open

- The yield on registry rows (no website) is unmeasured and will be lower
  than 58%.
- A **wrong but well-formed** position for a correctly matched person is not
  detectable here, the same residual M-104 records for sender identity.
- `tests/test_hunter_people_candidates.py` is not in
  `evals/compliance_testset.yaml`. Whether a data-honesty guard of this kind
  counts as an R-G5 guard is the open founder question in GAP-GATE-06;
  sealing it needs a gate PR (R-G1).
