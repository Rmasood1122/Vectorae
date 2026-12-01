import { api } from "./client";

/** The Doctor (app/api/doctor.py): what is stopping this account, in plain
 *  words with the fix, and the safe repairs it made on its own. */

export type DoctorSeverity = "critical" | "warning" | "info";
export type DoctorCategory = "leads" | "sending" | "limits" | "system";

export interface DoctorFinding {
  code: string;
  category: DoctorCategory;
  severity: DoctorSeverity;
  title: string;
  detail: string | null;
  fix: string | null;
  link: string | null;
  count: number | null;
  strategy_id: string | null;
  auto_fix: string | null;
}

export interface DoctorAction {
  id: string;
  code: string;
  outcome: "applied" | "refused";
  detail: string | null;
  strategy_id: string | null;
  created_at: string | null;
}

export interface DoctorReport {
  checked_at: string;
  status: "healthy" | "warning" | "critical";
  summary: Record<DoctorSeverity, number>;
  findings: DoctorFinding[];
  autofix_enabled: boolean;
  checks_failed: string[];
  actions?: DoctorAction[];
  applied?: DoctorAction[];
  can_fix?: boolean;
}

export const CATEGORY_LABELS: Record<DoctorCategory, string> = {
  leads: "Leads & research",
  sending: "Sending",
  limits: "Limits",
  system: "System",
};

export const getDoctor = () => api<DoctorReport>("/doctor");

export const runDoctorFixes = () => api<DoctorReport>("/doctor/fix", { method: "POST" });

export const getAdminDoctor = () => api<DoctorReport>("/admin/doctor");

/** Result of POST /doctor/fix/{finding_code} (docs/features/pipeline-health-checks.md,
 *  PR2/PR2b/PR4). Shape varies per finding -- every one carries `finding_code`
 *  and `applied`; the rest are that finding's own counters (`recovered`,
 *  `resumed`, `would_score`, `scored`, ...) or, for the pointer-only
 *  `smtp_pool_exhausted`, `note`/`deactivated`/`active_but_capped`/
 *  `reactivate_route`/`reactivate_body`. Never hardcode every field here --
 *  the UI reads known keys where it needs them and otherwise renders
 *  generically (see DoctorFixAction.tsx). */
export interface DoctorFixResult {
  finding_code: string;
  applied: boolean;
  dry_run?: boolean;
  [key: string]: unknown;
}

/** How a per-finding fix action behaves, mirroring
 *  app/services/doctor_fixes.py's NEEDS_STRATEGY / POINTER_ONLY / REPORT_ONLY
 *  sets exactly:
 *   - "mutating": dry-run preview, then an explicit separate apply
 *     (leads_recoverable, leads_stranded, batch_unverified_emails,
 *     leads_unscored).
 *   - "pointer": a report only -- nothing to apply, ever
 *     (smtp_pool_exhausted; PR2b).
 *  A finding code with no entry here (every other Doctor finding, including
 *  the two PR1 findings that are deliberately report-only --
 *  sequences_overlap, send_approval_diverged) gets no fix-action button. */
export type FindingFixKind = "mutating" | "pointer";

export const MUTATING_FIX_CODES: readonly string[] = [
  "leads_recoverable",
  "leads_stranded",
  "batch_unverified_emails",
  "leads_unscored",
];

export const POINTER_FIX_CODES: readonly string[] = ["smtp_pool_exhausted"];

/** The two PR1 findings with no fix at all, by explicit product decision
 *  (docs/features/pipeline-health-checks.md): deciding which of several
 *  overlapping sequences to keep, or how a diverged approval should be
 *  reconciled, is a judgment call no PR makes for the operator. Used only to
 *  render the "no automatic fix" note -- never to show a button. */
export const REPORT_ONLY_FIX_CODES: readonly string[] = [
  "sequences_overlap",
  "send_approval_diverged",
];

export function fixKindFor(code: string): FindingFixKind | null {
  if (MUTATING_FIX_CODES.includes(code)) return "mutating";
  if (POINTER_FIX_CODES.includes(code)) return "pointer";
  return null;
}

export const runDoctorFix = (
  findingCode: string,
  body: { strategy_id?: string | null; dry_run: boolean; limit?: number },
) => api<DoctorFixResult>(`/doctor/fix/${findingCode}`, { method: "POST", body });
