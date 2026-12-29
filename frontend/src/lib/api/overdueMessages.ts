/** Emails whose time has passed, and giving them a new one (app/api/overdue_messages.py). */
import { apiClient } from "./client";

export interface OverdueMessage {
  message_id: string;
  lead_id: string;
  lead_name: string | null;
  lead_email: string | null;
  company: string | null;
  strategy_id: string;
  strategy_name: string | null;
  sequence_id: string;
  sequence_name: string | null;
  channel: string;
  step_no: number;
  subject: string | null;
  scheduled_at: string;
}

export interface OverdueList {
  items: OverdueMessage[];
  total: number;
  limit: number;
  offset: number;
  /** When the next sending round starts. */
  next_sweep_at: string | null;
}

export interface RescheduleRequest {
  /** Null with all_overdue. */
  message_ids: string[] | null;
  all_overdue: boolean;
  strategy_id: string | null;
  /** ISO with an offset. */
  start_at: string;
  spacing_minutes: number;
}

export interface RescheduleResult {
  rescheduled: number;
  skipped: number;
  remaining: number;
  first_at: string | null;
  last_at: string | null;
}

/** The server moves at most this many in one request. */
export const MAX_RESCHEDULE = 500;

const PATH = "/overdue-messages";

export const overdueHref = (strategyId?: string) =>
  (strategyId ? `/overdue?strategy=${encodeURIComponent(strategyId)}` : "/overdue");

export const overdueApi = {
  list: ({ strategyId, limit, offset }: { strategyId?: string; limit: number; offset: number }) => {
    const query = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (strategyId) query.set("strategy_id", strategyId);
    return apiClient.get<OverdueList>(`${PATH}?${query}`);
  },
  reschedule: (body: RescheduleRequest) => apiClient.post<RescheduleResult>(`${PATH}/reschedule`, body),
};
