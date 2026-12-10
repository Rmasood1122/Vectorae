# Sending from a Microsoft 365 mailbox (Microsoft Graph)

**Adapter** `app/integrations/microsoft365.py` (`Microsoft365Channel.send`, `can_send`,
`sends_today`, `SENDER_REF_PREFIX`, `MAIL_SEND_SCOPE`) · **Send path**
`app/workers/outreach_tasks.py` (`_account_for_strategy`, `_get_channel`) · **HTTP layer**
`app/integrations/plumbing.py` (`call`, now `content` / `content_type`) · **Settings**
`MICROSOFT365_DAILY_CAP` · **Tests** `tests/test_microsoft365_send.py` ·
**Rules** R-L1, R-L2, R-C1, R-C9, R-G2, R-G4 · **Supersedes** the "not yet a send channel"
half of `docs/features/microsoft365-connect.md`

## What this adds

A connected Microsoft 365 work/school mailbox can now send outreach email. Before this,
`Microsoft365Channel.send()` raised `ChannelNotReady` and `_account_for_strategy` did not
look at `Microsoft365Account` at all, so a user who connected Microsoft and removed their
other mailboxes got `NoSenderAccount` — or, with Gmail still connected, silently kept
sending from Gmail.

Three things had to be true at once, and each is pinned by a test.

## 1. MIME, not Graph's JSON message object

Graph's `message` resource takes `internetMessageHeaders`, but **it refuses any header
whose name does not start with `x-`** — the .NET SDK raises *"The internet message header
name 'List-Unsubscribe' should start with 'x-' or 'X-'"*. R-L2 requires a working
`List-Unsubscribe` **and** `List-Unsubscribe-Post` (RFC 8058 one-click) on every commercial
email, so the JSON object cannot carry a compliant message at all. The documented
workarounds are worse: `singleValueExtendedProperties` can set `List-Unsubscribe` but not
`List-Unsubscribe-Post`, which is the half that makes one-click work.

So `send()` posts the message in MIME form: `POST /me/sendMail` with
`Content-Type: text/plain` and a body that is the base64 of the full RFC 5322 message.
The bytes come from `gmail.build_mime` — the **same** function the Gmail channel uses — so:

- one compliance footer and one `OUTBOUND_POLICY` describe both channels (M-70's SmtpChannel
  bug, where `List-Unsubscribe` went out RFC 2047-encoded, cannot recur here);
- the F03 one-click preflight, which inspects `build_mime` without a mailbox or a network
  call, already describes this channel too.

`build_mime` is imported **inside** `send()`, not at module level, so a test that
monkeypatches `gmail.build_mime` is testing this channel as well.

Two details that bite: the encoding is **standard** base64, not Gmail's urlsafe alphabet
(Graph answers *"Invalid base64 string for MIME content"* for `-` and `_`), and the body
goes on the wire verbatim with no JSON wrapper.

## 2. Graph returns nothing, so we mint the Message-ID

`sendMail` answers **202 Accepted with an empty body**: no message id, no conversation id,
and no sent message to read one back from. Gmail's channel reads its own `Message-ID` back
after sending; here there is nothing to read.

So `send()` writes a `Message-ID` into the MIME itself (`email.utils.make_msgid`, domained
on the sending address) and returns it as both `rfc_message_id` and `provider_message_id`.
Without it a follow-up could never set `In-Reply-To`, and no mail client would thread the
conversation.

`status()` therefore still raises `ChannelNotReady`, and permanently: there is no id to look
a delivery state up by. That is a property of the API, not an unfinished piece.

### The resend trap this opened in the shared HTTP layer

`plumbing.call()` parsed every non-204 response body as JSON. Graph's 202-with-no-body would
have raised `JSONDecodeError` **on a send that had already succeeded** — and the send path
treats an exception as a failure, so the prospect would have been mailed a second time.
`call()` now returns `{}` for any 2xx with an empty body. This is a change to the HTTP layer
every adapter shares; it is covered by `TestEmptyBody` against a real `httpx.MockTransport`.

A timeout or 5xx after the request left is still `OutcomeUnknown` → `permanent_failure=True`,
never resent, with an error that tells the operator to check the mailbox's Sent folder.

## 3. Where it sits in the sender chain

Order is now **custom SMTP → Microsoft 365 → Gmail**.

- **SMTP stays first**, unchanged (M-70, founder decision 2026-11-24). A pool that exists
  but cannot send now still DEFERS the message and never falls through — adding a third
  provider did not touch that branch, and `test_custom_smtp_still_comes_first` passed before
  this change as well as after.
- **Microsoft before Gmail**, because a user who connects a work mailbox connects it in
  order to send from it. This is a product judgment, stated rather than asked: it is one
  line to reverse and no data migrates either way.
- Microsoft is **skipped, not failed**, in three cases — no `Mail.Send` consent on record,
  at its daily cap, or outside the client workspace's sending-domain pool. In each case
  Gmail carries the message if it is connected, and each is logged with the reason.

`Message.sender_ref` is `ms365:<account id>`, which is what makes a per-mailbox count
possible at all.

## The daily cap, and why not Gmail's

`MICROSOFT365_DAILY_CAP` (default 100) is enforced by `microsoft365.sends_today`, which
counts by `sender_ref` **and `sent_at`** — the SMTP pattern, deliberately not Gmail's
`sequence_engine.allowance_left`:

- `allowance_left` and `mailbox_health.gate` key on a **bare** `<account id>`, so they read
  zero sends for ever for any mailbox tagged with a prefix (M-70's second bug, still true
  for SMTP today);
- counting by `created_at` reads zero for ever, because a step-1 row is created at
  **enrolment**, not at send (M-70's third bug).

Exchange Online's own published limits are far higher than 100. The conservative figure
protects the mailbox and its sending domain, not the service — this is cold outbound from a
work mailbox, and both Microsoft and Google tell you not to do high-volume external sending
from one. Raising it is an operator decision with a reputation cost attached.

## Re-consent is required, and it cannot be skipped

A mailbox connected **before** `Mail.Send` was requested does not gain it when the scope
list changes: Microsoft's consent is what the user granted at the time, and Entra ID says as
much when the permission is edited ("users will have to consent even if they've already done
so previously"). The row's `scopes` string is our only record of that grant, so `can_send()`
reads it and the send path skips the mailbox rather than letting Graph answer 403 on every
single email.

**The owner must disconnect and reconnect the mailbox after this ships.** Until they do,
nothing changes for them.

## What this deliberately does NOT do

- **No reply or bounce detection.** `fetch_replies()` still raises `ChannelNotReady`.
  `poll_replies` iterates `GmailAccount` and `smtp_inbox.pollable` only, so nothing calls
  it and nothing crashes — but a reply, a bounce and an unsubscribe-by-reply to this mailbox
  are **invisible**, exactly as they were for custom SMTP before GAP-OUT-19. That means the
  bounce-rate pause cannot fire on this mailbox's bounces, and a "stop emailing me" reply
  does not end the sequence by itself. Tracked as **GAP-OUT-22**; the Graph implementation
  is its own change, modelled on `app/services/smtp_inbox.py` (read-only, header-first
  triage).
- **Follow-ups do not thread (GAP-OUT-23, pre-existing and live).** Step 2+ goes out with
  no `In-Reply-To` and no `References`, so the prospect sees repeated cold emails rather than
  one conversation. Not caused here: `_thread_ref_for_followup` gates on
  `Message.thread_ref.isnot(None)`, which is a *Gmail* threadId, and `SmtpChannel.send`
  returns none either — so this is already true for every custom SMTP mailbox, the
  first-choice sender. Microsoft inherits it. The `Message-ID` minted above IS stored on the
  row, so the data the fix needs is already there and only the predicate is wrong. Reported,
  not fixed here (R-C1): widening it changes live send behaviour for ~30 SMTP mailboxes at
  once and needs its own tests.
- **No warm-up ramp.** Gmail has one (`daily_allowance`); this is a flat cap. A brand-new
  mailbox sending 100 cold emails on day one is a deliverability risk the operator carries
  until a ramp is added.
- **No `Mail.Send.Shared`.** Sending as or on behalf of another mailbox is not supported and
  the scope is not requested, even where a tenant has granted it.
- **No change to any compliance check.** Every guard, the footer, the unsubscribe token and
  the review queue run exactly as before: this adds a transport, not a send path (R-L1).

## Executed evidence

```
python3 -m pytest tests/test_microsoft365_send.py -q                    # 26 passed
python3 -m pytest tests/test_microsoft365_oauth.py \
    tests/test_microsoft365_connect_contract.py -q                      # 18 passed
```

Two pre-existing tests asserted the connect-only requirement this change supersedes and were
rewritten to assert the new one, not removed (R-G2, M-62):
`test_mail_send_scope_not_requested_yet` → `test_mail_send_scope_is_requested`, and
`test_send_raises_channel_not_ready` → `test_status_raises_channel_not_ready`.

**Not verified against a live tenant.** Every HTTP call in the suite is a fake (R-G6), so
Graph's real behaviour on a 403 without consent, on a throttled 429, and on the MIME body
itself is unproven until the mailbox is reconnected and one message is sent for real.

Sources read 2026-12-10: [user: sendMail](https://learn.microsoft.com/en-us/graph/api/user-sendmail?view=graph-rest-1.0),
[Send mail with MIME content](https://learn.microsoft.com/en-us/graph/outlook-send-mime-message),
[message resource type](https://learn.microsoft.com/en-us/graph/api/resources/message?view=graph-rest-1.0),
[msgraph-sdk-dotnet#2105 (List-Unsubscribe rejected)](https://github.com/microsoftgraph/msgraph-sdk-dotnet/issues/2105).
