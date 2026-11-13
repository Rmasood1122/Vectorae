# Bug report — Vectorae

Fill every field; write `UNKNOWN` rather than guessing. Never paste secrets, tokens, real lead or
customer data (R-S1, R-S5): replace emails with `name@example.com` and ids with placeholders that keep
their shape. Hand the filled report to Claude Code; the first deliverable is a failing test, not a fix.

## 1. Summary
- **One line** (what is wrong, for whom): *e.g. "Daily send approval resets at local midnight instead of UTC for accounts in UTC+5"*
- **Severity**:
  - **S1** data loss, cross-tenant exposure, a send that bypassed suppression/consent, or the API down
  - **S2** core flow broken (strategy, lead sourcing, sending, booking, billing) with no workaround
  - **S3** broken with a workaround, or a wrong number shown to users
  - **S4** cosmetic
- **Linked**: issue #, gap `GAP-*`, finding `F-*`, incident, PR

## 2. Reproduction
Steps (numbered, from a clean state; say which account role: user, admin, workspace member, API key, connector):
1.
2.
3.

Minimal request (if API), with placeholders:
```bash
curl -s -X POST http://localhost:8000/<path> -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{ ... }'
```

## 3. Expected vs actual
| Expected | Actual |
|---|---|
| *what the spec, docs/features/*.md, or help-center article says should happen (cite it)* | *what happens; paste the exact response body and status* |

## 4. Environment
- Where: production (`api.calendarharvest.com`) · local · CI · Android app version
- Commit / deploy: *SHA from the Render deploy or `git rev-parse --short HEAD`*
- Settings that matter (names and values that are not secrets): `AI_MODE`, `EMAIL_PROVIDER`, plan tier, feature flags
- Browser / device (frontend bugs):

## 5. Evidence
- `request_id` from the response body or `X-Request-ID` header (ERRORS.md §6):
- Log lines (structlog event name, timestamp, request_id; redact PII):
- `/health` output at the time (if worker/queue related):
- Screenshot or screen recording (frontend):

## 6. Suspected area (optional; the agent verifies before trusting it)
- Files / functions: *path:line*
- Recent related change: *PR or commit*
- Matches a known pattern? `MEMORY.md` M-60 to M-64, ERRORS.md ERR-D1 to ERR-D5:

## 7. First failing commit (fill in if the bug is a regression)
```bash
git bisect start <bad-sha> <good-sha>
git bisect run python3 -m pytest tests/test_<area>.py::test_<repro> -q
git bisect reset
```
Result: *first bad commit SHA and subject, or "not a regression"*

## 8. Acceptance test to write (red first)
- File and name: `tests/test_<area>.py::test_<subject>_<condition>_<expected>`
- Arrange (fixtures: `db_session`, `test_user`, `auth_headers`, `fake_claude`, `mailbox`, ...):
- Act:
- Assert (the observable behavior from §3 "Expected"):
- Also assert, if relevant: other tenant gets 404 (R-C4); no send to a suppressed recipient (R-L1).
- Must fail on current `master` for the reason in §3 (keep that output: evidence item 5).

## 9. Done when
1. The test in §8 fails before and passes after, both runs recorded.
2. `.claude/commands/test-diff.sh` and `scripts/gate/quick_gate.sh` pass.
3. Root cause stated in one sentence in the PR; if it is a recurring pattern, add a `MEMORY.md` entry.
4. S1/S2: `reviewer` and, for security-relevant bugs, `security-reviewer` verdict READY.
