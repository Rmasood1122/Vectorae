# Interrupted emails: did it go out?

GAP-OUT-43. Branch `wip/dashboard-memory`. Not merged, not deployed. The rules are agent
13's (`app/services/interrupted_sends.py`, `docs/features/contact-gap-and-queue.md`); this
is the page and the routes on top of them.

## The problem

When the server stops in the middle of a send, nobody can know whether the email left.
Vectorae never sends such an email again by itself, because a second copy cannot be taken
back. So it waited for ever: the Doctor counted them, told people to look in "your Gmail
Sent folder" whatever mailbox it was, and there was nothing to press.

## The page

`/interrupted`, in the menu as **Interrupted**, reached from the Doctor's finding. One card
for each email: who it was for, the subject, the step, the mailbox it was sent from, when
it stopped and what is known. Two answers:

| Button | What it does | Asked first |
|---|---|---|
| **It went out** | records it as sent at the time it stopped, and the sequence goes on | that you saw it in the Sent folder of that mailbox |
| **Send again** | puts it back in the queue with the text it already has | to look in that mailbox's Sent folder first, because the person would get it twice |

An email that failed four times certainly did not go out, so it has **Send again** only.
"Send again" sends nothing itself: the unsubscribe list, the sending hours, the daily
approval and every other check run again.

## Routes

| Route | Answers |
|---|---|
| `GET /interrupted-sends` | `{items, total, limit}`, newest first, at most 200 |
| `POST /interrupted-sends/{message_id}/went-out` | `{message_id, status, sent_at}` |
| `POST /interrupted-sends/{message_id}/send-again` | `{message_id, status, scheduled_at, note}` |

All are for the signed-in account (in a workspace, its owner). Another account's email
answers 404 `interrupted_send_not_found`, the same as one that does not exist. A second
answer, or an email that is being sent right now, is 409 `interrupted_send_not_open` with
the reason. A viewer can read the list and not answer.

A refusal stays in the dialog, in the server's words. After an answer the list is read
again. The page is in the classic menu and in the "Results" group of the eight other
templates.
