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
