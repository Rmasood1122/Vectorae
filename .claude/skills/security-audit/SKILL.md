---
name: security-audit
description: Security audit of a Vectorae diff or area against OWASP Top 10:2025 mapped to this FastAPI/Celery/Next.js stack, covering authn/authz, tenant isolation (IDOR), webhook signatures, capability tokens, SSRF, prompt injection, secrets and dependency CVEs, with severity rules and a report template. Use when a change touches auth, a public or signed route, OAuth/MCP, file upload, outbound fetches, model prompts, or dependencies, and before any release.
---

# Security audit (Vectorae)

Read-only (R-S1, R-S2). Proof beats suspicion: every finding gets an offline test or a local
reproduction; otherwise it goes in the UNVERIFIED list.

## 0. Scope
```bash
git diff --name-only origin/master...HEAD            # diff scope
python3 scripts/agent/api_inventory.py --check        # route table current?
rg -n "public|signed|token|oauth" docs/api/ROUTES.generated.md | wc -l
```
List the trust boundaries the scope crosses (`ARCHITECTURE.md` §8).

## 1. OWASP Top 10:2025 → where to look here
| Category | Vectorae checks |
|---|---|
| A01 Broken Access Control (incl. SSRF) | Every new route depends on `get_current_user` / `require_admin`, or is in the public list with a reason. Owner filter on every tenant query; foreign id → 404 (R-C4). `db.get(Model, id)` on tenant data. Workspace actor vs owner (`request.state.actor`). API keys refused on admin (`app/api/deps.py:25`). Outbound URLs only via `app/services/safe_fetch.py` (R-L7). |
| A02 Security Misconfiguration | `/docs`, `/openapi.json` public in all envs (`app/main.py:189-191`); `DEBUG_ROUTE_ENVS` allowlist (`app/api/debug.py`); CORS origins from env; `app/core/production_guard.py` refuses unsafe `SECRET_KEY`/`ENCRYPTION_KEY`/`CORS_ORIGINS`. |
| A03 Software Supply Chain Failures | Pins identical in `requirements.txt` / `pyproject.toml`; lockfiles; Actions pinned to SHA; `verify-security` job reports (does not block) dependency audits. |
| A04 Cryptographic Failures | Fernet token storage (`app/integrations/token_store.py`, `app/core/crypto.py`), key rotation via `ENCRYPTION_KEY_PREVIOUS`; JWT HS256 with `SECRET_KEY`; audit log signing (`AUDIT_SIGNING_KEY`). No new homemade crypto. |
| A05 Injection | Raw SQL (`text(`) with f-strings; LLM prompt injection: untrusted text through `prompt_safety` / `app/mcp/untrusted.py` (R-L5); header injection in email (`app/services/email_sender.py`); Jinja autoescape in `app/templates/`. |
| A06 Insecure Design | Capability tokens: unguessable, single-object, expiring where possible (unsubscribe, opt-in, share, SSE ticket 60 s single-use). Rate limits on cost-bearing actions. |
| A07 Authentication Failures | Login/refresh/reset rate limits (`RATE_LIMIT_AUTH`); suspension at `get_current_user`; email verification; OAuth PKCE/redirect URI exact match (`app/services/oauth_server.py`); MCP step-up (`app/mcp/stepup.py`). |
| A08 Software or Data Integrity Failures | Webhook signature over raw body with `hmac.compare_digest`; missing secret ⇒ 503 closed; replay: timestamp tolerance, insert-first idempotency (`processed_webhooks`). |
| A09 Logging & Alerting Failures | `security_audit_events` for admin and MCP writes; no secrets/PII in logs; `post-merge-alarm`; health degraded states visible. |
| A10 Mishandling of Exceptional Conditions | Fail-open paths (rate limiter on Redis error, ERR-D5); provider text leaking through errors (use `public_detail`); 500s carry only `request_id`. |

## 2. Mechanical sweeps (run, paste counts)
```bash
python3 scripts/gate/scan_secrets.py --help >/dev/null && scripts/gate/quick_gate.sh --steps secrets
rg -n "text\(f\"|text\(f'|execute\(f\"" app                     # SQL built with f-strings
rg -n "db\.get\(" app/api app/services        # ownership review list (288 on 2026-11-13; review the new ones)
rg -n "httpx\.(get|post)\(|requests\." app | rg -v safe_fetch      # outbound calls outside safe_fetch
rg -n "compare_digest|== *signature|== *expected" app/api          # signature comparisons
rg -n "logger\.(info|warning|error)\(.*(token|password|secret|api_key)" app
pip install pip-audit && pip-audit -r requirements.txt             # tool only, not a project dependency
cd frontend && npm audit --omit=dev
```
For each new or changed route, write an offline test: unauthenticated → 401, other tenant → 404,
API key on admin route → 403.

## 3. Severity
| Severity | Definition (Vectorae) |
|---|---|
| Critical | Cross-tenant read/write of leads, messages, tokens or credentials; auth bypass; RCE; secret exposure; a send that bypasses suppression/consent |
| High | Privilege escalation to admin; SSRF to internal network; webhook forgery; stored prompt injection that triggers a send or tool call |
| Medium | Information disclosure (route map, user enumeration, provider error text); missing rate limit on a cost-bearing action; fail-open control |
| Low | Defense-in-depth gaps with no demonstrated exploit path |

Critical/High: verdict NOT READY and report to the user immediately.

## 4. Report template
```
## Security audit — <scope> — <date> — <commit>
Scope and boundaries crossed:
Commands run (with exit codes):
| ID | Severity | Category | Location | Exploit scenario | Proof (test/request) | Fix |
UNVERIFIED (suspicions without proof):
Out of scope, reported:
Verdict: READY | NOT READY
```
Known open items to re-check, not re-report as new: ERR-D5, AD-2 (`ARCHITECTURE.md` §10), F-AI-04, GAP-EXT-01.
