# Daily call sheet

**Status:** builder only (2026-12-06). This part chooses leads, screens phones
and renders one email. **It sends nothing, stores nothing and has no route.**
Delivery (the daily job and its two tables) is a separate change.
**Settings:** six, all defaulting to off (below).
**Code:** `app/services/call_sheet.py`, `app/services/call_script.py`.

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

1. its status is `verified`;
2. `ai_booking_likelihood` is **strictly above** the threshold (80 is out, 81
   is in, an unscored lead is out). This is the 0-100 score the lead-scoring
   step writes; F-P-T-A scores are not read;
3. it has a phone number that is not blank;
4. none of its email address, phone or LinkedIn profile is on the suppression
   list, read at the moment the sheet is built. A phone stored in another
   format is still matched.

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
4. The number has 10 digits, or 11 starting with 1.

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
- The first name comes from `person_names.greeting_name`, which gives nothing
  for a company, so a company is never greeted as a person.
- The lead's job title is never read. The word "owner" is in no sentence, and
  a value containing it removes its sentence: a licence file says who holds
  the licence, not who runs the business.
- A value is unusable when it is longer than 120 characters or contains
  markup, braces, an `@`, a link or a control character.
- A lead whose company field only repeats the person's name is not asked
  "someone at {company}".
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

## Limits and open questions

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
`tests/test_call_sheet_render.py` — offline, no clock read, made-up data.
