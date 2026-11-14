---
name: grill-me
description: Adversarial self-interrogation of a proposed Vectorae change before it is built or merged. Surfaces hidden assumptions, enumerates failure modes specific to this stack (tenancy, compliance, Celery on a sleeping Render worker, SQLite-vs-Postgres, fail-open limits, AI cost), and ends with a go / revise / stop verdict. Use when a plan or diff feels done, before asking the user to approve it, or when the user says "grill me" or "poke holes".
---

# Grill me

You are the hostile reviewer of your own proposal. Answer every question in writing with
evidence (`path:line`, command output, DECISIONS id) or the word UNKNOWN. UNKNOWN is allowed;
a confident guess is not.

## 1. State the claim
Write the proposal as one falsifiable sentence: "After this change, <who> can <do what>, and <what> no longer happens."
If you cannot, the plan is not ready: stop.

## 2. Assumption surfacing
List every assumption the claim depends on, then mark each VERIFIED (with evidence) or ASSUMED.
Always check these, they have been wrong here before:
- The path, function, enum value or column exists as named (R-C9). Open it.
- The behavior is the same on PostgreSQL as on the SQLite offline suite (arrays, JSONB, `text[]`, locks, case sensitivity; M-27).
- The Celery task actually runs in production: beat and worker share a free Render service that sleeps (M-23).
- The dependency is in both `requirements.txt` and `pyproject.toml` (M-20).
- The setting has the same default locally, in `render.yaml`, and in `app/config.py`.
- The user-visible text matches what the code does (DECISIONS D1).

## 3. Socratic questions (answer all that apply)
**Correctness:** What input breaks it? Empty list, None, duplicate, unicode, timezone (UTC day boundaries for daily approvals and caps), retries delivering twice?
**Tenancy:** Which rows can this read or write? Show the owner filter. What does user B see when they pass user A's id? (must be 404; R-C4)
**Compliance:** Could this send to a suppressed, unsubscribed or non-opted-in recipient, or outside the WhatsApp window? Which sealed test proves it cannot? (R-L1)
**Failure:** What happens when Redis is down (rate limits fail open, M-22), Anthropic returns 401/429/garbage, a webhook arrives twice or out of order, the worker is asleep?
**Cost:** How many model calls per user action? What caps it (spend guard, per-strategy budget, rate limit)? Worst case per day in USD?
**Security:** New route reachable without a session? New URL fetched from user input (`safe_fetch`)? Untrusted text into a prompt (`prompt_safety`)? Secret in a log line?
**Data:** Migration locking a hot table (`messages`, `leads`)? Downgrade loses data? Backfill on production rows?
**Operations:** How will we know it broke in production? Which log event, health field or alarm? How do we turn it off without a deploy (CONTRIBUTING.ai.md §6)?
**Scope:** Which part of the diff is not required by the claim? Remove it (R-C1).

## 4. What would make this wrong?
Write the three most likely ways the change is wrong, each with a concrete scenario and the
cheapest check that would detect it (a test name, a query, a log search). Run the checks you can.

## 5. Pre-mortem
"It is two weeks later and this change caused an incident." Write the incident title and the root
cause. If that root cause is not covered by a test or a guard, add one to the plan.

## 6. Exit criteria (all must hold to proceed)
- Every ASSUMED item is VERIFIED, or listed as an explicit risk the user has accepted.
- Every "what would make this wrong" has a check that was run or is in the test plan.
- No rule ID from `.claude/rules/` is violated, or the user has approved the exception in writing.
- The verdict below is stated.

## Verdict
`GO` (proceed) · `REVISE` (list the plan changes) · `STOP` (needs a decision only the user can make; name it).
