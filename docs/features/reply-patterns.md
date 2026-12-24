# Reply patterns, learned weekly

Requested by the founder 2026-12-24. Once a week, find which writing patterns get replies
and which do not, then use the first and remove the second in new emails.

## The weekly run

Task `app.workers.reply_pattern_tasks.learn_reply_patterns`, Mondays 05:20 UTC, queue
`learning`. Per account, over its own emails only (R-C4):

1. Read sequence emails sent in the last 180 days and at least 7 days old.
2. Mark which patterns each carries (`app/services/copy_patterns.py`, a fixed list of nine:
   subject is a question, short subject, short email, asks a question, three or more
   questions, opens with I/we/our, stock opening line, mentions a number, carries a link).
   The footer, region notice and mailbox signature are left out.
3. Mark whether a **person** replied. Out-of-office, bots, bounces and opt-outs do not count.
4. Compare reply rates with and without each pattern, first emails and follow-ups in
   separate groups (Cochran-Mantel-Haenszel), corrected for testing several at once
   (Benjamini-Hochberg, 10%).

| Status | Meaning |
|---|---|
| `insufficient` | Under 200 emails or under 10 human replies. Nothing is applied |
| `no_pattern` | Enough data, no clear difference that can be applied |
| `applied` | New emails follow the findings |
| `withdrawn` | Emails written with the guidance got clearly fewer replies than the held-out ones |

A pattern also needs 100 emails on each side before it is judged. The minimums are our
judgment: they stop the worst noise, and at a 2% reply rate only large differences will
pass. The newest run is the one in force, and it lapses after 21 days without a new one.

## Applying it

- Preferred patterns, and avoided ones, are added to the copy prompt
  (`reply_patterns.guidance_for`). A draft that still carries an avoided pattern is
  rewritten once by the spam gate's repair; that alone never holds an email.
- 20% of leads (fixed by lead id) never get the guidance. They show whether it helps.
- Which guidance an email was written with is in `messages.personalization_json`.
- `carries a link` is reported and never applied: the booking link is the owner's setting.
- Emails already written, approved or edited are not changed.

It finds association, not cause. No email text is stored in `reply_pattern_runs`, and no
account's data is used for another.

Switch: `reply_patterns_enabled` in /admin/settings, on by default.

Known limits: a custom list, so a pattern outside it is never found; opens are not used; no
live evaluation. Tests: `tests/test_reply_patterns.py` (not sealed, GAP-GATE-06).
