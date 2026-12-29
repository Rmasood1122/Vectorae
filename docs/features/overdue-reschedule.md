# Overdue emails: see them and give them a new time

Built 2026-12-29 on branch `claude/youthful-darwin-qhtj24`. Not merged, not deployed.

## The problem

The screens say how many emails are overdue, and not which ones. Nobody could look at them or
move them to a better time.

## The page

`/overdue` lists each overdue email: who it is for, the strategy, the sequence, the step and
when it should have gone. You choose some of them or all of them, a start time, and the gap
between two emails.

"Overdue" means the same as everywhere else (`app/services/send_queue_state.py`): the email's
time passed more than two sending rounds ago, and nothing is paused or waiting for your
approval. The list and the Overdue number use the same SQL.

## Routes

| Route | Answers |
|---|---|
| `GET /overdue-messages?strategy_id&limit&offset` | `{items, total, limit, offset, next_sweep_at}`, the longest waiting first |
| `POST /overdue-messages/reschedule` | `{rescheduled, skipped, remaining, first_at, last_at}` |

The POST takes `start_at` (with a UTC offset), `spacing_minutes` (1 to 120, default 2),
optionally `strategy_id`, and exactly one of `message_ids` (1 to 500) and `all_overdue`.

- The longest waiting email goes to `start_at`, and each next one `spacing_minutes` later.
- `all_overdue` moves at most the 500 oldest in one call. `remaining` says how many are left.
- `skipped` counts emails that are not overdue any more, do not exist or belong to another
  account. The answer does not say which.
- 422 `reschedule_time_invalid`: no UTC offset, more than a minute in the past, or an email
  would land more than 90 days ahead. 422 `reschedule_selection_invalid`: both or neither of
  the two choices. 404 `strategy_not_found`: no such strategy in this account.
- A viewer can read the list and not move anything.

## What moving an email does not do

It sends nothing and approves nothing. The text, the status and the approvals stay as they
are. At the new time every check runs again, so an email can still wait for the person's
sending hours, the mailbox's daily limit or the daily approval. Emails leave in sending rounds
(every 30 minutes by default), so a gap of 2 minutes sets the order and not the exact minute.

A recorded reason that means "a person must act" is removed, because it is about the try that
is over; if it still applies, the next try records it again. Other reasons stay.

An email listed under Needs approval for such a reason leaves that list until its new time.

Each moved email gets a row in the audit log (`overdue_rescheduled`, with the old and the new
time and who moved it). It carries no user id, so it does not count as a send that a rule refused.

## An email that is just being sent

The change is made only if the email is still waiting and still late, so one that the worker
has taken is skipped. A send task that was already queued looks at the time when it starts, and
again when it claims the email after its checks, and does nothing if the email was moved.

One gap is left: if a check puts the email off in the same seconds in which you move it, the
check's time can replace yours. The email still waits; it is not sent early.
