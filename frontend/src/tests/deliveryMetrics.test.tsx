import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { DeliveryMetrics, ratePct } from "@/components/analytics/overview/DeliveryMetrics";
import type { OverviewMetrics } from "@/lib/api/analyticsOverview";

const METRICS: OverviewMetrics = {
  unsubscribe_rate: 0.01, bounced: 3, bounce_rate: 0.25, delivery_rejected: 1,
  clicked: 2, click_rate: null, overdue_scheduled: 4, awaiting_review: 5, dropped_leads: 6,
};

describe("ratePct", () => {
  it("shows a dash when nothing was sent, never 0%", () => {
    expect(ratePct(null)).toBe("—");
  });

  it("shows one decimal place", () => {
    expect(ratePct(0.25)).toBe("25.0%");
  });
});

describe("DeliveryMetrics", () => {
  it("shows the nine metrics with their rates", () => {
    render(<DeliveryMetrics metrics={METRICS} days={30} />);
    expect(screen.getByText("Bounce rate")).toBeInTheDocument();
    expect(screen.getByText("25.0%")).toBeInTheDocument();
    expect(screen.getByText("Unsubscribe rate")).toBeInTheDocument();
    expect(screen.getByText("Overdue")).toBeInTheDocument();
    expect(screen.getByText("Awaiting review")).toBeInTheDocument();
    expect(screen.getByText("Dropped leads")).toBeInTheDocument();
  });

  it("shows a dash for a rate with nothing sent in the window", () => {
    render(<DeliveryMetrics metrics={METRICS} days={30} />);
    expect(screen.getByText("—")).toBeInTheDocument();
  });
});
