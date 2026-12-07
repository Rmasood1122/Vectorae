# Call-only leads

**Founder decision, 2026-12-06:** a lead that has a phone number and no email
address is kept so it can appear on the daily call sheet. A lead that has both
is emailed and called, as before.

**Code** `app/workers/lead_tasks.py` (`_keep_for_calling`, `CALL_ONLY_REASONS`)
· `app/services/lead_status.py` (`CALL_ONLY`, `is_call_only`, `CallOnlyLead`,
`promotion_refused`) · `app/services/call_sheet.py` (`_call_only`,
`_candidates`) · `app/services/lead_approval.py` · `app/api/crm.py` ·
**Tests** `tests/test_call_only_leads.py` · builds on
`docs/features/daily-call-sheet.md`

## The problem

The find-emails stage dropped every lead it could not give an address to.
A licence-registry lead arrives with a business phone and no email, so a
business with no findable address was dropped (`no_domain`, `no_email_found`
and the like) and never scored. The call sheet reads scored leads that have a
phone, so the lead that most needed a call was the one it could not list.

## Behaviour

### What is kept

At the end of the find-emails stage, on the single-provider path and on the
waterfall path, a lead is kept instead of dropped when all of these hold:

1. it has a phone number that is not blank, and no email address;
2. the stage ended for a reason that is a verdict on this lead's data:
   `no_domain`, `domain_rejected`, `geography_unknown`, `geography_mismatch`,
   `no_person_name`, `no_email_found`, `email_provider_rejected`;
3. the phone is not on the suppression list, in any form
   `do_not_call.phone_forms` gives, and neither is its LinkedIn profile;
4. the account's own exclusion list does not match its phone, LinkedIn
   profile or company.

A lead that fails 3 is dropped as `suppressed`; one that fails 4 as
`excluded`. Both are final for lead recovery. A lead with no phone is dropped
with the reason it had before this change.

**A provider fault is not a verdict.** When the domain lookup itself failed
(`domain_lookup_error`) the lead is dropped as before and stays recoverable:
nothing was decided about it, and a later run may still find its address. If
that run ends on one of the reasons in 2, the lead is kept then.

### How it is kept

No new status and no migration. The lead is written as:

- `status = flagged`;
- `enrichment_json["status_hold"] = "call_only"`, the key that already
  records why a lead is held at `flagged` (`no_named_role` is the other
  value);
- `enrichment_json["call_only_reason"]` = the reason from 2 above. The
  waterfall path reports every miss as `no_email_found`, as it always has.

`dropped_reason` is removed. The stage's counts carry `call_only` when at
least one lead was kept (absent otherwise, like `stopped`).

A lead **is call-only** while all three are true: it is `flagged`, it has no
email address, and the hold is `call_only` (`lead_status.is_call_only`).

### It is never enrolled and never emailed

- `sequence_engine.ENROLLABLE_STATUSES` is unchanged: exactly `{verified}`.
  No file on the send path was changed (R-L1).
- A call-only lead cannot be moved to `verified`. The manual
  `flagged -> verified` move exists so a person can accept a risky address;
  this lead has no address, and once verified it could be enrolled in a
  sequence that opens on WhatsApp or a call. The refusal is in
  `lead_status.set_status` (the kanban route and the `set_lead_status`
  connector tool: 422 / tool error), in `lead_approval.approve_lead`
  (409 `lead_is_call_only`), and in the two CRM grid routes, which write a
  status without `set_status` (422, or a skipped row in a bulk change).
- It can be moved to `dropped`. A "do not call" press does that.
- If a person gives the lead an email address it stops being call-only and is
  an ordinary flagged lead: it can be approved by hand, and it leaves the
  call-only selection below.

### The call sheet

`call_sheet._candidates` now selects, for one account, a lead with a phone
that is either `verified` or call-only. The call-only test is in the SQL
(`enrichment_json ->> 'status_hold'`), so the row limits count only leads the
sheet may list. Every other rule of the sheet is unchanged and applies to a
call-only lead too: the owner filter, the score bar, suppression read at send
time, the state gate on the phone, each lead once. A flagged lead held for
any other reason is still not listed.

`flagged` is already a scorable status (`lead_scoring.SCORABLE`), so the
finalize stage scores a call-only lead with the same score every lead gets.
The call sheet no longer reads that score: since 2026-12-06 it chooses by a
separate call score that needs neither an email nor a title
(`docs/features/daily-call-sheet.md`, "The call score").

### Looked up once

A kept lead has left `enriched` and is not `dropped`. The find-emails stage
reads `enriched` leads only and `lead_recovery` reads `dropped` leads and
stranded `enriched` ones, so neither reads it again: the domain lookup and
the email search are paid for once. The daily sourcing job creates new
leads; it does not re-run old ones.

## Limits and what is not done

- **A call-only lead is listed only when its call score reaches the bar.**
  On the existing score it measured 48 with no title and 62 with the title
  `Owner` (heuristic scorer, made-up lead), so it could not be listed. The
  call sheet now uses the call score and lists a lead at
  `CALL_SHEET_SCORE_THRESHOLD` (default 77) or more. A call-only lead with a
  US-shaped number, a US state on record and an industry the strategy names
  scores 86 with no title. One with no industry on record scores 52 and is
  not listed. The call score is unproven against real results
  (`docs/features/daily-call-sheet.md`, "The call score").
- **Leads dropped before this change are not moved.** A lead recovery run
  (dry run first) sends recoverable drops through the stage again, and those
  with a phone are kept then. That run pays for the lookups once more.
- **The bulk-import path is unchanged.** An imported lead with no email is
  still dropped there (`no_email_found`).
- **"Business phone" is decided at import, not here.** The licence converters
  take business phone columns only (`docs/features/licence-registry-sources.md`).
  This stage keeps a lead for whatever number is in `leads.phone`; a lead from
  another source may carry a personal number. The call sheet's state gate
  hides every number until a state is cleared.
- **Flagged-lead screens show it.** A call-only lead appears wherever flagged
  leads are listed (the Leads page filter, the "flagged leads" pending item,
  Autopilot's pool for dataset batches). Approving it there is refused with
  the message above; no screen was changed to say why in advance.
- **A lead with both is listed only while `verified`.** Once its first email
  is sent it becomes `contacted`, which the sheet does not select. That rule
  is older than this change.
- The JSON filter was run on SQLite and its PostgreSQL SQL was compiled and
  read in a test; it was not executed on PostgreSQL.
- `tests/test_call_only_leads.py` is not in the sealed list (R-G5 needs a
  gate PR; see GAP-GATE-06).

## Tests

`python3 -m pytest tests/test_call_only_leads.py -q` — kept, not dropped, on
both paths; neither phone nor email still dropped; suppressed and excluded
dropped for good; a provider fault stays recoverable; never enrolled, no
message row, every route to `verified` refused; selected for its own account
only, under the same bar; recovery and a second run do not touch it.
