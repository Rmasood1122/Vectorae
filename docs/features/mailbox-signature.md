# Mailbox signature, and which mailbox a held email leaves from

GAP-OUT-31. Requested by the founder 2026-12-22.

## Signature

`app/services/mailbox_signature.py` puts the sending mailbox's signature on every
email that leaves from a custom SMTP mailbox. The copy model no longer decides it.

- The text is `custom_smtp_accounts.signature` (migration `0143_smtp_signature`),
  else the display name over the company name. A mailbox with neither signs nothing.
- A known sign-off already in the copy (any mailbox the account has had, the company
  name or a variant of it) is replaced, so nothing is signed twice.
- It runs twice: at render, so the copy guards and the review queue see it, and again
  just before the send, because an approved email can leave from another mailbox.
- The unsubscribe footer and the region notice are never touched. A signature may not
  contain a line that is only `--`, which is where the footer starts.
- An introduction ("I'm Kim from ...", "my name is Kim") that names another mailbox of the
  account is changed to the sending mailbox's name. A name nobody on the account owns is not.
- Copy signed by a name no mailbox owns is left as it is: `check_sender_match` holds it.

No send-path check is added, removed or reordered (R-L1). The HTML part is now rebuilt
from the words that send; before, an edited approval reached only the text part.

## Review tab

`GET /send-reviews` returns `sender` per email (`id`, `email_address`, `display_name`,
`state`: `ready` or `off`) and `mailboxes`, the active ones. The body of an email not yet
sent is shown with the signature it will carry. `POST /send-reviews/{id}/approve` takes
`sender_account_id` to send from another mailbox; one that is not the user's, is switched
off, or is outside the client's domains is 422 `sender_mailbox_unavailable`.

## Limits

- An email whose mailbox is switched off names no replacement until one is picked: the
  ordinary rotation chooses at send time.
- Gmail and Microsoft 365 mailboxes have no name on record and are not signed.
- The connector's `approve_message` cannot choose a mailbox.
