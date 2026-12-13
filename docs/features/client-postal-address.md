# A client's own CAN-SPAM postal address

**Status:** built 2026-12-13 on `claude/dreamy-edison-80jijs`. Not merged, not
deployed. Nothing was written to any live account.

## Why

CAN-SPAM, 15 U.S.C. §7704(a)(5)(A)(iii), requires every commercial email to
carry "a valid physical postal address of the sender", and §7702(16) defines
the sender as whoever initiates the mail **and** whose goods or services it
promotes. For an agency mailing on a client's behalf that is the client's
address, not the agency's. 16 CFR §316.2(p) accepts a street address, a
USPS-registered PO box, or a private mailbox registered with a CMRA under USPS
rules.

The footer resolves client → account → deployment (`account_profile`
(postal_line_for_strategy)). The client and account columns shipped with
migration `0121`. The **client** half was unreachable:

* `client_workspaces._apply` handles `postal_address`, `client_out` returns
  both `postal_address` and `postal_line`, `PATCH /clients/{client_id}`
  accepts it, and `ClientDraft.postal_address` is typed in
  `frontend/src/lib/api/clients.ts` — all on `master`.
* No `.tsx` ever sent it. `frontend/src/app/(app)/clients/page.tsx` is the only
  page that touches clients and never referenced the field.
* No MCP connector tool exists for client workspaces at all.

So every client's mail printed the agency's address, or — with none on the
account, which is every account that signed up before `0121` — the single
deployment-wide `SENDER_IDENTITY` string shared by every account on the
deployment (GAP-OPS-04). This is GAP-UI-01's pattern: the field exists, nothing
reaches it.

Measured on the live deployment through the connector (R-S2 blocks the
database): mail signed by one agency went out under **two different** postal
addresses, `873 Broadway, New York, NY 10003, USA` on 2026-11-26 and an Atlanta
address on 2026-12-09 — the shape of someone editing the one global string when
the client changed.

## What this adds

Two controls on `/clients`, and nothing else. No route, no migration, no
service change, no connector tool, no send-path code (R-L1).

1. **At creation.** The create card carries an optional address, with copy
   stating that it is the client's own address and not the agency's, and that
   leaving it blank keeps the account's.
2. **After creation.** Each client row carries "Set a postal address" /
   "Change postal address", which `PATCH`es the client.

The second is the point. A field accepted only at creation cannot be corrected
afterwards — that is the GAP-OUT-14 defect (`booking_url`), and an address that
is wrong in every email the client sends is worse than a missing booking link.

Each row also states which address that client's emails actually print
(`clientFooterNotice`), naming the fallback chain rather than saying only that
the client has none: the footer always prints something, so "no address" would
read as "no address is printed".

## Rules it keeps

* **Blank sends nothing.** `addressIsEmpty` omits `postal_address` from the
  create body entirely, so a client created without one behaves exactly as
  every existing client does. It is not sent as `null`.
* **Half-filled is refused before the request.** `addressProblem` runs only
  when the draft is non-empty, so "optional" and "valid if given" do not
  collide. The server's own `account_profile.address_problem` still decides.
* **The server's words are shown.** A refusal is surfaced verbatim, not
  rephrased.

## Not done, on purpose

* **Clearing an address back to null** is not possible from here (R-C1). The
  server distinguishes "no address" from "an address", but no control sends
  `null`; an agency that set one wrongly corrects it rather than removes it.
* **No connector tool.** Client workspaces have none at all; adding one is its
  own change.
* **Nothing verifies the address.** Neither here nor on the account —
  GAP-OPS-04 records it.
* **No send is held** for a client with no address. The footer falls back, as
  it always has.
* **Whose address a client's campaign must legally carry is unreviewed by a
  lawyer** (GAP-OPS-04, STATUS.md §5). This change makes the client's address
  settable; it does not answer that question.

## Evidence

`frontend/src/tests/clientPostalAddress.test.tsx`, 8 tests. Against `master`'s
page, **7 of the 8 fail**. The eighth — that a blank address sends no
`postal_address` — passes on `master` too, because `master` never sends the
field at all; it is there to pin that the new control did not change what a
client created without an address does.
