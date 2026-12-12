# `source` removed from the lead-sourcing request

Owner decision, 2026-12-12: "remove source from the API".

## What was wrong

`POST /strategies/{strategy_id}/leads/source` accepted a `source` field
(`SourceLeadsRequest` in `app/api/schemas.py`) whose description read:

> `'provider'` = the configured data provider (Apollo); `'dataset'` = filter the
> shared business dataset an admin imported. Omitted = DEFAULT_LEAD_SOURCE (the
> dataset, falling back to the provider when nothing in it matches).

**Every clause of that was false.** Sourcing went dataset-only on 2026-12-07
(PR #399, commit `d2a06964`): `business_dataset.choose_source` stopped reading
its `requested` argument and returns the dataset for every call. Proven by
execution rather than by reading:

```
source='provider'   -> ACCEPTED, stored as 'provider'
source='dataset'    -> ACCEPTED, stored as 'dataset'
choose_source signature: (db, criteria, requested=None)
does the body read `requested` at all?   NO   <- the parameter is dead
does it ever return anything but the dataset?   no (one return: SOURCE)
```

So a caller could ask for Apollo, receive dataset leads, and be told nothing.
There was also no fallback of any kind.

## The second defect the removal exposed

The route's empty-match guard was keyed on the field:

```python
if body.source == "dataset" and (not can_filter(criteria)
                                 or count(db, criteria) == 0):
    raise HTTPException(409, {"code": "DATASET_NO_MATCH", ...})
```

No shipped client ever sent `source` (see "Clients" below), so **in practice
that guard ran for nobody.** Criteria the dataset *can* filter but that match
nothing therefore queued a batch which could only come back empty — the
`lead_search_found_none` symptom. `choose_source` does not close the gap: it
answers "can these criteria be filtered at all", not "does anything match".

Reproduced before the fix, in `tests/test_source_param_removed.py`:

```
assert bd.can_filter(criteria) is True      # shape is filterable
assert bd.count(db_session, criteria) == 0  # nothing matches
POST .../leads/source  ->  202 Accepted     # a doomed batch was queued
```

Meanwhile `source_dataset_leads` ran the same check **unconditionally**
(`app/mcp/tools/campaigns.py`), so the REST route and the connector tool
disagreed about one rule — the M-93 shape, inverted. Removing `body.source`
forces that branch to resolve either way; keeping the guard for every caller
is the conservative half, and it is what the tool already did.

## What changed

| File | Change |
|---|---|
| `app/api/schemas.py` | `source` deleted; `model_config = ConfigDict(extra="forbid")`; `icp_criteria`'s description corrected to say which keys actually filter |
| `app/api/leads.py` | `choose_source(db, criteria)`; the empty-match guard now runs for every caller |
| `app/services/business_dataset.py` | the dead `requested` parameter removed; the docstring states that it answers filterability, not match |
| `app/services/pipeline_run.py` | stops passing the dead argument; `source_requested`'s docstring now says what it really decides |
| `app/mcp/tools/campaigns.py` | stops passing the dead `"dataset"` argument |
| `frontend/src/lib/leadOutreach.ts` | `LeadSourceChoice`, `LEAD_SOURCE_OPTIONS` and `wireSource()` removed — an empty array and a function that returned `undefined` for its one input |
| `frontend/src/lib/api/outreach.ts` | `sourceLeads`' unused `source?: "auto"` parameter removed |
| `frontend/src/components/strategy/OutreachPanel.tsx` | stops calling `wireSource("auto")` |
| `sdk/src/clienthunter/client.py`, `models.py` | docstrings stopped saying "Apollo" and now name the filterable keys (D1/D4) |
| `ERRORS.md` | the route's `DATASET_NO_MATCH` registered: it uses `detail={code,message,criteria}`, not the `{error,message}` the tool uses |

### Why extras are forbidden rather than ignored

Pydantic ignores undeclared keys by default, so simply deleting the field
would have left `source="provider"` *still* silently discarded — the same
defect with honest documentation. `extra="forbid"` makes it a 422 that names
the field, so a caller who believed the old description is told. The
deliberate side effect: a misspelt `max_lead` is refused too, where it used to
be dropped and leave the batch on the server-wide cap.

## Clients

Nothing shipped sends `source`, so no client changes behaviour:

- **Web and Android** (one Capacitor build): `sourceLeads` posted
  `{ max_leads }` only, and `wireSource()` returned `undefined`.
- **Python SDK**: `_LeadsResource.source` builds a body from `max_leads` and
  `icp_criteria` only. No major bump is needed — nothing it sends changes.
- **MCP connector**: `source_dataset_leads` takes `strategy_id` and
  `max_leads`; it never had a source argument.

A third-party script that sent `source="provider"` was already getting dataset
leads. It now gets a 422 instead of silent substitution.

## Out of scope — reported, not fixed (R-C1)

`RunOutboundIn.source` on `POST /strategies/{strategy_id}/run-outbound` is a
**different** field, `Literal["apollo", "hunter", "dataset"]`, and it is not
wholly dead: `"hunter"` reaches `email_finder_provider` and names the batch's
email finder. But `"apollo"` is accepted and sources from the dataset with no
error — the same lie, on another route. Deciding its fate would remove or keep
a working capability, which is the owner's call, so only its docstring was
corrected here. Separately, the Campaigns page's Run Pipeline modal defaults
`source: "auto"`, which that `Literal` refuses with 422.

`_location_clause` reads a two-letter country code as a US state: `"Berlin, DE"`
becomes `(city='berlin' OR county='berlin') AND state='de'` -- Delaware, because
`"de"` is in `_STATE_CODES`. Found while seeding the test fixture, whose Berlin
row therefore carries `state="de"` to match what the code does. Same family as
the `ca`/`de`/`in`/`wa`/`pa`/`ma` collisions already recorded for lead
timezones (GAP-OUT-12). Not fixed here: it changes which rows every location
search returns.

The two `DATASET_NO_MATCH` shapes also still differ: the route answers
`{code, message, criteria}` with an upper-case code, the connector tool
`{error, message}` with a lower-case one, against the `ERRORS.md` convention.
Both are now registered; unifying them would break the web app's
`sourceErrorMessage`, which reads `detail.code`.

## Tests

`tests/test_source_param_removed.py` — 9 tests, **6 red before the change**:
the field is gone, `choose_source` takes no `requested`, `source="provider"`
and `source="dataset"` are both refused and name the field, a misspelt field
is refused, omitting it still sources from the dataset, the SDK's exact body is
accepted, and the empty-match guard now refuses for a caller that omits
`source`.

Rewritten, each naming the changed requirement inline (R-G2):
`tests/test_business_dataset.py` (5 — including `test_provider_source_is_no_longer_valid`,
which asserted `status_code in (202, 400)` and so could not fail),
`tests/test_hunter_email_finder.py` (3 dead-parameter tests replaced by one
that asserts the surviving rule), `tests/test_find_leads_in_flight.py` (its
helper sent `source="provider"`, which is how those tests were passing through
the hole — the file now seeds one matching dataset row),
`frontend/src/tests/leadOutreach.test.ts`.

**Eleven tests in four other files** post to this route and are about something
else -- plan caps, metering, local-business criteria building. They were green
only because the route queued a batch against an empty dataset, so each now
takes the shared `sourceable_dataset` fixture (`tests/conftest.py`), four
synthetic rows covering the ICPs the offline suite sources against. That churn
is the measure of how broadly the old guard was unreachable.
