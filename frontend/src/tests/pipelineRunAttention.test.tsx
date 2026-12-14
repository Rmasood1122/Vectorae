/** Run Pipeline: a green "Done" must not hide a lead search that did not
 *  start, a run must not be abandoned by switching workspace, and a refusal
 *  must be readable (docs/features/run-pipeline.md).
 *
 *  - `pipeline_run.run` answers `nothing_happened: false` when ONE due
 *    message was dispatched even though the lead search was refused or the
 *    running one is stuck. That row is "Done, but no new lead search", with
 *    the server's sourcing sentence shown on its own, and it is not counted
 *    as a clean success.
 *  - The run is one request, for the ONE strategy chosen in the chooser
 *    (run-pipeline-v2 P1.1 — it used to be a loop over every strategy).
 *    Switching workspace reloads the page, and signing out ends the session;
 *    neither may silently cut the run short or let its result be shown to, or
 *    continued as, someone else.
 *  - The 409's text is the server's engineer wording; a plain line goes above
 *    it, chosen from the strategy's own status / campaign_state as GET
 *    /strategies returned them (the 409 carries no code). */
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const { toast } = vi.hoisted(() => ({ toast: vi.fn() }));
vi.mock("@/components/ui/toast", () => ({ useToast: () => toast }));

import PipelinePage from "@/app/(app)/pipeline/page";
import { PipelineRunOutcome, PipelineRunPanel } from "@/components/pipeline/PipelineRunPanel";
import { WorkspaceSwitcher } from "@/components/shell/WorkspaceSwitcher";
import { clearSession } from "@/lib/api/client";
import {
  type PipelineRunResult,
  overallMessage,
  rowFromError,
  rowFromResult,
} from "@/lib/api/pipelineRun";
import { ApiError } from "@/lib/api/client";
import { setActiveWorkspace } from "@/lib/workspace";

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json" },
  });
}

/** The body pipeline_run.run returns (app/services/pipeline_run.py), every key. */
function result(strategyId: string, over: Partial<PipelineRunResult> = {}): PipelineRunResult {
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
    sourcing_stalled_since: null,
    standing_sequence: true,
    enrollment: { sequence_id: "seq-1", enrolled: 12, held_back: 0, reason: null,
                  already_enrolled: 0, detail: null },
    autopilot: "off",
    advance_queued: false,
    messages_dispatched_now: 0,
    messages_held_for_next_sweep: 0,
    errors: [],
    ...over,
  };
}

const NO_CRITERIA =
  "This strategy has no lead-search criteria on record yet, so no search was started. "
  + "Use Find leads once; Run Pipeline reuses those criteria.";
const STUCK =
  "A lead search for this strategy is listed as running but has not moved since "
  + "2026-11-30 09:00 UTC, so it looks stuck. No new search starts while it is listed.";
const NO_ENROL = "No verified lead is waiting to be enrolled.";

/** Sourcing refused, yet one due message went out: `nothing_happened` is false. */
const REFUSED_WITH_DISPATCH: Partial<PipelineRunResult> = {
  sourcing: "refused", sourcing_reason: "no_icp", sourcing_message: NO_CRITERIA,
  sourcing_batch_id: null, sourcing_requested_leads: null,
  enrollment: { sequence_id: "seq-1", enrolled: 0, held_back: 0, reason: "no_new_leads" },
  messages_dispatched_now: 1,
  summary: `1 due message(s) handed to sending. ${NO_CRITERIA} ${NO_ENROL}`,
};
const STALLED_WITH_DISPATCH: Partial<PipelineRunResult> = {
  sourcing: "in_flight", sourcing_reason: "batch_in_flight", sourcing_message: STUCK,
  sourcing_stalled_since: "2026-11-30T09:00:00+00:00", sourcing_requested_leads: null,
  enrollment: { sequence_id: "seq-1", enrolled: 0, held_back: 0, reason: "no_new_leads" },
  messages_dispatched_now: 1,
  summary: `1 due message(s) handed to sending. ${STUCK} ${NO_ENROL}`,
};
const HEALTHY_IN_FLIGHT_WITH_DISPATCH: Partial<PipelineRunResult> = {
  sourcing: "in_flight", sourcing_reason: "batch_in_flight",
  sourcing_message: "A lead search for this strategy is already running.",
  sourcing_stalled_since: null, sourcing_requested_leads: null,
  messages_dispatched_now: 2,
  summary: "12 lead(s) enrolled; 2 due message(s) handed to sending. "
    + "A lead search for this strategy is already running.",
};

const S1 = { id: "s1", product_name: "Acme HVAC", status: "verified", campaign_state: "active" };
const S2 = { id: "s2", product_name: "Bolt Electrical", status: "verified", campaign_state: "active" };

type Reply = { status: number; body: unknown } | Promise<Response>;
let runCalls: string[] = [];

function stubApi(strategies: object[], replies: Record<string, Reply>) {
  runCalls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    // The chooser asks with an explicit page (M-97), the old page asked for
    // the bare path. Both are this one list.
    if (url.endsWith("/strategies") || url.includes("/strategies?")) {
      return json(200, strategies);
    }
    if (url.endsWith("/workspaces")) {
      return json(200, [
        { id: "p", name: "Personal", is_personal: true, role: "owner" },
        { id: "ws-2", name: "Client Two", is_personal: false, role: "owner" },
      ]);
    }
    const run = url.match(/\/strategies\/([^/]+)\/run-outbound$/);
    if (run) {
      runCalls.push(run[1]);
      const reply = replies[run[1]];
      return reply instanceof Promise ? reply : json(reply.status, reply.body);
    }
    if (url.includes("/leads")) return json(200, { items: [], total: 0, limit: 200, offset: 0 });
    return json(200, {});
  }));
}

function renderPage(extra?: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}>{extra}<PipelinePage /></QueryClientProvider>);
  return client;
}

/** Click Run Pipeline and pick a strategy: P1.1 made the click itself ask. */
const clickRun = async (strategyId = "s1") => {
  await userEvent.click(screen.getByRole("button", { name: "Run Pipeline" }));
  await userEvent.click(await screen.findByTestId(`strategy-choose-${strategyId}`));
};
const row = async (id: string) => within(await screen.findByTestId(`pipeline-run-row-${id}`));
const lastToast = () => toast.mock.calls.at(-1) as [string, string];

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

beforeEach(() => { toast.mockClear(); });
afterEach(() => {
  vi.unstubAllGlobals();
  setActiveWorkspace(null);
});

describe("a lead search that did not start is never a clean Done", () => {
  it("sourcing refused with a dispatch: its own warning state and the server's sentence", async () => {
    stubApi([S1], { s1: { status: 202, body: result("s1", REFUSED_WITH_DISPATCH) } });
    renderPage();
    await clickRun();

    const r = await row("s1");
    expect(r.getByText("Done, but no new lead search")).toBeInTheDocument();
    expect(r.queryByText("Done")).toBeNull();
    // The sourcing sentence on its own, not only inside the summary.
    expect(r.getByTestId("pipeline-run-sourcing")).toHaveTextContent(NO_CRITERIA);
    // Was `getByText(<the whole summary>)`, which pinned the sourcing sentence
    // appearing a second time inside the summary. Requirement changed
    // (docs/features/stuck-lead-search.md, founder's screenshot: the same
    // paragraph twice in one row): the sentence is shown once, above, and the
    // line below carries the rest of the server's summary.
    expect(r.getByTestId("pipeline-run-text"))
      .toHaveTextContent(`1 due message(s) handed to sending. ${NO_ENROL}`);
    expect((r.getByTestId("pipeline-run-text").textContent ?? "")).not.toContain(NO_CRITERIA);

    await waitFor(() => expect(toast).toHaveBeenCalled());
    const [message, tone] = lastToast();
    expect(message).toMatch(/0 ran, 1 needs attention/);
    expect(tone).not.toBe("success");
  });

  it("the running search is stalled, with a dispatch: the same warning state", async () => {
    stubApi([S1], { s1: { status: 202, body: result("s1", STALLED_WITH_DISPATCH) } });
    renderPage();
    await clickRun();

    const r = await row("s1");
    expect(r.getByText("Done, but no new lead search")).toBeInTheDocument();
    expect(r.getByTestId("pipeline-run-sourcing")).toHaveTextContent(/looks stuck/);
    await waitFor(() => expect(toast).toHaveBeenCalled());
    expect(lastToast()[1]).not.toBe("success");
  });

  it("a healthy search already running is still a clean Done", async () => {
    stubApi([S1], { s1: { status: 202, body: result("s1", HEALTHY_IN_FLIGHT_WITH_DISPATCH) } });
    renderPage();
    await clickRun();

    const r = await row("s1");
    expect(r.getByText("Done")).toBeInTheDocument();
    expect(r.queryByTestId("pipeline-run-sourcing")).toBeNull();
    await waitFor(() => expect(toast).toHaveBeenCalled());
    expect(lastToast()[1]).toBe("success");
  });

  // INVERTED (P1.1): one click used to run both strategies, so the toast read
  // "1 ran, 1 needs attention". A click now runs the one picked, so the same
  // rule is asserted over one run each -- `overallMessage` itself is covered
  // for several rows by its own unit cases below.
  it("the toast says how many ran and how many need attention", async () => {
    stubApi([S1, S2], {
      s1: { status: 202, body: result("s1") },
      s2: { status: 202, body: result("s2", REFUSED_WITH_DISPATCH) },
    });
    renderPage();

    await clickRun("s1");
    await row("s1");
    await waitFor(() => expect(toast).toHaveBeenCalled());
    expect(lastToast()[0]).toMatch(/1 of 1 campaign/);
    expect(lastToast()[1]).toBe("success");

    toast.mockClear();
    await clickRun("s2");
    await row("s2");
    await waitFor(() => expect(toast).toHaveBeenCalled());
    const [message, tone] = lastToast();
    expect(message).toMatch(/0 ran, 1 needs attention/);
    expect(tone).not.toBe("success");
    expect(runCalls).toEqual(["s1", "s2"]);
  });

  it("an unknown sourcing_reason still shows the server's sentence", () => {
    const sentence = "Lead search is switched off for this account by your administrator.";
    const r = rowFromResult(S1, result("s1", {
      sourcing: "refused", sourcing_reason: "a_reason_added_next_month",
      sourcing_message: sentence, messages_dispatched_now: 1,
      summary: `1 due message(s) handed to sending. ${sentence}`,
    }));
    expect(r.state).toBe("no_search");
    expect(r.sourcingMessage).toBe(sentence);
  });

  it("an unknown reason with no sentence names the code rather than vanishing", () => {
    const r = rowFromResult(S1, result("s1", {
      sourcing: "refused", sourcing_reason: "a_reason_added_next_month",
      sourcing_message: null, messages_dispatched_now: 1, summary: "1 due message(s) handed to sending.",
    }));
    expect(r.state).toBe("no_search");
    expect(r.sourcingMessage).toContain("a_reason_added_next_month");
  });

  it("nothing happened AND the search was refused: needs attention, with the sentence", () => {
    const r = rowFromResult(S1, result("s1", {
      sourcing: "refused", sourcing_reason: "plan_lead_room",
      sourcing_message: "Your plan's lead limit for this strategy is reached.",
      nothing_happened: true, nothing_happened_reason: "x", summary: "Nothing happened: x",
    }));
    expect(r.state).toBe("nothing");
    expect(r.sourcingMessage).toMatch(/lead limit/);
    expect(overallMessage([r]).message).toMatch(/1 needs attention/);
  });

  it("a clean start whose forecast could not be attached is a failed step, not Done", () => {
    const r = rowFromResult(S1, result("s1", {
      ok: false, errors: ["sourcing"], sourcing_reason: "forecast_not_linked",
      sourcing_message: "The lead search is running, but its spend forecast could not be attached to it.",
    }));
    expect(r.state).toBe("partial");
  });
});

describe("the 409 has a plain line above the server's sentence", () => {
  const draft = "strategy status is 'researching' — run-outbound requires a verified strategy";
  const paused = "campaign is paused — resume it before running the pipeline";

  // INVERTED (P1.1). This drove a strategy the LIST said was `researching`
  // through the page: the chooser now refuses to offer such a strategy at all
  // (it is shown as unrunnable with the server's own status, P1.2), so that
  // click is unreachable. The 409 path that IS still reachable is the race --
  // the list said verified and active, and the campaign was paused before the
  // call landed -- and what it must show is unchanged: "Refused" with the
  // server's own sentence, and NO line of our own, because the state we hold
  // says nothing is wrong. refusalHint itself keeps its three cases below.
  it("refused after the list was read: the server's sentence, with no invented line",
     async () => {
    stubApi([S1], { s1: { status: 409, body: { detail: paused } } });
    renderPage();
    await clickRun();

    const r = await row("s1");
    expect(r.getByText("Refused")).toBeInTheDocument();
    expect(r.getByText(paused)).toBeInTheDocument();
    expect(r.queryByTestId("pipeline-run-hint")).toBeNull();
    // The plain line itself is asserted on the row builder in "campaign
    // paused: keyed on campaign_state" and the two cases after it, and as
    // rendered text in "the plain line is rendered" below.
    expect(r.getByTestId("pipeline-run-text")).toHaveTextContent(paused);
  });

  // RESTORED COVERAGE (R-G2). campaignsPage.test.tsx used to assert that the
  // rendered `pipeline-run-hint` element said the campaign is paused; that
  // went when the chooser stopped offering a paused strategy, and nothing
  // then asserted the element renders any text at all -- the hint line could
  // be deleted from PipelineRunPanel.tsx with the suite green. The click is
  // unreachable, the row is not (the list can say paused while the chooser's
  // copy is stale, and both pages render whatever rowFromError builds), so
  // the real row goes through the real components here.
  describe("the plain line is rendered", () => {
    const listedPaused = { ...S1, campaign_state: "paused_manual" };

    it("results panel (Pipeline page): the hint, then the server's sentence", () => {
      const built = rowFromError(listedPaused, new ApiError(409, paused));
      render(<PipelineRunPanel rows={[built]} total={1} running={false}
                               onDismiss={() => undefined} />);

      const r = within(screen.getByTestId("pipeline-run-row-s1"));
      const hint = r.getByTestId("pipeline-run-hint");
      expect(hint).toHaveTextContent(/campaign is paused/i);
      expect(hint).toHaveTextContent(/resume it on the campaigns page/i);
      expect(hint.textContent).toBe(built.hint);
      expect(r.getByText("Refused")).toBeInTheDocument();
      // Two lines, not one: the server's sentence is still shown, below ours.
      const text = r.getByTestId("pipeline-run-text");
      expect(text).toHaveTextContent(paused);
      expect(hint.compareDocumentPosition(text) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });

    it("the outcome the Campaigns page shares: the same hint", () => {
      render(<PipelineRunOutcome row={rowFromError(listedPaused, new ApiError(409, paused))} />);
      expect(screen.getByTestId("pipeline-run-hint")).toHaveTextContent(/campaign is paused/i);
    });

    it("research not finished: that line, above the server's own sentence", () => {
      const built = rowFromError({ ...S1, status: "researching" }, new ApiError(409, draft));
      render(<PipelineRunOutcome row={built} />);
      expect(screen.getByTestId("pipeline-run-hint"))
        .toHaveTextContent(/research is not finished/i);
      expect(screen.getByTestId("pipeline-run-text")).toHaveTextContent(draft);
    });

    it("a stopped campaign is said to be stopped, not paused", () => {
      render(<PipelineRunOutcome
        row={rowFromError({ ...S1, campaign_state: "stopped" }, new ApiError(409, paused))} />);
      const hint = screen.getByTestId("pipeline-run-hint");
      expect(hint).toHaveTextContent(/was stopped/i);
      expect(hint).not.toHaveTextContent(/resume/i);
    });

    it("no hint on the row: no element at all", () => {
      render(<PipelineRunOutcome row={rowFromError(S1, new ApiError(409, paused))} />);
      expect(screen.queryByTestId("pipeline-run-hint")).toBeNull();
      expect(screen.getByTestId("pipeline-run-text")).toHaveTextContent(paused);
    });
  });

  it("campaign paused: keyed on campaign_state", () => {
    const r = rowFromError({ ...S1, campaign_state: "paused_manual" }, new ApiError(409, paused));
    expect(r.hint).toMatch(/campaign is paused/i);
    expect(r.hint).toMatch(/resume/i);
    expect(r.text).toBe(paused);
  });

  it("the choice does not come from the English: swapped text changes nothing", () => {
    // The server's sentence says "paused" but the strategy's own state says
    // its research is unfinished: the state decides.
    const r = rowFromError({ ...S1, status: "pending" }, new ApiError(409, paused));
    expect(r.hint).toMatch(/research is not finished/i);
  });

  it("no known state: no invented line, only the server's sentence", () => {
    const r = rowFromError({ id: "s1", product_name: "Acme HVAC" }, new ApiError(409, draft));
    expect(r.hint).toBeUndefined();
    expect(r.text).toBe(draft);
  });
});

describe("a run in progress is not abandoned or continued as someone else", () => {
  function pendingReply() {
    let release: (r: Response) => void = () => undefined;
    const reply = new Promise<Response>((resolve) => { release = resolve; });
    return { reply, release };
  }

  it("blocks the workspace switcher, says why, and unblocks when the run ends", async () => {
    const { reply, release } = pendingReply();
    stubApi([S1], { s1: reply });
    renderPage(<WorkspaceSwitcher />);
    const select = await screen.findByRole("combobox", { name: "Workspace" });
    expect(select).toBeEnabled();

    await clickRun();
    await screen.findByRole("button", { name: /running/i });

    await waitFor(() => expect(select).toBeDisabled());
    expect(screen.getByText(/pipeline run is in progress/i)).toBeInTheDocument();
    expect(select).toHaveAccessibleDescription(/pipeline run is in progress/i);

    release(json(202, result("s1")));
    await row("s1");
    await waitFor(() => expect(select).toBeEnabled());
    expect(screen.queryByText(/pipeline run is in progress/i)).toBeNull();
  });

  it("warns before the page is left mid-run, and stops warning afterwards", async () => {
    const { reply, release } = pendingReply();
    stubApi([S1], { s1: reply });
    renderPage();

    const leave = () => {
      const event = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(event);
      return event.defaultPrevented;
    };
    expect(leave()).toBe(false);

    await clickRun();
    await screen.findByRole("button", { name: /running/i });
    await waitFor(() => expect(leave()).toBe(true));

    release(json(202, result("s1")));
    await row("s1");
    await waitFor(() => expect(leave()).toBe(false));
  });

  // INVERTED in name only (P1.1): there is no "next strategy" in a run now.
  // What it pins is unchanged -- the answer to a run whose session ended is
  // neither shown nor reported, and no other strategy is touched.
  it("stops when the session ends: the result is discarded and nothing is reported", async () => {
    const { reply, release } = pendingReply();
    stubApi([S1, S2], { s1: reply, s2: { status: 202, body: result("s2") } });
    renderPage();
    await clickRun();
    await screen.findByRole("button", { name: /running/i });
    await waitFor(() => expect(runCalls).toEqual(["s1"]));

    clearSession();                       // signed out (or the refresh was refused)
    release(json(202, result("s1")));
    // The run is over for this page: the button is usable again.
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Run Pipeline" })).toBeEnabled());

    expect(runCalls).toEqual(["s1"]);     // s2 was never run for whoever signs in next
    expect(toast).not.toHaveBeenCalled();
  });
});
