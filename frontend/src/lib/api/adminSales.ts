/** Admin > Sales: Vectorae's own customers, churn, plans and the sales team's
 *  commission (app/api/admin_sales.py, docs/features/sales-ledger.md).
 *  Growth-dashboard viewers only. Money is cents, rates basis points. */

import { apiClient } from "./client";

export type CustomerStatus =
  | "no_plan" | "trialing" | "active" | "past_due" | "cancelling" | "canceled" | string;
export type LineStatus = "needs_assignment" | "awaiting_first_payment" | "unpaid" | "paid";
export type Role = "setter" | "closer";

export interface SalesLine {
  role: Role;
  rep: { id: string; name: string; active: boolean } | null;
  rate_bp: number;
  owed_total_cents: number;
  paid_cents: number;
  outstanding_cents: number;
  status: LineStatus;
}

export interface CustomerRow {
  id: string;
  email: string;
  name: string | null;
  company: string | null;
  country: string | null;
  signed_up_at: string | null;
  last_active_at: string | null;
  plan: string | null;
  billing_model: string | null;
  status: CustomerStatus;
  canceled_at: string | null;
  price_cents: number | null;
  price_interval: string | null;
  first_payment_cents: number | null;
  first_paid_at: string | null;
  total_paid_cents: number;
  cancel_reason: string | null;
  sale_id: string;
  lines: SalesLine[];
}

export interface CustomerProfile extends CustomerRow {
  subscription: {
    tier: string; billing_model: string; status: string; trial_ends_at: string | null;
    current_period_end: string | null; cancel_at_period_end: boolean; started_at: string | null;
  } | null;
  payments: { id: string; amount_cents: number; currency: string; paid_at: string;
              source: string; note: string | null }[];
  cancellations: { reason: string; label: string; comment: string | null; source: string;
                   tier: string | null; at: string }[];
  payouts: { id: string; role: Role; rep_id: string | null; amount_cents: number;
             paid_on: string; method: string | null; reference: string | null }[];
  setter_source: string | null;
  closer_source: string | null;
  notes: string | null;
  sales_lead: {
    lead_id: string; name: string | null; company: string | null; status: string | null;
    messages_sent: number; replies: number;
    meetings: { at: string; host: string | null; title: string | null }[];
  } | null;
  usage: { products: number; leads: number };
}

export interface Rep {
  id: string;
  name: string;
  email: string | null;
  phone: string | null;
  role: string | null;
  linked_login: boolean;
  active: boolean;
  setter_rate_bp: number;
  closer_rate_bp: number;
  payout_method: string | null;
  notes: string | null;
  joined_on: string | null;
  customers_set: number;
  customers_closed: number;
  earned_cents: number;
  paid_cents: number;
  outstanding_cents: number;
}

export interface RepProfile extends Rep {
  customers: {
    customer_id: string; email: string; company: string | null; plan: string | null;
    status: string; role: Role; first_payment_cents: number | null; owed_total_cents: number;
    paid_cents: number; outstanding_cents: number; line_status: LineStatus;
  }[];
  payouts: { amount_cents: number; paid_on: string; role: Role; method: string | null;
             reference: string | null; customer_sale_id: string }[];
}

export interface Overview {
  days: number;
  customers: number;
  using_now: number;
  paying_now: number;
  trialing: number;
  cancelling: number;
  no_plan: number;
  churned_total: number;
  churned_period: number;
  churn_rate_period: number;
  signups_period: number;
  revenue_period_cents: number;
  revenue_all_cents: number;
  monthly: { month: string; signups: number; new_paying: number; churned: number }[];
  plans_using: { plan: string; count: number }[];
  plans_all: { plan: string; count: number }[];
  churn_reasons_period: { reason: string; label: string; count: number }[];
  churn_reasons_all: { reason: string; label: string; count: number }[];
  commission_earned_cents: number;
  commission_paid_cents: number;
  commission_outstanding_cents: number;
  needs_assignment: number;
  sales_account_configured: boolean;
}

export type RepInput = Partial<Omit<Rep, "id" | "linked_login" | "customers_set" |
  "customers_closed" | "earned_cents" | "paid_cents" | "outstanding_cents">>;

export const salesApi = {
  overview: (days = 30) => apiClient.get<Overview>(`/admin/sales/overview?days=${days}`),
  customers: () =>
    apiClient.get<{ items: CustomerRow[]; reasons: Record<string, string> }>("/admin/sales/customers"),
  customer: (id: string) => apiClient.get<CustomerProfile>(`/admin/sales/customers/${id}`),
  updateCustomer: (id: string, body: {
    setter_rep_id?: string | null; closer_rep_id?: string | null; notes?: string | null;
  }) => apiClient.patch<CustomerProfile>(`/admin/sales/customers/${id}`, body),
  addPayment: (id: string, body: { amount_cents: number; paid_on?: string; note?: string }) =>
    apiClient.post<CustomerProfile>(`/admin/sales/customers/${id}/payments`, body),
  removePayment: (id: string, paymentId: string) =>
    apiClient.delete<void>(`/admin/sales/customers/${id}/payments/${paymentId}`),
  addPayout: (id: string, body: { role: Role; amount_cents?: number; paid_on?: string;
                                  method?: string; reference?: string }) =>
    apiClient.post<CustomerProfile>(`/admin/sales/customers/${id}/payouts`, body),
  removePayout: (id: string, payoutId: string) =>
    apiClient.delete<void>(`/admin/sales/customers/${id}/payouts/${payoutId}`),
  reps: () => apiClient.get<{ items: Rep[] }>("/admin/sales/reps"),
  rep: (id: string) => apiClient.get<RepProfile>(`/admin/sales/reps/${id}`),
  addRep: (body: RepInput & { name: string }) =>
    apiClient.post<{ id: string; name: string }>("/admin/sales/reps", body),
  updateRep: (id: string, body: RepInput) =>
    apiClient.patch<RepProfile>(`/admin/sales/reps/${id}`, body),
  settings: () =>
    apiClient.get<{ sales_account_email: string | null; found: boolean }>("/admin/sales/settings"),
  saveSettings: (email: string) =>
    apiClient.put<{ sales_account_email: string; found: boolean }>(
      "/admin/sales/settings", { sales_account_email: email }),
};

export const STATUS_LABEL: Record<string, string> = {
  no_plan: "Signed up, no plan", trialing: "Trial", active: "Paying", past_due: "Payment failed",
  cancelling: "Cancelling", canceled: "Left", incomplete: "Checkout not finished",
};
export const LINE_LABEL: Record<LineStatus, string> = {
  needs_assignment: "Needs assignment", awaiting_first_payment: "Awaiting first payment",
  unpaid: "Not paid yet", paid: "Paid",
};
export const SOURCE_LABEL: Record<string, string> = {
  reply_sent: "sent a reply in the sales account", reply_handled: "handled the prospect's reply",
  lead_owner: "owns the lead in the sales CRM", meeting_host: "hosted the meeting",
  manual: "assigned by an admin",
};
