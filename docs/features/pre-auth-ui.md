# Pre-authorize automatic sending — the missing UI

**Routes** `POST/GET/DELETE /send-approval/pre-authorize` (`app/api/send_approval.py`, already shipped) · **Service** `app/services/send_approval_pre_auth.py` (already shipped) · **Worker** `app/workers/approval_tasks.py` `run_pre_auth_approvals`, daily 07:30 UTC (already shipped) · **Frontend** `frontend/src/components/campaigns/PreAuthPanel.tsx`, mounted on `/send-approval` · **Tests** `src/tests/PreAuthPanel.test.tsx` · **Rules** R-C6

## What this is

Daily send approval (`docs/features/daily-send-approval.md`) requires a person to approve automatic sending every single day. Monthly pre-authorization ("Option C") lets an owner or manager approve up to 30 days of automatic **email** sending at once; a daily beat task (`run_pre_auth_approvals`) then auto-approves each day for as long as the pre-auth is active, fully logged in `compliance_audit_log`. LinkedIn is **never** pre-authorized — the beat task never passes the LinkedIn risk acknowledgement, which only a person can give.

The entire backend for this already existed (model `SendApprovalPreAuth`, migration `0114_send_approval_pre_auth`, service, routes, beat task) with **no frontend caller at all** — `frontend/src` had zero references to "pre-auth" or "pre-authorize" before this change. This feature is only the missing UI.

## What shipped

`PreAuthPanel`, mounted below the existing daily-approval card on `/send-approval`:

- **Inactive**: a 1–30 day input and a "Pre-authorize" button.
- **Active**: an "active" badge, the exact expiry (`authorized_until`), and a "Cancel pre-authorization" button.
- `cancelPreAuth` → `DELETE /send-approval/pre-authorize`, which (per the existing service) also revokes any already-minted daily approvals so a cancel takes effect immediately rather than only at the next day boundary (GAP-LV-09).

## The feature gate, and why a 422 here is not a bug

`send_approval_pre_auth_enabled` is a system setting, **default off**, meant to be turned on only after Terms of Service §3 and Privacy Policy §3 are updated to describe automated daily approval. `createPreAuth` surfaces the server's own refusal text verbatim ("Monthly send pre-authorization is not enabled on this deployment...") rather than a generic error, the same pattern `LeadRecoveryCard` uses for its own server-side refusals — so an operator who has not enabled the setting sees why, not a bug report.

## What this does not do

No change to the backend at all: no new route, no new service logic, no new error code, no change to the beat schedule. Pre-authorizing is a per-channel (email-only), per-account setting, separate from — and does not replace — the per-message human review queue (`ReviewQueuePanel`) or Reply Copilot's own approvals.
