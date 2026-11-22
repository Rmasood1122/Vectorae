/**
 * The funnel exists to show WHERE PEOPLE FALL OUT.
 *
 * The board could not: an account with 542 leads and 16 ready to send looked
 * the same as a healthy one unless you counted cards. These tests pin the
 * drop-off line, and that exits are not drawn as rungs people climb through.
 */

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { FunnelView } from "@/components/pipeline/FunnelView";
import type { LeadOut, LeadStatus } from "@/lib/api/types";

function leads(counts: Partial<Record<LeadStatus, number>>): LeadOut[] {
  const out: LeadOut[] = [];
  for (const [status, n] of Object.entries(counts)) {
    for (let i = 0; i < (n ?? 0); i += 1) {
      out.push({ id: `${status}-${i}`, status: status as LeadStatus } as LeadOut);
    }
  }
  return out;
}

describe("a rung counts everyone who reached it, not only those still on it", () => {
  it("a later stage never makes an earlier rung look empty", () => {
    // The bug this pins: counting the EXACT status drew an empty top for a
    // healthy pipeline and printed "100 fewer than the step above".
    render(<FunnelView leads={leads({ contacted: 10 })} />);
    // Every rung up to and including Email sent holds all 10.
    for (const stage of ["sourced", "enriched", "email_found", "verified",
                         "contacted"] as LeadStatus[]) {
      expect(screen.getByTestId(`funnel-bar-${stage}`)).toHaveStyle({ width: "100%" });
    }
  });

  it("no gap line between rungs everyone has passed", () => {
    render(<FunnelView leads={leads({ contacted: 10 })} />);
    // Nobody is sitting at any stage before Email sent, so none of those
    // rungs may claim anyone is waiting.
    for (const label of ["Company found", "Details added", "Email found",
                         "Ready to send"]) {
      expect(screen.queryByText(`10 still at ${label}`)).toBeNull();
    }
    // But 10 ARE sitting at Email sent, waiting to reply -- the funnel says so
    // on the next rung, which is the signal this view exists to give.
    expect(screen.getByText("10 still at Email sent")).toBeInTheDocument();
  });

  it("names how many are waiting at the stage above", () => {
    // 40 moved on, 60 are sitting at Company found.
    render(<FunnelView leads={leads({ sourced: 60, enriched: 40 })} />);
    expect(screen.getByText("60 still at Company found")).toBeInTheDocument();
  });

  it("does not call a waiting lead a failure", () => {
    render(<FunnelView leads={leads({ sourced: 60, enriched: 40 })} />);
    expect(screen.queryByText(/did not reach/)).toBeNull();
    expect(screen.queryByText(/fewer than/)).toBeNull();
  });

  it("the real shape that prompted this view reads correctly", () => {
    // 542 leads: 16 ready to send, 453 stopped, the rest mid-pipeline.
    render(<FunnelView leads={leads({ enriched: 73, verified: 16, dropped: 453 })} />);
    expect(screen.getByLabelText("Pipeline funnel")).toBeInTheDocument();
    expect(screen.getByText("Ready to send")).toBeInTheDocument();
    expect(screen.getByText("Stopped")).toBeInTheDocument();
  });
});

describe("every status is placed, so no lead vanishes", () => {
  it("opportunity, lost and not-a-fit are all shown somewhere", () => {
    render(<FunnelView leads={leads({
      opportunity: 3, closed_lost: 2, disqualified: 1,
    })} />);
    // opportunity is a rung...
    expect(screen.getByTestId("funnel-bar-opportunity")).toBeInTheDocument();
    // ...the other two are exits.
    expect(screen.getByText("Lost")).toBeInTheDocument();
    expect(screen.getByText("Not a fit")).toBeInTheDocument();
  });

  it("an exit is not drawn as a rung", () => {
    render(<FunnelView leads={leads({ sourced: 10, dropped: 7, flagged: 2 })} />);
    expect(screen.getByText("Left the funnel")).toBeInTheDocument();
    expect(screen.queryByTestId("funnel-bar-dropped")).toBeNull();
    expect(screen.queryByTestId("funnel-bar-flagged")).toBeNull();
  });
});

describe("it uses the plain words, not the database values", () => {
  it("shows the shared labels", () => {
    render(<FunnelView leads={leads({ sourced: 1, enriched: 1 })} />);
    expect(screen.getByText("Company found")).toBeInTheDocument();
    expect(screen.getByText("Details added")).toBeInTheDocument();
    expect(screen.queryByText("Sourced")).toBeNull();
    expect(screen.queryByText("Enriched")).toBeNull();
  });
});

describe("an empty pipeline does not divide by zero", () => {
  it("renders with no leads at all", () => {
    expect(() => render(<FunnelView leads={[]} />)).not.toThrow();
    expect(screen.getByLabelText("Pipeline funnel")).toBeInTheDocument();
  });
});
