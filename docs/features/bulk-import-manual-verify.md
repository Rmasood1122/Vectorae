# Manually verifying a bulk-imported lead

**User decision, 2026-12-21:** the account owner can declare one of their
OWN bulk-imported (CSV-uploaded) leads VERIFIED by hand, even while it is
still SOURCED, ENRICHED or EMAIL_FOUND -- not only once it reaches FLAGGED,
which was the only pre-VERIFIED status with a manual escape hatch before
this. A sourced or dataset lead in those same statuses is unaffected: this
is not a general widening of `ALLOWED_TRANSITIONS`.

**Code** `app/services/lead_status.py` (`BULK_IMPORT_SOURCE`,
`BULK_IMPORT_MANUAL_VERIFY_FROM`, `bulk_import_manual_verify_allowed`,
`set_status`) · `app/services/lead_approval.py` (`approve_lead`) ·
`app/api/leads.py` (`approve_strategy_lead`) ·
`frontend/src/components/leads/ApproveLeadButton.tsx` ·
**Tests** `tests/test_lead_status_service.py`, `tests/test_lead_approval.py`,
`frontend/src/tests/lead-detail.test.tsx` · builds on
`docs/features/verified-requires-named-role.md` (GAP-LV-16) and the
geography decision behind GAP-LV-17.

## The problem

VERIFIED is the one send gate (`sequence_engine.ENROLLABLE_STATUSES ==
{VERIFIED}`). A lead the pipeline sourced itself only reaches it through the
automatic email-check chain, or -- once already held at FLAGGED for a
missing title -- through the "Approve & Verify" escape hatch
`lead_approval.approve_lead` already provided.

A bulk-imported lead (`app/workers/bulk_import_worker.py`, `Lead.source ==
"bulk_import"`) runs the SAME chain (`prepare_import_verification`,
`verify_emails`, `finalize_lead_batch`), but the account owner supplied this
contact themselves by uploading it: it did not come from a stranger's
directory row the way a sourced or dataset lead did. If the chain never
reaches a verdict (a verifier quota, a provider fault,
GAP-LV-01/GAP-LV-18's shape) the lead is stuck at EMAIL_FOUND, or earlier,
with no way for the owner to say "I know this one is good, send to it
anyway" short of asking an engineer to move the row by hand.

## Behaviour

`lead_status.bulk_import_manual_verify_allowed(lead, target)` is true only
when **all** of:

1. `target is LeadStatus.VERIFIED`;
2. `lead.source == BULK_IMPORT_SOURCE` (`"bulk_import"`) -- a sourced or
   dataset lead is refused exactly as before, whatever its status;
3. `lead.status` is one of SOURCED, ENRICHED, EMAIL_FOUND or FLAGGED
   (`BULK_IMPORT_MANUAL_VERIFY_FROM`). A DROPPED lead is never rescued by
   this path (dropped-by-decision keeps its reason, M-60's shape), and an
   already-VERIFIED lead is the existing no-op.

`lead_status.set_status` checks this as a second way into VERIFIED, beside
`ALLOWED_TRANSITIONS`, so every caller -- the kanban drag, the CRM PATCH
route, the MCP connector's `set_lead_status`, and `lead_approval.approve_lead`
-- gets the same rule from the one place. The automatic pipeline never calls
`set_status` to promote a lead (it writes `gate_automatic_verification`'s
result directly), so this is reachable **only** by a person acting through
one of those four surfaces, never by a scheduled job.

`lead_approval.approve_lead` (`POST
/strategies/{strategy_id}/leads/{lead_id}/approve`) is the one surface the
web app's "Approve & Verify" button calls, and is now reachable for a
bulk-imported lead in any of the four statuses above, not only FLAGGED. It
keeps every existing rule: a non-blank `reason` is required (422
`approval_reason_required`), the call-only refusal still applies to a
FLAGGED lead with no email (`lead_is_call_only` -- never true for a
bulk-imported lead, which always has an email at creation), and the move
still writes one `compliance_audit_log` row (`decision ==
"lead_manually_approved"`) recording the reason and the lead's real
`from_status` (previously hard-coded to `"flagged"`, which was correct only
because FLAGGED was the only reachable status before this change).

The frontend button (`ApproveLeadButton`) now renders for a lead whose
`status` is `flagged` (unchanged), or whose `source` is `"bulk_import"` and
`status` is `sourced`, `enriched` or `email_found`.

## What is NOT changed

- A sourced or dataset lead at SOURCED/ENRICHED/EMAIL_FOUND still has no
  manual path to VERIFIED; only DROPPED, same as before. GAP-LV-16's title
  gate and GAP-LV-17's geography decision are untouched for those leads.
- `ALLOWED_TRANSITIONS` itself is unchanged -- the new rule is a second,
  source-aware condition `set_status` consults, not a new table entry, so a
  caller that reads the table directly (none currently do besides the tests)
  still sees the original shape.
- No migration: no new column, no new status value.

## Bulk action (2026-12-21, branch `claude/manual-verify-bulk-imports`)

The same rule, applied to every eligible lead of one strategy at once. Same
eligibility as the per-lead path: `Lead.source == "bulk_import"` and status
SOURCED, ENRICHED, EMAIL_FOUND or FLAGGED, and not call-only.

**Code** `app/services/bulk_verify_imported.py` (`preview`, `apply`) ·
`app/api/leads.py` (`verify_imported_leads`,
`POST /strategies/{strategy_id}/leads/verify/imported`) ·
`app/mcp/tools/workspace_operations.py` (`verify_imported_leads_in_workspace`,
write scope, reaches a workspace the owner acts in) ·
`frontend/src/components/strategy/VerifyImportedLeads.tsx`, shown on the
Strategy page's Stuck leads card beside Score unscored leads and Resume
verification.

**Two steps, never one.** `dry_run` defaults to true and only counts:
`eligible`, `by_status`, `without_clean_verdict` (a verifier verdict other
than `valid`/`deliverable`, or none). An apply sends `dry_run: false`, a
non-blank `reason` and the `expected_count` the person was shown. A count
that has moved is refused (409 `bulk_verify_count_changed`) and nothing
changes. 422 `bulk_verify_reason_required` for a blank reason;
422 `bulk_verify_count_required` when an apply omits the count.

**Audit.** One `compliance_audit_log` row per lead that moved, decision
`lead_bulk_verified`, carrying the reason, the lead's `from_status`, the
verifier verdict it had (`none` when unchecked) and a `bulk_run_id`. The
connector also writes one `security_audit_events` row per apply (CONN-AUDIT).

**What it does not claim.** VERIFIED here is the owner's declaration, not a
deliverability result. The preview states how many leads lack a clean verdict
so the owner confirms knowingly. Sourced and dataset leads are never selected,
whatever their status; GAP-LV-16 and GAP-LV-17 are untouched for them.

**Tests** `tests/test_bulk_verify_imported.py` (eligibility, count guard,
reason, audit, no-op), `tests/mcp/test_verify_imported_tool.py` (connector:
preview, apply with audit, missing count, read-token refusal, other tenant
refused), `frontend/src/tests/verifyImportedLeads.test.tsx`.

**Not verified against production (R-S2).** Deployment, and any press of the
button or call of the tool against the live account, are the owner's call.
