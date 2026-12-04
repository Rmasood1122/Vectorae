# Needs approval tab

Status: built 2026-12-03; extended the same day after an independent check (section 8)
and corrected after a second one (section 9).
Owner: co-founders. Code: `app/services/pending_items.py`,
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
     "approve": {"method": "POST", "path": "/send-reviews/<uuid>/approve", "body": {}},
                                          // or null: not approvable here
     "approve_blocked": null              // or the sentence saying who may approve,
                                          // when the route would refuse THIS caller
     // send_review only: "subject", "body_excerpt" (first 320 characters,
     //   whitespace collapsed), "body_truncated"
     // summary items (held_message, flagged_lead, autopilot_hold, mailbox_inactive): "count"
  }]
}
```

| Category | Listed when | Approve in the tab | Handled at |
|---|---|---|---|
| `send_approval` | The daily send approval gate is on, today is not declined, today's approval does not cover the channel, and automatic messages are waiting on it: due today (`daily_send_approval.queued_counts`) **or already parked by the gate** (`scheduled` with the `daily_send_approval: ` prefix) even though their enrollment was since **paused** or their campaign stopped. A parked message whose enrollment is **stopped or missing** is not counted: once released, the send path cancels it (`cancelled_stopped`), so approving would send nothing for it. One item per channel. | Yes: `POST /send-approval/approve` with `{"channels": ["<channel>"]}`, **for an owner or manager signed in as a person**. **Not LinkedIn** - that approval needs the risk notice read and acknowledged, so it is a link. | `/send-approval` |
| `send_review` | A `send_reviews` row for this account is `pending`. The item carries the subject and the first 320 characters of the body the approval would send (the reviewer's edit if there is one, else the snapshot taken when the message was held). | Yes: `POST /send-reviews/{id}/approve` with `{}` (approves the copy as written). Not for a viewer. | `/campaigns?tab=review` (read, edit or reject) |
| `copy_guard_hold` | A message of this account is `scheduled` with a copy guard's prefix on `error`: the attachment claim, the research claim, or a **placeholder sign-off** (`copy_signoff_placeholder: `, written when the email is signed "[Your Name]" or similar). One item per message. The sign-off item says to check the sender name on the mailbox or account and the step's text; the other two say to edit the step brief. | **Never.** | `/campaigns?strategy=<id>&tab=sequences` |
| `held_message` | Messages of this account that will not send. **One item per (strategy, reason), with a count** - not one per message. Reasons, each read from the stored status and `error` prefix. *Releasable guard holds*, listed until released: Bounce Shield (`failed` + `bounce_shield: `), Champion Tracker role unverified (`failed` + `champion_tracker: `), plan limit (`failed` + `plan_limit: `). *Terminal failures*, which nothing retries, releases or cancels: a refusal written instead of an email (`failed` + `generated copy is not an email`), a forbidden phrase (`failed` + `forbidden phrase: `), a WhatsApp step that needs a template (status `needs_template`). **A terminal failure is listed only while both rules in section 5 hold** (14 days; not superseded). *No sending account* (kind `no_sender`): `scheduled` + `no sending account: `, written by the send path when the account has no active custom SMTP mailbox and no Gmail account; the messages are kept, retried hourly and listed until a sender is found (section 10). | **Never.** | One lead affected: `/leads/detail?id=<lead>`. Several: `/campaigns?strategy=<id>&tab=sequences`. Plan limit: `/usage`. WhatsApp: `/campaigns?strategy=<id>&tab=templates`. No sending account: `/settings?tab=integrations`. |
| `flagged_lead` | Leads of this account at status `flagged`. **One item per strategy, with a count.** Only `verified` leads are enrolled and nothing promotes a flagged lead automatically; a person moves it to verified or drops it. | **Never** - decided lead by lead. | `/leads?strategy=<id>&status=flagged` (see Limits) |
| `reply_draft` | A `reply_drafts` row for this account is `pending` and Reply Copilot is enabled. | No - a reply should be read first. | `/inbox?lead=<id>` |
| `sequence_approval` | A sequence of this account is `pending_approval`. | No - the approve route may require a lawful-basis confirmation and runs launch checks. | `/team?tab=approvals` |
| `autopilot_hold` | A strategy's Autopilot is switched on and `paused` (its confirmation text changed, or daily approval no longer covers it), or it holds messages on a channel outside the confirmed channel mode (`scheduled` + `autopilot: held -- `). One item per strategy. | No - confirming needs the lawful-basis text read. | `/strategies/detail?id=<id>` |
| `mailbox_inactive` | The account has at least one custom SMTP mailbox row and **none of them is active**. **At most one item**, with the number of inactive mailboxes as `count`; no address is shown. Not listed while any mailbox is active, **and not listed while a message of this account is deferred for want of any sender** - the `held_message` "No sending account" item is shown instead (section 10). | No. | `/settings?tab=integrations` - whose "Not sending" group lists switched-off mailboxes and can test one and switch it back on (section 6). |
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
- **The inline Approve is offered only to a caller the route would accept.** `GET /pending`
  reads the caller's workspace role and whether they signed in as a person, and sets
  `approve` to null (with the reason in `approve_blocked`) when the route named would
  refuse them: `/send-approval/approve` needs an owner or manager and refuses a personal
  API key; every other descriptor is a POST the workspace gate (`rbac.enforce`) decides,
  which refuses a viewer. The route is unchanged and still decides; this only stops the
  page offering a button that answers 403.
- **A send review is read before it is approved.** The card shows the subject and the
  start of the body; when the body is longer it says so and links to the review page.
- **A copy-guard hold is not approvable.** The held copy claims something false (a file
  that cannot be attached, research that was not done) or is signed with a placeholder
  instead of a name. Approving it would send that. The fix is an edit to the step brief -
  or, for a placeholder sign-off, a sender name on the mailbox or the account; the message
  is written again at its next attempt (24 hours after the hold) and sends if it is clean.
- **Tenancy (R-C4).** Every query filters by the account owner: on the row's own `user_id`
  (`send_reviews`, `reply_drafts`, `linkedin_tasks`, `daily_send_approvals`) or through
  lead -> strategy -> product. There is no lookup by a bare id.
  `tests/test_pending_items.py::test_two_populated_accounts_each_see_only_their_own_rows`
  builds one row of every category for EACH of two accounts - including a message held
  by Autopilot for channel confirmation (`autopilot: held -- `) and a message parked by
  the daily gate before its enrollment was paused - and asserts that each sees exactly
  its own items and counts; `test_another_accounts_rows_never_appear` reads the tab as an
  account with nothing.
- **A terminal failure is bounded by two rules.** Nothing retries, releases or cancels a
  message that failed as a refusal or for a forbidden phrase, or that sits at
  `needs_template`, so without a bound its item would never clear. It is listed only
  while (1) the row was last written inside the last **14 days**
  (`HELD_FAILURE_MAX_AGE_DAYS`, measured on `messages.updated_at`), **and** (2) the same
  enrollment (same sequence and lead) has **no later message that is `scheduled` or
  `sent`** - later meaning a higher step number, or a newer row for the same step. The
  advice on the item says this: editing the step brief (or the phrase list) changes the
  messages written **after** the edit and does not send or clear this one. The three
  guard holds are not bounded - each has a releaser (`send_holds.release`) and stays
  listed until it runs.
- **Counts are totals.** For the three summary categories the count is the number of
  ITEMS (strategies, or strategy-reason pairs); each item's own `count` is the number of
  leads or messages it stands for. At most 50 items per category are returned, by a SQL
  `LIMIT` on every list and grouped query; `summary.by_category` is counted in SQL in the
  same statement (`count(*) OVER ()`), and the page says "Showing 50 of 73" when they
  differ (MEMORY.md M-97: a capped list must not be presented as the whole).
- **A refusal shows the server's sentence**, then the list is refetched - a refusal usually
  means the item changed since the page loaded.
- Nothing is logged by this feature: titles carry lead names and a send-review item
  carries held copy. The message body is never put in a copy-guard or held-message item.

## 6. Limits

**Still NOT listed** (each waits on a person or on configuration and is not in the tab):

- A message `failed` with `ComplianceError: ...` on email, LinkedIn or phone, and any other
  plain failure (provider error, SMTP failure). Only the reasons in the `held_message` row
  above are listed.
- Messages deferred because a check could not run (`... -- deferred (fails closed)`),
  waiting for the next hour inside the permitted send window, at a daily cap, or
  `deferred_cap` when every mailbox is at its limit: these clear without a person.
- **A message moved to the next sending window because the mailbox's daily limit is used
  up.** Stored: `scheduled`, `error` starting `daily sending limit: `
  (`send_holds.DAILY_CAP_PREFIX`, result `deferred_cap`). It clears without a person: the
  send path removes the reason and sends it in the next window. Deliberately not listed
  (`tests/test_pending_items.py`,
  `test_a_daily_limit_deferral_is_not_listed_because_it_clears_by_itself`).
- **A message with no permitted send window at all.** Stored: `scheduled`, moved a day
  out, `error` = `no permitted send window under the current compliance rules`
  (`app/workers/outreach_tasks.py`, result `deferred_no_send_window`). Conflicting or
  invalid rules leave no permitted hour, so it is deferred again every day until a person
  changes the rules. It does **not** clear by itself, and it is not listed.
- **AI calls paused after a disclosure incident.** Stored on each waiting phone message:
  `scheduled`, `error` = `AI calls paused after a disclosure incident (Settings > Voice)`
  (`app/workers/outreach_tasks.py`, result `deferred_ai_calls_paused`). Every AI call
  waits until a person has read the transcript and resumed calls.
- **A mailbox paused for deliverability.** Stored: `scheduled`, `error` =
  `mailbox paused: <reason>` (or `mailbox paused: deliverability health`)
  (`app/workers/outreach_tasks.py`, result `deferred_mailbox_paused`).
- **A message stuck in `sending`.** Stored: status `sending`, nothing on `error`. The
  send path refuses to resend it (`in_flight_needs_review`, the idempotency guard at the
  top of `send_message_impl` in `app/workers/outreach_tasks.py`) and nothing else moves
  it, so it waits for a person indefinitely.
- Messages not sending because the campaign is paused, the sequence is paused or completed,
  or the enrollment is paused. They stay `scheduled` with nothing on the row saying so.
- Autopilot states other than `paused`: `blocked`, `waiting_for_review` and
  `waiting_for_channels` are shown on the strategy page only. Autopilot's
  `autopilot: waiting -- daily send approval does not cover <channel>` hold is not listed
  (it means the gate is switched off for that channel, an admin setting).
- A Gmail account whose token no longer works, and a custom SMTP mailbox that is active
  but failing (ranked last, not switched off - MEMORY.md M-72).
- A strategy stopped at `needs_human_review`, a pending sequence content review, and a lead
  batch that failed.
- Leads dropped for a recoverable reason (`GET /strategies/{id}/leads/recovery`).

**Limits of what is listed:**

- **The flagged-leads link is filtered.** The item links to
  `/leads?strategy=<id>&status=flagged`, and the Leads page reads both parameters
  (`filtersFromQuery` in `frontend/src/app/(app)/leads/page.tsx`): it opens on that
  strategy's flagged leads. A `strategy` value that is not shaped like an id is ignored,
  and the page says so.
- A `held_message` item links to one lead's page only when one lead is affected. With
  several, it links to the campaign's sequences tab, which does not list the held messages;
  each is visible on its lead's conversation ("On hold" badge).
- `flagged_lead` and the three releasable guard holds have no age limit: an old flagged
  lead or an old Bounce Shield / Champion Tracker / plan-limit hold stays listed until
  the lead is moved or the hold is released.
- **A terminal failure leaves the list without having been fixed.** After 14 days, or
  once a later message to the same lead is scheduled or sent, the item goes; the message
  itself is still `failed` (or `needs_template`) and was never sent. The bound is on
  `messages.updated_at`, so anything that rewrites the row later restarts the 14 days.
- **The mailbox item cannot tell a paused mailbox from a broken one.**
  A pause sets `is_active` false, which is also what a rejected login does (MEMORY.md
  M-71); no column records which. A mailbox the owner REMOVED is no longer counted: since
  2026-12-04 a removal erases the password and stamps `removed_at`
  (`app/services/custom_smtp_service.py`, `remove_account`;
  `docs/features/inactive-mailboxes.md`), so an account that removed every SMTP mailbox
  gets no item. Rows removed before that date carry no stamp and still count, and the
  text says nothing needs doing if they were switched off on purpose. Its link
  does lead to the fix: the settings card reads `GET /smtp-accounts?include_inactive=true`
  and lists switched-off mailboxes under "Not sending", where one can be tested, given a
  new password and switched back on (`docs/features/inactive-mailboxes.md`). The item's
  text says exactly that. (Until that card existed the text said inactive mailboxes were
  not shown on the settings page; corrected 2026-12-03, section 10.)
- **"No custom SMTP mailbox can send" is not "nothing can send".** With no active SMTP
  mailbox the send path uses Gmail when one is connected
  (`app/workers/outreach_tasks.py`, `_account_for_strategy`; MEMORY.md M-70). The tab
  does not check whether that Gmail account works.
- An account with one inactive mailbox beside an active one gets no item, including when
  the inactive one was retired by a rejected login.
- The send-approval count adds the messages already parked to the forecast; the forecast
  itself (`queued_counts`) is unchanged.
- The inline-approve check mirrors the routes' rules; if a route's rule changes, the check
  in `pending_items.approve_refusal` must change with it (the route still refuses either
  way).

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
- The nav entry has no count badge. `summary.total` is there for one.
- Inline approval of a send review approves the copy as written; editing or rejecting is on
  the review page.

## 7. Compatibility

`GET /pending` keeps its path, auth and top-level `items` / `summary.total`. Changed:
`summary` now carries `by_category` (the shape the page already typed) instead of four flat
plural counters; `category` values are the fixed set above (`review_item` is gone - it was
never emitted); each item gains `id`, `detail`, `action_url`, `approve`. The only caller in
the repository is the page, changed in the same PR. No schema change, no new error code.

## 8. Changes after the independent check (2026-12-03)

| Point raised | Outcome |
|---|---|
| Holds a person must clear were missing | Added `held_message`, `flagged_lead`, `autopilot_hold`, `mailbox_inactive`, all link-only. |
| Send-review cards did not show the message | The item carries `subject`, `body_excerpt`, `body_truncated`; the card renders them. |
| Tests proved shape, not release | `TestApprovingReallyReleases` drives real messages through `send_message_impl`: held by the daily gate, by the review gate and by both copy guards, then approved through the item's own descriptor. |
| Isolation was tested against an empty account | A two-account test populates every category for both. |
| The sequence-approval link opened the Members tab | `/team` reads `?tab=`; the item links to `/team?tab=approvals`. |
| The send-approval item was narrower than the hold | **Partly so.** The send path does not hold a message whose enrollment is already paused: it returns `enrollment_paused` before the daily gate (`app/workers/outreach_tasks.py`, the "hard gates" block), so `queued_counts` leaving those out matches the gate. The real gap was a message parked BEFORE its enrollment was paused or its campaign stopped: still parked, still released by an approval, and not counted. Those are now counted. |
| The inline Approve was offered to roles the route refuses | The descriptor is withheld for them, with the reason. |

No approval, send-path or guard code was changed. `GET /pending` gained a `Request`
parameter to read the caller's role; its path, auth and response keys are otherwise as in
section 7, with four more category keys.

## 9. Changes after the second check (2026-12-03)

| Point raised | Outcome |
|---|---|
| `mailbox_inactive` listed deleted mailboxes and linked to a page that cannot show them | **Confirmed.** One item at most, only when mailbox rows exist and none is active; a count, no addresses; the text names what actually re-enables a mailbox (since 2026-12-03 that is the settings card's "Not sending" group - section 10). |
| Terminal failures never cleared | **Confirmed for three kinds, not for three others.** Refusal, forbidden phrase and `needs_template` have no retry, release or cancel path: bounded by the two rules in section 5, and the advice no longer implies a brief edit clears the item. Bounce Shield, Champion Tracker and plan limit **do** clear (`send_holds.release`, called by `bounce_shield`, `champion_tracker.release_held` and the `plan_holds.release_sweep` beat job) and are left unbounded. |
| Four holds missing from "Still NOT listed"; one mis-filed | Added with their stored text; the no-send-window hold moved out of "clears without a person". |
| `parked_outside_queue` counted a stopped enrollment | **Confirmed, and one more.** The same branch of the send path cancels a message with **no** enrollment row, so that is excluded too. Paused enrollments and inactive campaigns are still counted. |
| Isolation test lacked an Autopilot channel hold and a parked-then-paused message | Both added for each account. |
| A comment claimed every state came from its real writer | Corrected: the test module's docstring lists which states are hand-written rows. |
| 27-32 statements per request plus a lookup per item | See below. |

**Statements per request** (`pending_items.collect`, one populated account with every
category, SQLite, counted with a `before_cursor_execute` listener): **32 before, 19
after**, and before it grew by one for every `held_message` item that stood for a single
lead (28 -> 33 for five more); now it does not grow with the number of items. Nine of
the 19 are `daily_send_approval.state` / `approval_for` and the parked count, unchanged
here. `tests/test_pending_items.py` pins the bound (`MAX_STATEMENTS = 20`) and asserts
the count is the same for one strategy as for six. What changed:

- The lead of a one-lead `held_message` item is read in the grouped query
  (`min` of the lead id as text - PostgreSQL 16 has no `min(uuid)`), not looked up per item.
- The six per-reason scans of `messages` are one grouped query (a `CASE` names the reason).
- Every list and grouped query has a SQL `LIMIT`; the total rides along as
  `count(*) OVER ()` instead of a second `COUNT` statement.
- Autopilot's paused rows and held messages are one statement.
- `inbox_reply` selects ten columns and the first 600 characters of the body, instead
  of 500 whole `inbound_replies` rows.

Not verified here: these statements were executed on SQLite only (the offline suite).
`count(*) OVER ()`, `CAST(uuid AS VARCHAR)` and `substr` are standard PostgreSQL, but no
PostgreSQL run was made.

## 10. Sign-off holds and sender deferrals (2026-12-03)

Three states written by the send path were added after this tab was built. What the tab
does with each:

| Stored on the message | Needs a person? | On the tab |
|---|---|---|
| `scheduled`, `error` starts `copy_signoff_placeholder: ` (`generated_copy_guard.SIGNOFF_ERROR_PREFIX`) | Yes: a sender name or the step's text | `copy_guard_hold`, one item per message, not approvable |
| `scheduled`, `error` starts `no sending account: ` (`send_holds.NO_SENDER_PREFIX`) | Yes: connect a mailbox | `held_message`, kind `no_sender`, one item per strategy with a count, link to `/settings?tab=integrations` |
| `scheduled`, `error` starts `daily sending limit: ` (`send_holds.DAILY_CAP_PREFIX`) | No | Not listed (section 6) |

The prefixes are imported from the module that writes them, never retyped.

**One cause, one item.** An account whose custom SMTP mailboxes are all inactive and which
has no Gmail account meets the condition of two items: `mailbox_inactive` and the
`no_sender` `held_message`. Only the second is shown. It is the accurate one: the send
path raised `NoSenderAccount` only after finding no active SMTP mailbox **and** no Gmail
account (`_account_for_strategy`), while the mailbox item cannot know about Gmail and says
"sent from your connected Gmail account if there is one" and "if you removed them on
purpose, nothing needs doing" - both wrong while mail is waiting. The `no_sender` item
carries what only the mailbox item used to say: where a switched-off mailbox is found and
switched back on (Settings > Integrations, "Not sending"). The check is an
`EXISTS` inside the mailbox category's one statement, with the same owner filter, so the
statement count is unchanged (19, bound 20).

**The settings sentence was corrected.** Both items used to say an inactive mailbox "is
not shown on the settings page" and had to be re-enabled through the API or the connector.
That stopped being true when the settings card began listing switched-off mailboxes
(`frontend/src/components/settings/SmtpAccountsCard.tsx`, "Not sending";
`GET /smtp-accounts?include_inactive=true`). Both now point at Settings > Integrations >
"Not sending". The test that pinned the old sentence was rewritten to pin the new one,
with the route's `include_inactive` answer as its premise.

Limits:

- With several strategies there is one `no_sender` item per strategy for what is one
  account-level cause; each carries its own count.
- The reason stays on a deferred row until the send path next tries it (within the hour,
  `NO_SENDER_RETRY`). For up to that long after a mailbox is connected the item is still
  listed, and the `mailbox_inactive` item still suppressed.
- The sign-off item links to the campaign's sequences tab like the other copy-guard
  items, and the page's link text is "Edit the step brief" for the whole category; the
  item's own text names the sender name first.
- A pool deferral (`sending deferred: `, every SMTP mailbox at its cap or outside the
  client's sending-domain pool) is still not listed. The second cause does not clear by
  itself; it was outside this change.
