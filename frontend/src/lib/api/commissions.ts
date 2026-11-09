/** Commissions — who chatted with and who closed each won client, what the
 *  client paid by bank transfer, and what commission each employee is owed.
 *  Money is integer cents, rates are basis points (1000 = 10%). */

import { api } from "./client";

export type Role = "setter" | "closer";
export type PaymentStatus = "paid" | "partially_paid" | "unpaid" | "overdue";
export type PayoutStatus = "distributed" | "pending_payout" | "awaiting_client_payment";

export interface CommissionLine {
  role: Role;
  member: { id: string; name: string; active: boolean } | null;
  rate_bp: number;
  total_cents: number;
  earned_cents: number;
  paid_cents: number;
  owed_cents: number;
  status: PayoutStatus;
}

export interface CommissionRecord {
  id: string;
  deal_id: string;
  deal_name: string;
  client_name: string;
  contact_name: string | null;
  contact_email: string | null;
  close_date: string | null;
  currency: string;
  value_cents: number;
  received_cents: number;
  balance_cents: number;
  payment_status: PaymentStatus;
  payout_status: PayoutStatus;
  invoice_ref: string | null;
  due_date: string | null;
  notes: string | null;
  setter_source: string | null;
  closer_source: string | null;
  lines: CommissionLine[];
  payments: { id: string; amount_cents: number; received_on: string; reference: string | null }[];
  payouts: {
    id: string; role: Role; amount_cents: number; member_id: string | null;
    paid_on: string; method: string | null; reference: string | null;
  }[];
}

export interface LedgerSummary {
  clients: number;
  value_cents: number;
  received_cents: number;
  overdue_cents: number;
  commission_total_cents: number;
  commission_earned_cents: number;
  commission_paid_cents: number;
  commission_owed_cents: number;
  needs_assignment: number;
}

export interface Ledger {
  summary: LedgerSummary;
  rows: CommissionRecord[];
  can_manage: boolean;
}

export interface TeamMember {
  id: string;
  name: string;
  email: string | null;
  linked_login: boolean;
  active: boolean;
  setter_rate_bp: number;
  closer_rate_bp: number;
  payout_method: string | null;
  deals: number;
  total_cents: number;
  earned_cents: number;
  paid_cents: number;
  owed_cents: number;
  awaiting_client_cents: number;
}

export const getLedger = (): Promise<Ledger> => api("/commissions/ledger");

export const getTeam = (): Promise<{ items: TeamMember[]; can_manage: boolean }> =>
  api("/commissions/team");

export interface MemberInput {
  name: string;
  email?: string | null;
  setter_rate_bp?: number;
  closer_rate_bp?: number;
  payout_method?: string | null;
}

export const addMember = (body: MemberInput) =>
  api("/commissions/members", { method: "POST", body });

export const updateMember = (id: string, body: Partial<MemberInput> & { active?: boolean }) =>
  api(`/commissions/members/${id}`, { method: "PATCH", body });

export const updateRecord = (id: string, body: {
  setter_member_id?: string | null;
  closer_member_id?: string | null;
  invoice_ref?: string | null;
  due_date?: string | null;
  notes?: string | null;
}): Promise<CommissionRecord> => api(`/commissions/records/${id}`, { method: "PATCH", body });

export const addPayment = (id: string, body: {
  amount_cents: number; received_on?: string; reference?: string | null;
}): Promise<CommissionRecord> =>
  api(`/commissions/records/${id}/payments`, { method: "POST", body });

export const removePayment = (id: string, paymentId: string): Promise<void> =>
  api(`/commissions/records/${id}/payments/${paymentId}`, { method: "DELETE" });

export const addPayout = (id: string, body: {
  role: Role; amount_cents?: number; paid_on?: string; method?: string | null;
  reference?: string | null;
}): Promise<CommissionRecord> =>
  api(`/commissions/records/${id}/payouts`, { method: "POST", body });

export const removePayout = (id: string, payoutId: string): Promise<void> =>
  api(`/commissions/records/${id}/payouts/${payoutId}`, { method: "DELETE" });

export function usd(cents: number, currency = "USD"): string {
  return new Intl.NumberFormat("en-US", {
    // Whole amounts without cents ($6,000); otherwise always two places ($456.80).
    style: "currency", currency, maximumFractionDigits: 2,
    minimumFractionDigits: cents % 100 === 0 ? 0 : 2,
  }).format(cents / 100);
}

export const pct = (bp: number): string => `${(bp / 100).toFixed(bp % 100 ? 2 : 0)}%`;

/** Parse "1,250.50" into cents; null for anything that is not a positive amount. */
export function toCents(text: string): number | null {
  const n = Number(text.replace(/[,$\s]/g, ""));
  if (!Number.isFinite(n) || n <= 0) return null;
  return Math.round(n * 100);
}
