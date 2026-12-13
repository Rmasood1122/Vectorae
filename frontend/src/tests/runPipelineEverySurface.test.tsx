/** Every Run Pipeline button asks which strategy (run-pipeline-v2 P1.3).
 *
 *  Owner's words, verbatim: "I want this workflow in every Run Pipeline
 *  Button: when I click on Run Pipeline ask to select a strategy".
 *  P1.1/P1.2 put the chooser in front of the Pipeline page's button only
 *  (src/tests/pipelineRunStrategyChoice.test.tsx). These are the others:
 *
 *    - the strategy page's header button (RunPipelineButton),
 *    - the strategy page's "1. Run Pipeline" card (OutreachPanel),
 *    - the Campaigns page's "Run pipeline now" on a sequence card
 *      (src/tests/campaignsPage.test.tsx, same flow).
 *
 *  Each of them already knows a strategy, so the chooser opens with that
 *  one marked — and the person must still confirm it: a click alone makes no
 *  POST. fetch is stubbed (not `api`), so what is asserted is what really
 *  left the page. */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

// The two strategy-page surfaces report through sonner, whose <Toaster> is
// mounted in the root layout (M-98). Mocked here only to read what was said.
const { sonner } = vi.hoisted(() => ({
  sonner: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}));
vi.mock("sonner", () => ({ toast: sonner }));

import { RunPipelineButton } from "@/components/strategy/RunPipelineButton";
import { OutreachPanel } from "@/components/strategy/OutreachPanel";
import { StrategyPicker } from "@/components/strategy/StrategyPicker";
import { runChosenStrategy } from "@/lib/api/pipelineRun";
import type { StrategyOut } from "@/lib/api/types";

/** Synthetic only (R-S5). */
const STRATEGIES = [
  { id: "s1", product_id: "p1", product_name: "Acme HVAC", flow_type: "no_clients",
    status: "verified", campaign_state: "active", created_at: null },
  { id: "s2", product_id: "p2", product_name: "Bolt Electrical", flow_type: "no_clients",
    status: "verified", campaign_state: "active", created_at: null },
  { id: "s3", product_id: "p3", product_name: "Cedar Plumbing", flow_type: "no_clients",
    status: "verified", campaign_state: "paused_manual", created_at: null },
];

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json" },
  });
}

function runResult(strategyId: string, over: Record<string, unknown> = {}) {
  return {
    strategy_id: strategyId, ok: true, summary: "A search for up to 50 new leads started.",
    nothing_happened: false, nothing_happened_reason: null, sourcing: "started",
    sourcing_reason: null, sourcing_message: null, standing_sequence: false,
    enrollment: null, autopilot: "off", messages_dispatched_now: 0, errors: [], ...over,
  };
}

/** Every request that was not a GET: "METHOD path". */
let writes: string[] = [];
let bodies: Record<string, unknown>[] = [];

function stubApi(over: { run?: (id: string) => Response; strategies?: unknown[] } = {}) {
  writes = [];
  bodies = [];
  vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
    const url = input.replace(/^.*?(\/(strategies|launch))/, "$1");
    const method = init?.method ?? "GET";
    if (method !== "GET") {
      writes.push(`${method} ${url}`);
      bodies.push(JSON.parse((init?.body as string | undefined) ?? "{}"));
    }
    const run = url.match(/^\/strategies\/([^/?]+)\/run-outbound$/);
    if (run) return over.run ? over.run(run[1]) : json(202, runResult(run[1]));
    if (/^\/strategies\/[^/?]+\/leads\/source$/.test(url)) return json(202, { id: "b1" });
    if (/^\/strategies\/[^/?]+\/icp$/.test(url)) {
      return json(200, { strategy_id: "s1", icp_criteria: {}, has_criteria: true });
    }
    if (/^\/strategies\/[^/?]+\/leads/.test(url)) {
      return json(200, { items: [], total: 0, limit: 50, offset: 0 });
    }
    if (url.startsWith("/launch/lawful-basis")) return json(200, { version: "v1", text: "ok" });
    if (/^\/strategies(\?|$)/.test(url)) return json(200, over.strategies ?? STRATEGIES);
    return json(200, {});
  }));
}

function renderWith(ui: React.ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

beforeAll(() => {
  // jsdom does not implement the modal half of <dialog>.
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
});

beforeEach(() => { Object.values(sonner).forEach((f) => f.mockClear()); });
afterEach(() => { vi.unstubAllGlobals(); });

describe("the strategy page's Run Pipeline button", () => {
  const button = () => screen.findByRole("button", { name: "Run Pipeline" });

  it("a click makes no call until a strategy is confirmed", async () => {
    stubApi();
    renderWith(<RunPipelineButton strategyId="s1" />);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());

    expect(await screen.findByTestId("strategy-choose-s1")).toBeInTheDocument();
    expect(writes).toEqual([]);

    await userEvent.click(screen.getByRole("button", { name: /cancel/i }));
    await waitFor(() => expect(screen.queryByTestId("strategy-choose-s1")).toBeNull());
    expect(writes).toEqual([]);
  });

  it("shows its own strategy as the one preselected", async () => {
    stubApi();
    renderWith(<RunPipelineButton strategyId="s2" />);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());

    const own = await screen.findByTestId("strategy-option-s2");
    expect(own).toHaveAttribute("aria-current", "true");
    expect(own).toHaveTextContent("Bolt Electrical");
    expect(screen.getByTestId("strategy-option-s1")).not.toHaveAttribute("aria-current");
    // Preselected is listed first, so it is the one under the hand.
    expect(screen.getAllByTestId(/^strategy-option-/)[0]).toBe(own);
  });

  it("confirming posts exactly one run-outbound, for that strategy", async () => {
    stubApi();
    renderWith(<RunPipelineButton strategyId="s1" />);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await userEvent.click(await screen.findByTestId("strategy-choose-s1"));

    await waitFor(() => expect(writes).toEqual(["POST /strategies/s1/run-outbound"]));
    // The option this button always sent, unchanged.
    expect(bodies).toEqual([{ verified_leads_first: true }]);
    await waitFor(() => expect(sonner.success).toHaveBeenCalledTimes(1));
    expect(String(sonner.success.mock.calls[0][0])).toMatch(/search for up to 50 new leads/);
    await waitFor(() => expect(screen.queryByTestId("strategy-choose-s1")).toBeNull());
    expect(writes).toHaveLength(1);
  });

  it("choosing a different strategy runs that one, not the page's", async () => {
    stubApi();
    renderWith(<RunPipelineButton strategyId="s1" />);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await userEvent.click(await screen.findByTestId("strategy-choose-s2"));

    await waitFor(() => expect(writes).toEqual(["POST /strategies/s2/run-outbound"]));
    // Said by name, because it is not the strategy this page is about.
    await waitFor(() => expect(sonner.success).toHaveBeenCalled());
    expect(String(sonner.success.mock.calls[0][0])).toMatch(/Bolt Electrical/);
  });

  it("a refusal is reported in the server's words and is not a success", async () => {
    const detail = "strategy must be verified before running the pipeline";
    stubApi({ run: () => json(409, { detail }) });
    renderWith(<RunPipelineButton strategyId="s1" />);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await userEvent.click(await screen.findByTestId("strategy-choose-s1"));

    await waitFor(() => expect(writes).toHaveLength(1));
    await waitFor(() => expect(
      sonner.warning.mock.calls.length + sonner.error.mock.calls.length).toBe(1));
    const said = String([...sonner.warning.mock.calls, ...sonner.error.mock.calls][0][0]);
    expect(said).toContain(detail);
    expect(sonner.success).not.toHaveBeenCalled();
    expect(writes).toHaveLength(1);                 // never retried
  });
});

describe("the strategy page's '1. Run Pipeline' card (OutreachPanel)", () => {
  const strategy = STRATEGIES[0] as unknown as StrategyOut;
  const button = () => screen.findByRole("button", { name: "Run Pipeline" });

  it("a click makes no call until a strategy is confirmed", async () => {
    stubApi();
    renderWith(<OutreachPanel strategy={strategy} />);
    await userEvent.click(await button());

    const own = await screen.findByTestId("strategy-option-s1");
    expect(own).toHaveAttribute("aria-current", "true");
    expect(writes).toEqual([]);

    await userEvent.click(screen.getByRole("button", { name: /cancel/i }));
    await waitFor(() => expect(screen.queryByTestId("strategy-choose-s1")).toBeNull());
    expect(writes).toEqual([]);
  });

  it("confirming posts exactly one lead search, for that strategy", async () => {
    stubApi();
    renderWith(<OutreachPanel strategy={strategy} />);
    await userEvent.click(await button());
    await userEvent.click(await screen.findByTestId("strategy-choose-s1"));

    // What this card has always posted (a lead search, not run-outbound):
    // unchanged, only asked about first.
    await waitFor(() => expect(writes).toEqual(["POST /strategies/s1/leads/source"]));
    expect(bodies).toEqual([{ max_leads: 200 }]);
    await waitFor(() => expect(sonner.success).toHaveBeenCalledTimes(1));
    expect(writes).toHaveLength(1);
  });

  it("offers a paused campaign here, because a lead search does not need an active one",
     async () => {
    // This card renders for a verified strategy whatever its campaign state
    // (lib/leadOutreach canSourceLeads), and did before the chooser.
    stubApi();
    renderWith(<OutreachPanel strategy={STRATEGIES[2] as unknown as StrategyOut} />);
    await userEvent.click(await button());
    const own = await screen.findByTestId("strategy-choose-s3");
    expect(own).toBeEnabled();
    await userEvent.click(own);
    await waitFor(() => expect(writes).toEqual(["POST /strategies/s3/leads/source"]));
  });
});

describe("StrategyPicker preselection", () => {
  it("marks the preselected strategy and still hands back only what is clicked", async () => {
    stubApi();
    const chosen = vi.fn();
    renderWith(<StrategyPicker open preselectedId="s2" onClose={() => undefined}
                               onChoose={chosen} />);
    const own = await screen.findByTestId("strategy-option-s2");
    expect(within(own).getByText(/this campaign/i)).toBeInTheDocument();
    // Marked, not chosen: nothing is handed back until a button is pressed.
    expect(chosen).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId("strategy-choose-s2"));
    expect(chosen).toHaveBeenCalledTimes(1);
    expect(chosen.mock.calls[0][0]).toMatchObject({ id: "s2" });
  });

  it("a preselected strategy the server lists as unrunnable cannot be confirmed", async () => {
    stubApi();
    renderWith(<StrategyPicker open preselectedId="s3" onClose={() => undefined}
                               onChoose={() => undefined} />);
    expect(await screen.findByTestId("strategy-choose-s3")).toBeDisabled();
    expect(screen.getByTestId("strategy-option-s3")).toHaveTextContent("paused_manual");
  });

  it("an id that is not in the list preselects nothing", async () => {
    stubApi();
    renderWith(<StrategyPicker open preselectedId="gone" onClose={() => undefined}
                               onChoose={() => undefined} />);
    await screen.findByTestId("strategy-option-s1");
    expect(document.querySelector("[aria-current]")).toBeNull();
  });
});

describe("runChosenStrategy, the one way a surface starts a run", () => {
  it("refuses a strategy with no id before any request is made", async () => {
    stubApi();
    await expect(runChosenStrategy({ id: "" } as never)).rejects.toThrow(/no strategy/i);
    await expect(runChosenStrategy(undefined as never)).rejects.toThrow(/no strategy/i);
    expect(writes).toEqual([]);
    expect(vi.mocked(fetch)).not.toHaveBeenCalled();
  });

  it("makes one call and turns a refusal into a row instead of throwing", async () => {
    stubApi({ run: () => json(409, { detail: "campaign is paused" }) });
    const row = await runChosenStrategy({ id: "s1", product_name: "Acme HVAC" });
    expect(row.strategyId).toBe("s1");
    expect(row.state).not.toBe("done");
    expect(writes).toEqual(["POST /strategies/s1/run-outbound"]);
  });
});
