/** GET /analytics/overview and GET /analytics/sending-now.
 *
 *  Every number is an aggregate the server computed; nothing here sums a
 *  paginated list (MEMORY M-97). Definitions: docs/features/analytics-overview.md. */

import type { QueueFields } from "@/lib/sendQueue";
import { api } from "./client";

export const PERIODS = [7, 30, 90] as const;
export type Period = (typeof PERIODS)[number];
export const DEFAULT_PERIOD: Period = 30;

export interface OverviewDay {
  /** A calendar day in the account's zone (`window.timezone`), YYYY-MM-DD. */
  date: string;
  /** Messages with status sent or bounced, by `sent_at`, every channel. */
  sent: number;
  /** The email part of `sent`. */
  emails_sent: number;
  /** `outcomes` rows with event = replied, by `ts`. */
  replied: number;
  /** `outcomes` rows with event = booked, by `ts`. */
  booked: number;
}

export interface OverviewTotals {
  sent: number;
  emails_sent: number;
  replied: number;
  booked: number;
  leads_added: number;
  enrolled: number;
  /** Recipients who asked not to be emailed again, in the window. */
  unsubscribed: number;
}

/**
 * Nine delivery and engagement numbers beside the totals. A rate is null when
 * nothing was sent in the window: show a dash, never 0%.
 */
export interface OverviewMetrics {
  unsubscribe_rate: number | null;
  bounced: number;
  bounce_rate: number | null;
  delivery_rejected: number;
  clicked: number;
  click_rate: number | null;
  overdue_scheduled: number;
  awaiting_review: number;
  dropped_leads: number;
}

export interface OverviewCampaign {
  strategy_id: string;
  name: string;
  campaign_state: string;
  /** Every lead of the campaign, as of now (not windowed). */
  leads_total: number;
  leads_added: number;
  enrolled: number;
  sent: number;
  replied: number;
  booked: number;
}

export interface MessageStateRow {
  key: string;
  label: string;
  count: number;
  held: boolean;
}

export interface AnalyticsOverview {
  strategy_id: string | null;
  window: {
    days: number;
    requested_days: number;
    /** The plan's analytics history in days; null = all of it. */
    history_days_limit: number | null;
    timezone: string;
    timezone_source: "account" | "calendar_availability" | "utc_fallback";
    first_day: string;
    last_day: string;
    start: string;
    end: string;
    as_of: string;
  };
  totals: OverviewTotals;
  metrics: OverviewMetrics;
  daily: OverviewDay[];
  lead_statuses: { total: number; items: { status: string; count: number }[] };
  message_states: { total: number; items: MessageStateRow[] };
  campaigns: { total: number; limit: number; items: OverviewCampaign[] };
  reply_outcomes: {
    human_replies: number;
    machine_replies: number;
    classified: number;
    unclassified: number;
    items: { label: string; count: number }[];
  };
}

export type SendingState =
  | "sending"
  | "queued"
  | "waiting_for_approval"
  | "held"
  | "scheduled"
  | "paused"
  | "idle";

export interface SendingCampaign extends QueueFields {
  strategy_id: string;
  name: string;
  state: SendingState;
  /** "no_sender": every queued message of the campaign is an email and the
   *  account has no usable email sender, so the next round can only hold
   *  them again. Null or absent otherwise. The state stays what the facts
   *  say (usually "queued"). */
  blocked?: "no_sender" | null;
  campaign_state: string;
  last_sent_at: string | null;
  sent_today: number;
  sent_recently: number;
  queued_next_sweep: number;
  waiting_for_approval: number;
}

export interface SendingNow {
  as_of: string;
  timezone: string;
  timezone_source: string;
  sweep_minutes: number;
  next_sweep_at: string;
  last_sent_lookback_days: number;
  approval: {
    required: boolean;
    status: "not_required" | "pending" | "approved" | "declined";
    approved_channels: string[];
  };
  /** Why no email can leave, in the server's words; null or absent when a
   *  sender exists or no email is queued. */
  sender_missing?: { code: string; title: string; fix: string | null; link: string | null } | null;
  total: number;
  limit: number;
  campaigns: SendingCampaign[];
}

export function overviewPath(days: number, strategyId?: string): string {
  const query = new URLSearchParams({ days: String(days) });
  if (strategyId) query.set("strategy_id", strategyId);
  return `/analytics/overview?${query.toString()}`;
}

export function getAnalyticsOverview(days: number, strategyId?: string): Promise<AnalyticsOverview> {
  return api(overviewPath(days, strategyId));
}

export function getSendingNow(): Promise<SendingNow> {
  return api("/analytics/sending-now");
}

/** How often the "Sending now" panel refetches. The route allows
 *  RATE_LIMIT_GET requests per MINUTE per account (300 by default); one a
 *  minute is far inside it, and the send path itself only moves once per
 *  sweep (`sweep_minutes`, 30 by default). */
export const SENDING_NOW_REFRESH_MS = 60_000;
