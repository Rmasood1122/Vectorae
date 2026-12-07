# Do not call

**Service** `app/services/do_not_call.py` (`mark`) · **Route**
`POST /leads/{lead_id}/do-not-call` in `app/api/leads.py` (`mark_do_not_call`) ·
**Tests** `tests/test_do_not_call.py` · **Error code** `lead_has_no_phone`
(`ERRORS.md` section 3) · **Rules** R-C4, R-C7, R-L1, R-S5

## What it is for

A person who is phoned and says "do not call me" must not be called again.
Before this, only an administrator could add a phone number to the
suppression list. This gives every caller one action that records the request
for good.

It must be merged before the daily call sheet is switched on
(`docs/features/daily-call-sheet.md`).

## What one press does

All of it happens in one database transaction.

1. **The phone is listed.** A row is added to `suppression_list`, reason
   `do_not_call_request`, for each form `do_not_call.phone_forms` gives:
   - the number as `+digits`, with any extension (`x12`, `ext 4`, `Ext: 12`,
     `p12`, `opt 2`) removed;
   - for ten digits, or eleven starting with 1, **both** spellings of the
     same US number (`+15125550142` and `+5125550142`). Every send path asks
     `is_suppressed`, which compares digits, so a lead that stores the other
     spelling is blocked only if both are on the list;
   - each number, when the field holds two whole numbers (`A / B`, `A B`,
     `o: A c: B`).

   **Messy values** (changed 2026-12-07). A value that is not only a number
   is searched for numbers in the US shape, so words and loose digits beside
   one are left out and never joined to it: `512-555-0142 Ext: 12`,
   `512-555-0142 or 0199` and `512-555-0142 (office 2)` all list
   `512-555-0142`. Before, the first was listed as `+512555014212`: the press
   answered "recorded" and the real number was not on the list. `001` or
   `011` before a US number is dropped, and full-width digits are read as
   digits. A value that opens with another country's code (`+44 ...`) is
   never searched for a US number.

   A form that is already listed, in any format, is not added again.
2. **A dated record is written**, unless the number as written was already
   listed. One row is added to `consent_events`: kind `suppressed`, channel
   `phone`, source `do_not_call_button`, the lead, the owning account, and
   the person who pressed (`actor_user_id`). So the ledger holds the first
   request for a number, not every press.
3. **Outreach to this lead stops.**
   - A lead that may move to `dropped` is moved there through
     `lead_status.set_status`, which stops its live enrollments and cancels
     their pending messages. Stop reason: `lead_removed_do_not_call`.
   - A lead that may not move to `dropped` (`contacted`, `replied`,
     `proposal_sent` and later; see `ALLOWED_TRANSITIONS`) **keeps its
     status**. Its live enrollments are stopped with the reason
     `suppressed_do_not_call`.
   - A lead that is already `dropped` is left as it is.

   Both stop reasons map to an authorised category in
   `sequence_completion`, so the completion report does not count them as
   unauthorised drops.

The answer is always `{"status": "recorded"}`.

## Rules

| Rule | Detail |
|---|---|
| Who may press | Any signed-in user of the account that owns the lead. In a workspace: owner, manager and SDR. A viewer gets 403 (`rbac.enforce`). |
| Another account's lead | 404, the same answer as an id that does not exist (R-C4). Nothing is written. |
| Lead with no phone | 422 `lead_has_no_phone`. Nothing is written. |
| Phone field that is not a number | The same 422, when the value has fewer than 7 or more than 15 digits (`N/A`, `call office`, `12345`). Nothing is written: the list is shared, and a row holding `N/A` would block every lead of every account that carries that text. The lead itself can still be moved to `dropped` by hand. |
| Pressing twice | Not an error. The second press adds no row. |
| Number already listed | Same 200 answer, no new ledger row. The listed row is left as it is; only a spelling it does not cover is added. Outreach to this lead still stops. |
| Rate limit | `RATE_LIMIT_CRM_WRITE`, per user. |
| Undo | None. There is no route that removes a phone from the list. |

### One answer for a new and an already-listed number

The suppression list is one list for the whole deployment. If the route said
"already listed", one account could learn that another account had recorded
that number. So the body is the same in both cases.

### It is permanent and deployment-wide

One press blocks the number for **every** account on the deployment: no
account can source, call or message it again. A wrong press cannot be undone
in the product, so the web button asks for confirmation first.

### Phone only

Only the phone is listed. The email address and the LinkedIn profile are not
added to any list, because the person asked not to be called.
`consent.suppress_everywhere` was not used for that reason: it lists every
identifier of the person for every account.

In practice outreach to **this lead** stops on every channel all the same:
each send path passes the lead's phone to `is_suppressed`
(`app/services/recipient_guards.py`), so an email to a lead whose phone is
listed is refused.

## Web button

`frontend/src/components/leads/DoNotCallButton.tsx`, on the lead detail page
beside "Approve & Verify". It is shown only when the lead has a phone. A click
opens a dialog: "This is permanent. This number will never be called or
messaged again, and outreach to this lead stops." Nothing is sent until the
person presses "Mark do not call", and the button is disabled while the
request is in flight. Test: `frontend/src/tests/doNotCallButton.test.tsx`.

## What is stored, and for how long

- `suppression_list.phone`: the number, in clear text, as every other row in
  that table.
- `consent_events.identifier`: the number as it is written on the lead, in
  clear text. This is the existing practice of the ledger
  (`consent.suppress_everywhere` does the same).
- Both rows stay when the account is erased: `account_erasure` keeps
  `consent_events` as proof, and the suppression list belongs to no account.
- Nothing in the product deletes either row. That is the only reason a
  request is kept for the five years the FCC rule asks for; there is no
  retention job and no check that the row is still there.

Nothing personal is logged. The one log line (`do_not_call_recorded`) carries
the lead id, whether a row was added and what was done to outreach.

## Limits

- **No national Do-Not-Call check exists.** This records a request made to
  us. It does not check any number against a government list, and it does not
  tell a mobile from a landline.
- **Ten digits are treated as a US number.** `(512) 555-0142` and
  `+1 512 555 0142` are listed together. A ten-digit number of another
  country also gets a `+1` twin it does not need, and a US number written
  without its `+1` is also listed as `+512...`, which has the shape of a
  number in another country. Both err towards not calling.
- **A lead that stores the number with an extension** (`512-555-0142 x12`)
  is left out of the call sheet after a press on the plain number
  (`call_sheet._not_suppressed`), but the other send paths ask
  `is_suppressed`, which reads the extension as part of the number.
- **A number of another country with loose digits and no word between** is
  still read as all the digits in the value (`+44 20 7946 0958 2` gains the
  2): nothing tells where such a number ends. Since 2026-12-07 a value that
  opens with another country's code is cut at its first letter, so
  `+44 20 7946 0958 office 2` is `+442079460958`; before that it gained the 2.
- **A US number written inside another country's number is not guarded
  against** when the value has no `+`: ten digits standing alone in the US
  shape are read as a US number.
- **The 7 and 15 digit bounds are the builder's.** They are not a check that
  the number exists.
- **A lead in `proposal_sent` cannot be moved anywhere** (GAP-LV-11). Its
  phone is listed and its enrollments are stopped; its status stays.
- **The web button is on the lead detail page only.** The pipeline board, the
  leads table and the CRM grid have none.
- **No connector tool.** The service takes the owner and the lead id, so a
  tool can call it later (CONN-SERVICES).
- **The guard test is not sealed.** `tests/test_do_not_call.py` joins
  `evals/compliance_testset.yaml` in the gate PR (R-G1, R-G5).

## Tests

`python3 -m pytest tests/test_do_not_call.py tests/test_phone_forms_messy.py -q`

Success path (reads both rows), second press, already listed in another
format, another account and unknown id (same 404), no phone, a verified lead
dropped with its enrollment stopped, a contacted lead keeping its status, a
`proposal_sent` lead, phone only, nothing personal in the response or in any
log (`caplog` and structlog capture together), no token, and a lost race on
the unique phone column. Also: both US spellings and an extension blocked on
`is_suppressed`, two numbers in one field, a value that is not a number
refused with nothing listed, no form longer than the column, and the next
call sheet holding neither the lead nor another lead with the same number
written another way.
