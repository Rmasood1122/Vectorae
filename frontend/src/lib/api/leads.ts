import { api } from "./client";
import type { LeadOut, LeadStatus } from "./types";

export function listAllLeads(params: {
  status?: LeadStatus;
  search?: string;
  limit?: number;
  offset?: number;
  sort?: "score" | "created" | "fpta";
} = {}): Promise<{ items: LeadOut[]; total: number; limit: number; offset: number }> {
  const q = new URLSearchParams();
  if (params.status) q.set("status", params.status);
  if (params.search) q.set("search", params.search);
  if (params.limit != null) q.set("limit", String(params.limit));
  if (params.offset != null) q.set("offset", String(params.offset));
  if (params.sort) q.set("sort", params.sort);
  const qs = q.toString();
  return api(`/leads${qs ? `?${qs}` : ""}`);
}

export function listLeads(
  strategyId: string,
  params: { status?: LeadStatus; limit?: number; offset?: number } = {},
): Promise<{ items: LeadOut[]; total: number; limit: number; offset: number }> {
  const q = new URLSearchParams();
  if (params.status) q.set("status", params.status);
  if (params.limit != null) q.set("limit", String(params.limit));
  if (params.offset != null) q.set("offset", String(params.offset));
  const qs = q.toString();
  return api(`/strategies/${strategyId}/leads${qs ? `?${qs}` : ""}`);
}

/** Every lead of this strategy, following `total`/`offset` until every page
 *  has been fetched. `listLeads` alone returns at most one page (the
 *  backend's default `limit` is 50) -- a caller that needs the whole
 *  strategy, not a page of it, must call this instead of looping by hand. */
export async function listAllLeadsForStrategy(
  strategyId: string,
  params: { status?: LeadStatus } = {},
): Promise<LeadOut[]> {
  const limit = 200;
  let offset = 0;
  const out: LeadOut[] = [];
  for (;;) {
    const page = await listLeads(strategyId, { ...params, limit, offset });
    out.push(...page.items);
    offset += page.items.length;
    if (page.items.length === 0 || offset >= page.total) break;
  }
  return out;
}

/** GAP-UI-01: restarts verify -> finalize for this strategy's lead batches
 *  that still hold leads parked at `email_found`. 409 `nothing_to_resume`
 *  when no batch has leads waiting. */
export function resumeLeadVerification(strategyId: string): Promise<{
  resumed: string[];
  skipped_running: string[];
  leads_to_verify: number;
}> {
  return api(`/strategies/${strategyId}/leads/verify/resume`, { method: "POST" });
}

export function getLead(id: string): Promise<LeadOut> {
  return api(`/leads/${id}`);
}

export function updateLeadStatus(
  id: string,
  status: LeadStatus,
): Promise<LeadOut> {
  return api(`/leads/${id}`, { method: "PATCH", body: { status } });
}

/** Move a FLAGGED lead to VERIFIED (a person's decision to let it be mailed).
 *  The route refuses a blank `reason` (422 `approval_reason_required`);
 *  409 `lead_not_flagged` = no longer flagged, 404 = not yours / not found,
 *  403 = role refused. */
export function approveFlaggedLead(
  strategyId: string,
  leadId: string,
  reason: string,
): Promise<{ status: string; lead: LeadOut }> {
  return api(`/strategies/${strategyId}/leads/${leadId}/approve`, {
    method: "POST",
    body: { reason },
  });
}

/** Record a "do not call" request: lists the lead's phone for good, for every
 *  account, and stops outreach to this lead. The answer is the same whether
 *  or not the number was already listed. 422 `lead_has_no_phone`, 404 = not
 *  yours / not found, 403 = role refused. There is no undo. */
export function markDoNotCall(id: string): Promise<{ status: string }> {
  return api(`/leads/${id}/do-not-call`, { method: "POST" });
}

export function deleteLead(id: string): Promise<void> {
  return api(`/leads/${id}`, { method: "DELETE" });
}

export function getOptin(
  leadId: string,
): Promise<{ current_status: string; history: unknown[] }> {
  return api(`/leads/${leadId}/whatsapp-optin`);
}

/** Allowed drag transitions on the kanban. The backend re-validates -
 *  this map only decides what the UI OFFERS (disallowed moves snap back). */
export const ALLOWED_TRANSITIONS: Record<LeadStatus, LeadStatus[]> = {
  sourced: ["dropped", "unsubscribed"],
  enriched: ["dropped", "unsubscribed"],
  email_found: ["dropped", "unsubscribed"],
  verified: ["flagged", "dropped", "unsubscribed"],
  flagged: ["verified", "dropped", "unsubscribed"],
  dropped: [],
  contacted: ["replied", "unsubscribed"],
  replied: ["meeting_booked", "unsubscribed"],
  // Feature Group 7 — mirrors app/api/ui_support.py. "Log Meeting Outcome"
  // is the normal way into these; a drag only moves the status.
  meeting_booked: ["opportunity", "disqualified"],
  opportunity: ["closed_won", "closed_lost", "disqualified"],
  closed_won: [],
  closed_lost: ["opportunity"],
  disqualified: [],
  // Terminal: a recipient's opt-out is not reversed by a move (lead_status.py).
  unsubscribed: [],
};

export function canTransition(from: LeadStatus, to: LeadStatus): boolean {
  return from === to || (ALLOWED_TRANSITIONS[from] ?? []).includes(to);
}
/** docs/features/bulk-import-manual-verify.md ("Bulk action"). `dryRun`
 *  (default true) only counts what would be declared VERIFIED. An apply needs
 *  the reason and the eligible count the person saw in the preview; a count
 *  that has moved since is refused (409 `bulk_verify_count_changed`). */
export type BulkVerifyPreview = {
  dry_run: true;
  eligible: number;
  by_status: Record<string, number>;
  without_clean_verdict: number;
};
export type BulkVerifyApplied = {
  dry_run: false;
  verified: number;
  run_id: string;
  without_clean_verdict: number;
};
export function verifyImportedLeads(
  strategyId: string,
  body: { dry_run: true } | { dry_run: false; reason: string; expected_count: number },
): Promise<BulkVerifyPreview | BulkVerifyApplied> {
  // api() stringifies `body` itself (client.ts): pass the object, not JSON.
  return api(`/strategies/${strategyId}/leads/verify/imported`, {
    method: "POST",
    body,
  });
}
