/**
 * Typed frontend API client for admin endpoints.
 * All methods require an admin JWT (enforced server-side).
 */
import { apiClient } from "./client";

/** Section B: one onboarding identity review (GET /admin/identity-reviews). */
export interface IdentityReview {
  user_id: string;
  email: string;
  personal_country: string | null;
  geo_detected_country: string | null;
  geo_check_status: string | null;
  geo_review_status: "pending" | "cleared" | "confirmed_risk" | null;
  account_type: "individual" | "company" | null;
  company_name: string | null;
  company_country: string | null;
  signup_ip: string | null;
  phone_verified: boolean;
  identity_submitted_at: string | null;
  geo_reviewed_by: string | null;
  geo_reviewed_at: string | null;
  geo_review_note: string | null;
}

/** One account in GET /admin/users. The origin fields are null for accounts
 *  created before the identity step (migration 0039). */
export interface AdminUser {
  id: string;
  email: string;
  is_admin: boolean;
  is_suspended: boolean;
  plan: string | null;
  created_at: string | null;
  strategy_count: number;
  active_campaign_count: number;
  last_active_at: string | null;
  signup_ip: string | null;
  signup_country: string | null;
  declared_country: string | null;
  company_name: string | null;
  company_country: string | null;
  /** The account's live billing hold, or null (docs/features/billing-hold.md).
   *  Returned on the row so the Billing column needs no query per user. */
  billing_hold?: BillingHoldSummary | null;
  /** Whether the address is verified, and when the one-time onboarding email
   *  went out (null: never). docs/features/onboarding-email.md */
  email_verified?: boolean;
  email_verified_at?: string | null;
  onboarding_email_sent_at?: string | null;
  /** An administrator's grant of the phone channel. It has an effect on a
   *  Growth account only: Scale has calling by plan, no other plan may have
   *  it. docs/features/cold-calling-access.md */
  cold_calling_allowed?: boolean;
}

/** The answer to Allow calling / Revoke calling. `changed` is false when the
 *  account was already in that state. A plan that is not Growth is refused
 *  with 409 `cold_calling_plan_not_eligible` and the server's own sentence. */
/** An account's live billing hold, as Admin > Users returns it on each row
 *  (docs/features/billing-hold.md). A hold stops the CHARGING; it never
 *  suspends the account, which is why `is_suspended` is a separate column. */
export interface BillingHoldSummary {
  hold_id: string;
  reason: string;
  /** ISO. While now <= this, the account works and is not charged. */
  access_until: string;
  on_expiry: "notify" | "suspend";
  charging_stopped: boolean;
  expired: boolean;
  stripe_paused: boolean;
  /** TRUE = Stripe refused the pause, so the card is STILL being debited.
   *  This must be shown; a hold that failed to pause is not a stopped payment. */
  still_charging: boolean;
  stripe_error: string | null;
}

/** The answer to placing a hold. `still_charging` carries the same warning. */
export interface BillingHoldResult {
  status: "held";
  user_id: string;
  hold_id: string;
  access_until: string;
  on_expiry: "notify" | "suspend";
  stripe_paused: boolean;
  still_charging: boolean;
  stripe_error: string | null;
}

export interface BillingHoldReleaseResult {
  status: "released";
  user_id: string;
  hold_id: string;
  stripe_resumed: boolean;
  stripe_error: string | null;
  /** TRUE = Stripe refused to resume, so the customer is NOT being charged yet. */
  still_paused: boolean;
}

export interface ColdCallingResult {
  status: "allowed" | "revoked";
  user_id: string;
  cold_calling_allowed: boolean;
  changed: boolean;
}

/** The answer to either Admin > Users email button. A refusal (409) or a
 *  failed send (502) arrives as an ApiError whose `detail` is the server's
 *  own sentence. */
export interface AdminEmailResult {
  status: "sent" | "already_sent";
  user_id: string;
  sent_at?: string | null;
  message: string;
}

/** One row of GET /admin/signups: an account created, or a refused attempt. */
export interface SignupRow {
  ts: string;
  event: string;
  outcome: string;
  email: string | null;
  ip: string | null;
  country: string | null;
  user_id: string | null;
}

/** GET /admin/growth (app/services/growth_dashboard.py). */
export interface GrowthSignup {
  signed_up_at: string | null;
  user_id: string | null;
  email: string | null;
  full_name: string | null;
  ip: string | null;
  ip_country: string | null;
  declared_country: string | null;
  account_type: string | null;
  company_name: string | null;
  company_country: string | null;
  source: string;
  utm_source: string | null;
  utm_medium: string | null;
  utm_campaign: string | null;
  referrer_host: string | null;
  landing_path: string | null;
  email_verified: boolean | null;
  phone_verified: boolean | null;
  identity_review: string | null;
  is_suspended: boolean | null;
  plan: string | null;
  subscription_status: string | null;
  last_active_at: string | null;
  account_deleted: boolean;
}

export interface GrowthPurchase {
  subscription_id: string;
  user_id: string;
  email: string | null;
  company_name: string | null;
  tier: string;
  billing_model: string;
  status: string;
  purchased_at: string | null;
  amount_cents: number | null;
  currency: string | null;
  interval: string | null;
  monthly_value_cents: number | null;
  counts_as_revenue: boolean;
  is_stub: boolean;
  trial_started_at: string | null;
  trial_ends_at: string | null;
  current_period_end: string | null;
  cancel_at_period_end: boolean;
  canceled_at: string | null;
  stripe_customer_id: string | null;
  signup_ip: string | null;
  signup_country: string | null;
  signup_source: string;
  days_signup_to_purchase: number | null;
  needs_attention: boolean;
}

export interface GrowthDashboard {
  generated_at: string;
  window_days: number;
  totals: {
    accounts: number;
    signups_24h: number;
    signups_7d: number;
    signups_window: number;
    verified_in_window: number;
    refused_attempts_window: number;
    paying_subscriptions: number;
    trialing_subscriptions: number;
    purchases_window: number;
    canceled_window: number;
    converted_in_window: number;
    mrr_cents_by_currency: Record<string, number>;
  };
  top_countries: [string, number][];
  top_sources: [string, number][];
  daily: { date: string; signups: number; purchases: number }[];
  signups: GrowthSignup[];
  purchases: GrowthPurchase[];
}

/** Admin > Clients (app/services/admin_clients.py). */
export type ClientMeetingStatus = "booked" | "completed" | "cancelled" | "no_show";
export type ClientPaymentStatus =
  | "overdue" | "awaiting_payment" | "needs_invoice" | "paid" | "nothing_to_bill";

export interface ClientMeetingCounts {
  total_booked: number;
  booked: number;
  completed: number;
  cancelled: number;
  no_show: number;
}

export interface ClientInvoice {
  id: string;
  client_id: string;
  period: string;
  amount_cents: number;
  currency: string;
  meetings_count: number | null;
  status: "issued" | "paid" | "void";
  reference: string | null;
  issued_at: string | null;
  due_at: string | null;
  paid_at: string | null;
  voided_at: string | null;
  note: string | null;
  overdue: boolean;
}

export interface MonthToInvoice {
  period: string;
  billable_meetings: number;
  retainer_cents: number;
  per_meeting_fee_cents: number;
  suggested_amount_cents: number;
  currency: string;
}

export interface ClientPayment {
  status: ClientPaymentStatus;
  label: string;
  currency: string;
  invoiced_cents: number;
  paid_cents: number;
  outstanding_cents: number;
  unpaid_invoices: number;
  overdue_invoices: number;
  months_to_invoice: MonthToInvoice[];
  last_invoice: ClientInvoice | null;
}

export interface AdminClientSummary {
  id: string;
  name: string;
  status: string;
  agency_email: string | null;
  contact_name: string | null;
  contact_email: string | null;
  billing_email: string | null;
  billing_reference: string | null;
  currency: string;
  monthly_fee_cents: number;
  per_meeting_fee_cents: number;
  meetings: ClientMeetingCounts;
  payment: ClientPayment;
}

export interface ClientMeetingRow {
  id: string;
  source: "calendar" | "manual" | "calendly";
  lead_id: string | null;
  prospect_name: string | null;
  prospect_email: string | null;
  company: string | null;
  start_at: string | null;
  end_at: string | null;
  booked_at: string | null;
  status: ClientMeetingStatus;
  title: string | null;
  meeting_url: string | null;
}

export interface AdminClientDetail extends AdminClientSummary {
  meeting_rows: ClientMeetingRow[];
  invoices: ClientInvoice[];
  generated_at: string;
}

export interface IssueInvoiceBody {
  period: string;
  amount_cents: number;
  currency?: string;
  meetings_count?: number;
  reference?: string;
  issued_at?: string;
  due_at?: string;
  note?: string;
}

export const adminApi = {
  // -------------------------------------------------------------------
  // Clients: booked meetings + invoices (app/api/admin_clients.py)
  // -------------------------------------------------------------------
  listClients: async (includeArchived = false) =>
    apiClient.get<AdminClientSummary[]>(
      `/admin/clients${includeArchived ? "?include_archived=true" : ""}`),

  getClient: async (clientId: string, status?: ClientMeetingStatus) =>
    apiClient.get<AdminClientDetail>(
      `/admin/clients/${clientId}${status ? `?status=${status}` : ""}`),

  issueClientInvoice: async (clientId: string, body: IssueInvoiceBody) =>
    apiClient.post<ClientInvoice>(`/admin/clients/${clientId}/invoices`, body),

  markClientInvoicePaid: async (clientId: string, invoiceId: string,
                                body: { paid_at?: string; note?: string } = {}) =>
    apiClient.post<ClientInvoice>(
      `/admin/clients/${clientId}/invoices/${invoiceId}/paid`, body),

  voidClientInvoice: async (clientId: string, invoiceId: string, note: string) =>
    apiClient.post<ClientInvoice>(
      `/admin/clients/${clientId}/invoices/${invoiceId}/void`, { note }),
  getGrowth: async (days = 30) =>
    apiClient.get<GrowthDashboard>(`/admin/growth?days=${days}`),

  /** Resolves for a permitted viewer, rejects (403) for everyone else. */
  growthAccess: async () => apiClient.get<{ allowed: boolean }>("/admin/growth/access"),

  listIdentityReviews: async (status = "pending") =>
    apiClient.get<{ pending_count: number; reviews: IdentityReview[] }>(
      `/admin/identity-reviews?status=${encodeURIComponent(status)}`),

  decideIdentityReview: async (userId: string, decision: "cleared" | "confirmed_risk",
                               note: string) =>
    apiClient.post<IdentityReview>(`/admin/identity-reviews/${userId}`, { decision, note }),

  // -------------------------------------------------------------------
  // Users
  // -------------------------------------------------------------------
  listUsers: async (page = 1, pageSize = 50) =>
    apiClient.get<AdminUser[]>(`/admin/users?page=${page}&page_size=${pageSize}`),

  listSignups: async (page = 1, pageSize = 50) =>
    apiClient.get<SignupRow[]>(`/admin/signups?page=${page}&page_size=${pageSize}`),

  getUserDetail: async (userId: string) =>
    apiClient.get(`/admin/users/${userId}`),

  suspendUser: async (userId: string, reason: string) =>
    apiClient.post(`/admin/users/${userId}/suspend`, { reason }),

  unsuspendUser: async (userId: string) =>
    apiClient.post(`/admin/users/${userId}/unsuspend`),

  /** Stops charging one account while it KEEPS WORKING for `days`
   *  (docs/features/billing-hold.md). Not a suspension: sign-in and every
   *  feature stay as they are. Refused with 409 when a live hold already
   *  exists; the server's own sentence is the error message. */
  placeBillingHold: async (
    userId: string,
    body: { reason: string; days?: number; on_expiry?: "notify" | "suspend" },
  ) => apiClient.post<BillingHoldResult>(`/admin/users/${userId}/billing-hold`, body),

  /** Lifts the hold so Stripe collects again. Any pay-per-meeting charge
   *  deferred while it stood is still pending and charges on the next sweep. */
  releaseBillingHold: async (userId: string, reason = "") =>
    apiClient.delete<BillingHoldReleaseResult>(
      `/admin/users/${userId}/billing-hold`, { body: { reason } }),

  getBillingHold: async (userId: string) =>
    apiClient.get(`/admin/users/${userId}/billing-hold`),

  /** Allows the phone channel for one Growth account. An entitlement only:
   *  it places no call and switches nothing on. */
  allowColdCalling: async (userId: string) =>
    apiClient.post<ColdCallingResult>(`/admin/users/${userId}/cold-calling/allow`),

  revokeColdCalling: async (userId: string) =>
    apiClient.post<ColdCallingResult>(`/admin/users/${userId}/cold-calling/revoke`),

  /** Sends the one-time onboarding email; never a second copy, never to an
   *  unverified address. */
  sendOnboardingEmail: async (userId: string) =>
    apiClient.post<AdminEmailResult>(`/admin/users/${userId}/onboarding-email`),

  /** Sends a fresh verification link. It verifies nothing by itself. */
  resendVerificationEmail: async (userId: string) =>
    apiClient.post<AdminEmailResult>(`/admin/users/${userId}/verification-email`),

  // -------------------------------------------------------------------
  // Suppression list
  // -------------------------------------------------------------------
  listSuppression: async (page = 1, pageSize = 100) =>
    apiClient
      .get(`/admin/suppression-list?page=${page}&page_size=${pageSize}`)
      ,

  addSuppression: async (email: string, reason: string) =>
    apiClient.post("/admin/suppression-list", { email, reason }),

  removeSuppression: async (email: string) =>
    apiClient.delete(`/admin/suppression-list/${encodeURIComponent(email)}`),

  // -------------------------------------------------------------------
  // Task errors
  // -------------------------------------------------------------------
  listTaskErrors: async (unresolvedOnly = true, page = 1, pageSize = 50) =>
    apiClient
      .get(`/admin/task-errors?unresolved_only=${unresolvedOnly}&page=${page}&page_size=${pageSize}`)
      ,

  resolveTaskError: async (errorId: string, note: string) =>
    apiClient
      .post(`/admin/task-errors/${errorId}/resolve`, { resolution_note: note })
      ,

  // -------------------------------------------------------------------
  // Circuit breakers
  // -------------------------------------------------------------------
  // ── Feature 2/3 admin surfaces ─────────────────────────────────────────
  // Tutorial completions are AGGREGATE ONLY — the payload deliberately
  // carries no user identifier. Support tickets DO carry the requester's
  // email, because a ticket you cannot reply to is useless.
  getTutorialCompletions: async () =>
    apiClient.get<import("./types").AdminTutorialCompletions>(
      "/admin/tutorials/completions"),

  // Task 3: the catalogue is editable. `listTutorials` returns DRAFTS too --
  // that is the difference between this and the user-facing /tutorials.
  listTutorials: async () =>
    apiClient.get<import("./types").AdminTutorialList>("/admin/tutorials"),

  createTutorial: async (body: Record<string, unknown>) =>
    apiClient.post<import("./types").AdminTutorial>("/admin/tutorials", body),

  updateTutorial: async (
    slug: string,
    patch: import("./types").AdminTutorialPatch,
  ) =>
    apiClient.put<import("./types").AdminTutorial>(
      `/admin/tutorials/${encodeURIComponent(slug)}`, patch),

  deleteTutorial: async (slug: string) =>
    apiClient.delete<{ deleted: string; progress_rows_kept: number }>(
      `/admin/tutorials/${encodeURIComponent(slug)}`),

  publishTutorial: async (slug: string) =>
    apiClient.post<import("./types").AdminTutorial>(
      `/admin/tutorials/${encodeURIComponent(slug)}/publish`),

  unpublishTutorial: async (slug: string) =>
    apiClient.post<import("./types").AdminTutorial>(
      `/admin/tutorials/${encodeURIComponent(slug)}/unpublish`),

  listSupportTickets: async (status?: string) =>
    apiClient.get<{ open_count: number;
                    tickets: import("./types").AdminSupportTicket[] }>(
      `/admin/support/tickets${status ? `?status=${status}` : ""}`),

  resolveSupportTicket: async (ticketId: string, note: string) =>
    apiClient.post<{ id: string; status: string }>(
      `/admin/support/tickets/${ticketId}/resolve`, { note }),

  listCircuitBreakers: async () =>
    apiClient.get("/admin/circuit-breakers"),

  resetCircuitBreaker: async (provider: string) =>
    apiClient.post(`/admin/circuit-breakers/${provider}/reset`),

  // -------------------------------------------------------------------
  // Playbook
  // -------------------------------------------------------------------
  listPlaybookScores: async (userId?: string, page = 1, pageSize = 100) => {
    const params = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
    if (userId) params.set("user_id", userId);
    return apiClient.get(`/admin/playbook/scores?${params}`);
  },

  recomputePlaybook: async () =>
    apiClient.post("/admin/playbook/recompute"),

  // -------------------------------------------------------------------
  // Health
  // -------------------------------------------------------------------
  getSystemHealth: async () =>
    apiClient.get("/health"),

  getLearningLoopHealth: async () =>
    apiClient.get("/health/learning-loop"),

  getChannelHealth: async () =>
    apiClient.get("/health/channels"),

  getCeleryStats: async () =>
    apiClient.get("/admin/celery-stats"),

  // -------------------------------------------------------------------
  // Encryption key rotation
  // -------------------------------------------------------------------
  rotateEncryptionKey: async () =>
    apiClient.post("/admin/rotate-encryption-key"),
};
