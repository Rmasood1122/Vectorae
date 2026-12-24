# Spam and reply rates on Analytics

Requested by the founder 2026-12-24. `GET /analytics/email-quality?days=&strategy_id=`,
built by `app/services/email_quality.py`, shown by `EmailQualityPanel` on the Analytics page.

| Rate | Counted | Over |
|---|---|---|
| Spam rate (our check) | Emails tagged at the first check | Emails checked in the window |
| Spam rate (reported by Gmail) | Google Postmaster Tools' user-reported rate, the worst of the account's domains | Google's own count |
| Automatic reply rate | People for whom an out-of-office or other automatic message came back. Bounces are not replies | People emailed in the window |
| Human reply rate | People who wrote back themselves. "Stop" counts | People emailed in the window |

- A rate with nothing to divide by is `null` and shown as a dash, never 0%.
- **No provider tells a sender which emails went to spam.** The first rate is a prediction
  from the words. The second needs the Postmaster import, which is behind a setting and
  unverified (GAP-RT-08), so most accounts will see a dash.
- Someone emailed yesterday may still answer, so a short window reads low.
- People are counted, not messages, so a rate cannot pass 100%.
- The panel also shows the last weekly pattern run ([reply-patterns.md](reply-patterns.md));
  it and Gmail's rate cover the whole account even when a strategy is chosen.
- Another account's strategy answers 404 (R-C4).

Tests: `tests/test_email_quality.py`, `frontend/src/tests/emailQualityPanel.test.tsx`.
