/** The Why report and delivery notices (app/api/why.py, app/api/delivery_notices.py).
 *  Every count and every sentence about a reason comes from the server. */
import { apiClient } from "./client";

/** The windows the page offers. The server takes 1 to 365, or "all". */
export const WHY_WINDOWS = [7, 30, 90, "all"] as const;
export type WhyDays = (typeof WHY_WINDOWS)[number];

export type WhyGroupKey =
  | "bounced" | "unsent" | "dropped" | "unsubscribed" | "unsubscribe_attempts";

export interface WhyReason {
  code: string;
  title: string;
  explanation: string;
  fix: string | null;
  count: number;
}

export interface WhyGroup {
  key: WhyGroupKey;
  total: number;
  reasons: WhyReason[];
}

export const NOTICE_CAUSES = {
  sender_blocked: "The other side blocked our mailbox",
  wrong_address: "The addresses were wrong",
  provider_limit: "The mail service's limit was reached",
  content_blocked: "The content was blocked",
  other: "Another reason",
} as const;
export type NoticeCause = keyof typeof NOTICE_CAUSES;

export const NOTICE_STATUSES = {
  bounced: "Bounced",
  rejected_downstream: "Refused after sending",
  failed: "Failed to send",
  sent: "Marked as sent",
} as const;
export type NoticeStatus = keyof typeof NOTICE_STATUSES;

/** Whether the server would take this row in a notice. */
export const canExplain = (row: WhyRow): row is WhyRow & { message_id: string } =>
  row.message_id !== null && row.status !== null && row.status in NOTICE_STATUSES;

export interface WhyReport {
  window: { days: number | "all"; from: string | null; to: string };
  groups: WhyGroup[];
  /** Only notices with an email in the window, counted within it. */
  notices: { id: string; title: string; note: string; cause: NoticeCause; count: number }[];
  unexplained_total: number;
}

export interface Page<T> {
  total: number;
  limit: number;
  offset: number;
  items: T[];
}

/** One email or lead, as both the report's lists and the picker show it. */
export interface WhyRow {
  /** null: the row is about a person, not one email. */
  message_id: string | null;
  /** The email's own state. A notice can explain the NOTICE_STATUSES only. */
  status: string | null;
  lead_id: string;
  name: string | null;
  company: string | null;
  email: string | null;
  subject: string | null;
  when: string | null;
  notice_id: string | null;
}

export interface WhyItem extends WhyRow {
  reason: string;
  reason_title: string;
  detail: string | null;
}

export interface NoticeCandidate extends WhyRow {
  message_id: string;
  status: NoticeStatus;
  mailbox: { label: string; kind: string; address: string | null; host: string | null; state: string };
}

export interface DeliveryNotice {
  id: string;
  title: string;
  note: string;
  cause: NoticeCause;
  /** Every email in the notice, whatever the window. */
  count: number;
  created_at: string;
  updated_at: string;
}

export interface NoticeFilter {
  sending_host_contains?: string;
  mailbox_domain?: string;
  /** 2026-12-01: whole days in the account's time zone, both ends included. */
  sent_from: string;
  sent_to: string;
  statuses: NoticeStatus[];
}

/** The most emails that can be named one by one; a filter may match more. */
export const MAX_TICKED = 500;
export type NoticeSelection = { message_ids: string[] } | { filter: NoticeFilter };
export type NoticeText = Pick<DeliveryNotice, "title" | "note" | "cause">;

export interface NoticeResult {
  dry_run: boolean;
  /** Emails that would be, or were, added. */
  count: number;
  matched: number;
  already_covered: number;
  message: string;
  sample: NoticeCandidate[];
  notice: DeliveryNotice | null;
}

export interface WhyItemsQuery {
  group?: WhyGroupKey;
  reason?: string;
  notice_id?: string;
  days: WhyDays;
}

const query = (values: Record<string, string | number | string[] | undefined>) => {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    for (const one of Array.isArray(value) ? value : [value]) {
      if (one !== undefined && one !== "") params.append(key, String(one));
    }
  }
  return params.toString();
};

const NOTICES = "/delivery-notices";

export const whyApi = {
  report: (days: WhyDays) => apiClient.get<WhyReport>(`/why?${query({ days })}`),
  items: (what: WhyItemsQuery, limit: number, offset: number) =>
    apiClient.get<Page<WhyItem>>(`/why/items?${query({ ...what, limit, offset })}`),
  honour: (leadId: string) =>
    apiClient.post<{ already_unsubscribed: boolean }>(`/why/unsubscribe-attempts/${leadId}/honour`),
  notices: (limit: number, offset: number) =>
    apiClient.get<Page<DeliveryNotice>>(`${NOTICES}?${query({ limit, offset })}`),
  candidates: (filter: NoticeFilter, limit: number, offset: number) =>
    apiClient.get<Page<NoticeCandidate>>(`${NOTICES}/candidates?${query({ ...filter, limit, offset })}`),
  createNotice: (text: NoticeText, selection: NoticeSelection, dryRun: boolean) =>
    apiClient.post<NoticeResult>(NOTICES, { ...text, ...selection, dry_run: dryRun }),
  updateNotice: (id: string, changes: Partial<NoticeText>) =>
    apiClient.patch<DeliveryNotice>(`${NOTICES}/${id}`, changes),
  deleteNotice: (id: string) => apiClient.delete(`${NOTICES}/${id}`),
  removeFromNotice: (id: string, messageId: string) =>
    apiClient.delete(`${NOTICES}/${id}/messages/${messageId}`),
};
