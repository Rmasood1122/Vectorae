# Run recipients: the owner and the manager of a run

Phase P2 of `docs/program/run-pipeline-v2/STEPS.yaml`, step **P2.1**. Shared by
P2 (kickoff mail and weekly update) and, later, P12 and P14.

The owner's words: *"it sends mails to owner and Manager"*. His answers of
2026-12-13 (`docs/program/run-pipeline-v2/OWNER-ANSWERS.md`): the Manager is a
workspace member with the role `manager`, and when a workspace has no manager
the Owner is told instead.

## Why a new module

Nothing resolved a workspace role to a person who can be mailed.
`app/services/workspaces.py:174` (approvers) returns user ids for owner and
manager together, and the roles themselves are only a tuple at
`app/services/rbac.py:26` (ROLES).

## What it does

`app/services/run_recipients.py:83` (recipients_for) takes a strategy and
returns `app/services/run_recipients.py:61` (Recipients):

| Field | Meaning |
|---|---|
| `owner` | The user who owns the strategy's product. Always present. |
| `manager` | The longest-standing mailable manager of the owner's workspace, or `None`. |
| `managers` | Every mailable manager, longest-standing first, ties by user id. |
| `workspace_id` | The owner's workspace, or `None` when no row exists yet. |
| `manager_fallback` | `True` when `manager` is `None`: the owner is told in the manager's place. |

It raises `app/services/run_recipients.py:56` (RecipientsUnavailable) when the
strategy's product or owner row is missing. Nobody is guessed.

## Tenant isolation (R-C4)

No workspace id and no user id is accepted from a caller. The owner is read
from the strategy's own product, the workspace is the one that user owns
(`workspaces.owner_user_id` is unique), and members are read from that
workspace only. A user who manages another account's workspace is never a
recipient of this run; `tests/test_run_recipients.py` builds exactly that case,
with the strategy's owner holding a `manager` role in a stranger's workspace.

## Who is left out

`app/services/run_recipients.py:76` (mailable): a suspended account, or one
whose address is unverified, is not a recipient. A manager like that is
dropped from `managers`. The owner is still returned, and the caller checks
`mailable(owner)` before mailing, so "nobody could be told" stays visible.
`sdr` and `viewer` members are never recipients.

## Read only

A workspace row is created on first use by
`app/services/workspaces.py:72` (personal_workspace). This module does not
create one: an owner with no workspace row simply has no manager.

## Logging (R-S1)

One line per resolution, carrying the strategy id, the owner's user id, a
manager count and whether a workspace exists. Never an address or a name;
asserted over both `caplog` and structlog's capture (M-108).

## Decided: every manager is mailed (owner, 2026-12-13)

When a workspace has several managers, **all** of them are mailed, not only
the longest-standing one. `managers` is the list the senders read
(`docs/features/run-pipeline-v2-run-notice.md`); `manager` is still the
longest-standing one, for a caller that needs a single name. With no manager
the owner alone is told, as before.

## Not decided here

- **A client workspace's own contacts.** A strategy filed under a client is
  resolved through the account that owns it, like every other strategy.

## Tests

`python3 -m pytest tests/test_run_recipients.py -q` (7 tests).
