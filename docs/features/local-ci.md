# Local CI: merging when GitHub Actions cannot run

Gate change, 2026-12-25, on the owner's instruction ("do without it", then
"Update merge script"). Branch `claude/gate-local-ci`.

## Problem

GitHub stopped starting jobs for this account by 2026-12-23 ("recent account
payments have failed or your spending limit needs to be increased"). Every
required check reads `failure` with no runner and no steps (M-36), so
`safe_merge` refuses every PR. The remaining way to merge is the web button,
past red checks, and that is how 11 failing tests reached `master`.

## What it does

`scripts/gate/local_ci.sh` runs the eight jobs in
`scripts/gate/required_checks.txt` on this machine by reading
`.github/workflows/*.yml` and executing the jobs' own steps, as a pull request
event would. There is no second list of checks to drift.

- Each job gets a clean clone of the exact commit, its own virtualenv, and the
  service containers the workflow declares.
- Each job's own Scope step decides whether it applies, as on GitHub.
- A workflow key, action or expression it does not know is an error, never a
  skipped step. `tests/test_local_ci.py` loads the real workflows, so an edit it
  cannot run fails in the suite.
- Settings in the developer's shell do not reach a job.

The result goes to `<git-common-dir>/leadpilot-gate/local-ci/<sha>.json`, next
to the quick-gate stamps.

`scripts/gate/safe_merge.sh <PR> --local-ci` accepts that record for a required
check only when all of these hold:

| Condition | Why |
|---|---|
| GitHub failed the job with `runner_id: 0` and no steps | it never started; a job that ran and failed, in any attempt, is never outvoted |
| the record is for the PR's head commit | code pushed after the run is not covered |
| the record is for the current `master` commit | a moved `master` can break a passing branch |
| the job's local result is `success` | |

Draft, conflict, behind-master and commit-status (Vercel) refusals are
unchanged. Without the flag nothing changes. The squash commit message names
every check that ran locally, so `master` keeps the record.

## How to use it

```bash
scripts/gate/local_ci.sh
scripts/gate/safe_merge.sh <PR> --local-ci --dry-run
scripts/gate/safe_merge.sh <PR> --local-ci
```

Run both in the same clone, with the PR's branch checked out. The machine needs
Python 3.12, Node 22 and network access to the package registries. Jobs in
scope for backend changes also need Docker, Rust and CMake.

## Limits

- The record is a local file. It stops mistakes, not a person who edits it.
  Once Actions works again, stop using the flag.
- Runs as the local user on the local machine, not on a fresh GitHub runner.
- `post-merge-alarm` also runs on Actions, so nothing reports a red `master`
  while Actions is blocked.
- `claude-ai-review` is advisory and is ignored when it never started.
