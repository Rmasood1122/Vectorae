# Safety rules (loaded every session)

Mirrored line-for-line in `/.clauderules`; `scripts/agent/check_agent_config.py` fails if they differ.
Cite a rule by its ID when you refuse or stop.

- R-S1 MUST NOT read, print, write or commit secret values: `.env`, `.env.*` (except `*.example`), `*-secrets.txt`, `*.secrets`, keystores. Refer to variables by NAME only. Enforced: `scripts/gate/scan_secrets.py` (quick gate, `verify-security`).
- R-S2 MUST NOT act on production without the user asking in this session: no connection to production `DATABASE_URL` / `MIGRATION_DATABASE_URL` / `REDIS_URL`, no `alembic upgrade` against them, no Render or Vercel deploy, rollback or env-var change (CLI or MCP), no `scripts/activate_with_keys.py` without `--dry-run`.
- R-S3 MUST NOT run `git push --force`, `git push --force-with-lease`, `git commit --no-verify`, `git push --no-verify`, or rewrite history on a branch you did not create. Enforced: `.claude/hooks/require_gate.py`, `.githooks/pre-push`.
- R-S4 MUST NOT merge by any route except `scripts/gate/safe_merge.sh <PR>`, and only when the user asks (MERGE-B). No `gh pr merge`, web UI, or MCP merge tool. Enforced: `.claude/hooks/guard_merge.py`.
- R-S5 MUST NOT put real customer, lead or user data in code, tests, fixtures, golden cases, logs or docs. Use synthetic names and `example.com` / `leadpilot.dev` addresses (DECISIONS VIC-KEEP).
- R-S6 MUST NOT cause a real send or a paid API call from a test or a local run: tests stay offline (FakeClaude, `no_external_network`); local `EMAIL_PROVIDER` stays `console` or `memory`; never set `AI_MODE=live` in a test.
- R-S7 MUST NOT run a data-mutating script without its dry run first and the user's go-ahead: `scripts/backfill_*.py --apply`, `scripts/linkedin_unipile_offboard.py`, `scripts/fail_stuck_strategies.py`, `scripts/import_business_dataset.py`.
- R-S8 MUST stop and ask when an action is irreversible and the request does not clearly cover it (deleting files outside your diff, dropping a column, closing PRs or issues, revoking keys).
