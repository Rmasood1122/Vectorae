import { api } from "./client";
import type { ReviewMailbox, SendReviewItem } from "../sendReview";

/** Part 1 Feature 5 — the human review queue for high-risk sends. */

export interface SendReviewQueue {
  total: number;
  limit: number;
  offset: number;
  status: string;
  /** The active custom mailboxes a reviewer may choose from. */
  mailboxes?: ReviewMailbox[];
  /** The executive hold is off until then; null = it is on. */
  vip_hold_paused_until?: string | null;
  items: SendReviewItem[];
}

export const listSendReviews = (status: "pending" | "approved" | "rejected" | "all" = "pending") =>
  api<SendReviewQueue>(`/send-reviews?status=${status}`);

export const countSendReviews = () =>
  api<{ pending: number }>("/send-reviews/count");

export const getSendReview = (id: string) =>
  api<SendReviewItem>(`/send-reviews/${id}`);

/** NOTE: `body` is passed as an OBJECT. api() stringifies it itself — passing
 *  JSON.stringify here would send a JSON *string* and FastAPI would answer
 *  422. See the fixed-bug note at the bottom of ./client.ts. */
export const approveSendReview = (
  id: string, payload: { note?: string; subject?: string; body?: string; sender_account_id?: string } = {},
) => api<SendReviewItem>(`/send-reviews/${id}/approve`, {
  method: "POST", body: payload,
});

export const rejectSendReview = (id: string, note: string) =>
  api<SendReviewItem>(`/send-reviews/${id}/reject`, { method: "POST", body: { note } });

/** Approve many held messages at once, as the reviewer read them in the queue
 *  (no edit — editing is per-message). Answers a per-id outcome rather than
 *  failing the whole call on one bad id. `body` is an OBJECT; see the note
 *  above. */
export interface BulkApproveResult {
  requested: number;
  approved: number;
  already_decided: number;
  not_found: number;
  /** Still tagged by the spam gate; left pending for an edit. */
  tagged_as_spam: number;
  items: { review_id: string; outcome: string; status?: string }[];
}

export const bulkApproveSendReviews = (reviewIds: string[]) =>
  api<BulkApproveResult>("/send-reviews/bulk-approve", {
    method: "POST", body: { review_ids: reviewIds },
  });

/** Switch the executive hold off for `days` days (it returns by itself), or
 *  back on now with 0. */
export const pauseVipHold = (days: number) =>
  api<{ vip_hold_paused_until: string | null }>("/send-reviews/vip-pause", {
    method: "POST", body: { days },
  });
