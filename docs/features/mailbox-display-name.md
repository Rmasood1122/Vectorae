# A mailbox's display name can be set after it exists

**Status:** built 2026-12-19. Branch `claude/mailbox-display-name`.
**Gap:** GAP-UI-07. **Related:** GAP-OUT-30 (the sender-match guard, merged
in `#473`), GAP-UI-01 (the family this belongs to).

## The defect

Every piece of this already worked:

| Piece | State on 2026-12-19 |
|---|---|
| `custom_smtp_accounts.display_name` column | exists |
| `sender_identity._mailbox_name` reads it | yes |
| `PATCH /smtp-accounts/{id}` accepts it | yes (`SmtpAccountPatch.display_name`) |
| `SmtpAccountPatch` declares it in TypeScript | yes |
| The Settings card **renders** it | yes |
| **Anything that SETS it** | **nothing** |

`add_smtp_account` takes a `display_name` at creation and nothing changes it
afterwards. The only `.tsx` caller of `patchSmtpAccount` sends `is_active` or
`smtp_password`. No connector tool touched the field at all.

So on the live account all nine mailboxes held `null` (×2) or `""` (×7), and
`sender_identity` therefore told the copy generator **no sender name**. That
is the upstream half of the live defect the owner found by opening a mailbox:
mail from `carla@toplines.online` signed *"Hi, I am Brooks from TopLine"*.

This is **GAP-UI-01's shape for the fifth time this week** — a working
backend with no control in front of it. The others: the two lead-recovery
routes, the client postal address, `editTask`, and `#301`'s step PATCH.

## What this adds

**A connector tool** — `set_smtp_display_name(account_id, display_name)`,
write scope, one audit row `mcp.set_smtp_display_name` with outcome
`renamed`. Surrounding whitespace is collapsed; a blank name is **refused**,
because blank is what the defect looks like and storing it again would be a
no-op that reads as success. A removed mailbox is refused
(`smtp_account_removed`). Registered in all five places M-59 names, including
both byte-identical copies of the skill reference and the complete-inventory
assertion in `tests/mcp/test_read_tools.py`.

**A control in the app** — a `Name` / `Rename` button per mailbox on the
Settings card, opening an inline field with Save and Cancel.

## The tool derives nothing

The owner's instruction was explicit: *"guess is ok — the mailbox which name
is the Display name will be that, like mail is carla@toplines.online Display
name will be Carla."*

Applied to **their** mailboxes, that is right. Baked into the **tool**, it
would be wrong: a name derived from `info@`, `sales@` or any shared box is a
wrong name signed on real mail, and worse than no name because it is
believable. A tool that guesses makes the guess authoritative for every
mailbox added later, which nobody would then notice.

So the split is:

- **`set_smtp_display_name` takes an explicit name and derives nothing.**
  Pinned by reading the module through `tokenize`: it must not split on `@`
  and must not capitalise. (The first two versions of that check were too
  blunt — one flagged the `@server.tool(title=...)` keyword, the other
  flagged the tool's own whitespace `.split()`. Same precision failure as the
  copy guards, M-85, in a test instead of a guard.)
- **`suggestedDisplayName()` in the web client offers the guess** where it
  belongs: prefilled in a field, in front of a person who can correct it, and
  never saved by itself. It returns `""` for 24 role local parts, for a
  one-letter or digits-only local part, and for anything without an `@` —
  leaving the field empty rather than proposing a name nobody owns.

## What this does NOT fix

**`send_review.gate` returns the approved body while the mailbox is
re-picked.** The six copy guards run on the body rendered on *this* pass with
*this* pass's mailbox; `gate()` then replaces subject and body with the
approved snapshot (`app/services/send_review.py`, the `APPROVED` branch),
which was rendered on an earlier pass, possibly under a different mailbox,
and is never re-checked against the current one.

Filling in the names **makes that reachable**: before, no body could carry a
mailbox name because no mailbox had one. Today the window is empty — 0
pending reviews and both campaigns `paused_manual` — which is why the names
were set now. Reported, not fixed: closing it means either re-checking the
approved body against the mailbox this pass picked, or pinning the mailbox on
the review row. Both change the send path (R-L1) and are their own change.

## Open

- The web control is not covered by an end-to-end test against a real server.
- `set_smtp_display_name` cannot clear a name back to `null`; blank is
  refused. Nothing needs that today.
- The brief still hard-codes a single sign-off name while nine mailboxes
  send. Whether one identity or one per mailbox is correct stays the owner's
  decision; this change makes the per-mailbox option possible.
