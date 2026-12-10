# Follow-up threading (GAP-OUT-23)

Why every step-2+ email from a custom SMTP mailbox left with no `In-Reply-To`
and no `References`, and what one predicate change fixes.

## The defect

`_thread_ref_for_followup` in `app/workers/outreach_tasks.py`
(_thread_ref_for_followup) chose the previous email in the cadence with:

```python
Message.thread_ref.isnot(None)
```

`thread_ref` is a **Gmail threadId**. Nothing else produces one:

| Channel | `SendResult.thread_ref` | `SendResult.rfc_message_id` |
|---|---|---|
| Gmail | threadId | read back after the send |
| **Custom SMTP** | **none** | **the id we minted** |
| **Microsoft Graph** | **none** (202, empty body) | **the id we minted** |

Custom SMTP is the **first-choice sender** (M-70, founder decision
2026-11-24): Gmail is used only when the account has no active SMTP mailbox. So
for the mailboxes that actually send, the filter matched nothing, the function
returned `None` at `if prev is None`, and execution never reached the line two
below it:

```python
headers.update(email_threading.reply_headers(prev.rfc_message_id,
                                             prev.rfc_references))
```

Two consequences, both live on `master` before this change:

1. **Every follow-up from an SMTP mailbox opened as a new email.** No
   `In-Reply-To`, no `References`. The prospect saw three or four unrelated
   cold emails instead of one conversation — and a reply's `References` chain,
   which `route_inbound_impl` matches against `Message.rfc_message_id` to
   attribute an inbound mail to a lead, could never be built.
2. **A cadence that changed mailbox mid-way threaded to the wrong message.**
   Step 1 by Gmail (has a threadId), step 2 by SMTP (invisible to the filter),
   step 3 asks for its parent → it got **step 1**. The prospect received a
   reply to an email two steps old. This was found by a test, not by reading:
   `assert 'th-1' is None` failed with the step-1 threadId and step-1 headers.

The `Message-ID` was already being stored on the send path, and
`route_inbound_impl` already matched inbound `References` against it. Only this
predicate was wrong.

## The fix

```python
or_(Message.thread_ref.isnot(None),
    Message.rfc_message_id.isnot(None))
```

Either id makes a previous email eligible. `prev.thread_ref` is still what the
function returns — `None` for SMTP and Graph, which is correct: there is no
threadId to return, and for every client except Gmail the headers alone do the
threading (RFC 5322 §3.6.4).

## Why this cannot emit a malformed header

`email_threading.reply_headers` fails closed: it returns `{}` when the parent's
`Message-ID` is missing **or** not well-formed (`clean_message_id` → `None`).
So widening the filter can add a parent with a junk id without putting anything
on the wire. Asserted directly rather than assumed
(`test_a_malformed_message_id_emits_no_header`).

## What is deliberately unchanged

- **The `channel == EMAIL` filter stays**, and stays load-bearing for a second
  reason now. Its original comment — "a LinkedIn chat id or a WhatsApp number is
  not a Gmail threadId" — was about `thread_ref`; with `rfc_message_id` in the
  predicate a non-email row could carry a Message-ID-shaped value too. Pinned by
  `test_a_non_email_previous_step_is_ignored`.
- **A pre-migration-0096 Gmail send still threads by threadId alone**, with no
  headers. That is the case the old predicate existed to serve and it still
  works (`test_a_threadid_with_no_message_id_still_works`).
- **No send-path or compliance code changed** (R-L1). This changes which row a
  `SELECT` returns. `List-Unsubscribe` and `List-Unsubscribe-Post` are asserted
  still on the wire (R-L2) because a change to the parent query is exactly the
  kind that could disturb the header dict.

## Evidence

```
python3 -m pytest tests/test_followup_threading.py -q          # 13 passed
python3 -m pytest tests/test_reply_threading.py tests/test_gmail_threading.py \
    tests/test_sender_account_priority.py tests/test_compliance.py \
    tests/test_deliverability_autopilot.py tests/test_send_path_guards.py -q
                                                              # 185 passed
```

Pre-fix failing state, 3 of 11 red on the unmodified predicate:

```
FAILED test_a_followup_after_an_smtp_send_threads
FAILED test_a_microsoft_send_threads_the_same_way
FAILED test_the_newest_eligible_step_wins_and_an_old_threadid_is_not_resurrected
  AssertionError: assert 'th-1' is None
```

Sabotage, reverting the `or_()` after the fix: **5 red**, including both
end-to-end tests that drive the real `send_message_impl` and inspect the bytes
`build_mime` would transmit. The unit tests pin the predicate; those two pin the
header actually reaching the wire (M-91 — a path tested only on refusal can
still be broken on success).

Found while writing them: the send path cancels a message whose lead has no
live `SequenceEnrollment` (`cancelled_stopped`, "enrollment stopped"), so an
end-to-end follow-up test must create one. The first version of both tests
failed with `IndexError: list index out of range` on an empty channel, which is
a refusal, not a threading failure.

## Not fixed here

- **Backfill.** Follow-ups already sent carry no headers and this does not
  revisit them. Nothing can: the mail is delivered.
- **GAP-OUT-22**, Microsoft 365 reply polling, is unrelated and still open.
