/** Campaigns page: the strategy it acts on, and what its run button does.
 *
 *  - The select shows the first strategy when none was picked by hand, but
 *    the overview query, Pause and Resume used the raw state "" -- so a
 *    single-strategy account read "No campaign data yet." and Pause would
 *    have posted to /strategies//campaign/pause.
 *  - "Send now" on the sequences tab posted to /strategies/{id}/outbound,
 *    which does not exist. The route is /strategies/{id}/run-outbound, and it
 *    does not force-send: it runs the pipeline for the strategy and hands
 *    over the messages already due. The button says that, calls the same
 *    client the Pipeline page uses, and shows the server's own summary. */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const { toast, nav } = vi.hoisted(() => ({ toast: vi.fn(), nav: { query: "" } }));
vi.mock("@/components/ui/toast", () => ({ useToast: () => toast }));
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(nav.query),
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () => "/campaigns",
}));
vi.mock("@/lib/stores/authStore", () => ({ useAuthStore: () => ({ user: null, isLoading: false }) }));
// Panels with their own requests, not under test here.
vi.mock("@/components/campaigns/SendTimePanel", () => ({ SendTimePanel: () => null }));
vi.mock("@/components/campaigns/ReengagementPanel", () => ({ ReengagementPanel: () => null }));
vi.mock("@/components/campaigns/SequenceReviewPanel", () => ({ SequenceReviewPanel: () => null }));
vi.mock("@/components/campaigns/AutoEnroll", () => ({
  AutoEnrollStatus: () => null, AutoEnrollSwitch: () => null,
}));

import CampaignsPage from "@/app/(app)/campaigns/page";

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json" },
  });
}

const STRATEGY = { id: "s1", product_name: "Acme HVAC", status: "verified", campaign_state: "active" };
const OTHER = { id: "s2", product_name: "Bolt Electrical", status: "verified", campaign_state: "active" };
const CHANNEL = { sent_total: 4, delivery_rate: 1, reply_rate: 0.25 };
const OVERVIEW = {
  strategy_id: "s1", campaign_state: "active", campaign_pause_reason: null,
  leads_by_status: {}, sent_total: 4321, reply_rate: 0.25, bounce_rate: 0,
  meetings_booked: 2, channels: { email: CHANNEL, whatsapp: CHANNEL },
};
const SEQUENCE = {
  id: "seq-1", strategy_id: "s1", name: "Outreach", channel: "email", status: "active",
  booking_url: null, steps: [{ step_no: 1, template: "Brief", variant: "A", delay_days: 0 }],
};
const RUN_OK = {
  strategy_id: "s1", ok: true, nothing_happened: false, nothing_happened_reason: null,
  summary: "3 lead(s) enrolled; 2 due message(s) handed to sending. "
    + "A lead search for this strategy is already running.",
  sourcing: "in_flight", sourcing_reason: "batch_in_flight",
  sourcing_message: "A lead search for this strategy is already running.",
  sourcing_batch_id: "b1", sourcing_requested_leads: null, sourcing_stalled_since: null,
  standing_sequence: true,
  enrollment: { sequence_id: "seq-1", enrolled: 3, held_back: 0, reason: null },
  autopilot: "off", advance_queued: false, messages_dispatched_now: 2,
  messages_held_for_next_sweep: 0, errors: [],
};

let calls: { url: string; method: string; body?: string }[] = [];

function stubApi(over: {
  overview?: object; run?: { status: number; body: unknown }; strategies?: object[];
  preview?: object;
} = {}) {
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
    const url = input.replace(/^https?:\/\/[^/]+/, "").replace(/^.*?(\/strategies)/, "$1");
    calls.push({ url, method: init?.method ?? "GET", body: init?.body as string | undefined });
    // The chooser asks with an explicit limit/offset (M-97); the page's own
    // list does not. Both read the same rows.
    if (url === "/strategies" || url.startsWith("/strategies?")) {
      return json(200, over.strategies ?? [STRATEGY]);
    }
    if (url === "/strategies/s1/campaign") return json(200, over.overview ?? OVERVIEW);
    if (url === "/strategies/s1/sequences") return json(200, [SEQUENCE]);
    if (url === "/strategies/s1/run-outbound/preview") {
      return json(200, over.preview ?? { strategy_id: "s1", verified_waiting: 0,
                                         standing_sequence: true });
    }
    if (/^\/strategies\/[^/]+\/run-outbound\/preview$/.test(url)) {
      return json(200, { strategy_id: "s2", verified_waiting: 0, standing_sequence: true });
    }
    if (/^\/strategies\/[^/]+\/run-outbound$/.test(url)) {
      return json(over.run?.status ?? 202, over.run?.body ?? RUN_OK);
    }
    if (/\/campaign\/(pause|resume)$/.test(url)) return json(200, {});
    return json(404, { detail: "Not Found" });
  }));
}

function renderPage(query = "") {
  nav.query = query;
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(<QueryClientProvider client={client}><CampaignsPage /></QueryClientProvider>);
}

const posts = () => calls.filter((c) => c.method === "POST").map((c) => c.url);

beforeAll(() => {
  // jsdom does not implement the modal half of <dialog> (the chooser's).
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
});
beforeEach(() => { toast.mockClear(); });
afterEach(() => { vi.unstubAllGlobals(); });

describe("Overview for the auto-selected strategy", () => {
  it("a single-strategy account sees its campaign with no manual selection", async () => {
    stubApi();
    renderPage();

    expect(await screen.findByText("4321")).toBeInTheDocument();
    expect(screen.queryByText(/no campaign data yet/i)).toBeNull();
    expect(screen.getByRole("combobox", { name: /select strategy/i })).toHaveValue("s1");
    expect(calls.map((c) => c.url)).toContain("/strategies/s1/campaign");
  });

  it("Pause posts to that strategy, never to an empty id", async () => {
    stubApi();
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /pause campaign/i }));

    await waitFor(() => expect(posts()).toEqual(["/strategies/s1/campaign/pause"]));
    expect(calls.some((c) => c.url.includes("/strategies//"))).toBe(false);
  });

  it("Resume posts to that strategy, never to an empty id", async () => {
    stubApi({ overview: { ...OVERVIEW, campaign_state: "paused_manual" } });
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Resume" }));

    await waitFor(() => expect(posts()).toEqual(["/strategies/s1/campaign/resume"]));
  });
});

describe("the run button on the sequences tab", () => {
  const runButton = () => screen.findByRole("button", { name: /run pipeline now/i });
  /** CHANGED REQUIREMENT (run-pipeline-v2 P1.3, the owner's words: "I want
   *  this workflow in every Run Pipeline Button: when I click on Run Pipeline
   *  ask to select a strategy"). The button used to open the "Run pipeline
   *  now" options dialog straight away; it now asks which strategy first,
   *  with this card's own strategy marked, and the options dialog follows the
   *  confirmation. Its Run still makes the one call. */
  async function confirmStrategy(id = "s1") {
    await userEvent.click(await runButton());
    await userEvent.click(await screen.findByTestId(`strategy-choose-${id}`));
  }
  async function clickRun(id = "s1") {
    await confirmStrategy(id);
    await userEvent.click(await screen.findByRole("button", { name: "Run" }));
  }

  it("does not promise to send: it is not called Send now", async () => {
    stubApi();
    renderPage("tab=sequences");
    await runButton();
    expect(screen.queryByRole("button", { name: /send now/i })).toBeNull();
  });

  it("calls the real route once and shows the server's summary", async () => {
    stubApi();
    renderPage("tab=sequences");
    await clickRun();

    const result = within(await screen.findByTestId("campaign-run-result"));
    expect(result.getByText(RUN_OK.summary)).toBeInTheDocument();
    expect(result.getByText("Done")).toBeInTheDocument();
    expect(posts()).toEqual(["/strategies/s1/run-outbound"]);
    expect(calls.some((c) => /\/outbound$/.test(c.url) && !c.url.endsWith("/run-outbound")))
      .toBe(false);
    await waitFor(() => expect(toast).toHaveBeenCalled());
    expect(toast.mock.calls.at(-1)).toEqual([RUN_OK.summary, "success"]);
  });

  it("nothing happened is said in the server's words and is not a success", async () => {
    const summary = "Nothing happened: No verified lead is waiting to be enrolled.";
    stubApi({ run: { status: 202, body: { ...RUN_OK, nothing_happened: true, summary,
                                          messages_dispatched_now: 0 } } });
    renderPage("tab=sequences");
    await clickRun();

    const result = within(await screen.findByTestId("campaign-run-result"));
    expect(result.getByText("Nothing happened")).toBeInTheDocument();
    expect(result.getByText(summary)).toBeInTheDocument();
    expect(toast.mock.calls.at(-1)?.[1]).not.toBe("success");
  });

  it("a 409 is shown as a refusal with the server's sentence", async () => {
    // CHANGED REQUIREMENT (P1.3, "every Run Pipeline Button ... ask to select
    // a strategy"): this used to list the strategy as paused_manual and
    // still POST. The chooser does not offer a strategy the server lists as
    // unrunnable (next test), so a 409 is now what a list that was stale
    // looks like: listed active, refused by the server. Every assertion on
    // the refusal itself is kept; the plain hint needs the listed state and
    // is asserted in pipelineRunAttention.test.tsx: on the row builder
    // ("campaign paused: keyed on campaign_state") and as the rendered
    // `pipeline-run-hint` element ("the plain line is rendered").
    const detail = "campaign is paused — resume it before running the pipeline";
    stubApi({ run: { status: 409, body: { detail } } });
    renderPage("tab=sequences");
    await clickRun();

    const result = within(await screen.findByTestId("campaign-run-result"));
    expect(result.getByText("Refused")).toBeInTheDocument();
    expect(result.getByText(detail)).toBeInTheDocument();
    expect(toast.mock.calls.at(-1)?.[1]).not.toBe("success");
    expect(posts()).toEqual(["/strategies/s1/run-outbound"]);   // never retried
  });

  it("a strategy the server lists as paused cannot be confirmed, so nothing is posted",
     async () => {
    stubApi({ strategies: [{ ...STRATEGY, campaign_state: "paused_manual" }] });
    renderPage("tab=sequences");
    await userEvent.click(await runButton());

    const own = await screen.findByTestId("strategy-option-s1");
    expect(own).toHaveTextContent("paused_manual");
    expect(screen.getByTestId("strategy-choose-s1")).toBeDisabled();
    expect(posts()).toEqual([]);
  });

  it("a 429 says when to try again, as the Pipeline page does", async () => {
    stubApi({ run: { status: 429, body: { detail: { error: "rate_limit_exceeded", retry_after: 720 } } } });
    renderPage("tab=sequences");
    await clickRun();

    const result = within(await screen.findByTestId("campaign-run-result"));
    expect(result.getByText("Rate limited")).toBeInTheDocument();
    expect(result.getByText(/try again in about 12 minutes/i)).toBeInTheDocument();
    expect(posts()).toEqual(["/strategies/s1/run-outbound"]);   // never retried
  });

  it("opens a dialog first and posts nothing until Run is pressed", async () => {
    stubApi();
    renderPage("tab=sequences");
    await userEvent.click(await runButton());

    // CHANGED REQUIREMENT (P1.3): the first dialog is now the strategy
    // chooser, with this card's strategy marked as the preselected one.
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(await screen.findByTestId("strategy-option-s1"))
      .toHaveAttribute("aria-current", "true");
    expect(posts()).toEqual([]);
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByTestId("strategy-option-s1")).toBeNull());
    expect(posts()).toEqual([]);

    // Confirming the strategy still posts nothing: the options dialog is next.
    await confirmStrategy();
    expect(await screen.findByRole("button", { name: "Run" })).toBeInTheDocument();
    expect(screen.queryByTestId("strategy-option-s1")).toBeNull();
    expect(posts()).toEqual([]);
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("button", { name: "Run" })).toBeNull();
    expect(posts()).toEqual([]);
  });

  it("choosing another strategy in the chooser runs that one, exactly once", async () => {
    stubApi({ strategies: [STRATEGY, OTHER],
              run: { status: 202, body: { ...RUN_OK, strategy_id: "s2" } } });
    renderPage("tab=sequences");
    await clickRun("s2");

    await waitFor(() => expect(posts()).toEqual(["/strategies/s2/run-outbound"]));
    // Reported by name: it is not the strategy this tab is showing.
    await waitFor(() => expect(toast).toHaveBeenCalled());
    expect(String(toast.mock.calls.at(-1)?.[0])).toContain("Bolt Electrical");
    // And the s1 tab does not show s2's result as its own.
    expect(screen.queryByTestId("campaign-run-result")).toBeNull();
  });

  it("shows the waiting verified leads and that the new search is skipped", async () => {
    stubApi({ preview: { strategy_id: "s1", verified_waiting: 7, standing_sequence: false } });
    renderPage("tab=sequences");
    await confirmStrategy();

    expect(await screen.findByTestId("verified-waiting"))
      .toHaveTextContent("7 verified lead(s) ready to contact");
    expect(screen.getByText(/automatic enrolment is off/i)).toBeInTheDocument();
    const search = screen.getByRole("region", { name: "New lead search" });
    expect(search).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByTestId("new-search-note")).toHaveTextContent(/skipped/i);

    await userEvent.click(screen.getByRole("checkbox", { name: "Verified leads first" }));
    expect(search).toHaveAttribute("aria-disabled", "false");
  });

  it("sends the option the person chose", async () => {
    stubApi({ preview: { strategy_id: "s1", verified_waiting: 2, standing_sequence: true } });
    renderPage("tab=sequences");
    await clickRun();
    await screen.findByTestId("campaign-run-result");
    const post = calls.find((c) => c.method === "POST" && c.url.endsWith("/run-outbound"));
    expect(JSON.parse(post?.body ?? "{}")).toEqual({ verified_leads_first: true, source: "auto" });

    await confirmStrategy();
    await userEvent.click(await screen.findByRole("checkbox", { name: "Verified leads first" }));
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    await waitFor(() => expect(posts().length).toBe(2));
    const second = calls.filter((c) => c.method === "POST").at(-1);
    expect(JSON.parse(second?.body ?? "{}")).toEqual({ verified_leads_first: false, source: "auto" });
  });
});
