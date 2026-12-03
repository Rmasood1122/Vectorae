/** The "Needs approval" tab (docs/features/needs-approval-tab.md).
 *
 *  GET /pending is read-only. An item is approved through the EXISTING route
 *  its `approve` descriptor names -- there is no approve route of the tab's
 *  own, and no bulk approve. */
import { api } from "./client";

/** The ONE list of category keys: the type, the labels and the page all read
 *  it. Mirrors app/services/pending_items.py CATEGORIES key for key, in the
 *  same (display) order -- src/tests/pendingApi.test.ts pins it. */
export const PENDING_CATEGORIES = [
  "send_approval",
  "send_review",
  "copy_guard_hold",
  "held_message",
  "flagged_lead",
  "reply_draft",
  "sequence_approval",
  "autopilot_hold",
  "mailbox_inactive",
  "inbox_reply",
  "linkedin_task",
] as const;

export type PendingCategory = (typeof PENDING_CATEGORIES)[number];

export const PENDING_CATEGORY_LABELS: Record<PendingCategory, string> = {
  send_approval: "Today's automatic sending",
  send_review: "Messages held for your review",
  copy_guard_hold: "Held by a copy check",
  held_message: "Messages that will not send",
  flagged_lead: "Flagged leads",
  reply_draft: "Drafted replies",
  sequence_approval: "Sequence launches",
  autopilot_hold: "Autopilot waiting for you",
  mailbox_inactive: "No active SMTP mailbox",
  inbox_reply: "Replies waiting for an answer",
  linkedin_task: "LinkedIn tasks",
};

/** What the link says for an item that is handled on another page. */
export const PENDING_LINK_LABELS: Record<PendingCategory, string> = {
  send_approval: "Open send approval",
  send_review: "Read and edit",
  copy_guard_hold: "Edit the step brief",
  held_message: "See what is held",
  flagged_lead: "Review flagged leads",
  reply_draft: "Open the conversation",
  sequence_approval: "Open approvals",
  autopilot_hold: "Open the strategy",
  // Settings > Integrations lists switched-off mailboxes under "Not sending"
  // and can switch one back on (SmtpAccountsCard.tsx).
  mailbox_inactive: "Open email settings",
  inbox_reply: "Open the conversation",
  linkedin_task: "Open LinkedIn tasks",
};

/** How to approve an item in place: an existing route, called as given. */
export interface PendingApprove {
  method: string;
  path: string;
  body: Record<string, unknown>;
}

export interface PendingItem {
  /** Stable across refetches: `<category>:<row id>`. */
  id: string;
  category: PendingCategory;
  title: string;
  detail: string;
  /** Same text as `detail` (the field's earlier name). */
  description: string;
  created_at: string | null;
  /** The page where this item is handled. */
  action_url: string;
  /** null = not approvable here; use `action_url`. Also null when the route
   *  would refuse THIS caller (see `approve_blocked`). */
  approve: PendingApprove | null;
  /** Why this caller gets no inline approve (the route's own sentence), or
   *  null. Set for a role the approve route refuses. */
  approve_blocked?: string | null;
  /** send_review only: the copy the approval would send. The body is an
   *  excerpt; `body_truncated` says when the review page has more. */
  subject?: string | null;
  body_excerpt?: string | null;
  body_truncated?: boolean;
  /** Summary items (held_message, flagged_lead, autopilot_hold, and the one
   *  mailbox_inactive item): how many rows the one item stands for. */
  count?: number;
}

export interface PendingResponse {
  categories: PendingCategory[];
  items: PendingItem[];
  summary: {
    total: number;
    /** TOTAL per category -- `items` is capped per category, so this can be
     *  larger than the number of rows listed. */
    by_category: Record<PendingCategory, number>;
  };
}

export const pendingApi = {
  list: () => api<PendingResponse>("/pending"),
  /** Approve one item through the route the server named for it. */
  approve: async (item: PendingItem): Promise<unknown> => {
    if (!item.approve) throw new Error("This item cannot be approved here.");
    return api<unknown>(item.approve.path, { method: item.approve.method, body: item.approve.body });
  },
};
