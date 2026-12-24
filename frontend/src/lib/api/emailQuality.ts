/** GET /analytics/email-quality. Definitions: docs/features/email-quality.md.
 *  A rate is null when there is nothing to divide by: show a dash, never 0%. */

import { api } from "./client";

export type PatternStatus =
  | "not_run" | "insufficient" | "no_pattern" | "applied" | "withdrawn" | "stale";

export interface PatternItem {
  key: string;
  label: string;
  /** What the evidence supports. `applied` says whether new emails follow it. */
  action: "prefer" | "avoid" | "none";
  applied: boolean;
  with_sent: number;
  with_rate: number | null;
  without_sent: number;
  without_rate: number | null;
  p_value: number;
}

interface Group { sent: number; replied: number }

export interface EmailQuality {
  window: { days: number; start: string; end: string };
  replies: {
    people_emailed: number;
    human_replies: number;
    human_reply_rate: number | null;
    auto_replies: number;
    auto_reply_rate: number | null;
  };
  spam: {
    enabled: boolean;
    checked: number;
    tagged: number;
    tagged_rate: number | null;
    fixed: number;
    held: number;
    top_reasons: { code: string; count: number }[];
    /** The whole account's, whatever the strategy. Null when Google has reported nothing recent for the account. */
    gmail_reported: { domain: string; rate: number; day: string } | null;
  };
  /** The whole account's, whatever the strategy or the days. */
  patterns: {
    enabled: boolean;
    status: PatternStatus;
    run_at: string | null;
    emails: number;
    replies: number;
    needs: { emails: number; replies: number };
    mature_days: number;
    items: PatternItem[];
    lift: { applied: Group; holdout: Group; p_value: number; worse: boolean } | null;
  };
}

export function getEmailQuality(days: number, strategyId?: string): Promise<EmailQuality> {
  const query = new URLSearchParams({ days: String(days) });
  if (strategyId) query.set("strategy_id", strategyId);
  return api(`/analytics/email-quality?${query.toString()}`);
}
