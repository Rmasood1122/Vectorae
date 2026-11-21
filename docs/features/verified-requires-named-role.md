# Automatic VERIFIED requires a named role

## What it does

A lead is promoted to `verified` automatically only when the email verifier
says the address is deliverable **and** the lead has a non-empty `title`. A
deliverable address with no named role holds at `flagged` instead, for a
person to decide.

`verified` is not a label. It is the send gate:
`sequence_engine.ENROLLABLE_STATUSES` is exactly `{VERIFIED}`
(`app/services/sequence_engine.py:91`), so nothing else makes a lead
mailable. Promoting a row to `verified` is the decision to allow outreach to
it.

## Why

The previous rule was the verifier's verdict alone
(`app/integrations/base.py` `VERIFICATION_TO_LEAD_STATUS`):

```
deliverable -> verified      risky         -> flagged
undeliverable -> dropped     unknown       -> flagged
```

That makes a generic company inbox with no human attached fully mailable.
A real example from the LeadValets pipeline:

```
full_name:    "Mccarthy Building Companies Inc."   <- a company, not a person
title:        null
email:        mccarthybuilding@mccarthy.com
verification: {status: "deliverable", score: 100}
```

`deliverable` promoted that to `verified`. Two consequences:

1. **No personalisation is possible.** With no person there is no first name,
   so a merge falls back to the mangled company name. That is where
   "Hi Llc Solar2sk" comes from — the shared-business-dataset rows carry a
   business name in `full_name` and no title at all (GAP-LV-02, GAP-LV-03).
2. **The ICP cannot be applied.** F-P-T-A's Fit dimension says so itself for
   that lead: "no title on file means we can't confirm an owner-led
   decision-maker". Scoring already knew; the send gate did not ask.

A title is the cheapest available evidence that there is a person at the
other end. This change makes the send gate ask for it.

## The rule

`app/services/lead_status.py` `gate_automatic_verification(status, lead)`:

| Verdict | Title present | Status |
|---|---|---|
| deliverable / VALID | yes | `verified` |
| deliverable / VALID | **no** | `flagged` |
| risky / catch_all / unknown | either | `flagged` (unchanged) |
| undeliverable / invalid | either | `dropped` (unchanged) |

A whitespace-only title counts as absent. The gate only ever moves a status
from `verified` to `flagged`; it never rescues a `dropped` lead and never
promotes anything.

### Why it was held

`flagged` routes a lead to a person, so that person has to be able to tell
"no named role" apart from a risky or unknown verdict. When the gate holds a
lead, `enrichment_json["status_hold"]` is set to `"no_named_role"`, and it is
cleared again if the lead later verifies cleanly (a title was added), so no
stale hold lingers.

That is a **separate key** from `enrichment_json["verification"]`, which keeps
recording what the provider actually said — `deliverable`, score 100, which
remains true. The provider's verdict and our decision not to act on it are
two different facts and are stored as two different things.

Known limitation: the CRM verdict split (`app/services/crm_service.py:383`)
counts these leads as `flagged` without surfacing the reason. Showing the hold
there is a follow-up, not part of this change.

## Where it applies

Every path that promotes a lead automatically, so turning a setting on
cannot bypass it:

| Site | Path |
|---|---|
| `app/workers/lead_tasks.py` verify stage | legacy verifier (live: `waterfall_enrichment_enabled` is OFF by default) |
| `app/workers/lead_tasks.py` waterfall verify stage | F01 waterfall, when enabled |
| `app/services/champion_tracker.py` | a champion's address at a new company |

**Not gated, on purpose:** the manual `flagged -> verified` transition in
`ALLOWED_TRANSITIONS`. A person looking at a lead and deciding to contact it
is the intended escape hatch; this change is about what happens with nobody
watching.

## What it does not do

- It does not fix the mangled `full_name` values. That is `person_name()`
  reading a comma in a business name as `LAST, FIRST` (GAP-LV-03), a separate
  defect with a separate fix.
- It does not reduce the number of leads that reach the verify stage at all.
  Leads still have to get an address found and checked first.

## Effect on existing data

Fewer leads reach `verified`, which is the point. On the LeadValets pipeline
the split falls along the two lead sources:

- shared-dataset rows (~521 of 542) carry `title: null`, so a deliverable
  address holds at `flagged`;
- the CSV-imported rows (21) carry real titles ("President Partner",
  "Co-owner", "Owner") and are unaffected.

Leads already sitting at `verified` are not rewritten. The gate runs when a
verdict is applied, not retroactively.

## Tests

`tests/test_verified_requires_named_role.py`:

- the gate's own table, including that it never rescues a `dropped` lead;
- the **legacy** verify stage (the live path): a titled lead reaches
  `verified`, an untitled one with the same `deliverable` verdict holds at
  `flagged` and is not in `ENROLLABLE_STATUSES`;
- the **F01 waterfall** verify stage with the flag switched on: the same split
  on a `VALID` verdict, so "turning the waterfall on cannot bypass it" is
  tested rather than asserted;
- an **all-paths source guard**: every `<x>.status = <expr>` in `app/` whose
  expression derives from a verifier verdict (`LEAD_STATUS_FOR`,
  `.lead_status`) must route through `gate_automatic_verification`. Found with
  `ast`, so a multi-line call still matches, and a guard-the-guard test fails
  if the scan stops finding the known sites.

That last one is what covers `champion_tracker`, which has no integration test
here, and it is the only check that catches a FOURTH promotion site added
later. Each was proven to fire by reverting a gate site and watching the
matching test fail.
