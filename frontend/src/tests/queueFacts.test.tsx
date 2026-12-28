/** What waits to be sent, in the same words on both panels
 *  (docs/features/dashboard-queue-truth.md). */
import { describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";

vi.mock("@/lib/api/analyticsOverview", async (original) => ({
  ...(await original<typeof import("@/lib/api/analyticsOverview")>()), getSendingNow: vi.fn(),
}));
vi.mock("@/lib/api/autopilot", async (original) => ({
  ...(await original<typeof import("@/lib/api/autopilot")>()), getSendDiagnostics: vi.fn(),
}));

import { getSendingNow, type SendingCampaign, type SendingNow } from "@/lib/api/analyticsOverview";
import { getSendDiagnostics } from "@/lib/api/autopilot";
import { SendingNowPanel } from "@/components/analytics/overview/SendingNowPanel";
import { SendDiagnosticsPanel } from "@/components/strategy/SendDiagnosticsPanel";
import { campaignLine } from "@/components/templates/home/HomeA";
import { diagnosticsHeadline, type Diagnostics } from "@/lib/autopilot";
import type { QueueFields } from "@/lib/sendQueue";

const why = (code: string, title: string, count: number | null, fix: string | null = null) =>
  ({ code, title, explanation: `${title} explained`, fix, count });

const EMPTY: QueueFields = {
  due_now: 0, overdue: 0, oldest_overdue_at: null, put_off: 0, put_off_reasons: [], held: 0,
  held_reasons: [], paused: 0, planned: 0, next_send_at: null, next_send_reason: null,
};
const LATE: QueueFields = {
  ...EMPTY, due_now: 9, overdue: 7, oldest_overdue_at: "2026-12-23T15:00:00+00:00",
  put_off: 3, put_off_reasons: [why("send_window", "Outside sending hours", 3)],
  held: 2, held_reasons: [why("copy_signoff", "No name to sign with", 2, "Set a display name.")],
  next_send_at: "2026-12-28T18:34:00+00:00",
};

const campaign = (queue: Partial<QueueFields>, over: Partial<SendingCampaign> = {}): SendingCampaign => ({
  strategy_id: "s1", name: "Roofers", state: "queued", campaign_state: "active", last_sent_at: null,
  sent_today: 0, sent_recently: 0, queued_next_sweep: 0, waiting_for_approval: 0, ...EMPTY, ...queue, ...over,
});

const inClient = (ui: ReactNode) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);

async function sendingNow(c: SendingCampaign) {
  vi.mocked(getSendingNow).mockResolvedValue({
    as_of: "2026-12-28T18:10:00+00:00", timezone: "America/Chicago", timezone_source: "account",
    sweep_minutes: 30, next_sweep_at: "2026-12-28T18:34:00+00:00", last_sent_lookback_days: 30,
    approval: { required: false, status: "not_required", approved_channels: [] },
    total: 1, limit: 50, campaigns: [c],
  } as SendingNow);
  inClient(<SendingNowPanel />);
  return (await screen.findByRole("rowheader", { name: "Roofers" })).closest("tr") as HTMLElement;
}

async function diagnosis(queue: QueueFields, sending = true) {
  vi.mocked(getSendDiagnostics).mockResolvedValue({
    sending, general: [], verified_leads_not_enrolled: 0,
    channels: [{ channel: "email", label: "Email", sending, scheduled: 9, reasons: [], ...queue }],
  });
  inClient(<SendDiagnosticsPanel strategyId="s1" />);
  return screen.findByRole("region", { name: "Why isn't this sending?" });
}

describe("late mail", () => {
  it("is said on both panels, with how old it is and what happens next", async () => {
    const row = await sendingNow(campaign(LATE));
    for (const where of [row, await diagnosis(LATE)]) {
      expect(where).toHaveTextContent(/7 late/);
      expect(where).toHaveTextContent(/waiting since .*Dec 23/);
      expect(where).toHaveTextContent(/Next try .*Dec 28/);
      expect(where).toHaveTextContent("Outside sending hours (3)");
      expect(where).toHaveTextContent("No name to sign with (2)");
      expect(where).toHaveTextContent("Set a display name.");
    }
  });

  it("is not called fine by the headline", () => {
    const d = (queue: QueueFields): Diagnostics => ({
      sending: true, general: [], verified_leads_not_enrolled: 0,
      channels: [{ channel: "email", label: "Email", sending: true, scheduled: 9, reasons: [], ...queue }] });
    expect(diagnosticsHeadline(d(LATE))).toBe("Sending is set up, but 7 messages are late.");
    expect(diagnosticsHeadline(d(EMPTY))).toMatch(/Nothing is stopping/);
  });
});

describe("next send", () => {
  const PAUSED = { ...EMPTY, paused: 4, next_send_reason: why("campaign_paused_you", "You paused this campaign", 4) };

  it("gives the reason and no date for a paused campaign", async () => {
    const row = await sendingNow(campaign(PAUSED, { state: "paused" }));
    for (const where of [row, await diagnosis(PAUSED, false)]) {
      expect(where).toHaveTextContent("You paused this campaign");
      expect(where).not.toHaveTextContent(/Next try|Nothing scheduled/);
    }
  });

  it("is a plain date when nothing is due", async () => {
    const planned = { ...EMPTY, planned: 1, next_send_at: "2026-12-29T15:00:00+00:00" };
    const row = await sendingNow(campaign(planned, { state: "scheduled" }));
    for (const where of [row, await diagnosis(planned)]) {
      expect(where).toHaveTextContent(/Dec 29/);
      expect(where).not.toHaveTextContent(/Next try|late/);
    }
  });

  it("says so when the queue is empty", async () => {
    expect(await sendingNow(campaign(EMPTY, { state: "idle" }))).toHaveTextContent("Nothing scheduled");
  });

  it("has a state of its own when every message waits for a person", async () => {
    const row = await sendingNow(campaign({ ...LATE, due_now: 0, overdue: 0, next_send_at: null,
      next_send_reason: LATE.held_reasons[0] }, { state: "held" }));
    expect(within(row).getByText("On hold")).toHaveAttribute("title", expect.stringMatching(/waits for you/));
  });

  it("still works with a server that does not send the new fields yet", async () => {
    const old = campaign({ due_now: 4, next_send_at: "2026-12-29T15:00:00+00:00" });
    for (const key of ["put_off_reasons", "held_reasons", "overdue", "next_send_reason"] as const) {
      delete (old as Partial<SendingCampaign>)[key];
    }
    expect(await sendingNow(old)).toHaveTextContent(/Dec 29/);
  });
});

describe("the home page's line for a campaign", () => {
  it.each([
    [campaign(LATE), "7 late, next try"],
    [campaign({ ...EMPTY, next_send_reason: why("no_mailbox", "No mailbox can send", 2) }), "No mailbox can send"],
    [campaign(EMPTY), "Nothing queued"],
  ])("tells late, blocked and empty apart", (c, line) => {
    expect(campaignLine(c)).toContain(line);
  });
});
