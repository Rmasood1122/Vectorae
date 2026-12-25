/** The mailbox planner (docs/features/mailbox-planner.md). Every number and
 *  price comes from the server; the page multiplies nothing itself. */
import { apiClient } from "./client";

export type MailboxKind =
  | "existing" | "local" | "fresh" | "prewarmed_2_4" | "prewarmed_4_8" | "prewarmed_8";

export interface PlannedMailbox {
  name: string;
  kind: MailboxKind;
  email: string | null;
}

export interface MailboxQuote {
  /** Emails a week in week 1, 2, ... The last is full volume. */
  capacity_by_week: number[];
  weekly_emails: number;
  limited_by_plan: boolean;
  /** Gmail or Microsoft 365 stops sending once an SMTP mailbox is connected. */
  replaces_connected: boolean;
  monthly_price_cents: number;
  domains: number;
  domain_price_cents: number;
}

export interface MailboxPlanOverview {
  plan: {
    name: string;
    can_send_email: boolean;
    /** null: no weekly figure exists for this plan. */
    weekly_emails: number | null;
    recommended_mailboxes: number | null;
    max_leads_per_strategy: number;
    max_sequence_steps: number;
  };
  sending_days: number;
  warm_daily: number;
  max_mailboxes: number;
  mailboxes_per_domain: number;
  domain_price_cents: number;
  options: { kind: MailboxKind; label: string; note: string; monthly_price_cents: number }[];
  connected: { email: string; provider: "smtp" | "microsoft365" | "gmail"; daily: number }[];
  saved: { mailboxes: PlannedMailbox[]; domain: string | null; saved_at: string } | null;
  quote: MailboxQuote;
}

export type KindCounts = Partial<Record<MailboxKind, number>>;

export const mailboxPlanApi = {
  get: () => apiClient.get<MailboxPlanOverview>("/mailbox-plan"),
  quote: (counts: KindCounts) => {
    const query = new URLSearchParams(
      Object.entries(counts).map(([kind, n]) => [kind, String(n)]));
    return apiClient.get<MailboxQuote>(`/mailbox-plan/quote?${query}`);
  },
  save: (body: { mailboxes: PlannedMailbox[]; domain: string | null; names_confirmed: boolean }) =>
    apiClient.put<MailboxPlanOverview & { changed: boolean }>("/mailbox-plan", body),
};

/** How many of each kind, leaving out existing mailboxes already connected:
 *  the server counts those from the account itself. */
export function countKinds(rows: PlannedMailbox[], connected: { email: string }[]): KindCounts {
  const have = new Set(connected.map((m) => m.email.toLowerCase()));
  const counts: KindCounts = {};
  for (const row of rows) {
    if (row.email && have.has(row.email.trim().toLowerCase())) continue;
    counts[row.kind] = (counts[row.kind] ?? 0) + 1;
  }
  return counts;
}
