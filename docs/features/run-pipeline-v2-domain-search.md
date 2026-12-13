# Searching a domain for the leads that have no website

Phase P6 of `docs/program/run-pipeline-v2/STEPS.yaml`, step **P6.3**.
`docs/features/run-pipeline-v2-website-stage.md` is the first half (P6.1,
P6.2). This change is a **library only**: one new module, off by default,
**called by nothing**. Wiring it into the run is a separate change (see
"Wiring").

The owner's words: *"Then open every Website of those who have leads and
search domain for those who don't have websites"*. His cap for lead data:
*"$50 maximum cannot spent 0.1 more than $50"* a month.

## What already existed (read before building, R-C9)

**(a) The lookup and what it costs.** `app/services/domain_lookup.py`
(resolve_domains) calls `find_domain` on the batch's verifier, which for the
default verifier is `app/integrations/hunter.py` (find_domain): Hunter Domain
Search by `company=`, `limit=10`. That adapter's own docstring records the
measurement of 2026-12-06 on this account: 50 names asked, 29 resolved, the
credit counter moved 29 — **one credit per domain that resolves**, nothing
for a name that resolves to nothing, whatever `limit` is. The price of a
credit is not in code. `docs/features/cost-based-pricing.md` records the
vendor's page as read on 2026-11-18: Starter $49 for 2,000 credits
($0.0245 each), Growth $149 for 10,000, Scale $299 for 25,000.

It runs **inside the find-emails stage** (`app/workers/lead_tasks.py`
(find_missing_emails_impl)), one lead at a time, and only for a lead that is
from the dataset, `ENRICHED`, **with no email** and with a company name. It
has **no budget of its own**: one call per such lead, bounded only by the
account's monthly spend cap in `app/services/spend_guard.py`, whose Hunter
price setting (`spend_guard_hunter_usd_per_credit`) defaults to 0 — "counted,
not priced". The spend ledger counts **one unit per uncached call**
(`app/integrations/plumbing.py`), not one per resolving domain, so it
over-counts Hunter's real bill for this endpoint.

**(b) What a lead with no domain looks like.** There is no domain column; the
domain is `enrichment_json["company_domain"]`. After a lookup the row carries
`enrichment_json["domain_lookup"]` with `result` (`accepted`, `not_found`,
`rejected`, `geography_mismatch`, `error`) and `geography.basis` (`lead`,
`strategy`, `none` — M-57). The find-emails stage then ends the lead one of
two ways: **`DROPPED`** with `dropped_reason` `no_domain`, `domain_rejected`,
`geography_mismatch` or `domain_lookup_error`; or, when it has a phone,
**`FLAGGED`** with `status_hold = call_only` and `call_only_reason`
(`docs/features/call-only-leads.md`). A third kind never passes through the
lookup at all: a lead that **arrived with an email** is moved straight to
`EMAIL_FOUND` and never gets a domain, and neither does any non-dataset lead
whose source gave none.

**(c) What the website stage does with them.** It skips them silently as far
as any lead is concerned: `app/services/lead_website.py` (batch_due_lead_ids)
selects only leads with a domain. They are **counted**, in
`app/services/lead_website.py` (batch_not_opened), as `no_domain` — but that
count excludes `DROPPED` leads, so a lead dropped as `no_domain` appears in
**no** figure of the website stage. For an email-less dataset batch that is
most of the leads without a domain.

## What this adds

`app/services/lead_domain_search.py`:

| Function | What it answers |
|---|---|
| `needs_domain`, `batch_lead_ids_needing_domain`, `count_needing_domain` | Which leads of a batch have no domain. Owner-filtered in the query (R-C4): another account's batch id answers with nothing. `DROPPED` leads are never included |
| `allowance` | How many paid lookups the month's budget still buys. Pure arithmetic |
| `plan` | The smaller of `allowance` and the number of leads needing a domain |
| `free_candidates` | Domains the row already holds — no network, no cost |
| `judge` | The **existing** acceptance rules, called in the existing order |
| `settle` | One lead, completely |
| `run` | Up to `CHUNK` (100) leads of one batch **after the caller's cursor**, with counts and the next cursor |

### The budget

`allowance` is `floor((budget − spent) / price)`, in `Decimal`, never
negative.

* The default budget is **0.00**: nothing is looked up until one is set.
* A budget above **50.00** (`MONTHLY_CAP_USD`) raises `BudgetRefused`. It is
  refused, not clamped: a number above the owner's ceiling is a mistake to
  surface, not to absorb. 50.00 exactly is accepted; 50.01 is not.
* A negative, non-finite or non-numeric amount raises `BudgetRefused`.
* A price of **0 buys 0 lookups**. The existing price setting defaults to 0
  meaning "not priced"; that must never read as "free".
* Every **call** counts as one paid lookup, although the provider bills only
  a name that resolves. The real spend can therefore only be at or below the
  plan — the direction a hard cap needs.
* `spent_this_month_usd` is the caller's figure and must be **all lead-data
  spend** of the month, not only domain lookups: the owner's $50 is for lead
  data as a whole.

### Progress is the caller's, and explicit

`run` writes nothing, so it cannot remember where it stopped. The first build
had no cursor: `batch_lead_ids_needing_domain` returned the oldest 100
domain-less leads on every call, and a lead the lookup could not resolve
still had no domain — so a batch of 140 never reached lead 101 and paid for
the same failed lookups each time (M-92). Three things now stop that:

1. **A cursor the caller must pass.** `run(..., after_id=...)` is a
   **required** keyword with no default: `None` means "from the start", and
   forgetting it is a `TypeError`, not a silent restart. The result carries
   `next_after_id` — the last lead this call looked at — to hand to the next
   call, and `more`. Order is `created_at`, then `id`. A cursor that is not a
   lead of this batch (or is another account's) raises
   `app/services/lead_domain_search.py` (CursorNotFound) rather than
   restarting from the top.
2. **`already_settled`**, an optional id set (at most `MAX_ALREADY_SETTLED`,
   1,000) for leads the caller settled outside the cursor's order.
3. **The existing mark.** A lead whose `enrichment_json["domain_lookup"]
   ["result"]` already holds an answer is no longer selected, so once the
   caller persists outcomes (see Wiring) a restarted run does not pay twice
   even with a lost cursor. `include_answered=True` on the query restores the
   old selection.

**Signature change, the one break in this module:** a caller written against
the first build, `run(db, batch, owner_id=...)`, now fails with a
`TypeError` until it passes `after_id`. That is intended. The cursor reaching
lead 101 and beyond is tested over 205 leads in three runs
(`tests/test_lead_domain_search.py`, TestCursor).

The cursor is the caller's to keep — for a Celery stage, the argument of the
next `task.replace`. Nothing here stores it, because this change may not add
a table or a column.

### The cap under concurrency

**The $50 cap is NOT safe under concurrency.** `allowance` is arithmetic over
`spent_this_month_usd`, a figure the caller read once before the run. Two
runs that start together — two batches, a retry beside the original, two
accounts on one deployment — each read the same month-to-date figure and each
spend the same remainder. With $10 left, both spend $10. The owner's
"cannot spend 0.1 more than $50" holds **only while one run at a time
exists for the whole deployment**, and nothing in this module enforces that.

What would make it safe, none of it built here:

* **A reservation ledger**: a row per planned lookup (or one counter row per
  month) written and committed **before** the call, under a row lock or a
  `UNIQUE` month key with an atomic `UPDATE ... SET spent = spent + price
  WHERE spent + price <= cap`, so the database refuses the lookup that would
  cross the cap. That needs a table, hence a migration.
* **Or a single-run lock** for the month's lead-data spend:
  `pg_try_advisory_xact_lock` held in a transaction that stays open on a
  **separate connection** for the length of the run (M-99 — a session-level
  lock is unsafe on the pooled endpoint production uses), with the spend
  figure re-read inside it.

Until one exists, a caller must run this stage serially (the worker runs at
concurrency 1 today, which is configuration, not a guarantee) and must not
describe the cap as hard.

### Free candidates

From data already on the row, best first:

1. a website the source stated — any key of `enrichment_json["raw"]`, of a
   provider payload's `organization`, or of the source record's own columns
   when the caller passes them (`record_raw`), whose name is one of
   `app/services/business_dataset.py` (COLUMN_ALIASES)'s `domain` aliases;
2. the domain of a business email — `Lead.email`, then the same rows' email
   columns — unless it is in `FREE_MAIL_DOMAINS`.

`FREE_MAIL_DOMAINS` is explicit and small: the account's own
`app/services/guardrails.py` (CONSUMER_DOMAINS), which a test holds it a
superset of, plus the US ISP mailboxes small trades use (`comcast.net`,
`att.net`, `sbcglobal.net`, …). A platform page (Facebook, Yelp) is never a
domain: values pass through the import's own normaliser.

A dataset lead's `raw` holds eight fixed keys, none of them a website
(`app/services/dataset_lead_source.py` (record_to_raw)), so for dataset leads
the website column is reachable only through `record_raw`, which the caller
must load from the shared record.

### The acceptance rules are the existing ones

Every candidate, free or paid, goes through `app/services/domain_lookup.py`
(names_match) and then `app/services/domain_lookup.py` (geography_allows) —
**called, not copied**; a test replaces both and sees them invoked. Nothing
is relaxed (M-52), and the order of authority is unchanged: the lead, then
the strategy's declared locations, then nothing, and nothing allows (M-57).
The basis used is returned on every outcome (`geography`) so the caller can
write it exactly as `resolve_domains` does.

A consequence to know: a free candidate has **no organisation name** beside
it, so `names_match` can accept it only when the domain's first label spells
the business name (`coolair.example` for "Cool Air Services LLC"). A real
business on a domain that does not spell its name is rejected. That is the
existing rule's cost — "a missed match costs one lead; a wrong match emails a
stranger" — and it is not softened here.

### Outcomes

`already_had`, `found_free`, `found_paid`, `rejected` (with the rule's own
word in `reason`: `rejected` for the name, `geography_mismatch` for the
place), `not_looked_up_budget`, `no_candidate` (with `reason: not_found` when
a paid lookup answered with nothing). Three more, so that no code lies about
why a lookup was not made:

* `previously_looked_up` — the row already holds an **answer** from an earlier
  lookup (`not_found`, `rejected`, `geography_mismatch`); it is not paid for
  again (GAP-LV-19). A stored `error` is not an answer and may be asked again.
* `lookup_error` — the caller's lookup raised. Only the exception's class is
  logged; none of its text is kept.
* `not_looked_up_paused` — an earlier lookup in the same run raised, so the
  provider is not asked again for the rest of that run (M-90).

A lead with no company name is never sent to the paid lookup.

### It writes nothing

No lead, no batch, no ledger row; a test watches the statements sent and sees
only `SELECT`. The caller persists. `run` calls `on_settled(lead, record)`
as soon as each lead is settled and before the next is looked at, so a paid
answer can be committed before the next one is paid for (M-92).

### No network

The module imports no HTTP client, no provider adapter, no `safe_fetch` and
no model client (asserted over its AST). The paid lookup is a callable the
**caller** hands in; tests hand in a counting stub (R-S6).

## The arithmetic, stated honestly

| Number | Value | Measured or assumed |
|---|---|---|
| Leads sourced a month | 270,000 | The owner's own answer (3× a 90,000 target), `docs/program/run-pipeline-v2/STEPS.yaml` |
| Price of one lookup | $0.0245 | Vendor page read 2026-11-18, Starter plan; **the only plan a $50 cap can buy** ($49) |
| Lookups $50 buys at that price | **2,040** (the plan itself holds 2,000 credits) | Arithmetic |
| At the Growth or Scale per-credit rate | 3,355 / 4,180 | Arithmetic only — those plans cost $149 and $299, above the cap |
| Catalogue rows carrying an email | 483,896 of 2,191,968 = 22.1% | Measured 2026-12-12 (`docs/features/open-data-lead-sources.md`, `app/services/lead_source_catalog.py`) |
| Catalogue sources mapping a website | 1 of 24 (81 of 115 rows) | Measured, same file |
| Share of names Hunter resolves | 58% | Measured 2026-12-06 on 50 well-documented firms; registry rows will be **lower** |

If the 270,000 are drawn in proportion to the catalogue — an **assumption**;
the real mix depends on each strategy's ICP — about **210,000** arrive with
no email and no website, and about 60,000 with an email. So:

* **2,040 paid lookups against roughly 210,000 leads with nothing to derive a
  domain from: under 1%.** At the cap, the paid search cannot be the main
  answer to the owner's sentence; it reaches about one lead in a hundred, and
  only if the whole $50 goes to domain search and none to email finding or
  verification, which draw on the same budget.
* The free path helps only the ~60,000 with an email, and only those whose
  address is not free-mail **and** whose domain spells the business name.
  **That share is unmeasured.**
* Everything else gets `not_looked_up_budget`, and the run says so with a
  count rather than dropping anything.

Reaching every domain-less lead at $0.0245 would cost about $5,150 a month.
That is the gap between the sentence and the cap; closing it is an owner
decision, not something code can do.

## Wiring (not done here)

* **Flag — registered 2026-12-13, still off, and no stage reads it.**
  `domain_search_enabled` is in `app/services/system_settings.py` (DEFAULTS)
  with a default of False, pinned by `tests/test_run_pipeline_v2_flags.py`.
  The `domain_search_monthly_budget_usd` setting was **not** added: a float
  setting has no ceiling and no negative check in `system_settings._coerce`,
  and nothing would read it until the stage below exists.
* **Call site.** In `app/workers/lead_tasks.py`, a stage **after
  `verify_emails` and before `read_lead_websites`**: after find-emails, so
  the existing lookup has already answered for email-less dataset leads and
  `previously_looked_up` stops a second payment; before the website stage, so
  a domain found here is opened in the same run. It must start through
  `_run_stage` (M-107) and hand over like the other stages.
* **The cursor.** Pass `after_id=None` on the first run and the previous
  result's `next_after_id` on each handover; stop when `more` is false.
* **Persistence.** In `on_settled`, write `company_domain`,
  `domain_lookup` (`result`, `domain`, `organization`, `geography`) and the
  provenance row exactly as `resolve_domains` does, and commit per lead.
* **The spend ledger.** `spent_this_month_usd` needs a month-to-date figure
  for lead data in dollars. The ledger exists (`enrichment_attempts`, read by
  `app/services/spend_guard.py` (month_spend)), but it is priced at 0 by
  default, and a `lookup` callable that bypasses the adapter's `call()` would
  write no row. Pass the adapter's own `find_domain` so each call is metered,
  and set the Hunter price before any budget above 0.

## Open, reported not fixed (R-C1)

* **The monthly cap is not safe under concurrency** (see "The cap under
  concurrency"); it needs a ledger or a lock, which needs a migration.
* `count_needing_domain`, and so `plan`'s `needing` figure, still counts a
  lead that already carries a lookup answer; the batch query does not select
  it. The plan can therefore overstate, never understate, the work left.
* The cursor compares `created_at` inside the database; PostgreSQL was not
  run (the offline suite is SQLite).
* Dropped `no_domain` leads are counted by no stage.
* A dataset lead's website column is not carried onto the lead.
* `domain_lookup._allowed_countries` and `business_dataset._domain` are
  private names this module calls rather than copies.
* The existing lookup in the find-emails stage still has no budget of its
  own; this module's allowance does not bound it.
* STEPS.yaml names `app/services/domain_lookup.py` and
  `tests/test_website_stage.py` for P6.3; this change edits neither, so the
  step's two named tests do not exist yet.

## Not wired on 2026-12-13, and exactly what is missing

The lead-chain wiring of 2026-12-13 registered `domain_search_enabled` (default
False) and wired nothing:

1. **Month-to-date lead-data spend in dollars.** `allowance` and `plan` need
   `spent_this_month_usd`. `enrichment_attempts` counts calls and
   `spend_guard` meters a batch, but the price per call is 0 by default, so no
   honest dollar figure exists. A ledger was not invented.
2. **The monthly budget as a setting.** A float setting has no ceiling and no
   negative check in `system_settings._coerce`; the module's default constant
   stands until that is decided.
3. **Persistence.** The module writes nothing by design; storing an accepted
   domain means repeating what `resolve_domains` does (domain, geography
   basis, attempt row), which belongs in one place.
