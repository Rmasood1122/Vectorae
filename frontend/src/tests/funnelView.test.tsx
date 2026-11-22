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

describe("it shows where people fall out", () => {
  it("names how many did not reach a step", () => {
    render(<FunnelView leads={leads({ sourced: 100, enriched: 40 })} />);
    expect(screen.getByText("60 fewer than the step above")).toBeInTheDocument();
  });

  it("says nothing about a gap when two steps are level", () => {
    // Only the FIRST two stages are compared here; later stages are empty and
    // legitimately show a gap, so the assertion is scoped to the level pair.
    render(<FunnelView leads={leads({ sourced: 10, enriched: 10 })} />);
    expect(screen.queryByText("0 fewer than the step above")).toBeNull();
  });

  it("does not call an in-flight lead a failure", () => {
    // Wording matters: a lead at `enriched` has not failed to reach
    // `email_found`, it has not got there yet.
    render(<FunnelView leads={leads({ sourced: 10, enriched: 10 })} />);
    expect(screen.queryByText(/did not reach/)).toBeNull();
  });

  it("the real shape that prompted this view is readable", () => {
    // 542 in, 16 ready to send, 453 stopped with no email.
    render(<FunnelView leads={leads({ sourced: 542, verified: 16, dropped: 453 })} />);
    expect(screen.getByLabelText("Pipeline funnel")).toBeInTheDocument();
    expect(screen.getByText("Ready to send")).toBeInTheDocument();
    expect(screen.getByText("No email — stopped")).toBeInTheDocument();
  });
});

describe("exits are not drawn as steps", () => {
  it("dropped and flagged sit under 'Left the funnel'", () => {
    render(<FunnelView leads={leads({ sourced: 10, dropped: 7, flagged: 2 })} />);
    expect(screen.getByText("Left the funnel")).toBeInTheDocument();
    // They must not appear as a bar in the ordered funnel list.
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
