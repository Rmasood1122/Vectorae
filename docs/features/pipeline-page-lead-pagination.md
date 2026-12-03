# Pipeline page: fetch every lead, not the first page

**Files** `frontend/src/lib/api/leads.ts` (`listLeads`, `listAllLeadsForStrategy`) ·
`frontend/src/app/(app)/pipeline/page.tsx` (`useAllLeads`) · **Tests**
`frontend/src/tests/leadsApi.test.ts`, `frontend/src/tests/pipelineWorkspace.test.tsx`

## The bug

The Pipeline page (`/pipeline`, board and funnel views) built its lead list with:

```ts
const strats = await listStrategies();                 // every strategy, unpaginated
const results = await Promise.all(
  strats.slice(0, 5).map(s => listLeads(s.id).then(r => r.items))
);
```

Two separate truncations, both silent:

- `strats.slice(0, 5)` dropped every strategy past the 5th.
- `listLeads(s.id)` was called with no `limit`/`offset` at all, so each strategy
  contributed only its first page — the backend's default
  (`GET /strategies/{id}/leads`, `limit: int = Query(default=50, ...)`).

Nothing downstream could tell the difference between "this strategy has 50 leads"
and "this strategy has 50 or more leads and we only fetched the first page" — the
page's own lead count (`{leads?.length} leads`) and the `FunnelView`/board columns
built from it were all derived from this truncated set, while the Leads page
(`GET /leads`, `listAllLeads`) and the Campaigns page's per-sequence `sent` counts
both read the real, un-truncated numbers from the same rows. Three screens that
should agree about how many leads exist and how many have been emailed could
therefore show three different counts for the same account, with no error and no
indication that anything was cut off.

`listLeads`'s own client signature made a page-based fix impossible without
changing it first: it took `{status?, page?}`, but the backend route accepts
`limit`/`offset`, not `page` — `page` was silently dropped on the wire by every
caller that passed it (none did; it was dead).

## The fix

- `listLeads(strategyId, { status?, limit?, offset? })` — `page` replaced with the
  params the backend actually reads, matching `listAllLeads`'s existing shape.
- `listAllLeadsForStrategy(strategyId, { status? })` — follows `total`/`offset` in
  200-row pages until every page has been fetched (or the server returns an empty
  page, so a `total` that never lines up with the real count cannot loop forever).
- `useAllLeads()` (Pipeline page) now maps every strategy from `listStrategies()`
  (no `.slice(0, 5)`) through `listAllLeadsForStrategy`, so the page's "N leads"
  figure and every funnel/board count is the same number the Leads and Campaigns
  pages would compute from the identical rows.

## What this does not do

- Does not change `FunnelView`'s counting logic (already correct — see
  `frontend/src/tests/funnelView.test.tsx`); the bug was entirely in what leads it
  was given, not how it counted them.
- Does not change `listAllLeads` (`GET /leads`, used by the Leads page) or any
  backend route — both were already correct and DB-accurate.
- Does not add a strategy picker to the Pipeline page; it still shows every
  strategy's leads combined, just completely instead of a sample of them.
- Other `listLeads` callers (`EnrollLeadsModal`, `LeadRecoveryCard`,
  `OutreachPanel`) still take the default first page by design — they show a
  bounded preview, not a total, and were not the source of the disagreement
  reported.
