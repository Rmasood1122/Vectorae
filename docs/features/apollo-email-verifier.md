# Apollo as the email verifier

**Status:** implemented · **Code:** `app/integrations/apollo.py` (`ApolloEmailVerifier`),
`app/services/lead_batch_resume.py` · **Tests:** `tests/test_apollo_verifier.py`,
`tests/test_lead_verify_resume.py::TestResumeUsesTodaysVerifier`

## Why

Hunter was the **only** registered email verifier (`_EMAIL_VERIFIERS` had one
entry). On 2026-11-22 its quota ran out and every call returned **HTTP 429**:

```
{"event":"external_call","provider":"hunter","endpoint":"/email-verifier",
 "status":429,"latency_ms":187,"attempt":1}        (then attempts 2 and 3, all 429)
{"event":"circuit_opened","provider":"hunter","cooldown_seconds":300}
CircuitOpenError('[hunter] circuit open — retry in ~186s')
```

Verification is the gate to `VERIFIED`, and `ENROLLABLE_STATUSES` is exactly
`{VERIFIED}`, so **one provider's billing stopped the entire product**. There
was no second verifier to fall back to and no way to configure one.

## What this adds

`ApolloEmailVerifier`, registered under the key `apollo`, so
`EMAIL_VERIFIER_PROVIDER=apollo` is now a valid configuration.

It verifies through Apollo's `people/match`, reading the person's
`email_status`.

## The status mapping is the whole feature

| Apollo `email_status` | Project status | Lead becomes | Mailable |
|---|---|---|---|
| `verified` | DELIVERABLE | `verified` | **yes** |
| `guessed` | RISKY | `flagged` | no |
| `bounced`, `invalid` | UNDELIVERABLE | `dropped` | no |
| `unavailable`, `pending_manual_fulfillment` | UNKNOWN | `flagged` | no |
| missing, null, empty, or any value Apollo adds later | UNKNOWN | `flagged` | no |

**A `guessed` address is deliberately not mailable.** It is a pattern, not a
confirmed mailbox, and guessed addresses are exactly what drives the bounce
rate — bounces above ~3% pause the whole campaign (`paused_bounce_rate`).
Loosening this row to move more leads would trade a visible "0 verified" for
an invisible sender-reputation problem. Do not do it without a founder
decision that says so in writing.

Everything unrecognised **fails closed** to UNKNOWN → `flagged`, never to
DELIVERABLE. That includes the empty response Apollo returns for a person it
does not hold.

## What it is NOT

Apollo does not probe the mailbox. `email_status` is Apollo's own record of
an address; Hunter's verifier makes a live SMTP check. **Apollo's "verified"
is weaker evidence than Hunter's "valid."** This is a fallback for when
Hunter is unavailable, not an equivalent. Watch the bounce rate after
switching, and prefer Hunter when it has credit.

## The second half: a batch pinned to a dead provider

`_get_verifier` reads `batch.verifier_provider or settings.email_verifier_provider`
(`app/workers/lead_tasks.py:72`), and `LeadBatch.verifier_provider` is written
at batch creation. So **changing the setting alone changes nothing** for
batches that already exist — they stay pinned to the provider that was
configured when they were made, for ever.

With Hunter dead, that pin made every existing batch permanently
unverifiable, recoverable only by writing to the database.

`lead_batch_resume.resume_strategy` now re-points a batch it resumes to the
currently configured verifier. A resume is an operator saying "run this now",
so it runs under today's configuration. A batch that is **still running** is
left completely alone, verifier included — changing it under a live run would
split one batch across two providers.

## Cost

`people/match` is a paid Apollo enrichment call: **one credit per lead
verified**, the same call `enrich` makes. Hunter's verifier was also one
credit per lead, so the per-lead cost is unchanged; only the provider moves.

## Switching

`EMAIL_VERIFIER_PROVIDER=apollo` on **both** `leadpilot-api` and
`leadpilot-worker` — the worker is what runs verification, and a variable set
on the api and forgotten on the worker is the documented failure mode here
(`render.yaml`, the comment above the worker's env block). Then resume the
strategy's verification so existing batches are re-pointed.

To go back to Hunter once it has credit, set the variable back and resume
again.
