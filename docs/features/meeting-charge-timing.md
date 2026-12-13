# Pay-per-meeting billing charges from when a meeting is HELD (2026-12-13)

**Decides** `app/services/usage_meter.py` (`record_meeting_usage`,
`_meeting_held_at`), `app/workers/calendar_tasks.py`
(`on_booking_created_impl`), `app/api/webhooks.py`
(`_process_calendly_event`, `_booked_meta`) ·
**Tests** `tests/test_billing.py::TestMetering`, `tests/test_calendly.py`,
`tests/test_engagement_crm.py::TestBookingCreated` ·
**Migration** none (no schema change; the fix reads a key the BOOKED
outcome's writers now also write to the existing `meta_json` column).

## Problem (GAP-PRICE-05)

`usage_meter.record_meeting_usage` set a pay-per-meeting `BillableMeeting`'s
`charge_after` to `now + grace_hours` (48h), where `now` is the moment the
`BOOKED` outcome was written — i.e. the moment the meeting was **booked**,
never the moment it would be **held**. `billing.charge_due_meetings` only
waives a charge if the lead's status moved back to `REPLIED` (a cancellation)
before `charge_after`.

For a meeting booked for the same day this is harmless. For a meeting booked
days or weeks out — the normal case for a sales call — it is not: the
customer was invoiced 48 hours after the *booking*, while the meeting itself
was still in the future. A no-show or a cancellation that happens on or near
the actual meeting date arrives too late to waive anything, because the grace
window already closed around the booking call. That is exactly the dispute
and refund risk item 22 of the 2026-12-13 audit named.

## Fix

`charge_after` is now computed from the meeting's own scheduled **end**
time (falling back to its start time), never earlier than the booking
instant itself, plus the unchanged 48-hour grace period:

```
charge_after = max(meeting_end_at, booked_at) + grace_hours
```

That time has to travel with the `BOOKED` outcome, so both of its writers
now record it in `Outcome.meta_json`:

- `app/workers/calendar_tasks.py::on_booking_created_impl` (the native
  calendar) already recorded `start_at`; it now also records `end_at` from
  the `CalendarBooking` row.
- `app/api/webhooks.py::_process_calendly_event` (the Calendly webhook) did
  not record a time at all — only the Calendly event id. A new `_booked_meta`
  helper reads `payload.payload.event.start_time` / `.end_time`, the nested
  scheduled-event object Calendly's `invitee.created` delivery carries, and
  adds them to the outcome's `meta_json` when present.

`usage_meter._meeting_held_at` reads `end_at` (else `start_at`) off the
outcome and parses it defensively; a bad or missing value is `None`, and
`record_meeting_usage` then falls back to the pre-fix basis (booking time) —
so a future `BOOKED` writer that does not supply a scheduled time still
works exactly as it did before this change, rather than crashing or silently
never charging.

## What did not change

- The grace period itself is unchanged at 48 hours.
- The waiver rule (`billing._BOOKED_OR_LATER` / `_charge_one`) is unchanged:
  a lead that went back to `REPLIED` before `charge_after` is still waived.
  It simply now has a realistic window to do so, since `charge_after` no
  longer closes before the meeting has happened.
- No schema change: both writers already had a `meta_json` JSON column to
  write into.
- `BillableMeeting.occurred_at` still records the booking instant (used
  elsewhere as "when this was metered"); only `charge_after` moved.

## GAP-PRICE-06: the stale $179 figure (same audit item, separate bug)

Item 23 of the 2026-12-13 audit also named a second, unrelated defect under
the same heading: the live **Terms** page (`frontend/src/app/terms/page.tsx`
section 8) still said pay-per-meeting was "$179 for each meeting" and "no
longer offered to new accounts" — both true before the 2026-11-18 re-price
(`docs/program/DECISIONS.md` PRICE-PPM) and false since. The dynamically
served Pricing page and the live GEO pages (`frontend/src/content/geo/*.ts`)
already read $109 correctly (they call `GET /billing/catalog`); only the
hand-written Terms clause, and 14 files of AI-visibility/GEO *content-prep*
material under `docs/program/ai-visibility/geo/` (not yet published anywhere
— see `citation_acquisition_plan.md`), still carried the old figure, 26
occurrences in all. Fixed by replacing every `$179` with `$109` in those 15
files, and rewriting the Terms clause to also match GAP-PRICE-05's new
"charged from when the meeting is held" wording and drop the stale
"no longer offered" line.

Deliberately **not** touched: the same GEO content library's monthly tier
figures (Starter $149, Growth $349, Scale $699, Enterprise $1,499) are
*also* stale — they predate the 2026-11-18 cost-based re-price and M-87's
further +$200 adjustment (current: Leads Only $459, Starter $479, Growth
$749, Scale $1,799; "Enterprise" is no longer sold at all) — but that is a
separate, much larger staleness problem across the same files, not the
$109-vs-$179 contradiction item 23 named. Reported, not fixed here (R-C1).

## Open

- A Calendly `invitee.created` delivery whose nested `event` object is
  missing `start_time`/`end_time` (not observed in practice, but not
  guaranteed by Calendly's contract either) falls back to the pre-fix
  booking-time basis rather than refusing — reported, not treated as a
  blocker, since the alternative (never charging) is worse.
- A **reschedule** of an already-booked meeting does not re-write
  `charge_after` on an existing `BillableMeeting` row; that is a narrower,
  separate gap (not part of item 22) and is not fixed here (R-C1).
