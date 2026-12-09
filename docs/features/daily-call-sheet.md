# Daily call sheet

**Status:** built, switched off (2026-12-06). The builder chooses leads,
screens phones and renders one email; delivery (below) mails it once a day and
remembers which leads were listed. **With every setting at its default nothing
is sent and nothing is stored.** There is no route and no screen.
**Settings:** seven, all defaulting to off (below).
**Code:** `app/services/call_sheet.py`, `app/services/call_score.py`,
`app/services/call_script.py`, `app/workers/call_sheet_tasks.py`. **Schema:** migration `0126_call_sheet`.

## What it is for

A person phones the best leads by hand. Once a day they get one internal email:
the leads whose call score is at or above a bar, each with a fixed script. No machine
calls anybody, and no model writes a word of the script.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `CALL_SHEET_ENABLED` | `false` | Master switch. Off: nothing is built or sent. |
| `CALL_SHEET_RECIPIENTS` | empty | Comma-separated addresses that get the mail. Empty: nothing is sent. |
| `CALL_SHEET_OWNER_EMAIL` | empty | Sign-in address of the one account whose leads are listed. |
| `CALL_SHEET_HOUR_LOCAL` | `8` | Hour of the day (0 to 23) the sheet is sent, on the clock of `CALL_SHEET_TIMEZONE`. |
| `CALL_SHEET_TIMEZONE` | `America/New_York` | IANA time zone name for that hour. Daylight saving is followed. |
| `CALL_SHEET_STATES_CLEARED` | empty | Two-letter US state codes whose phones may be shown. Empty: every phone hidden. |
| `CALL_SHEET_SCORE_THRESHOLD` | `77` | A lead is listed when its call score is this number **or more**, from 0 to 100. A value outside that range gives 77 and a warning in the log (`call_sheet_threshold_unusable`); before 2026-12-07 it was clamped, so `-5` became 0 and every lead was listed. A decimal is rounded **up** (`80.5` is 81); a value that is not a number gives 77 with no warning. |

With every default in place the feature is off, mails nobody and hides every
phone. The names are declared on both Render services with no value.

A blank or mistyped value never stops the API or the worker from starting and
never switches the feature on: `CALL_SHEET_ENABLED` is on only for `1`,
`true`, `yes` or `on`; an hour or a threshold that is not a whole number
falls back to its default (`app/config.py`); an hour outside 0 to 23 is read
as 8 and a blank or unknown time zone name as `America/New_York`
(`call_sheet.local_hour`, `call_sheet.zone`). `CALL_SHEET_HOUR_UTC`, the
setting this replaced, is no longer read.

`CALL_SHEET_STATES_CLEARED` accepts state codes only. `*`, `all`, a state name
such as `texas` and an unknown code are dropped, so no single value can clear
every state. Clearing a state is the account owner's decision; no state should
be cleared before a lawyer has answered whether calling there is allowed.

`CALL_SHEET_RECIPIENTS` is lower-cased and de-duplicated; a value that is not
shaped like an address is dropped and counted.

## Which leads are listed

One query, filtered by the owning account (`Lead` to `Strategy` to `Product`,
`Product.user_id`), so one account never sees another's lead. A lead is listed
when all of these hold:

1. its status is `verified`, or it is a call-only lead: `flagged`, no email
   address, held as `call_only` (`docs/features/call-only-leads.md`);
2. its **call score** (next section) is the threshold **or more**: with the
   default, 77 is in and 76 is out (founder decision, 2026-12-06: "more than
   or equal to 77"). `ai_booking_likelihood` and the F-P-T-A scores are not
   read, so a lead that step never scored can be listed;
3. it has a phone number that is not blank;
4. none of its email address, phone or LinkedIn profile is on the suppression
   list, read at the moment the sheet is built. A phone stored in another
   format is still matched, and so is the same US number written with or
   without the leading 1 or with an extension (`do_not_call.phone_forms`),
   which is what a "do not call" press lists;
5. it is not on the account's own exclusion list (`guardrails`), when that
   list is switched on for the deployment (`guardrails_enabled`). The list
   is read when the sheet is built, for this account's rows only, with the
   lead's phone, email address, LinkedIn profile, company and domain; the
   phone is asked under each spelling of the number. Any reason keeps the
   lead off the sheet (customer, competitor, do not contact). Before
   2026-12-07 the list was read only once, when a lead was kept for calling,
   so a lead excluded later was still listed with its phone.

Order: call score, highest first; then the older lead; then the id.

On a day with no lead, the mail says how many never-listed leads scored in the
ten points under the bar (a number, no names), so a bar set too high is
visible.

## The call score

A score from 0 to 100 used by the call sheet and by nothing else
(`app/services/call_score.py`). It exists because the existing score,
`ai_booking_likelihood`, gives a fifth of its weight to a verified email
address and a quarter to a job title, so a lead kept for calling, which has
neither, cannot score high on it (measured by the call-only change: 48 with no
title).

**It is unproven.** The four weights below are the builder's. No call has
been made from this score, and no result has been compared with it. Whether
a lead at 86 is a better call than a lead at 76 is not known. The founder's
bar of 77 was set before this formula existed; with this formula it falls
between "the industry matches" and "only the company name matches" for a
lead with no title (see the table of examples).

It is worked out from the record each time the sheet is built. No model is
called, no paid service is called, nothing is stored, and nothing on the lead
is written. The existing score, the email send gate and enrollment are not
touched and do not read it.

The score is the sum of four parts:

| Part | Points | What gives the points |
|---|---|---|
| Industry | up to 40 | 40 when the lead's industry on record is one the strategy names. 30 when only its company name or description uses the strategy's words. 6 when its industry is on record and is not one the strategy names. |
| Phone | up to 25 | 25 when the number has the North American shape (the same check that decides whether a phone may be shown). 0 otherwise. |
| Place | up to 15 | 15 when the record itself proves a US state. 0 otherwise. |
| Role | up to 20 | 20 for a title such as owner, founder, president or partner; 16 for director, head of, VP or general manager ("vice president" written out scores 20, because the existing rule matches "president" first; measured 2026-12-07, left as it is); 11 for manager, lead or senior; 6 for any other title. Also 6 (since 2026-12-07) for a title holding a whole word that says the person is not in the role now: former, formerly, previous, previously, ex, retired, deceased, not, assistant, asst, intern, trainee, apprentice, secretary, receptionist. Before that "Former Owner" and "Assistant to the Owner" scored 20. The word list is the builder's; a title that denies the role in other words still scores as senior, and "Assistant Manager" now scores 6, not 11. |

The industry and role values are the ones the existing score already uses
(`lead_scoring.industry_match`, `lead_scoring.seniority`); only the weights
and the floors are new.

**Evidence or floor.** Each part records whether its points come from the
record ("on record") or stand in for something missing ("floor"). The mail
prints this for every lead, on the line `Score parts:`. The floors:

| Missing | Points given | Same as |
|---|---|---|
| No industry on record, or the strategy names none | 6 of 40 | an industry known to be wrong |
| No US state on record | 0 of 15 | a record that places the lead outside the US |
| No title | 6 of 20 | a title that names no senior role |

A floor is never higher than the lowest value real evidence can give for that
part. So a lead with missing data never scores above a lead whose data is
known and bad. The existing score does not follow this rule: it gives an
unknown title more than a known junior one, and an unknown industry more than
a known wrong one. That was left as it is.

Examples, all with a US-shaped number and a US state on record:

| Lead | Industry | Role | Call score | At the default bar of 77 |
|---|---|---|---|---|
| Industry matches, no title | 40 | 6 (floor) | 86 | listed |
| Industry matches, title "Owner" | 40 | 20 | 100 | listed |
| Only the company name matches, no title | 30 | 6 (floor) | 76 | not listed |
| Only the company name matches, title "Service Manager" | 30 | 11 | 81 | listed |
| No industry on record, no title | 6 (floor) | 6 (floor) | 52 | not listed |
| Industry matches, no title, **no state on record** | 40 | 6 (floor) | 71 | not listed |

What the score does not use: the email address and whether it was verified,
the existing score, company size, funding, and past campaign results.
Nothing checks that the number is in service or that the person named still
works there.

The score is not saved. It is recorded in the mail (total and parts) and
nowhere else; `call_sheet_items` has no column for it.

### A strategy that cannot reach the bar

A strategy whose stored search criteria name no industry and no keyword gives
every one of its leads the industry floor (6 of 40), so the best such a lead
can score is 66 (`call_score.BEST_WITHOUT_INDUSTRY`): under the default bar
of 77, none is ever listed. The score is left as it is; what such a lead
should score is a product decision. Since 2026-12-07 the sheet says so
instead of staying silently empty. When the bar is above 66 and at least one
such strategy has a lead waiting, the mail's first block carries the line
"N strategies with leads waiting name no industry and no keyword in its
search criteria ...", the run logs the warning
`call_sheet_strategies_out_of_reach` (three numbers), and the run result and
the preview carry the count `strategies_out_of_reach`. The way out is to give
the strategy an industry or a keyword, or to lower the bar.

## When a phone is shown

All four must hold. Otherwise the line reads "Phone hidden" with the reason,
and the number is not in the message at all — it is removed before rendering,
not blanked by the template.

1. The lead came from an imported licence file (`Lead.source == "dataset"`).
   A lead from any other source never shows a phone, even in a cleared state.
2. The record itself places it in a US state: the stored row has a state that
   is a real state code and its country is the US.
3. That state code is in `CALL_SHEET_STATES_CLEARED`.
4. The number has the North American shape: 10 digits, or 11 starting with
   1, where neither the area code nor the exchange starts with 0 or 1. This
   is a shape check only; it does not show the number is in service.
5. Its area code is not one known to be outside the US (added 2026-12-07):
   Canada, the Caribbean and Atlantic countries that share the +1 plan,
   Canada's non-geographic codes and premium rate 900
   (`call_sheet.NOT_US_AREA_CODES`, read by `call_sheet.is_us_number`).
   Before this a Texas record carrying a Toronto number (416) was printed.
   US territories count as the US. Such a number also gets 0 of the 25
   phone points. Limits: the list was written from the builder's knowledge
   and is **not checked against the numbering administrator's published
   list**, so a foreign code missing from it is still shown; and nothing
   ties the area code to the cleared state -- a Texas record with a
   California number is shown when Texas is cleared, because a number keeps
   its area code when its owner moves and no table here could settle it.

**Where the number comes from.** By founder decision (2026-12-06) only a
business phone may be given to callers. The two licence-file converters now
read the phone only from a column headed as a business phone; an owner,
personal, home, mobile or cell phone column is never read, and a bare `Phone`
column is read only when the operator names it with `--phone-column`
(`docs/features/licence-registry-sources.md`, "Business phones only"). The
call sheet itself does not and cannot check this: `leads.phone` carries no
record of which column it came from. So the rule holds for files converted
after this change and imported through those scripts. It does not hold for a
record imported before it, or for a CSV given to the dataset importer
directly, which still accepts a bare `phone` / `phone_number` / `telephone`
column (since 2026-12-07 it no longer takes `contact_phone` by itself, never
takes an owner's or personal phone column, and does not store one). A sole trader's personal mobile entered as the business phone is not
detected by anything.

**Hiding the phone in the mail does not hide it in the product.** The lead page
prints the phone to every role, viewers included, and the connector's
`get_lead` returns it (`app/mcp/tools/leads.py`). Neither is changed here.

The mail states that no number was checked against any Do Not Call list or for
phone type (mobile or landline). That is true: no such check exists.

## When to call

The mail names a time zone only when the state has exactly one answer in the
state table (`lead_timezone.zone_for`). It never falls back to the strategy,
the account or a default, because a guessed window is worse than none. With no
state: "Local time is not known. Find the local time before you call."

## The script

Fixed sentences. A sentence is printed only when the value it needs is on
record and fit to be spoken; nothing is guessed, shortened or reworded.
**No lawyer has read these sentences.**

| Sentence | Printed when |
|---|---|
| `Hello {first name}, my name is [your name].` | the lead is a person with a name |
| `Hello, my name is [your name].` | otherwise |
| `I am calling from {seller company}.` | the account (or client) company is on record |
| `Am I speaking with someone at {lead company}?` | the lead has a company name |
| `I am calling about {product}.` | the product name is on record |
| `Our records list your business under {trade}.` | the licence file gave a trade |
| `Our records list your business in {city}.` | the licence file gave a city |
| `I would like to set up a short meeting to show you what we do.` | always |
| `I am not asking you to buy anything on this call.` | always |
| `What day would suit you?` | always |
| `If you do not want calls from us, tell me now and we will not call again.` | always |

Four notes for the caller follow, never read aloud: say your own real name; say
only what is written; take no payment and agree no sale; and what to do when the
person says "do not call".

Rules the code enforces:

- `[your name]` is printed as written. The account holder's name is never
  used, because the caller is a different person.
- The first name comes from `call_sheet.greeting_name`. It gives nothing for
  a company, for a name that still holds a comma (`Rivers, Dana`), and for a
  first word that does not look like a given name: capitals only (`DANA`),
  one letter (`J`), a form of address (`Dr.`), or a placeholder (`N/A`,
  `None`). Those leads get the plain greeting.
- The lead's job title is never read. The word "owner" is in no sentence, and
  a value containing it, on its own or inside another word (`Homeowner`),
  removes its sentence: a licence file says who holds the licence, not who
  runs the business. A city such as Downers Grove loses its sentence too.
- A value is unusable when it is longer than 120 characters or 10 words, or
  contains markup, braces, an `@`, a link, a control or invisible character
  (zero-width space, right-to-left override), a question or exclamation
  mark, a colon or semicolon, or a full stop after a word of five letters or
  more with text behind it. The last four stop lead data from adding a
  sentence of its own.
- A lead whose company field only repeats the person's name, in any case or
  spacing, is not asked "someone at {company}".
- Sentences about trade and city repeat the licence file. A stale record makes
  the caller repeat it.

## The mail

Subject: `Vectorae call sheet {date}: {n} new leads`, or `... no new leads`.
No lead data in the subject. The body has, per lead: name, company, trade,
place, call score and its four parts (each marked "on record" or "floor"),
phone (or why it is hidden), when to call, the script, the notes.
It ends with four fixed lines: the numbers are unchecked; a shown phone means
only that the state was switched on; a hidden-phone lead is listed once more
when its state is cleared; the message is internal.

Never printed: the lead's email address, the lead's title. No link, no image,
no tracking. Every value is cut to 200 characters, put on one line and escaped.

## When it is sent

Founder decision (2026-12-06): 8 a.m. New York time, all year. A fixed UTC
hour cannot do that: 13:00 UTC is 8 a.m. in New York in winter and 9 a.m. in
summer.

The scheduler (beat) runs on UTC, so it does not choose the hour. It starts
the task every hour, at minute 4. The task reads the clock once and asks
`call_sheet.due_date` whether the clock of `CALL_SHEET_TIMEZONE` reads
`CALL_SHEET_HOUR_LOCAL`. If so, it runs the delivery below for that
**local** date. If the wanted hour of that local date has already passed
(`call_sheet.late_date`), it runs the delivery too: see "A late start" below.
Before the wanted hour it returns `not_the_hour` and opens no database
session.

- With the defaults the sheet is sent at 8:04 a.m. New York time: 13:04 UTC
  in winter, 12:04 UTC in summer, and on both changeover days.
- One sheet per local date. The run row (step 4 below) is keyed on the local
  date, so a second start in the same hour sends nothing.
- An hour the clocks skip (2 a.m. on the day they go forward) is sent in the
  next hour, so that day still gets a sheet.
- An hour the clocks repeat (1 a.m. on the day they go back) is due twice for
  the same date; the run row stops the second.
- **A late start still sends that day's sheet, once** (changed 2026-12-07).
  If the worker was down or the queue was behind at the wanted hour, the
  first start that gets through later on the same local date sends the sheet
  and logs one warning, `call_sheet_sent_late`, with the date and the whole
  hours late and nothing else. Until then such a date got no sheet and no
  log line. What follows:
  - every start after the wanted hour makes one read to ask whether the date
    has its run row. It has on a normal day; the start then ends with
    `already_run` and no log line;
  - a date with no start at all between the wanted hour and local midnight
    still gets no sheet, and nothing says so;
  - switching the feature on after the wanted hour sends that day's sheet
    within the hour, not the next morning;
  - a sheet can arrive late in the evening. The "When to call" line in each
    entry still gives the hours; nothing stops a person calling outside them;
  - while it is switched on with no usable recipient or owner, the
    `call_sheet_skipped` warning is logged every hour after the wanted hour,
    not once a day.
- The hour and the zone are read by the worker when it starts. A change of
  either needs a restart of the worker, not of the API container.

## Delivery

One beat entry, `daily-call-sheet`, starts the task
`app.workers.call_sheet_tasks.send_daily_call_sheet` every hour on the
`default` queue. The entry always exists. In the due hour, or a later hour of
the same local date, the task passes the local date to
`call_sheet.send_daily`, which works in this order:

1. `CALL_SHEET_ENABLED` off: stop (`disabled`). No query is made.
2. No usable address in `CALL_SHEET_RECIPIENTS`: stop (`no_recipients`).
3. `CALL_SHEET_OWNER_EMAIL` empty (`no_owner`), matching no account
   (`owner_not_found`) or matching a suspended account (`owner_suspended`):
   stop. The match ignores case.
4. **Claim the date.** A `call_sheet_runs` row (account, date, `claimed`) is
   inserted and committed. If the row exists the run stops (`already_run`).
   This row is the only lock; no database lock is held while mail is sent.
5. Score and choose leads as described above, with suppression read now
   (`call_sheet.scan`). A lead never listed is new. A lead listed
   with its phone hidden, whose phone may be shown now, is listed once more.
   A lead whose phone was already shown is left out by the query itself, so
   it costs later runs nothing. Re-sends come first; at most 50 are listed
   and the rest wait for the next date. The call score is not stored, so it
   cannot be a filter in the query: one run scores at most 2,000 never-listed
   leads, 200 at a time, in two reads ("The read is bounded", below). Of
   those at or above the bar at most 200, best first, are screened for
   suppression and exclusion. When more passed the bar than were screened,
   the mail says "at least" for the number waiting. When the run stopped
   before it had scored every waiting lead, the mail says "Not every lead
   was read today" and promises nothing about the rest.
6. **Mark the leads, before any mail.** Write a `call_sheet_items` row per
   new lead (date first listed, whether its phone is shown) and mark re-sent
   leads as shown, and commit. An error here closes the run as `failed`
   (stage `mark`).
7. Render once and send the same message to each recipient, one message per
   address. A refused recipient is counted and the others are still sent.
   If no message went out, the marks of step 6 are taken back in the commit
   that closes the run.
8. Finish the run row: `sent`, `empty` (mailed, no lead to list) or `failed`
   (no message went out), with the counts in `result_json`, and
   `scan_resume`: where the read stopped (a time and a lead id), or null.

### The read is bounded

A lead under the bar leaves no row, so it is waiting again on the next run.
Until 2026-12-07 a run scored the newest 2,000 waiting leads and nothing
else: on an account with more than 2,000 waiting leads under the bar, the
same leads filled every run and an older lead that qualified was never
scored, while the mail said more leads "will be listed tomorrow".

Now a run makes two reads (`call_sheet.scan`):

1. the newest 1,000 waiting leads, on every run, so a new lead is scored on
   the first run after it arrives;
2. up to 1,000 more, going on from where the last run that mailed a sheet
   stopped (`call_sheet.last_resume` reads that run's `scan_resume`). When
   this read reaches the oldest lead, `scan_resume` is null and the next run
   starts again just under the newest 1,000.

So with N waiting leads, every one of them is scored at least once in about
(N - 1,000) / 1,000 runs, rounded up. An account with 2,000 or fewer has all
of them scored on every run, as before. A run that mailed nothing (`failed`)
does not move the place. The preview reads the place and moves nothing. The
split in half is the builder's.

What follows from that order:

- **A run that dies after step 6 never lists those leads again** (changed
  2026-12-07). Until then the item rows were written after the last send, so
  a run killed in between, or one whose last commit failed, left no row and
  the next date mailed the same lead and phone a second time. Now the next
  run closes the dead one as `failed` and logs `call_sheet_run_interrupted`
  with `leads_marked`, the number of leads it had marked. The price: if the
  run died before the first message left, those leads were never mailed and
  will not be. Find them with `call_sheet_items.first_sent_on` (or
  `phone_shown_on`) equal to that date and hand them over by hand. Nothing
  tells which of the two happened.

- **A `failed` date is not tried again that date.** The leads are listed on
  the next date, because no item was written.
- **A recipient whose message was refused misses that day's leads** when
  another recipient's message went out. There is no per-recipient retry.
- **An error in step 5, before any mail** closes the run as `failed` with
  `{"stage": "build", "error_class": ...}`, logs `call_sheet_run_failed` at
  error level and raises. That date gets no sheet; the leads are listed on
  the next date.
- **The task running out of time while sending** stops the sending. What went
  out is stored (step 8), `call_sheet_run_out_of_time` is logged at
  error level, and the time-out is raised again so the task is reported as
  failed. Addresses not reached are counted as failed.
- **A killed process** (the worker has been killed for memory before) cannot
  close its own run, so the row stays at `claimed`. The next run on a later
  date marks it `failed` with `{"stage": "interrupted", "leads_marked": N}`
  and logs `call_sheet_run_interrupted` at error level. If it was killed
  after step 6, its leads stay marked and are not mailed again (first bullet
  above): until 2026-12-07 a repeat was chosen instead, which could put one
  person on two sheets. If it was killed before step 6, that date gets no
  sheet and the leads are listed on the next date. **Nothing pages anyone:**
  an error log line is the only report, and it comes a day late.
- "Sent" means the mail provider accepted the message, not that it arrived.
- The date is the local date in `CALL_SHEET_TIMEZONE` ("When it is sent").

`call_sheet_runs` holds the account, the date, a status and counts.
`call_sheet_items` holds the account, the lead id, two dates and one yes/no.
Neither holds a phone, an address, a name or a recipient. Both are deleted
with the account and are part of its data export. Log lines carry counts, the
run id, a run date and an error class name only.

**A local or development setup prints the whole sheet to the log.** The
account-mail gateway's `console` provider (`email_sender._send_console`, the
local default for `EMAIL_PROVIDER`) logs the recipient, the subject and the
full text body, which here means every listed lead's name and any shown
phone. Do not switch the call sheet on with real leads where the provider is
`console`.

## Preview

`GET /admin/call-sheet/preview` returns the sheet a run would mail now, so a
person can read it before the switch is set. Code: `call_sheet.preview`,
`app/api/admin.py` (call_sheet_preview).

- **Who:** an administrator signed in to the web app. A personal API key is
  refused, as on every admin route. Anyone else gets 403.
- **Whose leads:** the account named by `CALL_SHEET_OWNER_EMAIL`, the same
  account the run lists. The administrator therefore reads another account's
  lead names and any shown phone; that is the point of the route.
- **What it needs:** only that owner account. It works with
  `CALL_SHEET_ENABLED` off and with no recipient set. With no owner set, no
  account with that address, or a suspended one, it answers 409
  `call_sheet_not_configured`; the message names the variable and does not
  repeat the address.
- **What it does not do:** it sends no mail and writes no call-sheet row.
  The date is not claimed, so the run still sends, and no lead is marked as
  listed.
- **Same text:** the preview and the run both call `call_sheet.compose`, so
  the subject, text and HTML are the ones the run would mail at that moment.
  A phone is shown only for a state in `CALL_SHEET_STATES_CLEARED`; with that
  empty every phone is hidden, here as in the mail.
- **Date:** the local date of `CALL_SHEET_TIMEZONE` at the time of the
  request, whatever the hour.
- **Limit:** `RATE_LIMIT_AUTH` calls per administrator per 15 minutes
  (`admin_call_sheet_preview`), checked inside the handler. Like every limit
  here it lets the call through when Redis cannot be reached.
- **Log:** one line, `admin.call_sheet_previewed`, with the administrator's
  id, the date and five counts.
- **Audit row** (added 2026-12-07): each preview that returns a sheet writes
  one `security_audit_events` row, action `admin.call_sheet_previewed`:
  the administrator (`user_id`), the account whose leads were shown
  (`owner_user_id`, and the target), the request's IP and user agent as for
  every audit row, and in `details` the date and four counts (`leads_new`,
  `leads_resent`, `phones_shown`, `phones_hidden`). No name, number or lead
  id. A refused preview (409, 403, 429) writes none. The owner sees the row
  in their own activity list as "An administrator read a preview of the
  account's call sheet".

Response fields: `run_date`, `subject`, `text`, `html`, `leads_new`,
`leads_resent`, `phones_shown`, `phones_hidden`, `near_misses`, `held_over`,
`held_over_is_floor`, `strategies_out_of_reach`, `threshold`, `states_cleared`, `enabled`, `recipients`
(a count, never the addresses), `dropped_recipients`, `already_run`.

What the preview can differ on from the mail that is sent later:

- It is a reading at one moment. A lead that arrives, is suppressed or is
  dropped before the run changes the mail.
- `already_run: true` means today's run has happened. The preview then shows
  what a further run would list, which is nothing that was already mailed.
- There is no screen for it in the web app. It is called with an
  administrator's session token.

## Switch-on checklist

Nothing below is done by the code. All of it is the founder's to do, in order.

1. The "do not call" change (`docs/features/do-not-call.md`) is merged and
   deployed, so a request made on a call can be recorded.
2. The sending mail domain is verified with the mail provider (GAP-007 is
   still open).
3. `CALL_SHEET_RECIPIENTS`, `CALL_SHEET_OWNER_EMAIL` and, if 8 a.m. New York
   is not wanted, `CALL_SHEET_HOUR_LOCAL` and `CALL_SHEET_TIMEZONE` are set on
   Render, on the API and the worker.
4. `CALL_SHEET_STATES_CLEARED` stays empty until a lawyer has answered for a
   state. Until then every phone is hidden and the sheet still arrives.
5. An administrator reads the preview ("Preview") once the owner address is
   set, and again after a state is cleared.
6. `CALL_SHEET_ENABLED` is set last. Restart the worker after a change of
   hour or time zone.

## Limits and open questions

- **A name written family name first with no comma** (`Smith John`) is
  greeted by the first word. After import the order cannot be told apart
  from a name in the usual order.
- **The script screen narrows what lead data can say; it cannot make a
  business name harmless.** A short company name of ordinary words is spoken
  as written.
- **The suppression screen costs two or three queries per lead**, one of them
  a scan of stored phones in old formats (`lead_tasks._phone_suppressed`).
  The run is bounded at 200 never-listed leads plus 50 re-sends, not made
  cheap. A normalised phone column would remove the scan.
- **The call score is unproven** ("The call score"). Its weights were not
  fitted to any result, and the bar of 77 was chosen before the formula.
- **A licence lead with no title is listed only on an industry match.** The
  Texas converter no longer writes the title `Owner` (founder decision,
  2026-12-06), and the one TDLR file read has no role column. Such a lead
  scores 86 when the industry on its record is one the strategy names, and 76
  (not listed) when only its company name matches. So the industry wording in
  the imported file must match the strategy's wording, or the lead is not
  listed.
- **A licence lead that has an email address and no title is still not
  selectable.** It is held at `flagged` for the title (`no_named_role`), and
  rule 1 takes `verified` and call-only leads only. The call score does not
  change who is selectable. The email gate that holds it was not changed.
- **One run scores at most 2,000 never-listed leads.** A lead older than the
  newest 1,000 waits for the second read to reach it ("The read is
  bounded"): about one run per 1,000 waiting leads. Every lead under the bar
  is scored again each time it is reached, because no score is stored. This
  was not timed against a large account, and the order uses `created_at`:
  two leads with the same time are ordered by id.
- **The exclusion check costs one query per lead on the sheet's candidate
  list**, and one more per other spelling of its phone, when the list is
  switched on.
- **A date with no start at all after the wanted hour gets no sheet**, and
  nothing says so ("When it is sent").
- **A run that died after marking its leads does not list them again**; if
  it died before the first message left, they were never mailed
  ("Delivery").
- **The list of area codes outside the US is unchecked** against the
  numbering administrator's list, and no area code is tied to a state
  ("When a phone is shown").
- **A title that denies the role in words outside the short list** still
  scores as senior ("The call score").
- **Each lead once** means once per lead id. The same business sourced under
  two strategies is two leads and is listed twice.
- An agency account's client workspaces are mixed in one sheet.
- The mail has no unsubscribe link; it is treated as internal mail. Whether
  the unsubscribe rule (R-L2) applies when a recipient works for another
  company is a question for the founders and a lawyer.
- These numbers are the builder's, not founder decisions: 50 leads per mail,
  10 recipients, a near-miss span of 10 points, 2,000 leads scored per run,
  and the four weights and three floors of the call score. The bar of 77
  and the hour (8 a.m. New York) are the founder's.
- The script names the seller company from the account profile; when it is
  not on record the caller is told only their own name to give.

## Tests

`tests/test_call_script.py`, `tests/test_call_score.py`,
`tests/test_call_sheet_selection.py`, `tests/test_call_sheet_render.py`,
`tests/test_call_sheet_delivery.py`, `tests/test_call_sheet_schedule.py`,
`tests/test_call_sheet_migration.py`, `tests/test_call_sheet_preview.py`,
`tests/test_call_sheet_scan_rotation.py`, `tests/test_call_sheet_exclusions.py` —
offline, no clock read, made-up data.
The schedule tests pin the clock for a winter date, a summer date and both
changeover days of 2027.
