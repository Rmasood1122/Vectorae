/** "Clear stuck search" (docs/features/stuck-lead-search.md).
 *
 *  A founder's Run Pipeline result said the lead search "looks stuck ... ask
 *  your administrator to clear the stuck search" -- twice in one row -- and he
 *  was the administrator with nothing to press. What matters here:
 *    * the button appears only when the SERVER names the action
 *      (`sourcing_action: "clear_stalled"`), never on a healthy search;
 *    * the first press is a preview (`dry_run: true`) and shows the server's
 *      own account of the search and that no lead is deleted;
 *    * only a separate confirmation applies it, and it does not run the
 *      pipeline afterwards -- it says to;
 *    * a refusal is shown in the server's words;
 *    * the lead-search sentence is shown once, not again inside the summary;
 *    * the same control sits on the strategy page's Stuck leads card. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api/pipelineRun", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/pipelineRun")>();
  return { ...actual, clearStalledSearch: vi.fn(), runPipeline: vi.fn() };
});
vi.mock("@/lib/api/leads", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/leads")>();
  return { ...actual, listLeads: vi.fn(), resumeLeadVerification: vi.fn() };
});

import { ApiError } from "@/lib/api/client";
import { listLeads } from "@/lib/api/leads";
import {
  type ClearStalledReport,
  type PipelineRunResult,
  type PipelineRunRow,
  clearStalledSearch,
  rowFromResult,
  runPipeline,
  textBesideSourcing,
} from "@/lib/api/pipelineRun";
import { PipelineRunOutcome } from "@/components/pipeline/PipelineRunPanel";
import { LeadRecoveryCard } from "@/components/strategy/LeadRecoveryCard";

const mockedClear = vi.mocked(clearStalledSearch);
const mockedRun = vi.mocked(runPipeline);

const STOPPED =
  "The lead search that started on 2026-11-24 stopped and never finished (no progress "
  + "since 2026-11-24 15:53 UTC). Clear it to start a new one. Clearing deletes no lead.";
const NO_ENROL = "No verified lead is waiting to be enrolled.";
const HELD = "396 more first message(s) are due and were not handed over yet.";
const SUMMARY = `51 due message(s) handed to sending. ${STOPPED} ${NO_ENROL} ${HELD}`;

function result(over: Partial<PipelineRunResult> = {}): PipelineRunResult {
  return {
    strategy_id: "s1", ok: true, summary: SUMMARY, nothing_happened: false,
    nothing_happened_reason: null, sourcing: "in_flight",
    sourcing_reason: "batch_in_flight", sourcing_message: STOPPED,
    sourcing_batch_id: "b1", sourcing_requested_leads: null,
    sourcing_stalled_since: "2026-11-24T15:53:00+00:00", sourcing_action: "clear_stalled",
    standing_sequence: true,
    enrollment: { sequence_id: "q1", enrolled: 0, held_back: 0, reason: "no_new_leads" },
    autopilot: "off", advance_queued: false, messages_dispatched_now: 51,
    messages_held_for_next_sweep: 396, errors: [],
    ...over,
  };
}

const STRATEGY = { id: "s1", product_name: "Acme HVAC" };

const SEARCH_SUMMARY =
  "The lead search that started on 2026-11-24 15:20 UTC stopped at the finding emails "
  + "stage and has not moved since 2026-11-24 15:53 UTC. It holds 140 leads; none is "
  + "deleted and none changes.";
const RECOVER =
  "132 leads had no email found yet. Lead recovery runs the email search for them again.";

function report(over: Partial<ClearStalledReport> = {}): ClearStalledReport {
  return {
    strategy_id: "s1", dry_run: true,
    cleared: [{
      batch_id: "b1", stage: "finding_emails", started_at: "2026-11-24T15:20:00+00:00",
      last_moved_at: "2026-11-24T15:53:00+00:00", leads_total: 140,
      leads_by_status: { enriched: 132, dropped: 8 },
      next_steps: [{ action: "lead_recovery", leads: 132, message: RECOVER }],
      summary: SEARCH_SUMMARY,
    }],
    skipped_running: [], leads_deleted: 0, leads_changed: 0, can_search_again: true,
    message: "1 lead search of this strategy stopped and never finished.",
    ...over,
  };
}

function renderOutcome(row: PipelineRunRow) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}><PipelineRunOutcome row={row} /></QueryClientProvider>,
  );
}

const clearButton = () => screen.queryByRole("button", { name: "Clear stuck search" });

beforeEach(() => {
  vi.clearAllMocks();
});

describe("the row built from the server's answer", () => {
  it("carries the action only when the server named it", () => {
    expect(rowFromResult(STRATEGY, result()).action).toBe("clear_stalled");
    expect(rowFromResult(STRATEGY, result({ sourcing_action: null })).action).toBeUndefined();
    // An older server: the stalled marker alone is not a button.
    const old = result();
    delete old.sourcing_action;
    expect(rowFromResult(STRATEGY, old).action).toBeUndefined();
    // An action this page has no control for is not one either.
    expect(rowFromResult(STRATEGY, result({ sourcing_action: "something_new" })).action)
      .toBeUndefined();
  });

  it("keeps the whole summary as its text, and offers it without the repeat", () => {
    const row = rowFromResult(STRATEGY, result());
    expect(row.text).toBe(SUMMARY);
    expect(textBesideSourcing(row))
      .toBe(`51 due message(s) handed to sending. ${NO_ENROL} ${HELD}`);
  });

  it("a summary that was only the lead-search sentence leaves nothing to repeat", () => {
    const row = rowFromResult(STRATEGY, result({
      nothing_happened: true, summary: `Nothing happened: ${STOPPED}`,
    }));
    expect(textBesideSourcing(row)).toBe("");
  });

  it("a row with no lead-search sentence is unchanged", () => {
    const row = rowFromResult(STRATEGY, result({
      sourcing: "started", sourcing_message: null, sourcing_action: null,
      sourcing_stalled_since: null, summary: "A search for up to 50 new leads started.",
    }));
    expect(textBesideSourcing(row)).toBe("A search for up to 50 new leads started.");
  });
});

describe("the Run Pipeline result row", () => {
  it("shows the stopped-search sentence once, not again inside the summary", () => {
    const { container } = renderOutcome(rowFromResult(STRATEGY, result()));

    const text = container.textContent ?? "";
    expect(text.split(STOPPED).length - 1).toBe(1);
    expect(screen.getByTestId("pipeline-run-sourcing")).toHaveTextContent(STOPPED);
    // The rest of the summary is still there.
    expect(screen.getByTestId("pipeline-run-text"))
      .toHaveTextContent(`51 due message(s) handed to sending. ${NO_ENROL} ${HELD}`);
    expect(text.toLowerCase()).not.toContain("administrator");
  });

  it("offers Clear stuck search only when the row carries the action", () => {
    renderOutcome(rowFromResult(STRATEGY, result()));
    expect(clearButton()).toBeInTheDocument();
  });

  it("offers nothing for a refused search or a healthy running one", () => {
    const refused = renderOutcome(rowFromResult(STRATEGY, result({
      sourcing: "refused", sourcing_reason: "no_icp", sourcing_action: null,
      sourcing_stalled_since: null, sourcing_message: "No criteria on record.",
      summary: "51 due message(s) handed to sending. No criteria on record.",
    })));
    expect(clearButton()).toBeNull();
    refused.unmount();

    renderOutcome(rowFromResult(STRATEGY, result({
      sourcing_action: null, sourcing_stalled_since: null,
      sourcing_message: "A lead search for this strategy is already running.",
    })));
    expect(clearButton()).toBeNull();
  });

  it("previews first, applies only on confirmation, and does not run the pipeline", async () => {
    mockedClear.mockResolvedValueOnce(report());
    mockedClear.mockResolvedValueOnce(report({ dry_run: false }));
    renderOutcome(rowFromResult(STRATEGY, result()));

    await userEvent.click(clearButton()!);

    // The first call is the dry run, and nothing has been applied.
    await waitFor(() => expect(mockedClear).toHaveBeenCalledWith("s1", true));
    expect(mockedClear).toHaveBeenCalledTimes(1);
    expect(await screen.findByText(SEARCH_SUMMARY)).toBeInTheDocument();
    expect(screen.getByText(/No lead is deleted and no lead changes/)).toBeInTheDocument();
    expect(screen.getByText(RECOVER)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Yes, clear it" }));

    await waitFor(() => expect(mockedClear).toHaveBeenLastCalledWith("s1", false));
    expect(mockedClear).toHaveBeenCalledTimes(2);
    expect(await screen.findByText(/Run the pipeline again to start a new lead search/))
      .toBeInTheDocument();
    // What to do with the leads it held is still on the screen.
    expect(screen.getByText(RECOVER)).toBeInTheDocument();
    // Sourcing spends money and the route is rate limited: never automatic.
    expect(mockedRun).not.toHaveBeenCalled();
    expect(clearButton()).toBeNull();
  });

  it("shows the server's caution when the search moved recently", async () => {
    // The worker may only be behind: the server says so, in its own words,
    // before the person confirms (docs/features/stuck-lead-search.md).
    const caution = "This search last moved 13 minutes ago. If the background worker is "
      + "stopped or behind, its next step may only be waiting its turn, and that cannot "
      + "be seen from here.";
    const base = report();
    mockedClear.mockResolvedValueOnce(report({
      cleared: [{ ...base.cleared[0], caution }],
    }));
    renderOutcome(rowFromResult(STRATEGY, result()));

    await userEvent.click(clearButton()!);

    expect(await screen.findByRole("note")).toHaveTextContent(caution);
    expect(screen.getByRole("button", { name: "Yes, clear it" })).toBeInTheDocument();
  });

  it("shows no caution for a search silent for days", async () => {
    mockedClear.mockResolvedValueOnce(report());
    renderOutcome(rowFromResult(STRATEGY, result()));

    await userEvent.click(clearButton()!);

    expect(await screen.findByText(SEARCH_SUMMARY)).toBeInTheDocument();
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });

  it("Cancel applies nothing", async () => {
    mockedClear.mockResolvedValueOnce(report());
    renderOutcome(rowFromResult(STRATEGY, result()));

    await userEvent.click(clearButton()!);
    await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));

    expect(mockedClear).toHaveBeenCalledTimes(1);
    expect(mockedClear).toHaveBeenCalledWith("s1", true);
    expect(clearButton()).toBeInTheDocument();
  });

  it("shows the server's own sentence when the clear is refused", async () => {
    const refusal = "No lead search of this strategy is stuck. 1 lead search of this "
      + "strategy made progress in the last 12 minutes, so it may be still running and "
      + "is left alone.";
    mockedClear.mockResolvedValueOnce(report());
    mockedClear.mockRejectedValueOnce(new ApiError(409, refusal, "lead_search_still_running"));
    renderOutcome(rowFromResult(STRATEGY, result()));

    await userEvent.click(clearButton()!);
    await userEvent.click(await screen.findByRole("button", { name: "Yes, clear it" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(refusal);
    expect(screen.queryByText(/Run the pipeline again/)).toBeNull();
  });

  it("a preview with nothing to clear says so and offers no confirmation", async () => {
    mockedClear.mockResolvedValueOnce(report({
      cleared: [], message: "No lead search of this strategy is stuck.",
    }));
    renderOutcome(rowFromResult(STRATEGY, result()));

    await userEvent.click(clearButton()!);

    expect(await screen.findByText("No lead search of this strategy is stuck."))
      .toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Yes, clear it" })).toBeNull();
  });

  it("says when another search is still running after the clear", async () => {
    const running = [{ batch_id: "b2", stage: "verifying", last_moved_at: null }];
    mockedClear.mockResolvedValueOnce(report({ skipped_running: running,
                                               can_search_again: false }));
    mockedClear.mockResolvedValueOnce(report({ dry_run: false, skipped_running: running,
                                               can_search_again: false }));
    renderOutcome(rowFromResult(STRATEGY, result()));

    await userEvent.click(clearButton()!);
    await userEvent.click(await screen.findByRole("button", { name: "Yes, clear it" }));

    expect(await screen.findByText(/no new one starts until it finishes/)).toBeInTheDocument();
    expect(screen.queryByText(/Run the pipeline again/)).toBeNull();
  });
});

describe("the strategy page's Stuck leads card", () => {
  it("has the same control beside Resume verification", async () => {
    vi.mocked(listLeads).mockResolvedValue({ items: [], total: 0, limit: 20, offset: 0 });
    mockedClear.mockResolvedValueOnce(report());
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    render(
      <QueryClientProvider client={client}><LeadRecoveryCard strategyId="s1" /></QueryClientProvider>,
    );

    expect(screen.getByRole("button", { name: /resume verification/i })).toBeInTheDocument();
    await userEvent.click(clearButton()!);

    await waitFor(() => expect(mockedClear).toHaveBeenCalledWith("s1", true));
    expect(await screen.findByText(SEARCH_SUMMARY)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Yes, clear it" })).toBeInTheDocument();
  });
});
