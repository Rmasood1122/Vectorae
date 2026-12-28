/** Emails whose sending broke off (app/api/interrupted_sends.py). */
import { apiClient } from "./client";

export interface InterruptedSend {
  message_id: string;
  state: "interrupted" | "unconfirmed" | "retries_used_up";
  /** What is known, in the server's words. */
  explanation: string;
  may_have_gone_out: boolean;
  can_mark_went_out: boolean;
  can_send_again: boolean;
  lead_id: string;
  lead_name: string | null;
  lead_email: string | null;
  company: string | null;
  strategy_id: string;
  sequence_id: string;
  sequence_name: string | null;
  channel: string;
  step_no: number;
  subject: string | null;
  /** The mailbox it was being sent from. */
  mailbox: string | null;
  stopped_at: string;
  detail: string | null;
}

export interface InterruptedAnswer {
  message_id: string;
  status: string;
  note?: string;
}

const PATH = "/interrupted-sends";

export const interruptedApi = {
  list: () => apiClient.get<{ items: InterruptedSend[]; total: number; limit: number }>(PATH),
  wentOut: (id: string) => apiClient.post<InterruptedAnswer>(`${PATH}/${id}/went-out`),
  sendAgain: (id: string) => apiClient.post<InterruptedAnswer>(`${PATH}/${id}/send-again`),
};
