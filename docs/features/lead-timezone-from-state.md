# A lead's timezone from a bare US state (GAP-OUT-12, lead half)

Spec for the change on `claude/fix-lead-timezone`. The resolver itself is
`app/services/lead_timezone.py` and predates this (shipped in #319, documented
in `docs/features/autopilot-launch.md` section 3.4); this document covers only
what changed and, more importantly, what it does **not** fix.

## 1. The defect

The send window (`sequence_engine.next_window_slot` / `in_send_window`, hours
from `settings.send_window_start_hour` / `send_window_end_hour`) runs in the
lead's own zone, read through `lead_timezone.resolve`. A lead whose location
did not resolve fell through to the deployment default, which is UTC. 09:00Z is
**04:00 US Eastern**, and this account's leads are all US home-services
contractors. Live evidence: 48 emails sent between 2026-11-26 and 2026-12-02
produced 4 opens, consistent with mail landing at 4am local.

Two location shapes failed to resolve and now do:

1. **A full US state name with no country on the row.** `zone_for` requires a
   country before it will look in a state table, so `{"state": "California"}`
   resolved to nothing even though a US state is itself evidence of the
   United States. `app/services/lead_timezone.py` (us_state_zone).
2. **The shared dataset's enrichment payload.** `DatasetLeadSource.enrich`
   built its `organization` dict from `industry`, `city` and `country` only,
   dropping the `state` that `record_to_raw` had already put on the lead. The
   United States is multi-zone, so that payload could never yield a zone --
   M-52's shape, evidence generated upstream and discarded a layer later. It
   now carries `state` and `postal_code` as well
   (`app/services/dataset_lead_source.py` (enrich)).

## 2. The state table and the ambiguity

The state table is not new. `_US_STATES` in `app/services/lead_timezone.py`
maps all 50 states plus DC and Puerto Rico to one IANA zone each, choosing for
a split state **the zone most of its people live in**. The states that straddle
two zones, and the call made for each:

| State | Zones it spans | Chosen | Why |
|---|---|---|---|
| Texas | Central, Mountain | `America/Chicago` | only the El Paso / Hudspeth corner is Mountain |
| Florida | Eastern, Central | `America/New_York` | the western panhandle is Central |
| Michigan | Eastern, Central | `America/Detroit` | four western Upper Peninsula counties are Central |
| Indiana | Eastern, Central | `America/Indiana/Indianapolis` | the Chicago and Evansville corners are Central |
| Kentucky | Eastern, Central | `America/New_York` | roughly half the land, but Louisville and Lexington are Eastern |
| Tennessee | Eastern, Central | `America/Chicago` | Nashville and Memphis are Central; Knoxville and Chattanooga are not |
| Kansas | Central, Mountain | `America/Chicago` | four far-western counties are Mountain |
| Nebraska | Central, Mountain | `America/Chicago` | the western panhandle is Mountain |
| North Dakota | Central, Mountain | `America/Chicago` | the south-west corner is Mountain |
| South Dakota | Central, Mountain | `America/Chicago` | the state splits near the Missouri; Sioux Falls is Central |
| Oregon | Pacific, Mountain | `America/Los_Angeles` | most of Malheur County is Mountain |
| Idaho | Mountain, Pacific | `America/Boise` | the northern panhandle is Pacific |
| Nevada | Pacific, Mountain | `America/Los_Angeles` | West Wendover is Mountain |
| Alaska | Alaska, Hawaii-Aleutian | `America/Anchorage` | the far western Aleutians differ |
| Arizona | Mountain, no DST | `America/Phoenix` | the Navajo Nation does observe DST |

The worst case any of these can be wrong by is **one hour**, which moves a
09:00 send to 08:00 or 10:00 local. That is inside business hours either way,
which is why a population-weighted guess is acceptable here and a guess
between continents is not.

## 3. What is deliberately NOT resolved

A **bare two-letter code with no country** stays unresolved. The code space
collides across the four state tables and with the single-zone country table:
`ca` is California and Canada, `de` Delaware and Germany, `in` Indiana and
India, `wa` Washington and Western Australia, `pa` Pennsylvania and Para, `ma`
Massachusetts and Maranhao, `al`/`ms`/`mt`/`pr`/`sc` all collide with Brazilian
states. Resolving one of those by preference would send mail at the wrong hour
on the wrong continent -- a worse version of the defect being fixed, not a fix.
`Georgia` is excluded for the same reason: it is also a country.

A code **beside its country** resolves exactly as before, and that is the shape
the dataset path actually produces: `business_dataset.normalise` infers
`country = "US"` from any recognised state code, so a correctly imported
dataset record arrives as `{"state": "tx", "country": "US"}` and has resolved
to `America/Chicago` since #319.

A row that names its country is never overridden by a US state name on the
same row, even for a country no table covers.

`postal_code` is now carried on the dataset payload but is **not** read by the
resolver. A US ZIP-to-state table would resolve a record that has a ZIP and no
state; that is a separate change and is reported, not made.

## 4. The boundary: what this does not touch

The remaining half of GAP-OUT-12 is the **deployment-wide UTC fallback** for a
lead with no location at all, and for an account that never chose a timezone.
That chain is pinned by the sealed `tests/test_compliance.py`
(`test_invalid_lead_timezone_falls_back` asserts a lead with an unusable zone
falls back to `settings.send_window_timezone`) and by the sealed
`tests/test_daily_send_approval.py`, so changing it is a gate PR (R-G1) plus a
founder decision. It is out of scope here and untouched: both sealed files pass
unchanged, and `tests/test_lead_timezone.py`
(`test_a_lead_with_no_location_at_all_is_untouched`) pins that a locationless
lead still gets the deployment default.

The compliance region is also untouched. `compliance_region.lead_region` reads
the lead's **country** first and a stored `timezone` only when no country is
known; `lead_timezone.record` still stores only a zone derived from the lead's
own location and never a fallback, so a US state can make a lead look American
-- which it is -- and the account's or the strategy's whereabouts still cannot.

## 5. How much this actually helps

Honestly: **unknown, and possibly nothing**, because it depends on data that
cannot be read from here (R-S2 forbids touching production). What is known:

* A dataset lead that carries a **state** already resolved before this change,
  because `normalise` supplies the country. For those leads this change is a
  no-op and the 4am sends were never explained by the resolver.
* A dataset lead with **no state** cannot be helped by any pure function. Per
  GAP-LV-04, records imported before the `city_state_zip` fix carry no state at
  all, and STATUS.md records that re-importing them is the remedy.
* So the shapes this change newly resolves are a full state name with no
  country (an Apollo-shaped row) and the dataset `organization` payload in
  isolation. Neither is known to be the shape this account's 48 leads take.

**The measurement that decides whether this is worth anything** is one
read-only count on production, which a founder must run:

```sql
SELECT enrichment_json->'raw'->>'state'  AS state,
       enrichment_json->'raw'->>'country' AS country,
       enrichment_json ? 'timezone'       AS has_recorded_zone,
       count(*)
FROM leads GROUP BY 1, 2, 3 ORDER BY 4 DESC;
```

If that returns mostly `(null, null, false)`, the real fix is **upstream in the
import**: backfill `business_records.state` from `raw_json` (the TDLR rows keep
the original `HOUSTON TX 77002` city field, so the state is recoverable there
even though GAP-LV-04's note says otherwise) or re-import the dataset, and only
then does the resolver have anything to read. `send_diagnostics.diagnose`
already reports the per-source counts (`out["timezones"]`, reason code
`timezone_fallback`) and is the cheaper way to read the same thing.
