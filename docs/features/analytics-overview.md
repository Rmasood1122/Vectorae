# Analytics overview and "Sending now"

Status: built 2026-12-04 on branch `claude/kind-darwin-kcax4y`. Not merged, not deployed.
Owner: co-founders. Code: `app/services/analytics_overview.py`, `app/api/analytics_overview.py`,
`frontend/src/app/(app)/analytics/page.tsx`, `frontend/src/components/analytics/overview/`,
`frontend/src/lib/api/analyticsOverview.ts`. Tests: `tests/test_analytics_overview.py`,
`tests/test_analytics_sending_now.py`, `frontend/src/tests/analyticsOverviewCharts.test.tsx`,
`frontend/src/tests/analyticsSendingNow.test.tsx`, `frontend/src/tests/analyticsOverviewPage.test.tsx`,
`frontend/src/tests/analyticsSignIns.test.ts`.

## 1. Requirement

Founder request: improve the Analytics page with charts (a line chart, a donut chart, a pie
chart, a bar chart), and let the user see which campaign is sending mail right now.

A "campaign" on this page is a strategy (`strategies` row); its name is its product's name.

## 2. `GET /analytics/overview?days=30&strategy_id=`

Signed-in user; read-only. In a workspace (`X-Workspace-Id`) the account is the workspace
owner, as for the strategy and lead routes. `days` is 1 to 365 (422 outside it). A
`strategy_id` that is not one of the account's answers 404 `strategy not found`, the same as
an id that does not exist. Limited by `RATE_LIMIT_GET` (300 a minute per account), scope
`analytics_overview`, consumed as the handler's first statement.

Every number is an aggregate SQL query over the account's rows
(messages / leads / outcomes -> strategies -> products, filtered on `products.user_id`).
None is the length or the sum of a paginated list (MEMORY M-97).

### 2.1 The window

- The window is the last `days` **calendar days ending today, in the account's time zone**.
  The zone is `daily_send_approval.account_timezone`: `users.timezone`, else the owner's
  earliest active calendar-availability zone, else UTC. The response names it
  (`window.timezone`) and where it came from (`window.timezone_source`: `account`,
  `calendar_availability`, `utc_fallback`). It is the same zone the daily send approval
  calls "today".
- Day boundaries are local midnights resolved in the zone, so a 23- or 25-hour day keeps its
  own rows. They are passed to the database as UTC instants in one `CASE`; no database
  time-zone function is used, so SQLite (tests) and PostgreSQL run the same statement.
- The plan's `analytics_history_days` (`app/core/plans.py`; 30 on Free) narrows the window,
  as it does for `GET /strategies/{id}/analytics`. The response says so:
  `window.requested_days`, `window.days`, `window.history_days_limit` (null = no limit).

### 2.2 What each number means

| Field | Definition | Column that dates it |
|---|---|---|
| `daily[].sent`, `totals.sent`, `campaigns.items[].sent` | messages whose `status` is `sent` or `bounced`, every channel | `messages.sent_at` |
| `daily[].emails_sent`, `totals.emails_sent` | the part of `sent` with `channel = email` | `messages.sent_at` |
| `replied` (daily, totals, per campaign) | `outcomes` rows with `event = replied` | `outcomes.ts` |
| `booked` (daily, totals, per campaign) | `outcomes` rows with `event = booked` | `outcomes.ts` |
| `campaigns.items[].leads_total` | `leads` rows of the strategy, **as of now** | not windowed |
| `leads_added` (totals, per campaign) | `leads` rows created in the window | `leads.created_at` |
| `enrolled` (totals, per campaign) | `sequence_enrollments` rows created in the window, in a sequence of the strategy | `sequence_enrollments.created_at` |
| `lead_statuses` | `leads` rows per `status`, **as of now**; every status is listed, zero included | not windowed |
| `message_states` | `messages` rows per current state, **as of now** (2.3) | not windowed |
| `reply_outcomes` | `inbound_replies` received in the window (2.4) | `received_at`, else `created_at` |

Same definition as screens that already exist:

- **sent** = SENT + BOUNCED is the campaign overview's and the CRM dashboard's "sent"
  (`app/api/strategies.py`, `app/services/crm_service.py`): a bounced message was dispatched.
  A row with no `sent_at` is in no window.
- **replied / booked** count outcome rows, like the campaign overview and the CRM dashboard.
  Revenue analytics counts meetings as **distinct leads** (`revenue_analytics.py`), so its
  meeting figure can be lower than `booked` here when one lead booked twice.
- **lead_statuses.total** equals `total` of `GET /leads` (asserted by a test with more leads
  than that list's default page).
- **reply_outcomes** is `reply_intent.strategy_metrics`' breakdown: replies a person wrote
  (`reply_intent.machine_reply` decides, not a copy of its rule), by `intent_label`.
  `unclassified` = human replies with no label; `machine_replies` are left out of the chart.
  It differs from `replied` on purpose: `replied` counts outcome events, this counts stored
  replies.
- The KPI tile "Reply rate" is `totals.replied / totals.sent`, and a dash when nothing was sent.

`campaigns.items` is at most 50 campaigns (those that sent most in the window), read from the
account's 500 newest strategies; `campaigns.total` is how many the account has. `totals` are
computed over every campaign, never over the list.

### 2.3 Message states

Mutually exclusive, from `messages.status` and the prefix of `messages.error`. Hold kinds and
labels are `send_holds.hold_of`'s, so this chart and the conversation's "On hold" badge name
a hold the same way.

| Key | Meaning |
|---|---|
| `scheduled` | `scheduled`, with none of the prefixes below |
| `held:daily_send_approval` | `scheduled`, parked by the daily approval ("Held: Daily approval") |
| `deferred:no_sender`, `deferred:daily_cap` | `scheduled`, moved later because the account has no sender / the mailbox's daily allowance is used up |
| `held:send_review` | `awaiting_review` ("Held: Send review") |
| `held:bounce_shield`, `held:champion_tracker`, `held:plan_limit` | `failed` with that guard's prefix: kept, releasable |
| `failed` | `failed` and not held |
| `sending`, `sent`, `bounced`, `needs_template`, `skipped`, `cancelled` | the status itself |

Here `sent` is status `sent` only and `bounced` is its own slice, because the slices must not
overlap. The copy-guard holds (`copy_claims_attachment`, `copy_claims_research`,
`copy_signoff_placeholder`), the Autopilot hold and the pool deferral leave a message
`scheduled` with their own prefix; they are counted in `scheduled` and not named.

## 3. `GET /analytics/sending-now`

Signed-in user; read-only; same ownership; limited by `RATE_LIMIT_GET`, scope
`analytics_sending_now`. It reads; it does not call the send path, create an approval row or
move a message. One row per campaign, at most 50 (`total` says how many there are).

Mail goes out in sweeps: beat runs the dispatch at minutes `range(4, 60, beat_sweep_minutes)`
(`app/workers/celery_app.py`; 30 by default, so :04 and :34). `sweep_minutes` and
`next_sweep_at` are in the response.

**What a scheduled message counts as** (due, put off, on hold, paused, planned), what
"overdue" means and how `next_send_at` is chosen are defined once for every screen in
`docs/features/dashboard-queue-truth.md` (`app/services/send_queue_state.py`). Changed
2026-12-28: this table used to have a rule of its own.

State of a campaign, first match wins:

| State | Definition |
|---|---|
| `paused` | `strategies.campaign_state` is not `active` (paused by hand, by the bounce monitor, or stopped). The send path sends nothing for it, whatever is queued. |
| `sending` | at least one message with status `sent` or `bounced` and `sent_at` within the last `sweep_minutes` minutes |
| `queued` | at least one counted message with `scheduled_at` at or before `next_sweep_at` that the daily approval does not hold. **Queued is not a promise of a send**: the next round will *try* these messages, and the send path can still hold each one (a mailbox at its daily limit, the send window, no sender). The page's tooltip says so. |
| `waiting_for_approval` | no such message, and at least one that the daily approval holds: either already parked by the send path (`messages.error` starts `daily_send_approval: `), or due by the next sweep, automatic (`daily_send_approval`'s own rule: not approved one by one in the review queue, not a human-approved Reply Copilot answer), on a gated channel that the decision in force (`effective_decision`) does not approve |
| `held` | every message left waits for a person to do something; `held_reasons` says what |
| `scheduled` | messages go out later by themselves, none before the next sweep |
| `idle` | nothing scheduled |

Per campaign it also returns: `last_sent_at` (latest `sent_at` in the last 30 days, else
null), `sent_today` (sent or bounced since local midnight in the account's zone),
`sent_recently` (within `sweep_minutes`), `queued_next_sweep`, `waiting_for_approval`, and
the shared fields `due_now`, `overdue`, `oldest_overdue_at`, `put_off`, `put_off_reasons`,
`held`, `held_reasons`, `paused`, `planned`, `next_send_at`, `next_send_reason`.

`approval` reports whether the daily approval gate is on and today's decision
(`not_required`, `pending`, `approved`, `declined`) with the approved channels.

**No sender.** A campaign row also carries `blocked`: `"no_sender"` when its state is
`queued`, every queued message is an email, and the account has no usable email sender (no
active custom SMTP mailbox and no working Gmail); `null` otherwise. The state stays `queued`,
because that is the fact; `blocked` says why none will leave (the send path defers each one
with `deferred_no_sender`). The report then carries `sender_missing`, the reason in
`send_diagnostics.channel_readiness`' own words (`code`, `title`, `fix`, `link`), and the
page shows a "No sender" badge on those rows and the sentence above the table. It is asked
once for the account, and only when some campaign has email queued. Other holds (a mailbox
at its daily limit, the send window) are per message and are not surfaced here.

The "Sending" tooltip says what the state means: a message of the campaign left within the
last sending round, not that one is leaving this second.

The page refetches it every 60 seconds (`SENDING_NOW_REFRESH_MS`), 1 request a minute against
a limit of 300.

## 4. The page

`/analytics`: a campaign filter ("All campaigns" or one) and a period selector (7 / 30 / 90
days); the "Sending now" table; KPI tiles; a **line** chart of sent / replies / meetings
booked per day; a **bar** chart comparing campaigns; a **donut** of lead statuses; a **pie**
of message states; a **pie** of reply outcomes when the period has replies. Below them the
panels the page already had (reply quality, completion, attribution, per-channel series,
variants, benchmarks) for one campaign, unchanged. `/analytics/revenue` and
`/analytics/usage` are unchanged.

- A failed request shows the server's error; no chart is drawn from a failed request.
- Nothing measured shows "No data yet"; a chart is not drawn as a line of zeros.
- Each chart is one named image with the same numbers in a table ("Show the numbers as a
  table"). Series differ by dash pattern or hatch as well as colour, slices carry the number
  of their legend entry, and a state is always written in words. Legends are buttons.
  Colours are the theme's variables.
- The chosen campaign and period are dropped when the session ends (`SESSION_ENDED_EVENT`).

For the Security page (not edited here): `SignInsPerDayChart` and `SignInsByDeviceDonut` in
`frontend/src/components/analytics/` take counts as props and fetch nothing;
`signInCharts.lazy.tsx` exports lazily loaded versions so that page does not carry the chart
library; `signIns.ts` counts rows the caller already holds. A caller that counts one page of
a longer history must pass `partial` so the chart says so.

## 5. What it does NOT show

- **Whether a queued message will be sent.** `queued` means the next sweep will pick it up.
  The send path can still defer, hold or cancel it: send window, daily cap and warm-up,
  suppression, plan limits, Bounce Shield, the copy guards, the Autopilot hold, no sending
  account. A first-touch backlog larger than one sweep's stagger slots also waits.
- **A send in progress to the second.** `sending` means a message left within one sweep
  interval, not that one is leaving now.
- **Replies in a mailbox we cannot read.** Custom SMTP and Microsoft 365 mailboxes are read
  (`docs/features/smtp-inbox-reading.md`, `docs/features/microsoft365-inbox.md`), but a
  mailbox whose sign-in fails is not, so `replied` undercounts until it is reconnected.
- **Opens and clicks, revenue, cost, deliverability.** Not on this page's new charts.
- **History of lead statuses or message states.** Both are as of now; neither is a trend.
- **A meeting that was later cancelled** is still one `booked` outcome.
- **Per-mailbox or per-sequence figures**, and campaigns beyond the 50 listed.
- **Live model quality.** Reply outcomes are the stored classifier labels; their accuracy is
  not measured (STATUS.md AI-LIVE).

## 6. Cost

`overview` runs 10 statements and `sending-now` 5 on PostgreSQL (up to 8, the tested ceiling, when email is queued and the sender check runs: at most three more, once per poll, never per campaign), whatever the amount of data
(tests assert the count does not grow and stays under a ceiling). Measured locally on
PostgreSQL 16 with synthetic rows (40 accounts, 200,000 leads, 600,000 messages, about
120,000 outcomes; one account = 5 campaigns, 5,000 leads, 15,000 messages): 97 ms for
`overview` with `days=90`, 42 ms for `sending-now`, both wall time for the whole report. The
heaviest statements use `ix_leads_strategy_id`, `ix_messages_lead_id` and
`ix_sequence_enrollments_lead_id`; no index was added.
