# LinkedIn connections as mailable leads

**Status:** implemented · **Branch:** `feat/linkedin-connection-enrichment`
**Code:** `app/services/linkedin_connection_enrich.py`, `app/api/linkedin_network.py`
(`POST /linkedin-network/to-leads`) · **Tests:** `tests/test_linkedin_connection_enrich.py`

## The problem

A user uploads their own LinkedIn `Connections.csv`. The file's email column is
**discarded at parse time** and `LinkedInConnection.email` is always NULL — a
privacy boundary the import notice promises and the sealed
`tests/test_linkedin_l3_attestation.py::TestNeverEmail` pins.

So a connection has never been mailable. `convert_connections_to_leads` answered
every request with `skipped_no_email` and a note suggesting the user upload a
different CSV. For an account whose whole lead pool is its LinkedIn network,
that is a dead end.

## What changed

The address is no longer *read from the file*. It is **found**, by the two
providers the product already pays for on every other lead:

1. **Apollo** `people/match` on (first name, last name, company).
2. **Hunter** `find_domain(company)` then `find_email(full_name, domain)` —
   used when Apollo returns no unlocked address (Apollo sends a placeholder for
   addresses you have not paid to unlock; `app/integrations/apollo.py` already
   treats those as "no email so Hunter can find one instead").

The stored connection row is **never written to**. Only the new `Lead` carries
an address, and its provenance records which provider found it:
`apollo` or `hunter_pattern` — never `hunter_verified`, because `find_email`
returns a pattern-derived address and the verify stage is what decides.

## What it does not decide

Nothing here sends. A lead lands at `EMAIL_FOUND` in a batch at `VERIFYING` and
goes through the ordinary verification stage. `ENROLLABLE_STATUSES` is exactly
`{VERIFIED}`, so enrolment still requires verification, the campaign's normal
launch and the daily send approval. Every existing guard applies unchanged (R-L1).

## Spending

Both providers bill per lookup, so the call **defaults to a dry run**:
`dry_run: true` returns `would_enrich` and calls neither provider.
`max_connections` (default and hard ceiling 500) bounds one call, and the
plan's lead room bounds it further. At the measured rates in
`docs/features/cost-based-pricing.md` a lookup is ~$0.022–$0.037.

## Why a connection produces no lead

Each reason is named on the result so a failure is never a silent zero
(the GAP-LV-01 lesson — a provider fault that reads like a clean negative is
the expensive bug):

| Reason | Meaning | Recoverable |
|---|---|---|
| `no_domain` | no company on the connection, or no domain found | yes |
| `no_email_found` | both providers searched and found nothing | yes |
| `enrichment_error` | a provider failed — **not** a clean negative | yes |
| `casl_no_consent` | a Canadian address; see below | yes, with consent |
| `suppressed` | unsubscribe or exclusion list | no — a person's decision |
| `already_a_lead` | this address is already a lead on this strategy | n/a |

## Canada

`CASL_COUNTRIES = {"CA"}`. CASL requires express or implied consent, and a
LinkedIn connection is neither — implied consent wants an existing business
relationship (a purchase or enquiry inside 24 months) or a conspicuously
published address. **Nothing on the send path checks CASL today**: the
email-network path checks it at its own door (`email_network_messages.contact_block`)
and `recipient_guards` does not, so a Canadian connection would otherwise be
mailed with no basis at all. Excluded here with a named reason rather than
silently dropped, so it is recoverable if consent is later obtained.

## The notice and the help centre

This changes what the product does with uploaded connections, so the text that
describes it changed in the same PR:

* `app/services/linkedin_consent.py` — notice version `2026-11-02.1` →
  **`2026-11-21.1`**. The purpose now covers email outreach; the body says
  plainly that the address is looked up from the name and company via Apollo
  and Hunter and never comes from the uploaded file; the "never does" list
  keeps LinkedIn automation, cross-account sharing and reading from LinkedIn.
* `docs/help-center/11-linkedin.md` and its `frontend/src/content/` copy —
  the sentence "your connections are never added to email campaigns" is
  replaced by what is now true.

Users are **re-asked on their next upload** because the version changed — the
mechanism already existed. This is not a gate change: no sealed file is
touched, and all 64 sealed LinkedIn and privacy-doc tests stay green.

## Open, owner elsewhere

* **Subprocessors.** Apollo and Hunter now process LinkedIn-connection data.
  `docs/PRIVACY_POLICY.md`'s subprocessor list is already open as **GAP-LI-04**
  (it still names removed providers) and needs both added — founder + lawyer.
* **Lawful basis.** Legitimate interests for B2B email to one's own first-degree
  professional connections is the user's attestation to make, not the product's.
* **Row cap.** The importer still caps at 30,000 rows per file
  (`linkedin_network.MAX_ROWS`); a larger network uploads in parts.

## 2026-12-17 — the lead now carries its profile URL (GAP-LI-10)

`convert` wrote the connection's profile URL **only** to
`enrichment_json["linkedin_connection"]["profile_url"]` and never to
`Lead.linkedin_url`. `personalization_context.linkedin_url_for` looks for the
key `linkedin_url` (or `person.linkedin_url`), so the backfill could not recover
it either. Two consequences, both live on `master` until this change:

* `sequence_engine` gates a LinkedIn-first sequence on
  `Lead.linkedin_url.isnot(None)` — with a comment stating the intent, "a lead
  Apollo found no email for is still reachable". So every lead this path built
  was unreachable on the one channel it exists for: a working gate nothing could
  pass (GAP-UI-01's shape).
* `linkedin_tasks.create` refuses an empty profile URL with 422, so no assisted
  task could be made for such a lead either.

Now set from `linkedin_profile.public_profile_url(conn.profile_url)` — the one
home of the slug rule, so the stored value is canonical
(`https://www.linkedin.com/in/<slug>/`, tracking query string dropped) and
matches what suppression normalises against. **A connection whose export row had
no URL leaves `Lead.linkedin_url` NULL**: it fails closed rather than inventing
one, and the LinkedIn step then skips that lead instead of 422-ing at send time.

Tests: `tests/test_linkedin_connection_enrich.py::TestConvert`
— `test_the_lead_carries_the_profile_url_so_linkedin_steps_can_reach_it` (red
before the fix: `assert None == 'https://www.linkedin.com/in/Dana-Okafor/'`) and
`test_a_connection_with_no_profile_url_leaves_the_lead_url_null`. No migration,
no send-path change (R-L1), no sealed file touched.

**Not backfilled:** leads this path created earlier still have a NULL
`linkedin_url` while holding the URL in `enrichment_json`. A backfill is a
data-mutating script and needs its own dry run and go-ahead (R-S7).
