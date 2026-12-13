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
import { readFileSync, readdirSync, statSync } from "node:fs";
import path from "node:path";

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

/** P1.3: "every Run Pipeline Button". A behaviour test per surface lives in
 *  src/tests/runPipelineEverySurface.test.tsx and campaignsPage.test.tsx;
 *  this is the structural half, so a surface added later cannot quietly post
 *  on its own. Source is read as text: importing every page would run it. */
describe("no surface can start a run without the chooser", () => {
  const SRC = path.resolve(__dirname, "..");
  const CLIENT = "lib/api/pipelineRun.ts";

  function sources(dir: string, out: string[] = []): string[] {
    for (const name of readdirSync(dir)) {
      const full = path.join(dir, name);
      if (statSync(full).isDirectory()) {
        if (name !== "tests" && name !== "node_modules") sources(full, out);
      } else if (/\.tsx?$/.test(name)) {
        out.push(full);
      }
    }
    return out;
  }
  /** Code only: a comment may name the route it is about. */
  const code = (file: string) => readFileSync(file, "utf8")
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/(^|[^:])\/\/.*$/gm, "$1");
  const rel = (file: string) => path.relative(SRC, file).split(path.sep).join("/");
  const files = sources(SRC);

  it("test_every_caller_of_runPipeline_passes_an_explicit_id", () => {
    // 1. One client builds the POST. A second copy (lib/api/strategies.ts
    //    carried one) is a second place for the rule to be forgotten.
    const builders = files.filter((f) => /run-outbound`/.test(code(f))).map(rel);
    expect(builders).toEqual([CLIENT]);

    // 2. Nothing outside that client calls runPipeline directly: a surface
    //    goes through runChosenStrategy, which refuses a missing id.
    const direct = files
      .filter((f) => rel(f) !== CLIENT && /\brunPipeline\s*\(/.test(code(f)))
      .map(rel);
    expect(direct).toEqual([]);

    // 3. Every surface that runs a strategy also asks which one, through the
    //    one shared hook.
    const runners = files
      .filter((f) => rel(f) !== CLIENT && /\brunChosenStrategy\s*\(/.test(code(f)));
    expect(runners.map(rel).sort()).toEqual([
      "app/(app)/campaigns/page.tsx",
      "app/(app)/pipeline/page.tsx",
      "components/strategy/RunPipelineButton.tsx",
    ]);
    for (const f of runners) {
      expect(code(f), rel(f)).toMatch(/\buseStrategyChoice\s*\(/);
    }
  });

  it("every button labelled Run Pipeline sits in a file that asks first", () => {
    const labelled = files.filter((f) =>
      /["'`>]\s*Run [Pp]ipeline( now)?\s*["'`<]/.test(code(f))
      && /<Button|<button/.test(code(f)));
    expect(labelled.map(rel).sort()).toEqual([
      "app/(app)/pipeline/page.tsx",
      "components/campaigns/RunPipelineModal.tsx",
      "components/campaigns/SequenceCard.tsx",
      "components/strategy/OutreachPanel.tsx",
      "components/strategy/RunPipelineButton.tsx",
    ]);
    // SequenceCard's button only calls the onRun its page hands it, and
    // RunPipelineModal only opens after the chooser (both: campaigns page).
    const viaCampaignsPage = new Set([
      "components/campaigns/RunPipelineModal.tsx", "components/campaigns/SequenceCard.tsx",
    ]);
    for (const f of labelled) {
      if (viaCampaignsPage.has(rel(f))) continue;
      expect(code(f), rel(f)).toMatch(/\buseStrategyChoice\s*\(/);
    }
    expect(code(path.join(SRC, "app/(app)/campaigns/page.tsx")))
      .toMatch(/\buseStrategyChoice\s*\(/);
  });
});
