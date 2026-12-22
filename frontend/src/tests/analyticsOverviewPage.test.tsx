/** The Analytics page: the period and campaign filters change the query, a
 *  failed fetch is an error (never an empty chart), an account with nothing
 *  reads "No data yet", and the page forgets its filter when the session ends. */
import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("recharts", async (original) => {
  const actual = await original<typeof import("recharts")>();
  return {
    ...actual,
    ResponsiveContainer: ({ children }: { children: React.ReactElement }) => (
      <div>{React.cloneElement(children, { width: 800, height: 300 })}</div>
    ),
  };
});
vi.mock("@/lib/api/analyticsOverview", async (original) => ({
  ...(await original<typeof import("@/lib/api/analyticsOverview")>()),
  getAnalyticsOverview: vi.fn(),
  getSendingNow: vi.fn(),
}));
vi.mock("@/lib/api/strategies", () => ({ listStrategies: vi.fn() }));
vi.mock("@/lib/api/hooks", () => ({
  useAnalytics: () => ({ data: undefined, isLoading: false, error: null }),
}));
// The per-campaign panels below the overview have their own tests.
vi.mock("@/components/analytics/BenchmarkPanel", () => ({ BenchmarkPanel: () => null }));
vi.mock("@/components/analytics/ReplyQualityPanel", () => ({ ReplyQualityPanel: () => null }));
vi.mock("@/components/analytics/CompletionPanel", () => ({ CompletionPanel: () => null }));
vi.mock("@/components/analytics/AttributionPanel", () => ({ AttributionPanel: () => null }));
vi.mock("@/components/strategies/MultiVariateResults", () => ({ MultiVariateResults: () => null }));

import {
  getAnalyticsOverview, getSendingNow, type AnalyticsOverview, type OverviewMetrics,
} from "@/lib/api/analyticsOverview";
import { listStrategies } from "@/lib/api/strategies";
import { SESSION_ENDED_EVENT } from "@/lib/sessionEvents";
import AnalyticsPage from "@/app/(app)/analytics/page";

const ZERO_METRICS: OverviewMetrics = {
  unsubscribe_rate: null, bounced: 0, bounce_rate: null, delivery_rejected: 0,
  clicked: 0, click_rate: null, overdue_scheduled: 0, awaiting_review: 0, dropped_leads: 0,
};

function overview(over: Partial<AnalyticsOverview> = {}): AnalyticsOverview {
  return {
    strategy_id: null,
    window: {
      days: 30, requested_days: 30, history_days_limit: null, timezone: "America/Chicago",
      timezone_source: "account", first_day: "2026-11-03", last_day: "2026-12-02",
      start: "2026-11-03T06:00:00+00:00", end: "2026-12-03T06:00:00+00:00",
      as_of: "2026-12-02T18:00:00+00:00",
    },
    totals: { sent: 23, emails_sent: 21, replied: 5, booked: 1, leads_added: 40, enrolled: 30,
      unsubscribed: 0 },
    metrics: ZERO_METRICS,
    daily: [
      { date: "2026-12-01", sent: 12, emails_sent: 10, replied: 3, booked: 1 },
      { date: "2026-12-02", sent: 11, emails_sent: 11, replied: 2, booked: 0 },
    ],
    lead_statuses: { total: 60, items: [{ status: "verified", count: 20 },
                                        { status: "contacted", count: 40 }] },
    message_states: { total: 30, items: [
      { key: "scheduled", label: "Scheduled", count: 7, held: false },
      { key: "sent", label: "Sent", count: 23, held: false }] },
    campaigns: { total: 1, limit: 50, items: [{
      strategy_id: "s1", name: "Roofing audit", campaign_state: "active", leads_total: 60,
      leads_added: 40, enrolled: 30, sent: 23, replied: 5, booked: 1 }] },
    reply_outcomes: { human_replies: 0, machine_replies: 0, classified: 0, unclassified: 0,
                      items: [] },
    ...over,
  };
}

const EMPTY = overview({
  totals: { sent: 0, emails_sent: 0, replied: 0, booked: 0, leads_added: 0, enrolled: 0,
    unsubscribed: 0 },
  metrics: ZERO_METRICS,
  daily: [{ date: "2026-12-02", sent: 0, emails_sent: 0, replied: 0, booked: 0 }],
  lead_statuses: { total: 0, items: [] },
  message_states: { total: 0, items: [] },
  campaigns: { total: 0, limit: 50, items: [] },
});

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><AnalyticsPage /></QueryClientProvider>);
}

beforeEach(() => {
  vi.mocked(getAnalyticsOverview).mockReset().mockResolvedValue(overview());
  vi.mocked(getSendingNow).mockReset().mockResolvedValue({
    as_of: "2026-12-02T18:10:00+00:00", timezone: "UTC", timezone_source: "utc_fallback",
    sweep_minutes: 30, next_sweep_at: "2026-12-02T18:34:00+00:00", last_sent_lookback_days: 30,
    approval: { required: false, status: "not_required", approved_channels: [] },
    total: 0, limit: 50, campaigns: [],
  });
  vi.mocked(listStrategies).mockReset().mockResolvedValue([
    { id: "s1", product_name: "Roofing audit" }, { id: "s2", product_name: "HVAC tune-up" },
  ] as never);
});

describe("Analytics page", () => {
  it("asks for 30 days of every campaign first, and draws the four charts", async () => {
    renderPage();
    expect(await screen.findByRole("img", { name: /per day/i })).toBeInTheDocument();
    expect(getAnalyticsOverview).toHaveBeenCalledWith(30, undefined);
    expect(screen.getByRole("img", { name: /campaigns compared/i })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /leads by status/i })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /messages by current state/i })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: /sending now/i })).toBeInTheDocument();
  });

  it("the period selector changes the query", async () => {
    renderPage();
    await screen.findByRole("img", { name: /per day/i });
    fireEvent.click(screen.getByRole("button", { name: "7 days" }));
    await waitFor(() => expect(getAnalyticsOverview).toHaveBeenLastCalledWith(7, undefined));
    expect(screen.getByRole("button", { name: "7 days" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByRole("button", { name: "90 days" }));
    await waitFor(() => expect(getAnalyticsOverview).toHaveBeenLastCalledWith(90, undefined));
  });

  it("the campaign filter changes the query", async () => {
    renderPage();
    await screen.findByRole("option", { name: "HVAC tune-up" });
    fireEvent.change(screen.getByLabelText("Campaign"), { target: { value: "s2" } });
    await waitFor(() => expect(getAnalyticsOverview).toHaveBeenLastCalledWith(30, "s2"));
    fireEvent.change(screen.getByLabelText("Campaign"), { target: { value: "" } });
    await waitFor(() => expect(getAnalyticsOverview).toHaveBeenLastCalledWith(30, undefined));
  });

  it("a failed fetch is an error, never an empty chart", async () => {
    vi.mocked(getAnalyticsOverview).mockRejectedValue(new Error("boom from the server"));
    renderPage();
    expect(await screen.findByText("boom from the server")).toBeInTheDocument();
    expect(screen.queryByRole("img", { name: /per day/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/No data yet/)).not.toBeInTheDocument();
  });

  it("an account with nothing reads No data yet, with no chart of zeros", async () => {
    vi.mocked(getAnalyticsOverview).mockResolvedValue(EMPTY);
    renderPage();
    expect((await screen.findAllByText(/No data yet/)).length).toBeGreaterThan(0);
    expect(screen.queryByRole("img", { name: /per day/i })).not.toBeInTheDocument();
  });

  it("says when the plan shortened the period", async () => {
    vi.mocked(getAnalyticsOverview).mockResolvedValue(overview({
      window: { ...overview().window, days: 30, requested_days: 90, history_days_limit: 30 },
    }));
    renderPage();
    expect(await screen.findByText(/Your plan includes 30 days of analytics history/))
      .toBeInTheDocument();
  });

  it("forgets the chosen campaign when the session ends", async () => {
    renderPage();
    await screen.findByRole("option", { name: "HVAC tune-up" });
    fireEvent.change(screen.getByLabelText("Campaign"), { target: { value: "s2" } });
    fireEvent.click(screen.getByRole("button", { name: "7 days" }));
    await waitFor(() => expect(getAnalyticsOverview).toHaveBeenLastCalledWith(7, "s2"));
    act(() => { window.dispatchEvent(new Event(SESSION_ENDED_EVENT)); });
    await waitFor(() => expect(screen.getByLabelText("Campaign")).toHaveValue(""));
    expect(screen.getByRole("button", { name: "30 days" })).toHaveAttribute("aria-pressed", "true");
  });

  it("keeps the links to the revenue and usage sub-pages", async () => {
    renderPage();
    expect(screen.getByRole("link", { name: /Revenue/ })).toHaveAttribute("href", "/analytics/revenue");
    expect(screen.getByRole("link", { name: /Usage/ })).toHaveAttribute("href", "/analytics/usage");
  });
});
