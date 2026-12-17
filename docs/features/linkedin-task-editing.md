# Correcting a LinkedIn task before you send it

GAP-LI-13. Branch `claude/loving-edison-4jtq6p`. Not merged, not deployed.

## The defect

`editTask` was defined in `frontend/src/lib/api/linkedinTasks.ts` and

```
git grep -n "editTask" -- frontend/src
```

matched **that definition and nothing else**. No `.tsx` ever called it. So a
drafted task whose copy was wrong — a typo, a wrong company, a sentence the
grounding filter left awkward — could only be **skipped**, and the backend
route `PUT /linkedin-tasks/{id}` that exists to fix it was unreachable.

GAP-UI-01's shape again: a working route with no control in front of it. This
is the third instance on this branch alone.

Second, smaller defect in the same component: `LinkedInTasksPanel` returned
`null` when the queue was empty, so nothing told the user the queue existed,
that they had cleared it, or where tasks come from.

## The fix

An **Edit** control on each task that has not been opened, a textarea, and
Save / Cancel. Plus an empty state in place of `return null`.

### What the control respects, because the service does

`linkedin_tasks.edit` refuses any task past `approved`
(`"Only a task that has not been opened can be edited."`), so the control is
not offered on an opened, done, skipped or cancelled task — the UI mirrors the
service rather than inventing a rule (R-C1), and the service stays the
enforcement point.

Editing an **approved** task resets it to `pending` and clears
`approved_at` / `approval_expires_at`: *what was approved is no longer what
will be sent.* The UI says so before you save, rather than letting an
approval disappear silently.

**Unchanged text is not a write.** Saving identical text would withdraw an
approval for nothing, so `save()` closes the editor without calling the API.

## What did not change

No new route, no connector tool, no service change, no sealed file. The 24-hour
approval window, the per-day `HARD_CAPS` and the one-at-a-time approval rule
are untouched — and there is still, deliberately, **no bulk approve**: the
sealed `tests/test_linkedin_tasks.py` forbids any `/linkedin-tasks` route path
containing `bulk` or `approve-all`, and that remains true.

No audit event was added inside the create → approve → open → complete flow:
the sealed `tests/test_linkedin_tasks.py` asserts that user's **complete**
audit action list exactly, so an extra event there would turn a sealed test
red. Editing goes through the existing route, which records what it already
recorded.

## Evidence

```
cd frontend && npx vitest run src/tests/linkedinTaskEdit.test.tsx
```
5 passed. **4 were red before the change**; the fifth ("an opened task cannot
be edited") passed vacuously beforehand, because no Edit button existed at
all — worth stating, since a test that passes before and after proves nothing
on its own.

```
cd frontend && npm run type-check   # exit 0
cd frontend && npx vitest run       # 1918 passed
```

## Open

- No connector tool edits a task; the connector has no LinkedIn-task surface
  at all.
- The panel is still embedded in the Network page rather than being a screen
  of its own. An earlier note on this branch said there was "no queue screen":
  that was **wrong** — `LinkedInTasksPanel` already wired approve, open,
  complete and skip. Only editing and the empty state were missing.
- A task's text is not re-checked by `grounding.problems` or
  `_without_unsupported` after a user edit: the user's own words are theirs,
  which is the existing rule in `network_messages.save()`, applied here too.
- `frontend/src/tests/linkedinTaskEdit.test.tsx` is **not sealed**
  (GAP-GATE-06).
