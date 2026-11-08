# Admin › Clients — booked meetings and payment status per client

**Service** `app/services/admin_clients.py` ·
**API** `app/api/admin_clients.py` (`/admin/clients…`, admins only) ·
**UI** `frontend/src/app/(admin)/admin/clients/page.tsx` (overview) and
`…/clients/detail/page.tsx` (`/admin/clients/detail?id=<client>`), helpers in
`frontend/src/components/admin/clientStatus.tsx` ·
**Migration** `0108_client_invoices` (new table `client_invoices`, additive).

## Request

Founder request: in the admin panel, for each client:

1. a **booked meetings counter**;
2. **payment status**: has the client been charged, and has payment been
   received, so it is clear when an invoice must be issued or followed up;
3. a **cancelled** indicator on each meeting;
4. **meeting details**: prospect's full name, email, date and time, and status
   (Booked, Completed, Cancelled, No-show);
5. a **per-client dashboard** with total booked, completed and cancelled
   meetings, and payment status.

"Client" means a **client workspace** (`client_workspaces`, the agency's
clients — `docs/features/agency-mode.md`). The founder chose this over
pay-per-meeting user accounts when asked on 2026-11-08. The Stripe
pay-per-meeting path (`billable_meetings`) is unchanged.

## Which meetings belong to a client

A client's meetings are the meetings of the **leads in its campaigns**
(`strategies.client_workspace_id = client.id`). Every query starts from that
set of lead ids, so a lead in another client's campaign, or in the agency's
own (unassigned) work, never shows up in this client's numbers.

| Source | Row | Status |
|---|---|---|
| Vectorae booking page (`calendar_bookings` with that lead) | invitee name and email as typed, slot start and end | booking `cancelled` → Cancelled; `no_show` → No-show; otherwise the meeting created for the booking (`meetings.booking_id`): `completed` → Completed, `cancelled` → Cancelled; otherwise Booked |
| Meeting added by hand (`meetings` with no booking) | lead's name and email, meeting start and end | `completed` → Completed, `cancelled` → Cancelled, otherwise Booked |
| Calendly (`outcomes` with event `booked` on channel `calendly`) | lead's name and email; the time comes from the meeting-prep brief written by the same webhook (paired within 10 minutes) | a later Calendly cancel for that lead (`replied` with `meta.canceled`) → Cancelled; otherwise Booked |

Rules that avoid guessing:

- A meeting whose time has passed stays **Booked** until someone marks it.
  The dashboard labels it "Awaiting outcome".
- **Calendly reschedules**: Calendly sends a cancel flagged `rescheduled`
  (which writes no outcome), then a new booking. So two bookings for one lead
  with no cancel between them is one meeting, and only the later one is listed.
- Calendly sends nothing when a call is held or missed, so a Calendly row is
  never Completed or No-show. When meeting prep is off, there is no brief and
  the time shows as "Time not known (booked <date>)".

Counts: `total_booked` is every row, whatever its status. `booked`,
`completed`, `cancelled` and `no_show` count each status. Filtering the list
(`?status=`) never changes the counts.

## Payment status

Client invoices are created outside Vectorae. Before this change nothing
recorded that one had been issued or paid. `client_invoices` stores that:

| Field | Meaning |
|---|---|
| `period_start` | billing month (always the 1st) |
| `amount_cents`, `currency` | what was invoiced; integer cents |
| `status` | `issued` (charged, awaiting payment) → `paid`, or `issued` → `void` |
| `issued_at`, `due_at`, `paid_at`, `voided_at` | when each happened |
| `reference`, `meetings_count`, `note` | invoice number, meetings charged, free text (void reason is required) |
| `issued_by_user_id`, `paid_recorded_by_user_id`, `voided_by_user_id` | which admin did it (SET NULL) |

A client can have at most one non-void invoice per month. The service
enforces this (a partial unique index would be PostgreSQL-only). A paid
invoice cannot be voided or paid again.

**Months that need an invoice**: each closed month (before the current one)
from the client's creation date, going back at most 12 months, that has no
non-void invoice and where *retainer + per-meeting fee × billable meetings*
is above 0. **Billable** means Booked or Completed in that month, by meeting
time (or booking time when the meeting time is unknown). Cancelled meetings
and no-shows are not billed. This figure is only a **suggestion**: the admin
enters the actual amount, and nothing is charged automatically.

**Client payment status**, most urgent first:

| Status | When |
|---|---|
| Payment overdue | an issued invoice is past its due date |
| Invoiced, awaiting payment | an issued invoice is not yet paid |
| Invoice needed | a closed month still needs an invoice |
| Paid up | there are invoices, all paid, and nothing left to invoice |
| Nothing to bill yet | no invoices, and nothing to invoice |

## API

| Route | Does |
|---|---|
| `GET /admin/clients?include_archived=` | every client: counts, payment summary |
| `GET /admin/clients/{id}?status=booked\|completed\|cancelled\|no_show` | one client: counts, payment summary, meeting rows, invoices |
| `POST /admin/clients/{id}/invoices` | record an issued invoice (`period` YYYY-MM, `amount_cents` > 0, optional currency, meetings_count, reference, issued_at, due_at, note). 422 on bad input or a second invoice for the same month |
| `POST /admin/clients/{id}/invoices/{inv}/paid` | record payment (optional `paid_at`, `note`). 409 if not `issued` |
| `POST /admin/clients/{id}/invoices/{inv}/void` | void an unpaid invoice (`note` required). 409 if not `issued` |

All routes use `deps.require_admin`, so API keys and suspended admins are
refused. An invoice that belongs to a different client returns 404. Each
write is logged (`admin.client_invoice_issued|paid|voided`) with the admin's
email.

## Account data (GDPR)

`client_invoices` is in the account-export map
(`app/services/account_export.py`: client workspace → workspace → owner) and
in the erasure `DELETED` set (`app/services/account_erasure.py`). It cascades
with its client workspace, which is already deleted on erasure, so it cannot
outlive it. When an admin is erased, the `*_by_user_id` columns become NULL
and the invoice is kept.

## Limits

- Calendly No-show and Completed are not tracked (see above). If someone also
  adds a Calendly meeting to Vectorae by hand, it is listed twice: once as
  Calendly and once as added by hand.
- Bookings and meetings for a lead deleted under GDPR erasure (`lead_id` set
  to NULL) can no longer be linked to a client, so they drop out of its
  counts. Invoices are kept.
- The client's own billing view (`GET /clients/{id}/billing`) still counts
  booked *outcomes* in the current month, cancellations included. The admin
  suggestion above excludes cancellations, so the two numbers can differ.

## Tests

`tests/test_admin_clients.py` (sources, status mapping, isolation,
reschedules, payment status, invoice lifecycle, admin-only API),
`tests/test_client_invoices_migration.py` (migration = model, FKs, round
trip), `frontend/src/tests/adminClients.test.tsx`.
