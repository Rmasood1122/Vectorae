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

1. **The phone is listed.** One row is added to `suppression_list` with the
   phone in the canonical `+digits` form (`lead_tasks.suppression_phone`) and
   the reason `do_not_call_request`.
2. **A dated record is written.** One row is added to `consent_events`: kind
   `suppressed`, channel `phone`, source `do_not_call_button`, the lead, the
   owning account, and the person who pressed (`actor_user_id`).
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
| Pressing twice | Not an error. The second press adds no row. |
| Number already listed | Same 200 answer, no new row, no new ledger row. Outreach to this lead still stops. |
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
- **Numbers are compared by their digits.** `+1 512 555 0142` and
  `(512) 555-0142` have different digits (the second has no country code), so
  listing one does not block the other.
- **A lead in `proposal_sent` cannot be moved anywhere** (GAP-LV-11). Its
  phone is listed and its enrollments are stopped; its status stays.
- **The web button is on the lead detail page only.** The pipeline board, the
  leads table and the CRM grid have none.
- **No connector tool.** The service takes the owner and the lead id, so a
  tool can call it later (CONN-SERVICES).
- **The guard test is not sealed.** `tests/test_do_not_call.py` joins
  `evals/compliance_testset.yaml` in the gate PR (R-G1, R-G5).

## Tests

`python3 -m pytest tests/test_do_not_call.py -q`

Success path (reads both rows), second press, already listed in another
format, another account and unknown id (same 404), no phone, a verified lead
dropped with its enrollment stopped, a contacted lead keeping its status, a
`proposal_sent` lead, phone only, nothing personal in the response or in any
log (`caplog` and structlog capture together), no token, and a lost race on
the unique phone column.
