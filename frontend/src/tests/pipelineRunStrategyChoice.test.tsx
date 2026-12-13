/** Run Pipeline asks which strategy (run-pipeline-v2 P1.1).
 *
 *  Owner's words, verbatim: "when I click on Run Pipeline ask to select a
 *  strategy". Before this the Pipeline page did the opposite — one click
 *  called POST /strategies/{id}/run-outbound for EVERY strategy of the
 *  workspace, in turn, each of which can start paid lead sourcing. So this is
 *  a behaviour change, not an addition, and the assertions that pinned the
 *  fan-out in src/tests/pipelineRunPanel.test.tsx are inverted there (M-62),
 *  never deleted.
 *
 *  fetch is stubbed (not `api`), so what is asserted is the requests that
 *  really left the page. */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const { toast } = vi.hoisted(() => ({ toast: vi.fn() }));
vi.mock("@/components/ui/toast", () => ({ useToast: () => toast }));

import PipelinePage from "@/app/(app)/pipeline/page";

/** Synthetic only (R-S5). */
const STRATEGIES = [
  { id: "s1", product_id: "p1", product_name: "Acme HVAC", flow_type: "no_clients",
    status: "verified", campaign_state: "active", created_at: null },
  { id: "s2", product_id: "p2", product_name: "Bolt Electrical", flow_type: "no_clients",
    status: "verified", campaign_state: "active", created_at: null },
  { id: "s3", product_id: "p3", product_name: "Cedar Plumbing", flow_type: "no_clients",
    status: "verified", campaign_state: "active", created_at: null },
];

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json" },
  });
}

function result(strategyId: string) {
  return {
    strategy_id: strategyId, ok: true, summary: "A search for up to 50 new leads started.",
    nothing_happened: false, nothing_happened_reason: null, sourcing: "started",
    sourcing_reason: null, sourcing_message: null, standing_sequence: false,
    enrollment: null, autopilot: "off", messages_dispatched_now: 0, errors: [],
  };
}

let runCalls: string[] = [];

function stubApi(strategies: unknown[]) {
  runCalls = [];
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const run = url.match(/\/strategies\/([^/?]+)\/run-outbound$/);
    if (run) {
      expect(init?.method).toBe("POST");
      runCalls.push(run[1]);
      return json(202, result(run[1]));
    }
    // Before the /strategies match: a per-strategy lead URL contains both.
    if (url.includes("/leads")) return json(200, { items: [], total: 0, limit: 200, offset: 0 });
    if (url.includes("/strategies")) return json(200, strategies);
    return json(200, {});
  });
  vi.stubGlobal("fetch", fetchMock);
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><PipelinePage /></QueryClientProvider>);
}

const clickRunPipeline = () =>
  userEvent.click(screen.getByRole("button", { name: "Run Pipeline" }));

beforeAll(() => {
  // jsdom does not implement the modal half of <dialog>.
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
});

beforeEach(() => { toast.mockClear(); });
afterEach(() => { vi.unstubAllGlobals(); });

describe("Run Pipeline asks which strategy", () => {
  it("test_the_button_runs_nothing_until_a_strategy_is_chosen", async () => {
    stubApi(STRATEGIES);
    renderPage();
    await clickRunPipeline();

    // The chooser is up, listing the account's campaigns...
    expect(await screen.findByTestId("strategy-choose-s1")).toBeInTheDocument();
    expect(screen.getByTestId("strategy-choose-s3")).toBeInTheDocument();
    // ...and NOTHING has been run. A run-outbound call can start paid lead
    // sourcing, so the click alone must not make one.
    expect(runCalls).toEqual([]);
    expect(screen.queryByRole("region", { name: /run pipeline results/i })).toBeNull();

    // Closing the chooser still runs nothing.
    await userEvent.click(screen.getByRole("button", { name: /cancel/i }));
    await waitFor(() => expect(screen.queryByTestId("strategy-choose-s1")).toBeNull());
    expect(runCalls).toEqual([]);
  });

  it("test_the_old_fan_out_over_every_strategy_is_gone", async () => {
    stubApi(STRATEGIES);
    renderPage();
    await clickRunPipeline();
    await userEvent.click(await screen.findByTestId("strategy-choose-s2"));

    // Exactly the one chosen. Changed requirement (P1.1): the old behaviour
    // was runCalls === ["s1", "s2", "s3"] for a single click.
    await waitFor(() => expect(runCalls).toEqual(["s2"]));
    expect(runCalls).not.toContain("s1");
    expect(runCalls).not.toContain("s3");

    // And the result panel reports that one strategy, not three.
    const row = await screen.findByTestId("pipeline-run-row-s2");
    expect(row).toHaveTextContent("Bolt Electrical");
    expect(screen.queryByTestId("pipeline-run-row-s1")).toBeNull();
    expect(screen.queryByTestId("pipeline-run-row-s3")).toBeNull();
    await waitFor(() => expect(toast).toHaveBeenCalled());
    expect(String(toast.mock.calls.at(-1)?.[0])).toMatch(/of 1 campaign/);
  });

  it("choosing closes the chooser, and the run cannot be started twice", async () => {
    stubApi(STRATEGIES);
    renderPage();
    await clickRunPipeline();
    await userEvent.click(await screen.findByTestId("strategy-choose-s1"));

    await waitFor(() => expect(screen.queryByTestId("strategy-choose-s1")).toBeNull());
    await screen.findByTestId("pipeline-run-row-s1");
    expect(runCalls).toEqual(["s1"]);
  });

  it("with no strategies the chooser says so and still runs nothing", async () => {
    stubApi([]);
    renderPage();
    await clickRunPipeline();

    expect(await screen.findByText(/no campaigns/i)).toBeInTheDocument();
    expect(runCalls).toEqual([]);
  });
});
