/** StrategyPicker: the chooser "Run Pipeline" puts in front of a run
 *  (run-pipeline-v2 P1.2, owner's words: "when I click on Run Pipeline ask to
 *  select a strategy").
 *
 *  Two things are pinned here, both measured defects of this repo:
 *
 *  1. M-97 — a list call with an unstated limit is not safe to count or to
 *     treat as complete. GET /strategies takes no limit/offset today and
 *     returns every row, but the page that summed its first page shipped
 *     wrong counts on three screens. So the picker asks for an explicit page
 *     and keeps asking until the server runs out: the SECOND page must
 *     actually be requested, which is what this file asserts.
 *  2. The picker never invents a reason a strategy cannot run. The only
 *     fields GET /strategies carries about runnability are the server's own
 *     `status` and `campaign_state` (app/services/strategy_read.py
 *     list_owned); those values are shown verbatim. The authoritative
 *     sentence lives in app/services/pipeline_run.py `refusal` and is only
 *     returned by the POST, so it is NOT reproduced here.
 *
 *  fetch is stubbed, not `api`, so the real request building and error
 *  normalisation are part of what is tested. */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { StrategyPicker } from "@/components/strategy/StrategyPicker";
import { STRATEGY_PAGE_SIZE } from "@/lib/api/strategies";

/** Synthetic only (R-S5): no real customer, lead or account data. */
function strategy(n: number, over: Record<string, unknown> = {}) {
  return {
    id: `s${n}`,
    product_id: `p${n}`,
    product_name: `Campaign ${n}`,
    flow_type: "no_clients",
    status: "verified",
    campaign_state: "active",
    created_at: "2026-12-01T00:00:00+00:00",
    ...over,
  };
}

/** Every /strategies request this render made, as "limit:offset". */
let pages: string[] = [];

function stubStrategies(byOffset: (offset: number) => unknown[]) {
  pages = [];
  const fetchMock = vi.fn(async (url: string) => {
    const match = url.match(/\/strategies\?(.*)$/);
    if (match) {
      const params = new URLSearchParams(match[1]);
      const offset = Number(params.get("offset") ?? "0");
      pages.push(`${params.get("limit")}:${params.get("offset")}`);
      return new Response(JSON.stringify(byOffset(offset)), {
        status: 200, headers: { "Content-Type": "application/json" },
      });
    }
    return new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } });
  });
  vi.stubGlobal("fetch", fetchMock);
}

const chosen = vi.fn();

function renderPicker() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <StrategyPicker open onClose={() => undefined} onChoose={chosen} />
    </QueryClientProvider>,
  );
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

beforeEach(() => { chosen.mockClear(); });
afterEach(() => { vi.unstubAllGlobals(); });

describe("StrategyPicker", () => {
  it("test_every_page_of_strategies_is_fetched_before_the_list_is_shown", async () => {
    // A full first page means there may be more: the picker must ask again.
    const first = Array.from({ length: STRATEGY_PAGE_SIZE }, (_, i) => strategy(i + 1));
    const second = [strategy(STRATEGY_PAGE_SIZE + 1), strategy(STRATEGY_PAGE_SIZE + 2)];
    stubStrategies((offset) => (offset === 0 ? first : offset === STRATEGY_PAGE_SIZE ? second : []));
    renderPicker();

    // The last strategy only exists on page two, so it cannot be on screen
    // unless the second page was fetched.
    expect(await screen.findByText(`Campaign ${STRATEGY_PAGE_SIZE + 2}`)).toBeInTheDocument();
    expect(pages).toEqual([
      `${STRATEGY_PAGE_SIZE}:0`,
      `${STRATEGY_PAGE_SIZE}:${STRATEGY_PAGE_SIZE}`,
    ]);
    // The count is of every page, not of the first one.
    expect(screen.getByTestId("strategy-picker-count"))
      .toHaveTextContent(String(STRATEGY_PAGE_SIZE + 2));
  });

  it("stops asking when the server answers a short page, and never double-counts", async () => {
    stubStrategies((offset) => (offset === 0 ? [strategy(1), strategy(2)] : []));
    renderPicker();

    expect(await screen.findByText("Campaign 1")).toBeInTheDocument();
    expect(pages).toEqual([`${STRATEGY_PAGE_SIZE}:0`]);
    expect(screen.getByTestId("strategy-picker-count")).toHaveTextContent("2");
  });

  it("a server that ignores limit and offset is not paged for ever", async () => {
    // GET /strategies takes no limit/offset today (app/api/ui_support.py):
    // every page would come back identical. The picker must notice it has
    // been given rows it already holds and stop, listing each strategy once.
    const all = Array.from({ length: STRATEGY_PAGE_SIZE + 1 }, (_, i) => strategy(i + 1));
    stubStrategies(() => all);
    renderPicker();

    expect(await screen.findByText("Campaign 1")).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByTestId("strategy-picker-count"))
        .toHaveTextContent(String(STRATEGY_PAGE_SIZE + 1)));
    expect(pages.length).toBeLessThanOrEqual(2);
    expect(screen.getAllByText("Campaign 1")).toHaveLength(1);
  });

  it("test_a_paused_or_unverified_strategy_is_shown_as_unrunnable_with_the_servers_reason",
     async () => {
    stubStrategies((offset) => (offset === 0 ? [
      strategy(1),
      strategy(2, { campaign_state: "paused_manual" }),
      strategy(3, { status: "needs_human_review" }),
    ] : []));
    renderPicker();

    await screen.findByText("Campaign 1");

    // The server's own values, verbatim. Nothing is translated into a reason
    // of our own: the only authoritative sentence is the POST's 409 detail.
    const paused = screen.getByTestId("strategy-option-s2");
    expect(paused).toHaveTextContent("paused_manual");
    const unverified = screen.getByTestId("strategy-option-s3");
    expect(unverified).toHaveTextContent("needs_human_review");

    // Unrunnable means unchoosable.
    expect(screen.getByTestId("strategy-choose-s2")).toBeDisabled();
    expect(screen.getByTestId("strategy-choose-s3")).toBeDisabled();
    expect(screen.getByTestId("strategy-choose-s1")).toBeEnabled();

    await userEvent.click(screen.getByTestId("strategy-choose-s1"));
    expect(chosen).toHaveBeenCalledTimes(1);
    expect(chosen.mock.calls[0][0]).toMatchObject({
      id: "s1", status: "verified", campaign_state: "active",
    });
  });

  it("says when the account has no strategies at all, and offers nothing to choose", async () => {
    stubStrategies(() => []);
    renderPicker();

    expect(await screen.findByText(/no campaigns/i)).toBeInTheDocument();
    expect(screen.queryByTestId("strategy-choose-s1")).toBeNull();
  });

  it("a failed list is reported in place, and nothing is chosen", async () => {
    pages = [];
    vi.stubGlobal("fetch", vi.fn(async () => {
      throw new TypeError("Failed to fetch");
    }));
    renderPicker();

    expect(await screen.findByText(/could not load your campaigns/i)).toBeInTheDocument();
    expect(chosen).not.toHaveBeenCalled();
  });
});
