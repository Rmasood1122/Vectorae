# What is waiting to be sent, and when it goes

GAP-OUT-43 (screens), GAP-OPS-07 (memory). Branch `wip/dashboard-memory`. Not merged, not deployed.

## The problem

Two screens described one queue in two ways. The Sending now table called every message
whose time had passed "due", paused campaigns included. The sending diagnosis had its own
rule. The Overdue tile had a third. "Next send" was the earliest scheduled time, which for
overdue mail is in the past: on 2026-12-28 it named a morning that had gone by while about
900 emails waited. Nobody was told that they were waiting.

The same screens loaded every one of those messages, with its text and its lead, to count
them. The server ran out of memory and was restarted (section 5).

## 1. One definition

`app/services/send_queue_state.py` reads every scheduled message once and puts it in one
group. The first that fits wins:

| Group | Means | Counted as |
|---|---|---|
| `paused` | its campaign, sequence or this person's enrollment is paused | `paused` |
| `held` | somebody has to do something: today's approval is missing, no mailbox, a copy guard, a country with no rule | `held`, `held_reasons` |
| `due` | its time has come; the next sending round tries it | `due_now` |
| `put_off` | a check moved it to later and it goes by itself then: sending hours, the gap between two emails to one person, a full mailbox, a retry | `put_off`, `put_off_reasons` |
| `planned` | its time has not come and nothing is recorded against it | `planned` |

**Overdue** is the part of `due` that has waited for more than two sending rounds, and at
least an hour (`why_report.overdue_after`). One missed round is normal.

A message whose enrollment has stopped is in no group, because the send path cancels it. A
Reply Copilot answer is the exception there and here.

Which reasons are `held` and which pass by themselves is one list, `HELD_REASONS`. The
words come from the Why page (`app/services/why_reasons.py`), so all screens say the same.

Used by `GET /analytics/sending-now`, the Overdue tile of `GET /analytics/overview`, the
sending diagnosis of a campaign and the Doctor.

## 2. Next send

`next_send_at` is never in the past:

| The queue holds | `next_send_at` | `next_send_reason` |
|---|---|---|
| anything due | the next sending round (`next_sweep_at`) | none |
| nothing due, something put off or planned | the earliest of those | none |
| only held mail | none | the most common reason, with what to do |
| anything, in a paused campaign or with no mailbox | none | why |
| nothing | none | none |

`oldest_overdue_at` says how long the oldest overdue message has waited.

New campaign state `held` ("On hold"): every message left waits for a person.
`waiting_for_approval`, `queued_next_sweep` and the other states keep their meaning. For a
paused campaign `due_now` is now 0 and the messages are under `paused`; it used to count
them as due although no round would try them.

## 3. On the screen

One component writes the words for both panels (`frontend/src/components/analytics/QueueFacts.tsx`):

- **Next send:** the time, "Next try" and the next round when mail is due, or the reason.
- **7 late, waiting since Dec 23** when mail is overdue. The diagnosis no longer says
  "nothing is stopping outreach" while mail is late.
- **Also waiting:** "Needs you" (held, with what to do) and "Moved to later, goes by itself"
  (put off), each reason with its count.

The first home template's line for a campaign says the same. Checked in Chromium with
made-up answers in all nine interface templates, at 1280 and 375 pixels wide: no page
scrolls sideways and no script error.

## 4. The notice

`app/services/queue_overdue.py`, every hour from the scheduler: when an account has overdue
mail, its owner gets one notice in the app and in Slack, at most one in 24 hours.

## 5. Memory

The API has 512 MB and runs at about 430 MB. Peak Python memory of one call, on 2,500
synthetic queued messages, 2,500 dropped and 2,500 verified leads (`tracemalloc`):

| Read | Before | After |
|---|---|---|
| Sending diagnosis of one campaign | 227.4 MB | 3.4 MB |
| Doctor, one account | 226.9 MB | 2.4 MB |
| Lead recovery, survey | 75.8 MB | 0.2 MB |
| Lead recovery, dry run | 75.8 MB | 0.8 MB |
| Autopilot, its own leads | 76.2 MB | 1.4 MB |
| Leads waiting to be enrolled | 76.1 MB | 1.9 MB |
| Sending now | 0.7 MB | 1.8 MB |

So "Sending now" was the last request before the kill and not the cause: the diagnosis and
the Doctor, which the same page opens, were. Everything is now counted in SQL or read by
column. Where a rule needs a lead's stored enrichment (its region, its time zone), 20 rows
are in memory at a time. `tests/test_dashboard_memory.py` fails when whole rows come back.

Lead recovery could not be filtered in SQL when it was written ("the reason lives in a JSON
column"); the Why page has done exactly that since, on both databases.

**Also changed there:** a dropped lead that was recovered in the last 30 days, looked up
again and answered the same way is no longer offered (`retried_recently`), because a third
lookup is paid for and changes nothing. Naming its reason (`reasons=no_email_found`) still
retries it. A provider failure is not an answer, so those are always offered. See
`docs/features/lead-recovery.md`.

## 6. The connector's `get_message`

It failed for every message of a shared workspace. `list_messages` takes a `workspace_id`
and `get_message` did not, so the id it had just listed was looked up in the caller's own
workspace and not found; an unknown argument was ignored without a word. It now takes the
same `workspace_id`, and the refusal says to pass it, or that a review id is not a message
id. Reproduced by running it; the production log line was not available to confirm that this
was every one of the failures.
