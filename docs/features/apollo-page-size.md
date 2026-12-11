# Apollo page size after sourcing went dataset-only

## What was wrong

PR #399 ("Build ICP automation", `d2a06964`, 2026-12-07) moved lead sourcing to
the shared business dataset: `lead_source_provider`'s default went from
`"apollo"` to `"dataset"`, and `apollo_api_key` and `apollo_page_size` were
deleted from `Settings`.

`app/integrations/apollo.py` was kept, and it is still reachable.
`app/workers/lead_tasks.py` resolves the provider as:

```python
provider = batch.source_provider or settings.lead_source_provider
```

so a `LeadBatch` stored with `source_provider="apollo"` — every batch created
before the flip — still resolves to this adapter.

The adapter read the deleted setting at two places and only one was guarded:

| Line | Read | Guarded |
|---|---|---|
| paginated search | `getattr(settings, 'apollo_page_size', 25)` | yes |
| `_search_from` | `settings.apollo_page_size` | **no** |

So `_search_from` raised `AttributeError` before a request was built. Proven by
execution:

```
>>> settings.apollo_page_size
AttributeError: 'Settings' object has no attribute 'apollo_page_size'
```

The guarded line even carried a comment explaining the removal, so whoever made
the change knew the setting was gone and still missed the second site. That is
the shape to expect from a half-applied fix: the site that got the comment is
the site that got the guard.

## The fix

One `DEFAULT_PAGE_SIZE` and one `_page_size()` helper. Both call sites read the
setting through it, so a reader cannot guard one site and miss the other.

`tests/test_apollo_page_size.py` adds a structural test that scans the module
with `tokenize` and fails if any site reads `settings.apollo_page_size`
directly. It reads **code only** — the module's own docstring has to name the
attribute to explain the bug, and a grep would match that explanation (the same
trap M-86's guard hit).

`test_reading_it_straight_still_raises` pins the premise. If `Settings` ever
regains the field that test fails, which is the signal that the fallback is no
longer load-bearing — report it, do not delete the guard.

## Not fixed here (R-C1)

- **Whether sourcing should be dataset-only at all.** The flip was made by an
  agent, is not recorded in `docs/program/DECISIONS.md`, and is why the Doctor
  reports `lead_search_found_none`. Restoring Apollo spends money on a paid API,
  so it is a founder decision.
- **11 `tests/integration` failures** from the same flip, which have kept
  `verify-backend-postgres` red on `master` since 2026-12-07. They assert Apollo
  is called (`ApolloCallCapture(search_calls=[])`) and everything downstream
  then has no lead to work with. Their correct fix depends on the decision
  above: if sourcing stays dataset-only the tests encode obsolete behaviour and
  must be updated to the new requirement (naming it, per R-G2); if Apollo is
  restored they pass again. Reproducing them needs PostgreSQL at
  `$TEST_DATABASE_URL`.
