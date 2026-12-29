# Email on Saturdays (2026-12-29)

**Status:** built on `claude/saturday-sending`. No migration.

Founder instruction, 2026-12-29: "yes turn on Saturday sending". His ramp counts Saturday as a sending day.

- `SEND_WINDOW_EMAIL_SATURDAY=true` opens Saturday for **email**, in the usual hours where the recipient is.
  Sunday stays closed. The code default is false; `render.yaml` turns it on for the API and the worker, which
  must hold the same value.
- **Email only.** Phone calls, WhatsApp and LinkedIn use the same hours, and nobody asked to move them.
- A client's own weekend rule (`docs/features/compliance-rules.md`) still wins, in both directions. An invalid
  rule closes Saturday again. With `SEND_WINDOW_SKIP_WEEKENDS=false` both days were already open and stay so.
- No check at send time is added, removed or relaxed (R-L1): only the days of the window change.

How: the third value of a window is `True` (both days closed), `False` (neither) or `"sunday"`
(`app/services/send_days.py`). A reader that only tests its truth closes both days.

## Limits

- It applies to every account on the deployment. For one client, use a weekend rule in `/admin/compliance-rules`.
- "Smart send time" still picks weekday hours only, and a person's own sending window must include a weekday.
- An email moved by an out-of-office pause goes to Monday, not Saturday.

## Tests

`tests/test_saturday_sending.py`. Not in the sealed list (GAP-GATE-06).
