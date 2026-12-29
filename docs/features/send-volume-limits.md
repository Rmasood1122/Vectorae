# Send-volume limits raised (2026-12-15)

> **2026-12-29: everything below about custom SMTP mailboxes is history.** The flat 20, then 50, a day is
> replaced by a ramp of 10, 15 and 20 a day over the first 20 sending days, with no email on Sundays:
> `docs/features/sending-ramp.md`. `WARMUP_DAILY_CAP` and `warmup_limit` no longer exist.
> The Microsoft 365 limit is unchanged.

**Status:** built 2026-12-15 on `claude/exciting-davinci-sdtl68`. Not merged,
not deployed. Both changes are **founder instructions**, recorded here with
what they cost.

## What changed

| Limit | Was | Now | Where |
|---|---|---|---|
| Microsoft 365 per mailbox per day | 100 | **3000** | `app/config.py` (`microsoft365_daily_cap`) |
| Custom SMTP warmup, per mailbox per day | 5 / 10 / 15 / 20 over four weeks | **flat 20** for days 1–28 | `app/services/custom_smtp_service.py` (`WARMUP_DAILY_CAP`) |

Both remain bounded by the mailbox's own `daily_limit`: `warmup_limit` returns
`min(WARMUP_DAILY_CAP, account.daily_limit)`, so a mailbox the owner set to 25
can still only do 20 during warmup, and one set to 5 still only does 5.

The warmup change was ambiguous as asked ("increase the limit of 10 to 20 per
mailbox for warmup") because the old ladder contained both a 10 and a 20. The
founder chose **flat 20 for every day of warmup** over raising only the
days-8–14 step. That choice is why it is no longer a ramp at all.

## Why it mattered now

Measured through the connector on 2026-12-15: both mailboxes on this account
were created 2026-12-13, so they were on **day 3 of the old ladder and capped
at 5 sends a day** — and `akash@toplines.online` had already sent exactly 5.
The mailbox was not slow, it was full. The flat 20 lifts it to 20 immediately.

## What these numbers do not do

Stated plainly because neither limit is a safety mechanism:

- **Microsoft 365 has no warmup ramp.** `app/integrations/microsoft365.py`
  consults nothing about account age — asserted by
  `test_microsoft_has_no_warmup_ramp`, which fails if that stops being true.
  So a mailbox reconnected today may send 3000 cold emails tomorrow from a
  domain with no sending history. 3000 is inside Exchange Online's own
  published 10,000-recipients-a-day service limit, so Microsoft will accept
  them; whether receivers will is a different question, and this number does
  not answer it.
- **The warmup cap is now flat, so "warmup" is a misnomer** for days 1–28. The
  gradual ramp was the thing that built sending reputation; a new domain
  jumping straight to 20/day is the pattern spam filtering is designed to
  catch. The constant keeps the name because the 28-day boundary and the
  `daily_limit` interaction are unchanged.
- **Neither is a spend control.** Model and provider spend are capped
  separately (`spend_guard`, `max_ai_spend_usd_per_day`); raising send volume
  raises lead and enrichment spend against those caps, not against these.
- **Volume is not the current bottleneck for this account.** 354 messages were
  held in the send review queue because `send_review_vip_titles` defaults ON
  while this ICP *is* owners and founders (see `STATUS.md`, branch
  `claude/gracious-hypatia-jkifz6`). Lifting a per-mailbox cap does not
  release a message a human has not approved.

Deliverability consequences are the founder's call and were taken as made. No
bounce-rate threshold changed: `bounce_rate_pause_threshold` is still 0.03 and
`check_bounce_rate` still pauses a campaign above it, which is the backstop if
these volumes damage the domain.

## Tests

- `tests/test_microsoft365_sender_chain.py` — the 3000 default pinned, plus
  the no-warmup-ramp premise behind it. 12 passed.
- `tests/test_custom_smtp_accounts.py` — the ladder's five per-step
  assertions replaced by the flat cap, the 28/29-day boundary, and
  `daily_limit` still binding. The old expectations are **inverted with the
  changed requirement named** (R-G2, M-62), not loosened.
- `tests/test_sender_account_priority.py` —
  `test_a_mailbox_that_sent_five_today_is_skipped` is renamed
  `test_a_mailbox_at_its_effective_cap_is_skipped` and now sets the cap
  explicitly rather than leaning on the old week-1 5. The behaviour under test
  is unchanged. 55 passed across both files.

## Open

- `MICROSOFT365_DAILY_CAP` is now in `.env.example` but **not** in
  `render.yaml`, so production takes the 3000 default rather than an explicit
  value; set it there if it should be tunable per deployment without a code
  change.
- No warmup ramp was added for Microsoft 365. If these volumes are meant for a
  freshly reconnected mailbox, that ramp is the missing piece, and it is a
  product decision (R-C1) rather than something to invent here.
- Not verified against a live tenant: no mailbox has yet sent anything near
  either figure.

## 2026-12-21: 50 per mailbox from day one (branch `claude/smtp-limit-50`)

Founder instruction. The flat warm-up cap is now 50 (`WARMUP_DAILY_CAP`,
`app/services/custom_smtp_service.py`), replacing 20 from 2026-12-15. The
account's `daily_limit` is bounded at **50** by the API (`SmtpAccountIn` and
the patch model, `le=50`; was 500) and by the form (`max 50`). A mailbox sends
at most `min(50, daily_limit)` per day.

This is a deliverability decision: cold volume on a new mailbox at 50 a day
can damage its reputation. Stop at the first bounce spike; the bounce-rate
pause is unchanged.

Tests: `tests/test_custom_smtp_accounts.py` (`test_the_flat_cap_is_fifty`,
`TestDailyLimitBound`), `frontend/src/tests/` SMTP card tests. The Gmail
warm-up ramp (sealed `tests/test_compliance.py`) is untouched.
