/** Run Pipeline: the page must say what each strategy's run really did
 *  (docs/features/run-pipeline.md, "The web client still has to show the
 *  result").
 *
 *  Before this the button called POST /strategies/{id}/run-outbound for
 *  every strategy, swallowed every error and always toasted "Pipeline
 *  triggered for N campaign(s)". What matters now: one row per strategy with
 *  its name, the SERVER's summary and a state in words; a refusal (409), a
 *  rate limit (429) and a failed call are each shown as what they are; the
 *  toast counts only strategies where something happened; the panel stays
 *  until dismissed; one call per strategy, never a retry.
 *
 *  fetch is stubbed (not `api`), so the real error normalisation is part of
 *  what is tested -- the 429 body has no `message`, only `retry_after`.
 *
 *  CHANGED REQUIREMENT (run-pipeline-v2 P1.1, owner's words: "when I click on
 *  Run Pipeline ask to select a strategy"). The button no longer runs the
 *  whole workspace: it opens a chooser and runs the ONE strategy picked. So
 *  `clickRun` now clicks the button AND picks, and the three assertions that
 *  pinned the fan-out are inverted below, each marked INVERTED, never deleted
 *  (M-62). Everything else this file pins -- one row per run with the
 *  server's own words, the states, the toast, the panel outliving the toast,
 *  no retry -- is unchanged and still asserted. */
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const { toast } = vi.hoisted(() => ({ toast: vi.fn() }));
vi.mock("@/components/ui/toast", () => ({ useToast: () => toast }));

import PipelinePage from "@/app/(app)/pipeline/page";

type Reply = { status: number; body: unknown } | "network-error" | Promise<Response>;

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json" },
  });
}

/** The body pipeline_run.run returns (app/services/pipeline_run.py). */
function result(strategyId: string, over: Record<string, unknown> = {}) {
  return {
    strategy_id: strategyId,
    ok: true,
    summary: "A search for up to 50 new leads started; 12 lead(s) enrolled.",
    nothing_happened: false,
    nothing_happened_reason: null,
    sourcing: "started",
    sourcing_reason: null,
    sourcing_message: null,
    sourcing_batch_id: "batch-1",
    sourcing_requested_leads: 50,
    standing_sequence: true,
    enrollment: { sequence_id: "seq-1", enrolled: 12, held_back: 0, reason: null },
    autopilot: "off",
    advance_queued: false,
    messages_dispatched_now: 0,
    errors: [],
    ...over,
  };
}

const NOTHING = {
  ok: true,
  nothing_happened: true,
  nothing_happened_reason:
    "A lead search for this strategy is already running. No verified lead is waiting to be enrolled.",
  summary:
    "Nothing happened: A lead search for this strategy is already running. No verified lead is waiting to be enrolled.",
  sourcing: "in_flight",
  sourcing_reason: "batch_in_flight",
  sourcing_message: "A lead search for this strategy is already running.",
  enrollment: { sequence_id: "seq-1", enrolled: 0, held_back: 0, reason: "no_new_leads" },
};

const STRATEGIES = [
  { id: "s1", product_name: "Acme HVAC" },
  { id: "s2", product_name: "Bolt Electrical" },
  { id: "s3", product_name: "Cedar Plumbing" },
];

let runCalls: string[] = [];

function stubApi(strategies: typeof STRATEGIES, replies: Record<string, Reply>) {
  runCalls = [];
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    // The chooser asks with an explicit page (M-97); the old page asked for
    // the bare path. Both are this one list.
    if (url.endsWith("/strategies") || url.includes("/strategies?")) {
      return json(200, strategies);
    }
    const run = url.match(/\/strategies\/([^/]+)\/run-outbound$/);
    if (run) {
      expect(init?.method).toBe("POST");
      runCalls.push(run[1]);
      const reply = replies[run[1]];
      if (reply === "network-error") throw new TypeError("Failed to fetch");
      if (reply instanceof Promise) return reply;
      return json(reply.status, reply.body);
    }
    if (url.includes("/leads")) return json(200, { items: [], total: 0, limit: 200, offset: 0 });
    return json(200, {});
  });
  vi.stubGlobal("fetch", fetchMock);
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><PipelinePage /></QueryClientProvider>);
}

/** Click Run Pipeline and pick a strategy: P1.1 made the click itself ask.
 *  Defaults to s1, the single strategy most of these cases stub. */
async function clickRun(strategyId = "s1") {
  // Exact name: the panel's "Dismiss Run Pipeline results" is another button.
  await userEvent.click(screen.getByRole("button", { name: "Run Pipeline" }));
  await userEvent.click(await screen.findByTestId(`strategy-choose-${strategyId}`));
}

async function row(id: string) {
  return within(await screen.findByTestId(`pipeline-run-row-${id}`));
}

function lastToast(): [string, string] {
  const call = toast.mock.calls.at(-1);
  expect(call).toBeDefined();
  return call as [string, string];
}

const realShowModal = HTMLDialogElement.prototype.showModal;
const realClose = HTMLDialogElement.prototype.close;

beforeAll(() => {
  // jsdom does not implement the modal half of <dialog>; the chooser is one.
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
});

afterAll(() => {
  HTMLDialogElement.prototype.showModal = realShowModal;
  HTMLDialogElement.prototype.close = realClose;
});

beforeEach(() => {
  toast.mockClear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Run Pipeline result panel", () => {
  it("done: shows the strategy's name, the server's summary and the state", async () => {
    stubApi(STRATEGIES.slice(0, 1), { s1: { status: 202, body: result("s1") } });
    renderPage();
    await clickRun();

    const r = await row("s1");
    expect(r.getByText("Acme HVAC")).toBeInTheDocument();
    expect(r.getByText("A search for up to 50 new leads started; 12 lead(s) enrolled."))
      .toBeInTheDocument();
    expect(r.getByText("Done")).toBeInTheDocument();

    await waitFor(() => expect(toast).toHaveBeenCalled());
    const [message, tone] = lastToast();
    expect(message).toMatch(/1 of 1 campaign/);
    expect(tone).toBe("success");
  });

  it("nothing happened: says so with the server's reason, and is not a success", async () => {
    stubApi(STRATEGIES.slice(0, 1), { s1: { status: 202, body: result("s1", NOTHING) } });
    renderPage();
    await clickRun();

    const r = await row("s1");
    expect(r.getByText("Nothing happened")).toBeInTheDocument();
    expect(r.getByText(NOTHING.summary)).toBeInTheDocument();
    expect(r.queryByText("Done")).toBeNull();

    await waitFor(() => expect(toast).toHaveBeenCalled());
    const [message, tone] = lastToast();
    expect(message).toMatch(/nothing happened/i);
    expect(message).not.toMatch(/triggered/i);
    expect(tone).not.toBe("success");
  });

  it("409: refused, with the server's own message", async () => {
    stubApi(STRATEGIES.slice(0, 1), {
      s1: { status: 409, body: { detail: "campaign is paused — resume it before running the pipeline" } },
    });
    renderPage();
    await clickRun();

    const r = await row("s1");
    expect(r.getByText("Refused")).toBeInTheDocument();
    expect(r.getByText("campaign is paused — resume it before running the pipeline"))
      .toBeInTheDocument();

    await waitFor(() => expect(toast).toHaveBeenCalled());
    expect(lastToast()[1]).not.toBe("success");
  });

  it("429: rate limited, says when to retry, and does not retry by itself", async () => {
    stubApi(STRATEGIES.slice(0, 1), {
      s1: {
        status: 429,
        body: { detail: { error: "rate_limit_exceeded", retry_after: 720, limit: 5, window: 3600 } },
      },
    });
    renderPage();
    await clickRun();

    const r = await row("s1");
    expect(r.getByText("Rate limited")).toBeInTheDocument();
    expect(r.getByText(/try again in about 12 minutes/i)).toBeInTheDocument();
    await waitFor(() => expect(toast).toHaveBeenCalled());
    expect(runCalls).toEqual(["s1"]);
    expect(lastToast()[1]).not.toBe("success");
  });

  it("429 with no retry time: does not invent one", async () => {
    stubApi(STRATEGIES.slice(0, 1), {
      s1: { status: 429, body: { detail: { error: "rate_limit_exceeded" } } },
    });
    renderPage();
    await clickRun();

    const r = await row("s1");
    expect(r.getByText("Rate limited")).toBeInTheDocument();
    expect(r.getByText(/did not say when/i)).toBeInTheDocument();
  });

  it("a spending-limit 429 is shown as the server's sentence, not as a rate limit", async () => {
    const sentence = "This month's spend cap ($50.00) is reached. It resets on the 1st.";
    stubApi(STRATEGIES.slice(0, 1), {
      s1: { status: 429, body: { detail: { error: "monthly_spend_cap_reached", message: sentence } } },
    });
    renderPage();
    await clickRun();

    const r = await row("s1");
    expect(r.getByText("Refused")).toBeInTheDocument();
    expect(r.getByText(sentence)).toBeInTheDocument();
  });

  it("network error: failed, never reported as run", async () => {
    stubApi(STRATEGIES.slice(0, 1), { s1: "network-error" });
    renderPage();
    await clickRun();

    const r = await row("s1");
    expect(r.getByText("Failed")).toBeInTheDocument();
    expect(r.getByText(/did not complete/i)).toBeInTheDocument();

    await waitFor(() => expect(toast).toHaveBeenCalled());
    const [message, tone] = lastToast();
    expect(message).not.toMatch(/triggered/i);
    expect(tone).toBe("error");
  });

  // INVERTED (P1.1): one click used to run both strategies, so both rows
  // appeared together. A click now runs the one picked, so the two cases are
  // two runs. What each row must say is unchanged.
  it("a step that raised: failed when nothing else happened, partial when something did", async () => {
    stubApi(STRATEGIES.slice(0, 2), {
      s1: {
        status: 202,
        body: result("s1", {
          ok: false, errors: ["dispatch"], nothing_happened: true,
          nothing_happened_reason: "no reason",
          summary: "Failed: dispatch. Nothing happened: no reason",
        }),
      },
      s2: {
        status: 202,
        body: result("s2", {
          ok: false, errors: ["dispatch"],
          summary: "Failed: dispatch. A search for up to 50 new leads started.",
        }),
      },
    });
    renderPage();
    await clickRun("s1");

    const failed = await row("s1");
    expect(failed.getByText("Failed")).toBeInTheDocument();
    expect(failed.getByText("Failed: dispatch. Nothing happened: no reason")).toBeInTheDocument();
    await waitFor(() => expect(toast).toHaveBeenCalled());
    expect(lastToast()[1]).not.toBe("success");

    toast.mockClear();
    await clickRun("s2");
    const partial = await row("s2");
    expect(partial.getByText("Done, with a failed step")).toBeInTheDocument();
    await waitFor(() => expect(toast).toHaveBeenCalled());
    const [message, tone] = lastToast();
    // One run, one campaign: it was "1 of 2" when a click ran both.
    expect(message).toMatch(/1 of 1 campaign/);
    expect(tone).not.toBe("success");
    expect(runCalls).toEqual(["s1", "s2"]);
  });

  // INVERTED (P1.1). This case asserted the fan-out itself: one click gave
  // three rows and `runCalls === ["s1", "s2", "s3"]`. The requirement that
  // changed is the owner's "when I click on Run Pipeline ask to select a
  // strategy" -- a click now runs exactly the one picked, so the assertion is
  // turned round: the two NOT picked must not be called at all. The refusal
  // wording it also pinned is kept, on the strategy that is picked.
  it("only the chosen strategy is run, and its refusal is the server's own message", async () => {
    stubApi(STRATEGIES, {
      s1: { status: 202, body: result("s1") },
      s2: { status: 202, body: result("s2", NOTHING) },
      s3: { status: 409, body: { detail: "strategy status is 'researching' — run-outbound requires a verified strategy" } },
    });
    renderPage();
    await clickRun("s3");

    const refused = await row("s3");
    expect(refused.getByText("Refused")).toBeInTheDocument();
    expect(refused.getByText(/requires a verified strategy/)).toBeInTheDocument();
    expect(refused.getByText("Cedar Plumbing")).toBeInTheDocument();
    // The two that were not chosen were not run, and have no row.
    expect(screen.queryByTestId("pipeline-run-row-s1")).toBeNull();
    expect(screen.queryByTestId("pipeline-run-row-s2")).toBeNull();
    expect(runCalls).toEqual(["s3"]);

    await waitFor(() => expect(toast).toHaveBeenCalled());
    const [message] = lastToast();
    // Not the old "Pipeline triggered for 3 campaign(s)", and not 3 of 3.
    expect(message).not.toMatch(/triggered/i);
    expect(message).not.toMatch(/of 3 campaign/);
  });

  it("links to the Needs approval tab and stays until dismissed", async () => {
    stubApi(STRATEGIES.slice(0, 1), { s1: { status: 202, body: result("s1") } });
    renderPage();
    await clickRun();
    await row("s1");

    const panel = within(screen.getByRole("region", { name: /run pipeline results/i }));
    expect(panel.getByRole("link", { name: /needs approval/i })).toHaveAttribute("href", "/pending");

    // Outlives the toast: still there after the run has finished.
    await waitFor(() => expect(toast).toHaveBeenCalled());
    expect(screen.getByTestId("pipeline-run-row-s1")).toBeInTheDocument();

    await userEvent.click(panel.getByRole("button", { name: /dismiss/i }));
    expect(screen.queryByTestId("pipeline-run-row-s1")).toBeNull();
    expect(screen.queryByRole("region", { name: /run pipeline results/i })).toBeNull();
  });

  it("keeps the button disabled while a run is in progress", async () => {
    let release: (r: Response) => void = () => undefined;
    const pending = new Promise<Response>((resolve) => { release = resolve; });
    stubApi(STRATEGIES.slice(0, 1), { s1: pending });
    renderPage();
    await clickRun();

    const button = await screen.findByRole("button", { name: /running/i });
    expect(button).toBeDisabled();
    expect(toast).not.toHaveBeenCalled();

    release(json(202, result("s1")));
    await row("s1");
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Run Pipeline" })).toBeEnabled());
  });

  // INVERTED (P1.1): with no strategies the page used to list them itself and
  // toast an error. The chooser now says it in place, which is where the
  // person is looking, and still nothing is run.
  it("no strategies: the chooser says so, and shows no result panel", async () => {
    stubApi([], {});
    renderPage();
    await userEvent.click(screen.getByRole("button", { name: "Run Pipeline" }));

    expect(await screen.findByText(/no campaigns/i)).toBeInTheDocument();
    expect(runCalls).toEqual([]);
    expect(screen.queryByRole("region", { name: /run pipeline results/i })).toBeNull();
  });
});
