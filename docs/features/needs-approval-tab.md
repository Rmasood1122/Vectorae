# Needs approval tab

Status: built 2026-12-03. Owner: co-founders. Code: `app/services/pending_items.py`,
`app/api/pending.py`, `frontend/src/app/(app)/pending/page.tsx`,
`frontend/src/lib/api/pending.ts`. Tests: `tests/test_pending_items.py`,
`frontend/src/tests/pendingPage.test.tsx`, `frontend/src/tests/pendingApi.test.ts`.

## 1. Requirement

Everything on an account that needs the owner's approval appears in ONE tab, "Needs
approval", and what can be approved in one step is approved there.

## 2. What was wrong before

The page `/pending` and the route `GET /pending` existed, and the tab showed almost nothing:

- The route emitted singular category keys (`inbox_reply`, `linkedin_task`, `review_item`)
  while the page grouped by plural ones (`inbox_replies`, ...). Only `send_approval`
  matched, so only it rendered.
- The route emitted no `id` and no `action_url`, both of which the page read.
- Its "review items" came from a model, `ContentApprovalQueue`, that does not exist. The
  import was wrapped in `except ImportError`, so the category was silently always empty.
- Its LinkedIn task query read columns the model does not have (`action_type`,
  `message_body`), so an account with a pending task linked to a lead got a 500.
- Pending send reviews, copy-guard holds, Reply Copilot drafts and sequences awaiting a
  manager were not in it at all.
- The send-approval item appeared whenever today had no decision, including on an account
  with nothing queued and on a deployment with the gate off.

## 3. What the tab shows

`GET /pending` (signed-in user; read-only) returns:

```
{
  "categories": ["send_approval", "send_review", ...],      // the fixed set, display order
  "summary": {"total": 7, "by_category": {"send_review": 3, ...}},   // every key present
  "items": [{
     "id": "send_review:<uuid>",          // stable: <category>:<row id>
     "category": "send_review",
     "title": "...", "detail": "...",     // `description` repeats `detail` (old field name)
     "created_at": "2026-12-03T09:00:00+00:00",
     "action_url": "/campaigns?tab=review",                 // the page that handles it
     "approve": {"method": "POST", "path": "/send-reviews/<uuid>/approve", "body": {}}
                                          // or null: not approvable here
  }]
}
```

| Category | Listed when | Approve in the tab | Handled at |
|---|---|---|---|
| `send_approval` | The daily send approval gate is on, today is not declined, and a gated channel has automatic messages due today that today's approval does not cover. One item per channel. | Yes: `POST /send-approval/approve` with `{"channels": ["<channel>"]}`. **Not LinkedIn** - that approval needs the risk notice read and acknowledged, so it is a link. | `/send-approval` |
| `send_review` | A `send_reviews` row for this account is `pending`. | Yes: `POST /send-reviews/{id}/approve` with `{}` (approves the copy as written). | `/campaigns?tab=review` (read, edit or reject) |
| `copy_guard_hold` | A message of this account is `scheduled` with the attachment-claim or research-claim guard's prefix on `error`. | **Never.** | `/campaigns?strategy=<id>&tab=sequences` |
| `reply_draft` | A `reply_drafts` row for this account is `pending` and Reply Copilot is enabled. | No - a reply should be read first. | `/inbox?lead=<id>` |
| `sequence_approval` | A sequence of this account is `pending_approval`. | No - the approve route may require a lawful-basis confirmation and runs launch checks. | `/team` |
| `inbox_reply` | A person's reply is unhandled (one item per lead, oldest reply). | No - it needs an answer, not an approval. | `/inbox?lead=<id>` |
| `linkedin_task` | A `linkedin_tasks` row for this account is `pending`. | No - each task is approved beside its text and profile. | `/network` |

Items come in category order, oldest first inside a category.

## 4. When send reviews appear

**A send review is created when a message is rendered, and a message is rendered at send
time** (`send_review.gate`, called from the send path after the copy is written). So send
reviews appear in this tab **as each message comes due, not all at once after a pipeline
run**. Sourcing 200 leads and enrolling them does not put 200 reviews here; step 1 for each
lead is reviewed when its own send time arrives, step 2 when that comes due, and so on. An
empty tab after a pipeline run is the expected state, not a fault.

The same is true of copy-guard holds: a hold exists only after a render.

## 5. Rules

- **No new approve route, no bulk approve.** The tab approves one item at a time by calling
  the existing route named in the item's `approve` descriptor, unchanged. Every check that
  route makes still runs (role, personal-API-key refusal, rate limit, 409 for a decided
  review). No approval, send-path or guard code was changed (R-L1).
- **A copy-guard hold is not approvable.** The held copy claims something false (a file
  that cannot be attached, research that was not done). Approving it would send that claim.
  The fix is an edit to the step brief; the message is written again from the new brief at
  its next attempt (24 hours after the hold) and sends if it is clean.
- **Tenancy (R-C4).** Every query filters by the account owner: on the row's own `user_id`
  (`send_reviews`, `reply_drafts`, `linkedin_tasks`, `daily_send_approvals`) or through
  lead -> strategy -> product. There is no lookup by a bare id.
  `tests/test_pending_items.py::test_another_accounts_rows_never_appear` builds one row of
  every category and reads the tab as a second account.
- **Counts are totals.** At most 50 items per category are returned;
  `summary.by_category` is counted in SQL, and the page says "Showing 50 of 73" when they
  differ (MEMORY.md M-97: a capped list must not be presented as the whole).
- **A refusal shows the server's sentence**, then the list is refetched - a refusal usually
  means the item changed since the page loaded.
- Nothing is logged by this feature: titles carry lead names. The message body is never
  put in a copy-guard item.

## 6. Limits

- **There is no screen for editing a step brief.** `PATCH /sequences/{id}/steps/{step_no}`
  has no caller in the web app, so the copy-guard item links to the campaign's sequences
  tab, where the sequence is shown but its brief cannot be edited. Today the brief is
  edited through the connector or the API. The link is the closest existing page, not a
  working editor.
- A copy-guard item shows the guard's own stored text, which quotes the matched phrases
  (for example "is attached"). It does not show the body.
- `inbox_reply` reads at most 500 unhandled replies before collapsing them to one per
  lead, so its count is exact only up to that many.
- A reply with a pending draft appears twice, as `reply_draft` and as `inbox_reply`; both
  link to the same conversation.
- A send review whose message is no longer waiting (already cancelled or sent) is still
  listed while its row is `pending`, exactly as on `/campaigns?tab=review`.
- Held messages of other kinds are **not** in this tab: Bounce Shield, Champion Tracker and
  plan-limit holds (stored as `failed` with a prefix) are released elsewhere and are not
  approvals.
- The nav entry has no count badge. `summary.total` is there for one.
- Inline approval of a send review approves the copy as written; editing or rejecting is on
  the review page.

## 7. Compatibility

`GET /pending` keeps its path, auth and top-level `items` / `summary.total`. Changed:
`summary` now carries `by_category` (the shape the page already typed) instead of four flat
plural counters; `category` values are the fixed set above (`review_item` is gone - it was
never emitted); each item gains `id`, `detail`, `action_url`, `approve`. The only caller in
the repository is the page, changed in the same PR. No schema change, no new error code.
