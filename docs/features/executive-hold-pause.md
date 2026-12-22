# Pausing the executive hold for one account

Requested by the founder on 2026-12-22: switch the hold off for two days and have
it come back by itself.

## Why not the existing switch

`send_review_vip_titles` in `/admin/settings` covers every account on the
deployment and has no end date. This is per account and always ends.

## What it does

- `users.vip_review_paused_until` (migration `0144_vip_review_pause`). NULL or a
  past time means the hold is on.
- `send_review.evaluate` skips the executive reason while the time is in the
  future. The end is compared on each read, so no job has to run for the hold to
  return. If the time cannot be read, the hold stays on.
- `POST /send-reviews/vip-pause` with `days` 0 to 7; 0 switches it back on now.
  Anyone who may approve a review may use it, and each use is written to the
  security activity log under the member who did it.
- `GET /send-reviews` returns `vip_hold_paused_until`; the Review tab shows it.

## What it does not do

- Emails already in the queue stay there until someone decides them.
- A prior objection, a stalled deal and a tone or spam flag still hold.
- No compliance or copy check in the send path is touched (R-L1).

## Tests

`tests/test_vip_hold_pause.py`, `frontend/src/tests/vipHoldPause.test.tsx`.
The Python file is not in the sealed list (GAP-GATE-06).
