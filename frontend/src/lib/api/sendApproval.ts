import { api } from "./client";
import type { ApprovePayload, SendApprovalState } from "../sendApproval";

/** Daily send approval (docs/features/daily-send-approval.md). */

export const getSendApproval = () => api<SendApprovalState>("/send-approval/today");

/** NOTE: `body` is passed as an OBJECT. api() stringifies it itself. */
export const approveSendApproval = (payload: ApprovePayload) =>
  api<SendApprovalState>("/send-approval/approve", { method: "POST", body: payload });

export const declineSendApproval = (note?: string) =>
  api<SendApprovalState>("/send-approval/decline", {
    method: "POST", body: note ? { note } : {},
  });

// ---------------------------------------------------------------------------
// Monthly pre-authorization (Option C) — pre-authorize up to 30 days of
// automatic email sending, so the daily approval above does not need a
// person's click every single day. Email only; LinkedIn is never
// pre-authorized. Gated server-side by the `send_approval_pre_auth_enabled`
// system setting (default off) — a 422 here means an admin has not turned it
// on yet, not a client bug.
// ---------------------------------------------------------------------------

export interface PreAuthState {
  active: boolean;
  authorized_until: string | null;
  channels: string[];
}

export interface PreAuthResult {
  user_id: string;
  channels: string[];
  authorized_until: string;
  days_requested: number;
}

export const getPreAuth = () => api<PreAuthState>("/send-approval/pre-authorize");

export const createPreAuth = (days: number) =>
  api<PreAuthResult>("/send-approval/pre-authorize", { method: "POST", body: { days } });

export const cancelPreAuth = () =>
  api<void>("/send-approval/pre-authorize", { method: "DELETE" });
