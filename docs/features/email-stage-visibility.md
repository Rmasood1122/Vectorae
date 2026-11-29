# Why a lead was dropped at the email stage

## What it does

`find_missing_emails_impl` now records **which** failure dropped each lead,
returns a breakdown, and logs at a level that matches how bad the run was.

## Why

GAP-LV-01: 451 of 542 leads (83%) on the one active strategy were dropped
`no_email_found`, and nothing said what had actually happened. Three
different events wrote that one string, and one of them never made a
provider call at all:

| What happened | Used to say | Now says |
|---|---|---|
| no domain was ever found | `no_email_found` | `no_domain` |
| the domain lookup's provider **failed** | `no_email_found` | `domain_lookup_error` |
| a domain was found but was another company | `no_email_found` | `domain_rejected` |
| the lead has no state or country on file | `no_email_found` | `geography_unknown` |
| the domain is in another country | `no_email_found` | `geography_mismatch` |
| a domain, but no person's name to search | `no_email_found` | `no_person_name` |
| a real search that found nothing | `no_email_found` | `no_email_found` |

`no_person_name` was the worst of them: the provider's own guard returns
`None` without a call (`app/integrations/hunter.py` `find_email`:
`if not full_name or not domain: return None`), so that lead was dropped
with no request, no error and nothing to read.

Separately, `domain_lookup.resolve_domains` returns a counts dict with an
`errors` tally in it, and the caller **threw it away**. A provider outage
during the domain lookup and a clean run of negatives were identical from
outside — the same silent-failure shape `#280` fixed for scoring.

## What the stage returns

Existing keys are unchanged (`found`, `already_had`, `dropped`), with two
added:

```python
{"found": 1, "already_had": 0, "dropped": 3,
 "dropped_by_reason": {"no_domain": 1, "no_person_name": 1, "no_email_found": 1},
 "domains": {"looked_up": 4, "found": 1, "rejected": 1, "errors": 1}}
```

`sum(dropped_by_reason.values()) == dropped` is asserted by a test, so the
breakdown cannot silently drift from the total.

## What it logs

The return value goes to Celery's result backend, not to the batch row, so
the log is the only channel an operator actually sees.

| Condition | Level |
|---|---|
| the domain-lookup provider failed for any lead | `ERROR` |
| no lead in the batch got an email at all | `WARNING` |
| anything else, including an empty batch | `INFO` |

An empty batch is deliberately **not** a warning — `#280`'s lesson: nothing
to do must not look like a fault.

## What this change does NOT do

- **No lead's fate changes.** Every lead that was dropped before is still
  dropped, and every lead that got an email still gets one.
- **No provider error is newly swallowed.** A `find_email` outage still
  raises and fails the stage, deliberately: catching it per lead would mark
  every lead in the batch `DROPPED`, and dropped is where leads go to die.
  Failing the stage keeps the batch resumable. A test pins this.
  *Amended by GAP-LV-18:* an open circuit breaker or a 429 now stops the
  stage cleanly with the remaining leads left `ENRICHED`, and a 4xx drops
  only that lead (`docs/features/stranded-lead-recovery.md`). Any other
  failure still raises.
- The F01 waterfall path and the bulk-import path keep their own existing
  reasons; only the domain-lookup counts are added to the waterfall's
  return. Giving those paths the same breakdown is a separate change (R-C1).

## Tests

`tests/test_email_stage_visibility.py` (29 cases): each drop reason on the
lead, including every verdict the domain lookup can produce driven through
the **real** lookup rather than a seeded record (a seeded one proves
nothing — the stage runs `resolve_domains` first and overwrites it); the
returned counts, their original keys, and that the breakdown sums to the
total; the three log levels including the empty-batch case; and that a
`find_email` outage still propagates and leaves the lead `ENRICHED`.
