# Daily call sheet

**Status:** built, switched off (2026-12-06). The builder chooses leads,
screens phones and renders one email; delivery (below) mails it once a day and
remembers which leads were listed. **With every setting at its default nothing
is sent and nothing is stored.** There is no route and no screen.
**Settings:** six, all defaulting to off (below).
**Code:** `app/services/call_sheet.py`, `app/services/call_script.py`,
`app/workers/call_sheet_tasks.py`. **Schema:** migration `0126_call_sheet`.

## What it is for

A person phones the best leads by hand. Once a day they get one internal email:
the verified leads that scored above a bar, each with a fixed script. No machine
calls anybody, and no model writes a word of the script.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `CALL_SHEET_ENABLED` | `false` | Master switch. Off: nothing is built or sent. |
| `CALL_SHEET_RECIPIENTS` | empty | Comma-separated addresses that get the mail. Empty: nothing is sent. |
| `CALL_SHEET_OWNER_EMAIL` | empty | Sign-in address of the one account whose leads are listed. |
| `CALL_SHEET_HOUR_UTC` | `13` | Hour of the day (UTC) the sheet is built. |
| `CALL_SHEET_STATES_CLEARED` | empty | Two-letter US state codes whose phones may be shown. Empty: every phone hidden. |
| `CALL_SHEET_SCORE_THRESHOLD` | `80` | A lead is listed only when its score is above this. Clamped to 0..100. |

With every default in place the feature is off, mails nobody and hides every
phone. The names are declared on both Render services with no value.

A blank or mistyped value never stops the API or the worker from starting and
never switches the feature on: `CALL_SHEET_ENABLED` is on only for `1`,
`true`, `yes` or `on`; an hour or a threshold that is not a whole number
falls back to its default (`app/config.py`).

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
2. `ai_booking_likelihood` is **strictly above** the threshold (80 is out, 81
   is in, an unscored lead is out). This is the 0-100 score the lead-scoring
   step writes; F-P-T-A scores are not read;
3. it has a phone number that is not blank;
4. none of its email address, phone or LinkedIn profile is on the suppression
   list, read at the moment the sheet is built. A phone stored in another
   format is still matched, and so is the same US number written with or
   without the leading 1 or with an extension (`do_not_call.phone_forms`),
   which is what a "do not call" press lists.

Order: score, highest first; then the older lead; then the id.

On a day with no lead, the mail says how many verified leads scored in the ten
points at or under the bar (a number, no names), so a bar set too high is
visible.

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
directly, which still accepts any `phone` / `telephone` / `contact_phone`
column. A sole trader's personal mobile entered as the business phone is not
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
place, score, phone (or why it is hidden), when to call, the script, the notes.
It ends with four fixed lines: the numbers are unchecked; a shown phone means
only that the state was switched on; a hidden-phone lead is listed once more
when its state is cleared; the message is internal.

Never printed: the lead's email address, the lead's title. No link, no image,
no tracking. Every value is cut to 200 characters, put on one line and escaped.

## Delivery

One beat entry, `daily-call-sheet`, runs the task
`app.workers.call_sheet_tasks.send_daily_call_sheet` once a day at
`CALL_SHEET_HOUR_UTC`, minute 7, on the `default` queue. The entry always
exists; the task passes today's UTC date to `call_sheet.send_daily`, which
works in this order:

1. `CALL_SHEET_ENABLED` off: stop (`disabled`). No query is made.
2. No usable address in `CALL_SHEET_RECIPIENTS`: stop (`no_recipients`).
3. `CALL_SHEET_OWNER_EMAIL` empty (`no_owner`), matching no account
   (`owner_not_found`) or matching a suspended account (`owner_suspended`):
   stop. The match ignores case.
4. **Claim the date.** A `call_sheet_runs` row (account, date, `claimed`) is
   inserted and committed. If the row exists the run stops (`already_run`).
   This row is the only lock; no database lock is held while mail is sent.
5. Choose leads as described above, with suppression read now
   (`call_sheet.sheet_candidates`). A lead never listed is new. A lead listed
   with its phone hidden, whose phone may be shown now, is listed once more.
   A lead whose phone was already shown is left out by the query itself, so
   it costs later runs nothing. Re-sends come first; at most 50 are listed
   and the rest wait for the next date. At most 200 never-listed leads are
   read and screened in one run, best first; when there are more, the mail
   says "at least" for the number waiting.
6. Render once and send the same message to each recipient, one message per
   address. A refused recipient is counted and the others are still sent.
7. If at least one message went out, write a `call_sheet_items` row per new
   lead (date first listed, whether its phone was shown) and mark re-sent
   leads as shown. If none went out, write no item.
8. Finish the run row: `sent`, `empty` (mailed, no lead to list) or `failed`
   (no message went out), with the counts in `result_json`.

What follows from that order:

- **A `failed` date is not tried again that date.** The leads are listed on
  the next date, because no item was written.
- **A recipient whose message was refused misses that day's leads** when
  another recipient's message went out. There is no per-recipient retry.
- **An error in step 5, before any mail** closes the run as `failed` with
  `{"stage": "build", "error_class": ...}`, logs `call_sheet_run_failed` at
  error level and raises. That date gets no sheet; the leads are listed on
  the next date.
- **The task running out of time while sending** stops the sending. What went
  out is stored (steps 7 and 8), `call_sheet_run_out_of_time` is logged at
  error level, and the time-out is raised again so the task is reported as
  failed. Addresses not reached are counted as failed.
- **A killed process** (the worker has been killed for memory before) cannot
  close its own run, so the row stays at `claimed`. The next run on a later
  date marks it `failed` with `{"stage": "interrupted"}` and logs
  `call_sheet_run_interrupted` at error level. If it was killed after sending
  and before step 7, the same leads are mailed again on the next date: a
  repeat was chosen over a lead that is silently never listed. If it was
  killed before sending, that date gets no sheet. **Nothing pages anyone:**
  an error log line is the only report, and it comes a day late.
- "Sent" means the mail provider accepted the message, not that it arrived.
- The date is the UTC date. The hour is read when the API container starts
  (it runs beat), so a change of hour needs a restart of that container.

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

## Switch-on checklist

Nothing below is done by the code. All of it is the founder's to do, in order.

1. The "do not call" change (`docs/features/do-not-call.md`) is merged and
   deployed, so a request made on a call can be recorded.
2. The sending mail domain is verified with the mail provider (GAP-007 is
   still open).
3. `CALL_SHEET_RECIPIENTS`, `CALL_SHEET_OWNER_EMAIL` and, if wanted,
   `CALL_SHEET_HOUR_UTC` are set on Render, on the API and the worker.
4. `CALL_SHEET_STATES_CLEARED` stays empty until a lawyer has answered for a
   state. Until then every phone is hidden and the sheet still arrives.
5. `CALL_SHEET_ENABLED` is set last. Restart the API container after a change
   of hour.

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
- **A Texas licence lead will usually not be listed at all.** The Texas
  converter no longer writes the title `Owner` (founder decision, 2026-12-06);
  it writes a title only when the file has a role column, and the one TDLR
  file read has none. A lead with no title is held at `FLAGGED`, and rule 1
  lists `verified` leads only; scored with an unknown title it also sits
  under the default bar (60 by hand calculation, not run). It reaches the
  sheet only if a person moves it to `verified` and its score then passes.
  The email gate that holds it was not changed. Leads imported earlier keep
  the `Owner` they were given.
  Since the call-only change a licence lead with a phone and no findable
  email is selectable without that move, but its score is still under the
  default bar (`docs/features/call-only-leads.md`, limits).
- **Each lead once** means once per lead id. The same business sourced under
  two strategies is two leads and is listed twice.
- An agency account's client workspaces are mixed in one sheet.
- The mail has no unsubscribe link; it is treated as internal mail. Whether
  the unsubscribe rule (R-L2) applies when a recipient works for another
  company is a question for the founders and a lawyer.
- Three numbers are the builder's, not founder decisions: 50 leads per mail,
  10 recipients, and a near-miss span of 10 points.
- The script names the seller company from the account profile; when it is
  not on record the caller is told only their own name to give.

## Tests

`tests/test_call_script.py`, `tests/test_call_sheet_selection.py`,
`tests/test_call_sheet_render.py`, `tests/test_call_sheet_delivery.py`,
`tests/test_call_sheet_migration.py` — offline, no clock read, made-up data.
