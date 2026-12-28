# Reading replies and bounces without losing one

**Status:** merged #511 (`3e104a9a`), 2026-12-28; verified offline only (R-G6). No live Gmail, Microsoft 365 or
IMAP mailbox was read. No migration, no new dependency.

This page is about RECEIVING mail in the three kinds of mailbox a user can
connect: Gmail, Microsoft 365 and custom SMTP (read over IMAP). It replaces what
`docs/features/smtp-inbox-reading.md` and `docs/features/microsoft365-inbox.md`
say about how far one poll reads and when the cursor moves. The rest of those
pages still holds.

## What was wrong

| # | Fault | Effect |
|---|---|---|
| 1 | The IMAP cursor moved only when a message of ours was routed, and a poll took the oldest 200 | 200 newsletters hid every reply, stop request and bounce behind them, for good |
| 2 | Microsoft: the same, at 50 per folder | the same |
| 3, 4, 5 | The model classified a delivery notice before its status was read | a dead address stayed active, or a notice that quotes our footer was recorded as an unsubscribe |
| 9 | "Delayed" was treated as "failed" | a lead was dropped although the email was still on its way |
| 10 | Gmail notices were never parsed | a refusal of our own reputation dropped the lead, and the stored text was empty |
| 11 | A notice that names a forwarded address was thrown away | the bounce was never recorded |
| live | Google refused three connections and two IMAP logins were rejected, on every poll | replies and stop requests were missed and no owner was told |

## Who decides what an email is

In this order. The first that has an answer wins.

1. **The status the mail server states** (`app/services/delivery_status.py`
   (decide)). A model is not asked, so it cannot be wrong or down.

   | The notice says | Result |
   |---|---|
   | action `delayed`, `relayed`, `expanded`, `delivered` | nothing changes |
   | action `failed`, code 5.1.x, 5.2.x and similar | bounce: the lead stops |
   | action `failed`, code x.7.x | our reputation: the lead is kept (GAP-OUT-25) |
   | code 4.x.x and no action | nothing changes, the server is still trying |

2. **The wording**, for a server that sends prose only, and only when the sender
   is a mail system (`mailer-daemon@`, `postmaster@`, Exchange's own address).
3. **The model.**
4. **The opt-out check**, after the model and over it.

## A real stop request always wins

This is the legal side (R-L2), so the rules lean towards "unsubscribe":

- A plain stop ("stop", "unsubscribe", "remove me") is an unsubscribe whatever
  the model says and whoever writes, `postmaster@` and `no-reply@` included.
- "STOP" in the subject of an empty email is one too, and so are the common
  German, French and Spanish requests. After "Re:" the subject is ours, so there
  it has to be the stop word alone. A footer ("Wenn Sie keine E-Mails mehr
  erhalten möchten ...") is not a request, and neither is somebody who says why
  they are interested ("No quiero más llamadas perdidas").
- Read as stops too since the review of release 2B: "Ich möchte keine Anrufe mehr von
  Ihnen", "Ich will nichts mehr von Ihnen hören", "Je ne veux plus d'emails", "Je ne veux
  plus rien de votre part", "No quiero recibir nada de ustedes". The sentence has to end
  there, and what follows may not ask for something in its place ("Wir wollen keine Anrufe
  mehr. Wir suchen echte Aufträge."). "Je veux plus d'emails" can mean more of them: the
  model reads that one.
- "No me llame, mándeme la propuesta por correo" asks for an email and is not one. The
  same words in English ("Don't call me, email me the proposal") still are, as before.
  **Owner decision:** should the English rule change too?
- The status counts only when the email IS a notice. A person who attaches,
  forwards or pastes one has written their own email, and their words count.
- An ordinary sender is never judged by bounce wording before the model was
  asked. If the model understood a request to stop, that stands.
- Quoted text and our own footer are not the sender's words.
- The reply and what it changes are saved in one commit. A crash in between
  saves neither, so the next poll reads the stop request again.
- A mail counts as "already handled" only when mailbox, Message-ID, sender,
  subject and text are all the same.

## Nothing is skipped and nothing is handled twice

- Every message that was LOOKED AT moves the cursor, ours or not. Unrelated mail
  is passed once. As before, only its headers are read (IMAP, Microsoft) or it is
  never listed at all (Gmail).
- Messages are handled one at a time, oldest first on IMAP and Microsoft, and
  the cursor is saved after each. It never passes a message that failed; the ones
  behind it are still handled in the same poll.
- On Microsoft, messages that cannot be opened do not end the poll. Only when
  nothing at all could be opened (three or more) is the mailbox reported as
  unreadable, and then those messages are not counted as failed. A refused
  message does not count against the circuit breaker of the Microsoft client; a
  listing that fails and a request with no answer do. When the breaker opens, the
  poll ends there: an email that was never asked for is not counted as failed, so a
  stop behind five emails with no answer is read once those five were passed.
- Microsoft folders are read page by page. The four folders share one cursor, so
  it stops at the folder that was read least far, and stays five minutes behind
  the clock because Graph can list a message late.
- Gmail's window moves only after a complete read, and overlaps by ten minutes.
- A message that fails for a day (48 polls) is passed, and the owner is asked to
  look at that inbox by hand.
- Each mailbox has a time share per poll, and the one that has waited longest is
  read first.

## Telling the owner

`app/services/mailbox_unreadable.py`. One notice per mailbox and outage, in the app,
in Slack and by email. It says which mailbox, that replies and stop requests there are
being missed, why, how to repair it, and to unsubscribe by hand until it works.

By email since 2026-12-28: an owner with neither the app nor Slack got nothing. The mail
goes to the account's own proven address through the system mail gateway, whose users are a
reviewed list (`tests/test_unsubscribe_gate.py`, SYSTEM_MAIL). It is a service mail about
the account and holds no marketing. The Doctor lists the same mailboxes for as long as the
outage lasts (`docs/features/doctor-mail-health.md`).

- A refused sign-in is reported at once. A server that does not answer is
  reported at the third poll in a row.
- The next successful read ends the outage, so a later one is reported again.
- A Microsoft mailbox that can send but was never allowed to read is reported
  too. No poll ever failed for it, so nothing showed it.
- A mailbox is never switched off for this. It can still send.
- Logs carry the kind, the id and the reason. No address, no token, no server text.

State is kept in Redis for 30 days. Without Redis each process remembers on its
own, so a restart can repeat a notice.

## Limits

- Gmail: a notice that Gmail files outside the original conversation is not seen.
  Finding it would mean listing other people's mail, which the privacy policy
  (section 3) rules out.
- A Gmail mailbox with more replies than fit in one time share since its last
  complete read starts again at the same place each poll. What was handled is
  recognised without a model call, but it is fetched again.
- Prose notices are recognised in English, or in any language when a mail system
  sends them under a known subject.
- Replies that a mail rule moves to another folder are not read, and neither is a
  mailbox the user has switched off.
- Notices recorded as unsubscribes before this change are not corrected.

## Tests

`tests/test_reply_and_bounce_reading.py` and `tests/test_mailbox_unreadable.py`.
Neither is in the sealed list yet: that needs a gate PR (R-G1, R-G5).
