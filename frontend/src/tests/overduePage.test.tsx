/** Late emails: see them and give them a new time. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";

const address = vi.hoisted(() => ({ query: "" }));
vi.mock("next/navigation", async (original) => ({
  ...(await original<typeof import("next/navigation")>()),
  useSearchParams: () => new URLSearchParams(address.query),
}));
vi.mock("@/lib/api/overdueMessages", async (original) => ({
  ...(await original<typeof import("@/lib/api/overdueMessages")>()),
  overdueApi: { list: vi.fn(), reschedule: vi.fn() },
}));

import Page from "@/app/(app)/overdue/page";
import { DeliveryMetrics } from "@/components/analytics/overview/DeliveryMetrics";
import { LateText } from "@/components/analytics/QueueFacts";
import { NAV } from "@/components/shell/nav";
import { moreGroups } from "@/components/templates/pages";
import { ToastProvider } from "@/components/ui/toast";
import { overdueApi, type OverdueMessage } from "@/lib/api/overdueMessages";
import { fromLocalInput, nextFullHour, toLocalInput, toOffsetIso } from "@/lib/localTime";

const mail = (n: number, over: Partial<OverdueMessage> = {}): OverdueMessage => ({
  message_id: `m${n}`, lead_id: `l${n}`, lead_name: `Sam Sample ${n}`, lead_email: `sam${n}@example.com`,
  company: "Sample Co", strategy_id: "s1", strategy_name: "Roofers", sequence_id: "q1",
  sequence_name: "First contact", channel: "email", step_no: 2, subject: "A question",
  scheduled_at: "2026-12-23T15:00:00+00:00", ...over,
});
const many = (total: number) => vi.mocked(overdueApi.list).mockImplementation(async ({ limit, offset }) => ({
  items: Array.from({ length: Math.max(0, Math.min(limit, total - offset)) }, (_, i) => mail(offset + i + 1)),
  total, limit, offset, next_sweep_at: "2026-12-29T18:34:00+00:00",
}));
const RESULT = { rescheduled: 2, skipped: 0, remaining: 0,
  first_at: "2030-01-08T15:00:00+00:00", last_at: "2030-01-08T15:02:00+00:00" };

let client: QueryClient;
const inClient = (ui: ReactNode) => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><ToastProvider>{ui}</ToastProvider></QueryClientProvider>);
};
const open = () => inClient(<Page />);
const button = (name: RegExp) => screen.getByRole("button", { name });
const box = (n: number) => screen.findByRole("checkbox", { name: new RegExp(`Sam Sample ${n},`) });
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const sent = () => vi.mocked(overdueApi.reschedule).mock.calls[0][0];

beforeEach(() => {
  address.query = "";
  vi.mocked(overdueApi.list).mockReset();
  vi.mocked(overdueApi.reschedule).mockReset().mockResolvedValue(RESULT);
  many(3);
});
afterEach(() => vi.unstubAllEnvs());

describe("the list", () => {
  it("shows who, which campaign and step, and when it was due", async () => {
    open();
    const [row] = await screen.findAllByRole("listitem");
    for (const text of ["Sam Sample 1", "Sample Co", "A question", "Step 2 of Roofers, First contact"]) {
      expect(row).toHaveTextContent(text);
    }
    expect(row).toHaveTextContent(/Was due Dec 23, 2026/);
  });

  it("shows a row that has no names", async () => {
    vi.mocked(overdueApi.list).mockResolvedValue({ items: [mail(1, { lead_name: null, lead_email: null,
      company: null, subject: null, strategy_name: null, sequence_name: null })],
      total: 1, limit: 25, offset: 0, next_sweep_at: null });
    open();
    expect(await screen.findByRole("listitem")).toHaveTextContent(/No name recorded.*Step 2.*Was due/);
    expect(document.body).not.toHaveTextContent("null");
  });

  it("says so when nothing is late", async () => {
    many(0);
    open();
    expect(await screen.findByText(/No late emails/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Reschedule/ })).not.toBeInTheDocument();
  });

  it("shows an error, not an empty list, and tries again", async () => {
    vi.mocked(overdueApi.list).mockRejectedValueOnce(new Error("Could not reach the server"));
    open();
    fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await box(1)).toBeInTheDocument();
    expect(screen.queryByText(/No late emails/)).not.toBeInTheDocument();
  });

  it("keeps the real total and the selection on every page", async () => {
    many(60);
    open();
    fireEvent.click(await box(1));
    expect(screen.getByText("1 to 25 of 60 late emails")).toBeInTheDocument();
    fireEvent.click(button(/^Next/));
    expect(await screen.findByText("26 to 50 of 60 late emails")).toBeInTheDocument();
    fireEvent.click(await box(30));
    expect(screen.getByText("2 selected")).toBeInTheDocument();
    fireEvent.click(button(/^Next/));
    expect(await screen.findByText("51 to 60 of 60 late emails")).toBeInTheDocument();
    expect(button(/^Next/)).toBeDisabled();
    fireEvent.click(button(/^Reschedule/));
    await waitFor(() => expect(sent().message_ids).toEqual(["m1", "m30"]));
  });

  it("asks for one campaign only, and offers a way back", async () => {
    address.query = "strategy=s1";
    open();
    fireEvent.click(await box(1));
    expect(overdueApi.list).toHaveBeenCalledWith({ strategyId: "s1", limit: 25, offset: 0 });
    expect(screen.getByText(/Only Roofers is shown/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Show all campaigns" })).toHaveAttribute("href", "/overdue");
    fireEvent.click(button(/^Reschedule/));
    await waitFor(() => expect(sent().strategy_id).toBe("s1"));
  });

  it("forgets the selection when the campaign changes", async () => {
    address.query = "strategy=s1";
    const view = open();
    fireEvent.click(await box(1));
    address.query = "";
    view.rerender(<QueryClientProvider client={client}><ToastProvider><Page /></ToastProvider></QueryClientProvider>);
    expect(await screen.findByText("Nothing selected")).toBeInTheDocument();
  });
});

describe("rescheduling", () => {
  it("cannot start with nothing selected or a wrong field", async () => {
    open();
    await box(1);
    expect(button(/^Reschedule/)).toBeDisabled();
    fireEvent.click(await box(1));
    expect(button(/^Reschedule/)).toBeEnabled();
    for (const wrong of ["0", "121", "", "1.5"]) {
      type("Minutes between emails", wrong);
      expect(button(/^Reschedule/)).toBeDisabled();
    }
    type("Minutes between emails", "120");
    expect(button(/^Reschedule/)).toBeEnabled();
    type("Start", "2020-01-01T10:00");
    expect(button(/^Reschedule/)).toBeDisabled();
    expect(screen.getByLabelText("Start")).toHaveAccessibleDescription(/has passed/);
    type("Start", "");
    expect(button(/^Reschedule/)).toBeDisabled();
  });

  it("sends the ticked emails once, with the offset of the browser's zone", async () => {
    vi.stubEnv("TZ", "America/New_York");
    open();
    fireEvent.click(await box(1));
    fireEvent.click(await box(3));
    type("Start", "2030-07-09T15:00");
    type("Minutes between emails", "22");
    expect(screen.getByTestId("reschedule-preview")).toHaveTextContent(
      "2 emails, from Tue, Jul 9, 3:00 PM to Tue, Jul 9, 3:22 PM (America/New_York time).");
    fireEvent.click(button(/^Reschedule/));
    fireEvent.click(button(/^(Reschedule|Moving)/));
    await screen.findAllByText(/Moved 2 emails/);
    expect(overdueApi.reschedule).toHaveBeenCalledTimes(1);
    expect(sent()).toEqual({ message_ids: ["m1", "m3"], all_overdue: false, strategy_id: null,
      start_at: "2030-07-09T15:00:00-04:00", spacing_minutes: 22 });
    expect(screen.getByText("Nothing selected")).toBeInTheDocument();
  });

  it("selects this page only with the page checkbox", async () => {
    many(60);
    open();
    fireEvent.click(await screen.findByRole("checkbox", { name: "Select all 25 on this page" }));
    fireEvent.click(button(/^Reschedule/));
    await waitFor(() => expect(sent().message_ids).toHaveLength(25));
    expect(sent().all_overdue).toBe(false);
  });

  it("selects every late email and says how many are moved at a time", async () => {
    many(620);
    open();
    fireEvent.click(await screen.findByRole("button", { name: "Select all 620 late emails" }));
    expect(screen.getByTestId("reschedule-preview")).toHaveTextContent(/^500 emails, from/);
    expect(screen.getByText(/The other 120 stay late/)).toBeInTheDocument();
    fireEvent.click(button(/^Reschedule 500/));
    await waitFor(() => expect(sent()).toMatchObject({ message_ids: null, all_overdue: true }));
  });

  it("stops meaning all of them when one is taken out", async () => {
    many(60);
    open();
    fireEvent.click(await screen.findByRole("button", { name: "Select all 60 late emails" }));
    fireEvent.click(await box(2));
    expect(screen.getByText("24 selected")).toBeInTheDocument();
    fireEvent.click(button(/^Reschedule/));
    await waitFor(() => expect(sent().all_overdue).toBe(false));
    expect(sent().message_ids).not.toContain("m2");
  });

  it("says what was moved, skipped and left, and reads the counts again", async () => {
    vi.mocked(overdueApi.reschedule).mockResolvedValue({ ...RESULT, rescheduled: 12, skipped: 3, remaining: 40 });
    open();
    fireEvent.click(await box(1));
    const reread = vi.spyOn(client, "invalidateQueries");
    fireEvent.click(button(/^Reschedule/));
    const line = (await screen.findByText(/^3 had already gone out or were moved/)).parentElement as HTMLElement;
    expect(line).toHaveTextContent(/Moved 12 emails\. First goes at .*Jan 8.*, last at .*Jan 8/);
    expect(line).toHaveTextContent("40 emails are still late");
    expect(line).toHaveTextContent(/Every sending check still applies/);
    expect(line.closest('[role="status"]')).not.toBeNull();
    const keys = reread.mock.calls.map(([f]) => f?.queryKey?.[0]);
    for (const key of ["overdue-messages", "analytics", "send-diagnostics"]) expect(keys).toContain(key);
  });

  it("keeps a refusal on the screen with the selection", async () => {
    vi.mocked(overdueApi.reschedule).mockRejectedValue(new Error("Pick a time in the next 30 days."));
    open();
    fireEvent.click(await box(1));
    fireEvent.click(button(/^Reschedule/));
    expect(await screen.findByRole("alert")).toHaveTextContent("Pick a time in the next 30 days.");
    expect(await box(1)).toBeChecked();
    await waitFor(() => expect(button(/^Reschedule/)).toBeEnabled());
  });
});

describe("times", () => {
  it("starts at the next full hour that is 30 minutes away", () => {
    const hour = (h: number, m: number) => toLocalInput(nextFullHour(new Date(2030, 0, 8, h, m)));
    expect(hour(14, 30)).toBe("2030-01-08T15:00");
    expect(hour(14, 31)).toBe("2030-01-08T16:00");
    expect(hour(23, 45)).toBe("2030-01-09T01:00");
  });

  it.each([["America/New_York", "-05:00"], ["Asia/Kolkata", "+05:30"], ["UTC", "+00:00"]])(
    "writes the offset of %s", (zone, offset) => {
      vi.stubEnv("TZ", zone);
      expect(toOffsetIso(fromLocalInput("2030-01-08T15:00") as Date)).toBe(`2030-01-08T15:00:00${offset}`);
    });
});

describe("the way there", () => {
  it("is beside every late count", () => {
    const queue = { overdue: 7, oldest_overdue_at: null, next_send_at: null };
    const { container } = render(<LateText queue={queue} format={String} strategyId="s1" />);
    expect(within(container).getByRole("link", { name: /^Reschedule/ })).toHaveAttribute("href", "/overdue?strategy=s1");
    expect(render(<LateText queue={{ ...queue, overdue: 0 }} format={String} />).container).toBeEmptyDOMElement();
  });

  it("is under the overdue number only when there is one", () => {
    const metrics = { overdue_scheduled: 4 } as Parameters<typeof DeliveryMetrics>[0]["metrics"];
    const full = { ...metrics, unsubscribe_rate: null, bounced: 0, bounce_rate: null, delivery_rejected: 0,
      clicked: 0, click_rate: null, awaiting_review: 0, dropped_leads: 0 } as typeof metrics;
    const { rerender } = render(<DeliveryMetrics metrics={full} days={30} />);
    expect(screen.getByRole("link", { name: /^Reschedule/ })).toHaveAttribute("href", "/overdue");
    rerender(<DeliveryMetrics metrics={{ ...full, overdue_scheduled: 0 }} days={30} />);
    expect(screen.queryByRole("link", { name: /^Reschedule/ })).not.toBeInTheDocument();
  });

  it("is in the menu of the classic layout and of every template", () => {
    const at = NAV.findIndex((n) => n.href === "/overdue");
    expect(NAV[at - 1].href).toBe("/interrupted");
    expect(moreGroups().find((g) => g.items.some((i) => i.href === "/overdue"))?.title).toBe("Results");
  });
});
