# Recovering dropped leads

## What it does

Gives a strategy's **recoverable** dropped leads another pass, instead of
re-sourcing and paying a provider again for leads already bought.

```bash
curl -s -H "Authorization: Bearer $TOKEN" \
  "$API/strategies/$STRATEGY/leads/recovery"
```

```bash
curl -s -X POST -H "Authorization: Bearer $TOKEN" \
  "$API/strategies/$STRATEGY/leads/recovery?dry_run=false"
```

Also reachable from the connector as `recover_leads` (dry run by default).

## Why

A lead dropped at the email stage was terminal: nothing automatic ever
looked at it again. On the one live strategy that was **451 of 542 leads
(83%)**, and most were dropped for reasons a re-run can genuinely change — a
domain-lookup provider that was failing, a geography rule since corrected, a
contact name the parser mangled (GAP-LV-01, GAP-LV-03, GAP-LV-04).

Re-sourcing instead pays a provider a second time for the same companies,
which is why the register's own note on GAP-LV-01 asks for "re-running the
lookup for the 451 dropped leads **instead of re-sourcing them**".

## Which drops may be retried

The line is whether the drop recorded **our failure** or **someone's
decision**.

| Recoverable (a failure) | Never recovered (a decision) |
|---|---|
| `no_domain` | `suppressed` — the person is on the suppression list |
| `domain_lookup_error` | `excluded` — the account's own exclusion list matched |
| `domain_rejected` | `opted_out_at_data_provider` — objected at the provider (451) |
| `geography_unknown` | `duplicate_email` — another lead holds the address |
| `geography_mismatch` | `below_qualification_score` — the ICP refused it; rescore instead |
| `no_person_name` | `gdpr_deleted` — the row is a tombstone |
| `no_email_found` | |
| `email_provider_rejected` — the provider refused that lead's request (4xx) | |

Leads a dead chain left at `enriched` with no email are recovered too, as
`stranded`: `docs/features/stranded-lead-recovery.md` (GAP-LV-18).

An **unrecognised** drop reason is treated as the second kind. A reason
nobody has classified might be a person's decision, and guessing wrong mails
someone who asked not to be mailed. Asking to recover a terminal reason
explicitly is an **error**, not a silent no-op that reads like success:
`lead_recovery_reason_not_recoverable` (422).

## What recovery does and does not decide

Recovery **re-opens** the question; it does not answer it. A recovered lead
goes back to `enriched` and the chain runs again, so every original limit
applies a second time: Spend Guard, suppression, Guardrails exclusions, the
duplicate check, and the rule that an automatic `verified` needs a named role
(`docs/features/verified-requires-named-role.md`). A lead that should still
be dropped is dropped again, with a reason that now says which failure it
was.

## The trail it leaves

```python
lead.enrichment_json = {
  "recovered_from": "domain_lookup_error",   # the reason it was dropped
  "recovery_count": 1,                        # how many passes it has had
  "recovered_at": "2026-12-28T09:00:00Z",     # when (since 2026-12-28)
  # "dropped_reason" is removed; "domain_lookup" is cleared so the next
  # pass does not report a verdict that already happened
}
```

## Asked again too soon

Since 2026-12-28. A lead that was recovered within the last 30 days and then dropped for
the **same** reason is not offered again. The survey, the dry run, the run itself, the
connector tool and the Doctor all leave it out and count it as `retried_recently`. The live
case: 282 leads were looked up a second time, no email was found, and the Doctor still
called 281 of them recoverable.

- A provider failure (`domain_lookup_error`, `email_provider_rejected`) is not an answer,
  so those are always offered.
- A different reason than last time is a new answer, so it is offered.
- Naming the reason (`reasons=no_email_found`) retries them anyway, for example after
  changing the email finder.
- Leads recovered before `recovered_at` was stored count from their last change.

## Order of operations: batches first, then leads

A lead is moved out of `DROPPED` **only** once its batch is known to be
dispatchable. The other order strands it: a lead flipped to `enriched` whose
batch is then skipped as still-running is committed with no chain behind it,
and `survey`/`recover` only look at `DROPPED`, so nothing can ever see it
again. The same applies to a lead with no batch at all — there is nothing to
re-run for it.

Those leads are reported as `held` and stay `DROPPED`, so the next call
picks them up once the batch is free.

```python
{"recovered": 12, "held": 3, "batches": ["..."], "skipped_running": ["..."],
 "by_reason": {"domain_lookup_error": 12}}
```

## A GDPR-erased lead is never recovered

The erasure replaces `enrichment_json` with `{"gdpr_deleted": True}`, so
there is no `dropped_reason` left to classify. The guard keys on the flag
itself (`is_erased`), not on a reason string that no longer exists, and
`survey` reports those rows separately as `erased`.

## Cost control

Applying a recovery re-enqueues find-emails → verify for every batch, which
is paid provider work. Both the route and the `recover_leads` tool therefore
apply the account's rate limit and daily AI cap before writing. **A dry run
spends nothing and is deliberately not limited.**

## Safety properties, each a test

- **Dry run is the default** on both the route and the connector tool.
- **Owner-scoped**: every query is filtered by the strategy passed in, and
  the routes answer another account's id with 404, not 403 (R-C4).
- **One pass per batch**: a batch whose heartbeat is inside
  `2 × (pipeline_step_timeout_seconds + 60)` and whose stage is still a
  running one is skipped, so two passes never pay the email finder twice for
  the same batch — the same rule `lead_batch_resume` uses.
- The batch is set to `QUALIFYING`, whose next step is `find_emails`:
  recovery starts there, **not** at sourcing, because the leads are already
  bought (`lead_tasks.start_recovery_chain`).
- `recovery_count` increments, so a lead cycling through recovery repeatedly
  is visible rather than invisible.

## Tests

`tests/test_lead_recovery.py` (40 cases) — the recoverable/terminal split
including every member of both sets and four unclassified shapes; survey
counts without writing; dry run writes nothing; the trail; the cleared
domain verdict; repeat recovery; a suppressed lead untouched; `reasons`
narrowing; a terminal reason refused; `limit`; another strategy's leads
untouched; running-batch skip and stale-batch re-dispatch; and all five
route behaviours including the coded 422 and the cross-tenant 404.
`tests/mcp/test_lead_repair_tools.py` covers the connector tool.
