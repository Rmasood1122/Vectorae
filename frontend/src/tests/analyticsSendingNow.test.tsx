/** "Which campaign is sending now": every state, the error state, and the
 *  refresh interval. */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/analyticsOverview", async (original) => ({
  ...(await original<typeof import("@/lib/api/analyticsOverview")>()),
  getSendingNow: vi.fn(),
}));

import {
  getSendingNow, SENDING_NOW_REFRESH_MS, type SendingCampaign, type SendingNow,
} from "@/lib/api/analyticsOverview";
import { SendingNowPanel } from "@/components/analytics/overview/SendingNowPanel";

function row(over: Partial<SendingCampaign>): SendingCampaign {
  return {
    strategy_id: "s1", name: "Roofing audit", state: "idle", campaign_state: "active",
    last_sent_at: null, sent_today: 0, sent_recently: 0, due_now: 0, queued_next_sweep: 0,
    waiting_for_approval: 0, next_send_at: null, ...over,
  };
}

function report(campaigns: SendingCampaign[], over: Partial<SendingNow> = {}): SendingNow {
  return {
    as_of: "2026-12-02T18:10:00+00:00", timezone: "America/Chicago", timezone_source: "account",
    sweep_minutes: 30, next_sweep_at: "2026-12-02T18:34:00+00:00", last_sent_lookback_days: 30,
    approval: { required: true, status: "approved", approved_channels: ["email"] },
    total: campaigns.length, limit: 50, campaigns, ...over,
  };
}

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><SendingNowPanel /></QueryClientProvider>);
}

function rowFor(name: string) {
  return screen.getByRole("rowheader", { name }).closest("tr") as HTMLTableRowElement;
}

// Braces on purpose: a hook that RETURNS a function has it run as teardown,
// and mockReset() returns the mock itself.
beforeEach(() => { vi.mocked(getSendingNow).mockReset(); });
afterEach(() => { vi.useRealTimers(); });

describe("SendingNowPanel", () => {
  it("shows every state as words, not only as a colour", async () => {
    vi.mocked(getSendingNow).mockResolvedValue(report([
      row({ strategy_id: "a", name: "Alpha", state: "sending", sent_recently: 3, sent_today: 9,
            last_sent_at: "2026-12-02T18:05:00+00:00" }),
      row({ strategy_id: "b", name: "Bravo", state: "queued", due_now: 4, queued_next_sweep: 6,
            next_send_at: "2026-12-02T18:09:00+00:00" }),
      row({ strategy_id: "c", name: "Charlie", state: "waiting_for_approval",
            waiting_for_approval: 5 }),
      row({ strategy_id: "d", name: "Delta", state: "scheduled",
            next_send_at: "2026-12-03T15:00:00+00:00" }),
      row({ strategy_id: "e", name: "Echo", state: "paused", campaign_state: "paused_manual" }),
      row({ strategy_id: "f", name: "Foxtrot", state: "idle" }),
    ]));
    renderPanel();
    expect(await screen.findByRole("rowheader", { name: "Alpha" })).toBeInTheDocument();
    expect(within(rowFor("Alpha")).getByText("Sending")).toBeInTheDocument();
    expect(within(rowFor("Bravo")).getByText("Queued")).toBeInTheDocument();
    expect(within(rowFor("Charlie")).getByText("Waiting for approval")).toBeInTheDocument();
    expect(within(rowFor("Delta")).getByText("Scheduled")).toBeInTheDocument();
    expect(within(rowFor("Echo")).getByText("Paused")).toBeInTheDocument();
    expect(within(rowFor("Foxtrot")).getByText("Idle")).toBeInTheDocument();
  });

  it("shows last sent, sent today, due now and next send in the account's zone", async () => {
    vi.mocked(getSendingNow).mockResolvedValue(report([
      row({ name: "Alpha", state: "sending", sent_today: 9, due_now: 4,
            last_sent_at: "2026-12-02T18:05:00+00:00",
            next_send_at: "2026-12-02T18:30:00+00:00" }),
    ]));
    renderPanel();
    await screen.findByRole("rowheader", { name: "Alpha" });
    const cells = within(rowFor("Alpha")).getAllByRole("cell").map((c) => c.textContent);
    // 18:05 UTC is 12:05 PM in Chicago.
    expect(cells[1]).toMatch(/12:05/);
    expect(cells[2]).toBe("9");
    expect(cells[3]).toBe("4");
    expect(cells[4]).toMatch(/12:30/);
    expect(screen.getByText(/Times are in America\/Chicago/)).toBeInTheDocument();
  });

  it("says a campaign never sent, rather than showing a blank", async () => {
    vi.mocked(getSendingNow).mockResolvedValue(report([row({ name: "Foxtrot" })]));
    renderPanel();
    await screen.findByRole("rowheader", { name: "Foxtrot" });
    expect(within(rowFor("Foxtrot")).getByText("None in the last 30 days")).toBeInTheDocument();
    expect(within(rowFor("Foxtrot")).getByText("Nothing scheduled")).toBeInTheDocument();
  });

  it("points at the approval page when campaigns wait for today's approval", async () => {
    vi.mocked(getSendingNow).mockResolvedValue(report(
      [row({ name: "Charlie", state: "waiting_for_approval", waiting_for_approval: 5 })],
      { approval: { required: true, status: "pending", approved_channels: [] } }));
    renderPanel();
    const link = await screen.findByRole("link", { name: /approve today's sending/i });
    expect(link).toHaveAttribute("href", "/send-approval");
  });

  it("says there are no campaigns yet for an empty account", async () => {
    vi.mocked(getSendingNow).mockResolvedValue(report([]));
    renderPanel();
    expect(await screen.findByText(/No campaigns yet/)).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("shows an error, never an empty table, when the fetch fails", async () => {
    vi.mocked(getSendingNow).mockRejectedValue(new Error("server said no"));
    renderPanel();
    expect(await screen.findByRole("alert")).toHaveTextContent("server said no");
    expect(screen.queryByText(/No campaigns yet/)).not.toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("says when the list is shorter than the account's campaigns", async () => {
    vi.mocked(getSendingNow).mockResolvedValue(report([row({ name: "Alpha" })], { total: 61 }));
    renderPanel();
    expect(await screen.findByText(/Showing 1 of 61 campaigns/)).toBeInTheDocument();
  });

  it("refreshes on an interval that stays inside the route's rate limit", async () => {
    // RATE_LIMIT_GET: 300 requests a minute per account (app/config.py).
    expect(60_000 / SENDING_NOW_REFRESH_MS).toBeLessThanOrEqual(300);
    expect(SENDING_NOW_REFRESH_MS).toBeGreaterThanOrEqual(30_000);

    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.mocked(getSendingNow).mockResolvedValue(report([row({ name: "Alpha" })]));
    renderPanel();
    await waitFor(() => expect(getSendingNow).toHaveBeenCalledTimes(1));
    await act(async () => { await vi.advanceTimersByTimeAsync(SENDING_NOW_REFRESH_MS + 500); });
    await waitFor(() => expect(getSendingNow).toHaveBeenCalledTimes(2));
  });
});
