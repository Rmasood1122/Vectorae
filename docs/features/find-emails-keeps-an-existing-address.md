# The find stage keeps an address the lead already had

Spec for the one-branch change in `app/workers/lead_tasks.py`
(`_find_emails_waterfall`). Filed while diagnosing 174 `dropped` leads on one
live strategy (see "What this does NOT explain" below).

## The requirement

A lead that reaches the find-emails stage **already carrying an email address**
must not be dropped by that stage for an email-**discovery** failure. Discovery
failed only for a lead that had nothing to discover from; a lead that arrived
with an address never had that problem, and `no_email_found` is simply untrue
of it.

## What was wrong

There are two find-emails paths and they are documented as producing "the same
counts and the same statuses":

* the legacy path begins each lead with `if lead.email: → EMAIL_FOUND;
  continue` — a lead with an address is never searched for and never dropped;
* the waterfall path (`_find_emails_waterfall`, the live path since
  `waterfall_enrichment_enabled` defaults True — GAP-OUT-04 / #332) had **no
  such guard**. It ran the provider chain for every lead, and when the chain
  returned no candidate at all (`waterfall_enrichment.NOT_FOUND`) it set the
  lead `DROPPED` with `dropped_reason = "no_email_found"`, keeping the address
  on the row.

The chain returns `NOT_FOUND` for a lead that has an address whenever the
`apollo` step — `SourceEmailStep`, the step whose whole job is to offer the
address the lead already carries — is not in the chain. That step is in the
chain only while the `waterfall_provider_order` setting names it. The default
is `apollo,hunter`, so the default configuration does not hit this; but the
order is an **operator setting in /admin/settings and needs no deploy** (the
same class of trap as M-81). With an order of, say, `hunter` alone, every lead
whose company domain is unknown gets no candidate from any step:
`HunterFinderStep.find` returns `email=None, called=False` without a request.

Two consequences made it worse than one wrong status:

1. The address is thrown away as a send target although nothing ever said it
   was bad. These are the cheapest leads in the system — already bought, or
   imported by the customer.
2. `no_email_found` **is** in `lead_recovery.RECOVERABLE`, so recovery returns
   such a lead to `ENRICHED` and re-runs the same stage, which drops it again
   for the same reason. Each round pays the chain again for nothing.

Inconsistent with its own neighbour, too: in the same loop, a lead whose
existing address the verifier calls **invalid** is kept at `EMAIL_FOUND` (the
verify stage decides), while one the chain never looked at was dropped.

## What changed

One branch, before the existing drop:

```python
if result.verdict == wf.NOT_FOUND and original:
    lead.status = LeadStatus.EMAIL_FOUND
    session.commit()
    already_had += 1
    continue
```

`original` is the lead's address as the loop found it (already captured above
for the `is_new` test). Deliberately narrow:

* **`SUPPRESSED` still drops the person.** One opted-out address is the person
  opting out (R-L1); that branch is untouched, and a test asserts it.
* **Nothing is promoted.** `EMAIL_FOUND` is not a send gate —
  `ENROLLABLE_STATUSES` is exactly `{VERIFIED}` — so the verify stage still has
  to ask the provider, and an undeliverable address is still dropped there. No
  send-path code was touched.
* **No new drop reason, no new status, no schema change.**
* A lead that arrives with no address is unaffected: `original` is empty and it
  is dropped as `no_email_found`, which is the truth about it.

## Tests

`tests/test_waterfall_enrichment.py::TestAnExistingAddressSurvivesTheFindStage`
(5 cases): the address survives a chain that finds nothing; the kept lead is
still verified before it can be mailed; an undeliverable address is still
dropped by the verify stage; a suppressed address still drops the person; and
the shipped default order already kept the lead, which is what pins the fact
that the operator setting is what made this reachable.

Pre-fix, the first three fail — the first with
`<LeadStatus.DROPPED> is <LeadStatus.EMAIL_FOUND>` on a lead whose address is
still on the row.

## What this does NOT explain

The 174 `dropped` / `bulk_import` leads this was found while diagnosing were
**not** dropped by this branch. A CSV import never runs the find stage:
`prepare_import_verification` creates its batch at `VERIFYING` and
`start_import_verification_chain` runs verify → finalize only. Those 174 are
accounted for by exactly one of three paths, which only a read-only query
against production can separate:

| What to read on the lead | Path | Recoverable by `lead_recovery`? |
|---|---|---|
| `enrichment_json.dropped_reason` is `suppressed` or `excluded` | `prepare_import_verification` (`app/workers/lead_tasks.py` (prepare_import_verification)) | No — `TERMINAL` |
| no `dropped_reason`, and `enrichment_json.verification.status == "undeliverable"` (or `email_verdict.verdict == "invalid"`) | the verify stage's own verdict | **No** — `classify(None)` is `"unknown"`, which is never recovered |
| no `dropped_reason` and no undeliverable verdict | a person or the connector moved the lead (`lead_status.set_status`, the kanban route or the `set_lead_status` tool) | No — same `"unknown"` |

The second and third leave a lead permanently stuck: `ALLOWED_TRANSITIONS`
maps `DROPPED` to the empty set, so no manual move out of it exists either.
That gap is reported, not fixed here (R-C1).
