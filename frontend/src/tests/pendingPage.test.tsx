/** The "Needs approval" tab (docs/features/needs-approval-tab.md).
 *
 *  The page used to group by plural keys while the API answered singular
 *  ones, so only one category ever rendered. What matters now: every category
 *  the API names renders under its own heading with a count; an item with an
 *  `approve` descriptor is approved IN PLACE through the existing route it
 *  names; an item without one is a link; a refusal shows the server's own
 *  sentence; and the list is refetched after an action. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/client")>();
  return { ...actual, api: vi.fn() };
});

import { ApiError, api } from "@/lib/api/client";
import {
  PENDING_CATEGORIES,
  PENDING_CATEGORY_LABELS,
  type PendingCategory,
  type PendingItem,
  type PendingResponse,
} from "@/lib/api/pending";
import PendingPage from "@/app/(app)/pending/page";

const mockedApi = vi.mocked(api);

function item(category: PendingCategory, over: Partial<PendingItem> = {}): PendingItem {
  return {
    id: `${category}:1`,
    category,
    title: `Title for ${category}`,
    detail: `Detail for ${category}`,
    description: `Detail for ${category}`,
    created_at: "2026-12-01T09:00:00+00:00",
    action_url: `/handle-${category}`,
    approve: null,
    ...over,
  };
}

function response(items: PendingItem[], counts: Partial<Record<PendingCategory, number>> = {}): PendingResponse {
  const by_category = Object.fromEntries(
    PENDING_CATEGORIES.map((c) => [c, counts[c] ?? items.filter((i) => i.category === c).length]),
  ) as Record<PendingCategory, number>;
  const total = Object.values(by_category).reduce((a, b) => a + b, 0);
  return { categories: [...PENDING_CATEGORIES], summary: { total, by_category }, items };
}

const REVIEW = item("send_review", {
  id: "send_review:r1",
  title: "Approve the message to Sara Khan",
  approve: { method: "POST", path: "/send-reviews/r1/approve", body: {} },
});
const DAILY = item("send_approval", {
  id: "send_approval:2026-12-03:email",
  title: "Approve today's automatic Email sending",
  approve: { method: "POST", path: "/send-approval/approve", body: { channels: ["email"] } },
});

/** Route the mocked client: GET /pending answers from a queue, anything else
 *  is an approve call answered by `onApprove`. */
function serve(pages: PendingResponse[], onApprove: () => Promise<unknown> = async () => ({})) {
  let call = 0;
  mockedApi.mockImplementation(async (path: string) => {
    if (path === "/pending") {
      const page = pages[Math.min(call, pages.length - 1)];
      call += 1;
      return page;
    }
    return onApprove();
  });
}

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <PendingPage />
    </QueryClientProvider>,
  );
}

function approveCalls() {
  return mockedApi.mock.calls.filter(([path]) => path !== "/pending");
}

describe("Needs approval page", () => {
  beforeEach(() => vi.clearAllMocks());

  it("is titled Needs approval and shows the total", async () => {
    serve([response([REVIEW, DAILY])]);
    renderPage();
    expect(await screen.findByRole("heading", { level: 1, name: /needs approval/i })).toBeTruthy();
    // The heading renders before the data; the badge arrives with it.
    expect(await screen.findByLabelText("2 items need you")).toBeTruthy();
  });

  it("renders every category the API names, each with its count", async () => {
    serve([response(PENDING_CATEGORIES.map((c) => item(c)))]);
    renderPage();
    for (const category of PENDING_CATEGORIES) {
      const section = await screen.findByRole("region", {
        name: new RegExp(`^${PENDING_CATEGORY_LABELS[category]} \\(1\\)$`),
      });
      expect(within(section).getByText(`Title for ${category}`)).toBeTruthy();
      expect(within(section).getByText(`Detail for ${category}`)).toBeTruthy();
    }
  });

  it("shows the server's total for a category, not the number of rows on the page", async () => {
    serve([response([item("copy_guard_hold")], { copy_guard_hold: 73 })]);
    renderPage();
    const section = await screen.findByRole("region", { name: /held by a copy check \(73\)/i });
    expect(within(section).getByText(/showing 1 of 73/i)).toBeTruthy();
  });

  it("gives an item without an approve route a link to the page that handles it", async () => {
    serve([response([item("copy_guard_hold", { action_url: "/campaigns?strategy=s1&tab=sequences" })])]);
    renderPage();
    const link = await screen.findByRole("link", { name: /edit the step brief/i });
    expect(link.getAttribute("href")).toBe("/campaigns?strategy=s1&tab=sequences");
    expect(screen.queryByRole("button", { name: /approve/i })).toBeNull();
  });

  it("approves a send review in place through the route the API named", async () => {
    serve([response([REVIEW]), response([])]);
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /^approve/i }));

    await waitFor(() => expect(approveCalls()).toHaveLength(1));
    expect(approveCalls()[0]).toEqual(["/send-reviews/r1/approve", { method: "POST", body: {} }]);
  });

  it("approves today's sending for one channel with the body the API supplied", async () => {
    serve([response([DAILY]), response([])]);
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /^approve/i }));

    await waitFor(() => expect(approveCalls()).toHaveLength(1));
    expect(approveCalls()[0]).toEqual([
      "/send-approval/approve",
      { method: "POST", body: { channels: ["email"] } },
    ]);
  });

  it("refetches after an approval, so the approved item leaves the list", async () => {
    serve([response([REVIEW]), response([])]);
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /^approve/i }));

    expect(await screen.findByText(/nothing needs your approval/i)).toBeTruthy();
    expect(mockedApi.mock.calls.filter(([path]) => path === "/pending").length).toBeGreaterThan(1);
  });

  it("shows the server's own sentence when an approval is refused", async () => {
    serve([response([REVIEW])], async () => {
      throw new ApiError(409, "this review was already rejected", "review_already_decided");
    });
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /^approve/i }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("this review was already rejected");
    // A refusal usually means the item changed under us: reload it.
    await waitFor(() =>
      expect(mockedApi.mock.calls.filter(([path]) => path === "/pending").length).toBeGreaterThan(1),
    );
  });

  it("says so when nothing is waiting", async () => {
    serve([response([])]);
    renderPage();
    expect(await screen.findByText(/nothing needs your approval/i)).toBeTruthy();
  });
});
