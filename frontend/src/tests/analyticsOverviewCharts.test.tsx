/** The Analytics overview charts: each renders from fixture data, each has a
 *  text alternative, and an empty series says "No data yet" instead of
 *  drawing zeros as if they had been measured. */
import React from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";

// jsdom has no layout, so ResponsiveContainer measures 0x0 and draws nothing.
vi.mock("recharts", async (original) => {
  const actual = await original<typeof import("recharts")>();
  return {
    ...actual,
    ResponsiveContainer: ({ children }: { children: React.ReactElement }) => (
      <div style={{ width: 800, height: 300 }}>
        {React.cloneElement(children, { width: 800, height: 300 })}
      </div>
    ),
  };
});

import { DailyActivityChart } from "@/components/analytics/overview/DailyActivityChart";
import { CampaignComparisonChart } from "@/components/analytics/overview/CampaignComparisonChart";
import {
  LeadStatusDonut, MessageStatePie, ReplyOutcomePie,
} from "@/components/analytics/overview/ShareCharts";
import { KpiTiles } from "@/components/analytics/overview/KpiTiles";
import { SignInsPerDayChart } from "@/components/analytics/SignInsPerDayChart";
import { SignInsByDeviceDonut } from "@/components/analytics/SignInsByDeviceDonut";
import type { OverviewCampaign, OverviewDay } from "@/lib/api/analyticsOverview";

const DAYS: OverviewDay[] = [
  { date: "2026-11-30", sent: 4, emails_sent: 4, replied: 0, booked: 0 },
  { date: "2026-12-01", sent: 12, emails_sent: 10, replied: 3, booked: 1 },
  { date: "2026-12-02", sent: 7, emails_sent: 7, replied: 2, booked: 0 },
];
const ZERO_DAYS: OverviewDay[] = DAYS.map((d) => ({
  ...d, sent: 0, emails_sent: 0, replied: 0, booked: 0,
}));

function campaign(over: Partial<OverviewCampaign>): OverviewCampaign {
  return {
    strategy_id: "s1", name: "Roofing audit", campaign_state: "active", leads_total: 120,
    leads_added: 40, enrolled: 30, sent: 55, replied: 6, booked: 2, ...over,
  };
}

function table(name: RegExp | string) {
  return screen.getByRole("table", { name });
}

describe("DailyActivityChart (line)", () => {
  it("draws one line per series and names the chart, the axes and the zone", () => {
    const { container } = render(<DailyActivityChart days={DAYS} timezone="America/Chicago" />);
    const chart = screen.getByRole("img", { name: /sent, replies and meetings booked per day/i });
    expect(chart).toBeInTheDocument();
    expect(container.querySelectorAll(".recharts-line")).toHaveLength(3);
    expect(screen.getByText(/Days are in America\/Chicago/)).toBeInTheDocument();
    expect(screen.getByText("Messages per day")).toBeInTheDocument();   // y-axis unit
  });

  it("has a table alternative with every day and every value", () => {
    render(<DailyActivityChart days={DAYS} timezone="UTC" />);
    const rows = within(table(/per day/i)).getAllByRole("row");
    expect(rows).toHaveLength(1 + DAYS.length);
    const dec1 = within(rows[2]).getAllByRole("cell").map((c) => c.textContent);
    expect(within(rows[2]).getByRole("rowheader")).toHaveTextContent("Dec 1, 2026");
    expect(dec1).toEqual(["12", "3", "1"]);
  });

  it("has a keyboard-reachable legend that hides and shows a series", () => {
    const { container } = render(<DailyActivityChart days={DAYS} timezone="UTC" />);
    const replies = screen.getByRole("button", { name: /Replies/ });
    expect(replies).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(replies);
    expect(replies).toHaveAttribute("aria-pressed", "false");
    expect(container.querySelectorAll(".recharts-line")).toHaveLength(2);
  });

  it("encodes each series by more than colour (dash pattern named in the legend)", () => {
    const { container } = render(<DailyActivityChart days={DAYS} timezone="UTC" />);
    const dashes = Array.from(container.querySelectorAll(".recharts-line-curve"))
      .map((path) => path.getAttribute("stroke-dasharray") ?? "");
    expect(new Set(dashes).size).toBe(3);
  });

  it("says there is no data yet instead of drawing a flat zero line", () => {
    render(<DailyActivityChart days={ZERO_DAYS} timezone="UTC" />);
    expect(screen.getByText(/No data yet/)).toBeInTheDocument();
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});

describe("CampaignComparisonChart (bar)", () => {
  const rows = [campaign({}), campaign({ strategy_id: "s2", name: "HVAC tune-up", sent: 20,
                                         replied: 1, booked: 0 })];

  it("draws sent, replies and booked for each campaign", () => {
    const { container } = render(<CampaignComparisonChart campaigns={rows} total={2} />);
    expect(screen.getByRole("img", { name: /campaigns compared/i })).toBeInTheDocument();
    expect(container.querySelectorAll(".recharts-bar")).toHaveLength(3);
  });

  it("has a table alternative with every campaign's numbers", () => {
    render(<CampaignComparisonChart campaigns={rows} total={2} />);
    const body = within(table(/campaigns compared/i)).getAllByRole("row");
    expect(within(body[1]).getByRole("rowheader")).toHaveTextContent("Roofing audit");
    expect(within(body[1]).getAllByRole("cell").map((c) => c.textContent))
      .toEqual(["120", "40", "30", "55", "6", "2"]);
  });

  it("tells two campaigns with one name apart", () => {
    render(<CampaignComparisonChart
      campaigns={[campaign({ strategy_id: "aaaaaaaa-1" }), campaign({ strategy_id: "bbbbbbbb-2" })]}
      total={2} />);
    const headers = within(table(/campaigns compared/i)).getAllByRole("rowheader")
      .map((h) => h.textContent);
    expect(new Set(headers).size).toBe(2);
  });

  it("says when the list is shorter than the account's campaigns", () => {
    render(<CampaignComparisonChart campaigns={rows} total={57} />);
    expect(screen.getByText(/Showing 2 of 57 campaigns/)).toBeInTheDocument();
  });

  it("says there is no data yet when nothing was sent, replied or booked", () => {
    render(<CampaignComparisonChart
      campaigns={[campaign({ sent: 0, replied: 0, booked: 0 })]} total={1} />);
    expect(screen.getByText(/No data yet/)).toBeInTheDocument();
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
  });
});

describe("LeadStatusDonut", () => {
  const items = [
    { status: "verified", count: 30 }, { status: "contacted", count: 50 },
    { status: "replied", count: 15 }, { status: "dropped", count: 5 },
    { status: "sourced", count: 0 },
  ];

  it("draws a donut and lists each status with its count and share", () => {
    const { container } = render(<LeadStatusDonut items={items} total={100} />);
    expect(screen.getByRole("img", { name: /leads by status/i })).toBeInTheDocument();
    expect(container.querySelectorAll(".recharts-pie-sector")).toHaveLength(4);
    const legend = screen.getByRole("list", { name: /leads by status/i });
    const contacted = within(legend).getByRole("button", { name: /50.*50%/ });
    expect(contacted).toBeInTheDocument();
    expect(screen.getByText("100")).toBeInTheDocument();       // the centre total
  });

  it("has a table alternative that keeps the zero rows", () => {
    render(<LeadStatusDonut items={items} total={100} />);
    const rows = within(table(/leads by status/i)).getAllByRole("row");
    expect(rows).toHaveLength(1 + items.length);
  });

  it("a legend entry can be chosen with the keyboard", () => {
    render(<LeadStatusDonut items={items} total={100} />);
    const first = within(screen.getByRole("list", { name: /leads by status/i }))
      .getAllByRole("button")[0];
    expect(first).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(first);
    expect(first).toHaveAttribute("aria-pressed", "true");
  });

  it("says there is no data yet for an account with no leads", () => {
    render(<LeadStatusDonut items={items.map((i) => ({ ...i, count: 0 }))} total={0} />);
    expect(screen.getByText(/No data yet/)).toBeInTheDocument();
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
  });
});

describe("MessageStatePie", () => {
  const items = [
    { key: "scheduled", label: "Scheduled", count: 12, held: false },
    { key: "held:daily_send_approval", label: "Held: Daily approval", count: 8, held: true },
    { key: "sent", label: "Sent", count: 70, held: false },
    { key: "failed", label: "Failed", count: 10, held: false },
  ];

  it("draws a pie and names each hold by its reason", () => {
    const { container } = render(<MessageStatePie items={items} total={100} />);
    expect(screen.getByRole("img", { name: /messages by current state/i })).toBeInTheDocument();
    expect(container.querySelectorAll(".recharts-pie-sector")).toHaveLength(4);
    expect(screen.getByRole("button", { name: /Held: Daily approval.*8/ })).toBeInTheDocument();
    expect(within(table(/messages by current state/i)).getAllByRole("row")).toHaveLength(5);
  });

  it("says there is no data yet with no messages", () => {
    render(<MessageStatePie items={[]} total={0} />);
    expect(screen.getByText(/No data yet/)).toBeInTheDocument();
  });
});

describe("ReplyOutcomePie", () => {
  const outcomes = {
    human_replies: 10, machine_replies: 4, classified: 8, unclassified: 2,
    items: [{ label: "interested", count: 5 }, { label: "neutral", count: 1 },
            { label: "objection", count: 2 }, { label: "not_now", count: 0 },
            { label: "unsubscribe", count: 0 }],
  };

  it("draws the classified replies and says how many are not classified", () => {
    render(<ReplyOutcomePie outcomes={outcomes} />);
    expect(screen.getByRole("img", { name: /reply outcomes/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Interested.*5/ })).toBeInTheDocument();
    expect(screen.getByText(/2 not classified yet/)).toBeInTheDocument();
    expect(screen.getByText(/4 automatic replies/)).toBeInTheDocument();
  });

  it("says there is no data yet when no reply is classified", () => {
    render(<ReplyOutcomePie outcomes={{ ...outcomes, classified: 0, human_replies: 0,
      unclassified: 0, machine_replies: 0,
      items: outcomes.items.map((i) => ({ ...i, count: 0 })) }} />);
    expect(screen.getByText(/No data yet/)).toBeInTheDocument();
  });
});

describe("KpiTiles", () => {
  it("shows the window totals and a reply rate", () => {
    render(<KpiTiles totals={{ sent: 200, emails_sent: 180, replied: 10, booked: 3,
                               leads_added: 60, enrolled: 45, unsubscribed: 4 }} days={30} />);
    expect(screen.getByText("180")).toBeInTheDocument();
    expect(screen.getByText(/200 messages on every channel/)).toBeInTheDocument();
    expect(screen.getByText("5.0%")).toBeInTheDocument();          // 10 / 200
    expect(screen.getByText("3")).toBeInTheDocument();
  });

  it("shows a dash, not 0%, for a rate with nothing sent", () => {
    render(<KpiTiles totals={{ sent: 0, emails_sent: 0, replied: 0, booked: 0,
                               leads_added: 0, enrolled: 0, unsubscribed: 0 }} days={7} />);
    expect(screen.getByText("—")).toBeInTheDocument();
    expect(screen.queryByText("0.0%")).not.toBeInTheDocument();
  });
});

describe("Security page charts (presentational, no fetching)", () => {
  const perDay = [{ date: "2026-12-01", count: 2 }, { date: "2026-12-02", count: 5 }];
  const devices = [{ device: "Chrome on Windows", count: 6 }, { device: "Safari on iPhone", count: 1 }];

  it("SignInsPerDayChart draws bars and has a table alternative", () => {
    const { container } = render(<SignInsPerDayChart days={perDay} />);
    expect(screen.getByRole("img", { name: /sign-ins per day/i })).toBeInTheDocument();
    expect(container.querySelectorAll(".recharts-bar-rectangle")).toHaveLength(2);
    const rows = within(table(/sign-ins per day/i)).getAllByRole("row");
    expect(within(rows[2]).getByRole("cell")).toHaveTextContent("5");
  });

  it("SignInsPerDayChart can draw a line instead", () => {
    const { container } = render(<SignInsPerDayChart days={perDay} variant="line" />);
    expect(container.querySelectorAll(".recharts-line")).toHaveLength(1);
  });

  it("SignInsPerDayChart says no data yet for an empty list", () => {
    render(<SignInsPerDayChart days={[]} />);
    expect(screen.getByText(/No data yet/)).toBeInTheDocument();
  });

  it("SignInsByDeviceDonut lists each device with its count and share", () => {
    render(<SignInsByDeviceDonut devices={devices} />);
    expect(screen.getByRole("img", { name: /sign-ins by device/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Chrome on Windows.*6.*86%/ })).toBeInTheDocument();
    expect(within(table(/sign-ins by device/i)).getAllByRole("row")).toHaveLength(3);
  });

  it("both say when they were given only part of the history", () => {
    render(<>
      <SignInsPerDayChart days={perDay} partial={{ shown: 7, total: 40 }} />
      <SignInsByDeviceDonut devices={devices} partial={{ shown: 7, total: 40 }} />
    </>);
    expect(screen.getAllByText(/the 7 most recent of 40/)).toHaveLength(2);
  });

  it("SignInsByDeviceDonut says no data yet for an empty list", () => {
    render(<SignInsByDeviceDonut devices={[]} />);
    expect(screen.getByText(/No data yet/)).toBeInTheDocument();
  });
});
