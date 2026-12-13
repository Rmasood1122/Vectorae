# Daily auto Run Pipeline

A strategy can be given a time of day — in its own time zone — at which
Vectorae runs its whole pipeline, with nobody present. No browser, no phone,
no computer switched on.

## Why this exists

Everything the pipeline does already ran server-side:

| Job | When | What it covers |
|---|---|---|
| `auto-lead-discovery` | 03:15 UTC daily | sourcing only |
| `standing-enrollment-sweep` | hourly | enrolling verified leads |
| `dispatch-due-messages` | every beat burst | sending |

What did not exist was the **whole** pipeline on a clock the owner picks. The
thing the "Run Pipeline" button calls — `app/services/pipeline_run.py` (run) —
was on no schedule at all, so a daily run meant a person pressing a button at
the right hour.

## What it is not

It is a **clock**, and nothing more. Every judgment about what the pipeline
should then do already belongs to `pipeline_run.run`:

- whether verified leads are already waiting uncontacted (`verified_leads_waiting`)
- whether a sourcing batch is already in flight (`batch_in_flight`)
- whether the plan has lead room (`plan_lead_room`)
- whether the spend guard refuses (`spend_guard_refused`)
- whether there are search criteria on record at all (`no_icp`)

None of that is re-decided here. A second opinion would drift from the first.

The scheduled run always passes **`verified_leads_first=True`**. That is the
difference between an attended and an unattended run: a person pressing the
button sees the banner and decides; nobody is watching this one, so it must
never pay a provider for new leads while leads already in hand sit
uncontacted.

## Switching it on

| Route | Does |
|---|---|
| `GET /strategies/{id}/auto-run` | read the schedule |
| `PUT /strategies/{id}/auto-run` | set or move it |
| `DELETE /strategies/{id}/auto-run` | switch it off |

```
PUT /strategies/<id>/auto-run
{"local_time": "09:00", "timezone": "America/New_York"}
```

**Off by default.** All three columns are NULL on every strategy that exists,
and no deployment-wide setting turns this on for anybody. (Contrast
GAP-RT-09, where daily sourcing is default-on with no flag at all.)

## The three things that could go wrong, and what stops each

### 1. Daylight saving

"9am EST" is not a fixed instant. `America/New_York` is UTC−5 in winter and
UTC−4 (EDT) in summer, so a beat entry pinned to 14:00 UTC fires at 9am for
half the year and 10am for the other half.

So the schedule stores an **IANA zone name**, resolved on every tick, and the
beat entry is **hourly** — there is no single UTC hour that means 09:00 in New
York, Karachi and London at once.

An abbreviation is refused, and the reason is sharper than it looks:
`zoneinfo.ZoneInfo("EST")` **succeeds** — tzdata carries EST, MST and HST as
legacy fixed-offset zones. A validator that only tries to load the name would
accept `EST`, store a zone permanently at UTC−5, and send an hour late every
summer, while passing every test written in winter. The name must therefore
be `Area/Location` (or `UTC`). Pinned by
`tests/test_auto_run_schedule.py::TestTimezoneValidation::test_loading_the_zone_is_not_on_its_own_a_check`.

### 2. Firing twice

Beat runs in the API container (M-37), and Render's zero-downtime deploy runs
the old and new API containers side by side — so for the length of a deploy
**two beats fire every entry**. An hourly idempotent sweep survives that; a
once-a-day run that pays a lead provider does not.

The day is therefore claimed with one conditional `UPDATE` whose `WHERE` still
names the previous value, and `rowcount` says who won. The loser does nothing.
`rowcount` is read from the UPDATE itself, not from a re-read, because a
re-read is a second statement and the race would live in the gap.

A session-level advisory lock is **not** used, deliberately: the span it would
have to cover contains `pipeline_run.run`, which commits part-way through, and
production's `DATABASE_URL` is Neon's pooled endpoint, so a lock taken on one
backend can be released on another (M-99).

### 3. Firing at the wrong hour after an outage

If the worker is down all morning, a run meant for 09:00 must not go out at
23:00 — the hour was chosen because it is when the recipients are at work.
`CATCH_UP_WINDOW` (6 hours) bounds how late a missed run may still fire. Past
it the day is skipped and logged, and **nothing is marked as fired**, so a
skip stays visible rather than looking like a successful run.

## What the sweep reports

`leadpilot.pipeline.scheduled_run` returns a count per outcome, which is what
the worker log is read for when someone asks why a morning run did or did not
happen: `fired`, `not_due`, `missed_window`, `lost_claim`, `refused`,
`bad_timezone`, `errors`.

A paused campaign is `refused` **without** claiming the day, so resuming
inside the window still lets today run. A run that raises **keeps** the day
claimed — re-running a pipeline that failed part-way is how a provider gets
paid twice for one day.

## Out of scope, reported not built (R-C1)

- **No web UI.** Setting a schedule is an API call or a connector tool today.
- **No per-sequence schedule** — the unit is the strategy.
- **No account-level default.** Each strategy is set on its own.
- It does **not** read an account time zone. There isn't a trustworthy one on
  `master`: `users.timezone` exists only on an unmerged branch and
  `daily_send_approval.account_timezone` falls back to UTC through a calendar
  row (GAP-OUT-12). A schedule's zone is a property of the schedule anyway,
  so storing it here leaves GAP-OUT-12 exactly as it was.

## Before switching this on for a live account

An unattended daily run **sends real mail**. It inherits every send-path
guard, but it also inherits whatever is already wrong with the account:

- If leads are enrolled in more than one sequence, it mails them more than
  once, every morning, until the first-touch suppression of GAP-OUT-21 is
  deployed.
- The daily send approval must genuinely be in force; see GAP-LV-09 for a case
  where a cancelled pre-authorisation left a long-dated approval standing.
- Scheduling grants **no authority to send**. This tool once called
  `send_approval_pre_auth.create_or_replace(days=30)` as a silent side effect,
  which both revived a pre-authorization the owner had cancelled and cleared
  the anchor that keeps a DECLINE in force — GAP-LV-09 reached by another door
  (see `docs/features/send-stop-revocation.md`). It now only READS that state
  and returns it as `send_pre_authorized`; a schedule with no authorization
  runs the pipeline and leaves each day's sending waiting for approval.
