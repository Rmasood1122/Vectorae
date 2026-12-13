# Not every bounce is the lead's fault (GAP-OUT-25)

**Status:** built, offline-verified (R-G6 — no live tenant exercised).

## The problem

GAP-OUT-22 made Microsoft 365 bounces visible: a delivery-status notice
(NDR) is now read back and routed through the same `_route_inbound` path as
every other channel, so a message Graph had accepted with `202` and that was
then refused downstream no longer sits silently marked `sent`.

But visibility was only half the bug. Once `_route_inbound` classifies an
NDR as `"bounce"`, it called `sequence_engine.record_bounce` unconditionally
— and `record_bounce` treats **every** bounce identically: it drops the
lead (`LeadStatus.DROPPED`), stops every enrollment, and feeds
`check_bounce_rate`, which can pause the whole campaign once enough bounces
accumulate. That is the right response to a bad recipient address. It is
the wrong response to the exact case that prompted GAP-OUT-22: Microsoft's
own `550 5.7.708 Service unavailable. Access denied, traffic not accepted
from this IP` is **our sending reputation**, not the recipient's mailbox.
Observed live: 102 such messages, each one a good lead that would have been
dropped and counted toward an auto-pause it did not deserve.

The evidence to tell the two apart was already being parsed and thrown
away. `app/services/smtp_inbox.py`'s DSN reader (shared by the IMAP/SMTP
path and `ms365_inbox.py`, by that module's own docstring) extracts the
notice's RFC 3463 enhanced status code — e.g. `"5.7.708"` — into
`inbound.raw["bounce"]["status"]`. `_route_inbound`'s `"bounce"` branch
never read it.

## RFC 3463, and the one digit that matters

An enhanced status code is `class.subject.detail`:

* **class** (first digit): 2 success, 4 persistent transient failure, 5
  permanent failure.
* **subject** (second digit): what part of the delivery failed. `1` is
  Addressing Status (a bad recipient address — the lead's fault), `2` is
  Mailbox Status (full or disabled — also the lead's), `7` is **Security or
  Policy Status** (our standing with the receiving server, or a policy
  decision on their side — never the recipient's fault).

`is_policy_class_bounce` (`app/services/sequence_engine.py`) checks only
the **subject** digit, not the class: a transient `4.7.x` is exactly as
much a policy code as a permanent `5.7.x`, and the receiving server's
intent (temporary throttle vs. a standing block) does not change whose
fault it is.

## The fix

`app/workers/outreach_tasks.py`'s `"bounce"` branch (email channel only —
the only one that ever carries a parsed DSN) now reads
`inbound.raw["bounce"]["status"]` and branches:

* **Policy-class code** (`is_policy_class_bounce` is `True`) →
  `sequence_engine.record_policy_rejection`: the message is marked
  `MessageStatus.REJECTED_DOWNSTREAM` (not `SENT` — it was not delivered;
  not `BOUNCED` — it was not the lead's fault), a
  `OutcomeEvent.DELIVERY_REJECTED` outcome is recorded for visibility, and
  **nothing else happens** — the lead keeps its status, every enrollment
  keeps running, and `check_bounce_rate` is never called for this message.
* **Everything else** — an address-class code, a mailbox-class code, or
  **no status at all** — falls through to the existing `record_bounce`,
  completely unchanged. Absence of a status is deliberately *not* treated
  as evidence of a policy failure: a DSN with no parseable `Status:` field
  (a malformed or minimal notice) gets the old, safe default.

Because `record_policy_rejection` leaves the message out of both
`MessageStatus.SENT` and `MessageStatus.BOUNCED`, it falls out of
`check_bounce_rate`'s `sent` denominator too — it is excluded from the
bounce-rate calculation entirely, rather than counted as a successful send
or a bounce. No change to `check_bounce_rate` itself was needed.

`MessageStatus.REJECTED_DOWNSTREAM` and `OutcomeEvent.DELIVERY_REJECTED`
are new values on existing VARCHAR-backed enums (`app/db/models.py`,
`_enum`) — data-free additions, the same precedent as `OutcomeEvent.CLICKED`
(Feature A2). No migration. `app/services/analytics_overview.py`'s
`_STATUS_LABELS` map is a plain dict keyed by every `MessageStatus` value
(`message_state()` does `_STATUS_LABELS[status]` with no `.get`), so the new
status needed a label there too, or the first message to reach it would
`KeyError` the overview report.

## What this does not cover

* WhatsApp and LinkedIn bounces (`_route_whatsapp_inbound`,
  `_route_linkedin_inbound`) carry no RFC 3463 code — Meta reports delivery
  failures by webhook status, not a DSN — so neither branch changed.
* The fix depends on the receiving server sending a **structured**
  `message/delivery-status` part with a `Status:` field. A provider that
  only writes the code into free text, or omits it, degrades to the
  existing hard-bounce handling (see "no status at all" above) rather than
  guessing.
* Not re-run against a live Microsoft 365 tenant — the 102-message figure
  in GAP-OUT-22 is historical; this fix has not been confirmed against a
  fresh occurrence (R-S2 blocks an agent from production).
