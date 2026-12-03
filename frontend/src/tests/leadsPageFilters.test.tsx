/** The Leads page reads its filters from the URL.
 *
 *  It kept the status filter in local state and ignored the query string, so
 *  a link such as /leads?strategy=<id>&status=flagged (the Needs-approval
 *  tab's "leads that need your check" item, app/services/pending_items.py)
 *  opened the unfiltered list. What matters: `status` and `strategy` are read
 *  on load, `status` is checked against the real lead statuses, and changing
 *  a filter keeps the URL in step. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const nav = vi.hoisted(() => ({ query: "", replace: vi.fn() }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: nav.replace, push: vi.fn() }),
  usePathname: () => "/leads",
  useSearchParams: () => new URLSearchParams(nav.query),
}));
vi.mock("@/lib/api/leads", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/leads")>();
  return { ...actual, listAllLeads: vi.fn(), listLeads: vi.fn() };
});
vi.mock("@/lib/api/strategies", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/strategies")>();
  return { ...actual, listStrategies: vi.fn() };
});
vi.mock("@/components/bulk-import/BulkImportDialog", () => ({
  BulkImportDialog: () => null,
}));

import { ApiError } from "@/lib/api/client";
import { listAllLeads, listLeads } from "@/lib/api/leads";
import { listStrategies } from "@/lib/api/strategies";
import LeadsPage from "@/app/(app)/leads/page";

const mockedAll = vi.mocked(listAllLeads);
const mockedForStrategy = vi.mocked(listLeads);
const mockedStrategies = vi.mocked(listStrategies);

const STRATEGY = "11111111-2222-4333-8444-555555555555";
const OTHER = "99999999-2222-4333-8444-555555555555";

const LEAD = {
  id: "lead-1", full_name: "Ada Example", title: "Owner", company: "Example Co",
  email: "ada@example.com", phone: null, status: "flagged" as const, enrichment_json: null,
};

function page(items = [LEAD]) {
  return { items, total: items.length, limit: 50, offset: 0 };
}

function renderPage(query: string) {
  nav.query = query;
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><LeadsPage /></QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  mockedAll.mockResolvedValue(page());
  mockedForStrategy.mockResolvedValue(page());
  mockedStrategies.mockResolvedValue([
    { id: STRATEGY, product_name: "Acme HVAC" },
    { id: OTHER, product_name: "Bolt Electrical" },
  ] as never);
});

describe("Leads page URL filters", () => {
  it("opens unfiltered with no query string", async () => {
    renderPage("");
    expect(await screen.findByText("Ada Example")).toBeInTheDocument();
    expect(mockedAll).toHaveBeenCalledWith(
      expect.objectContaining({ status: undefined, limit: 50, offset: 0 }));
    expect(mockedForStrategy).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "All" })).toHaveAttribute("aria-pressed", "true");
  });

  it("reads status from the URL", async () => {
    renderPage("status=contacted");
    await screen.findByText("Ada Example");
    expect(mockedAll).toHaveBeenCalledWith(expect.objectContaining({ status: "contacted" }));
    expect(mockedAll).not.toHaveBeenCalledWith(expect.objectContaining({ status: undefined }));
  });

  it("reads strategy and status together (the Needs-approval link)", async () => {
    renderPage(`strategy=${STRATEGY}&status=flagged`);
    await screen.findByText("Ada Example");
    expect(mockedForStrategy).toHaveBeenCalledWith(
      STRATEGY, expect.objectContaining({ status: "flagged", limit: 50, offset: 0 }));
    expect(mockedAll).not.toHaveBeenCalled();
    // The filter in force is visible, not only applied.
    expect(screen.getByRole("button", { name: "Needs your check" }))
      .toHaveAttribute("aria-pressed", "true");
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: /filter by campaign/i })).toHaveValue(STRATEGY));
  });

  it("ignores a status that is not a real lead status", async () => {
    renderPage("status=definitely_not_a_status");
    await screen.findByText("Ada Example");
    expect(mockedAll).toHaveBeenCalledWith(expect.objectContaining({ status: undefined }));
    expect(screen.getByRole("button", { name: "All" })).toHaveAttribute("aria-pressed", "true");
  });

  it("shows a valid status that has no tab of its own as the selected filter", async () => {
    renderPage("status=email_found");
    await screen.findByText("Ada Example");
    expect(mockedAll).toHaveBeenCalledWith(expect.objectContaining({ status: "email_found" }));
    expect(screen.getByRole("button", { name: "Email found" }))
      .toHaveAttribute("aria-pressed", "true");
  });

  it("ignores a strategy value that is not an id", async () => {
    renderPage("strategy=../../admin&status=verified");
    await screen.findByText("Ada Example");
    expect(mockedForStrategy).not.toHaveBeenCalled();
    expect(mockedAll).toHaveBeenCalledWith(expect.objectContaining({ status: "verified" }));
  });

  it("says so when the campaign filter in the link was not valid", async () => {
    renderPage("strategy=../../admin&status=verified");
    await screen.findByText("Ada Example");
    const notice = screen.getByTestId("leads-invalid-filter");
    expect(notice).toHaveTextContent(/campaign filter in this link was not valid/i);
    expect(notice).toHaveTextContent(/all campaigns/i);
    // The bad value is never echoed back onto the page.
    expect(notice).not.toHaveTextContent("admin");
  });

  it("shows no such notice for a valid link, or for no filter at all", async () => {
    renderPage(`strategy=${STRATEGY}`);
    await screen.findByText("Ada Example");
    expect(screen.queryByTestId("leads-invalid-filter")).toBeNull();
  });

  it("the notice goes once a campaign is chosen", async () => {
    renderPage("strategy=not-an-id");
    await screen.findByText("Ada Example");
    expect(screen.getByTestId("leads-invalid-filter")).toBeInTheDocument();

    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: /filter by campaign/i }), STRATEGY);
    expect(screen.queryByTestId("leads-invalid-filter")).toBeNull();
  });

  it("keeps the URL in step when the status changes, keeping the strategy", async () => {
    renderPage(`strategy=${STRATEGY}&status=flagged`);
    await screen.findByText("Ada Example");

    await userEvent.click(screen.getByRole("button", { name: "Ready to send" }));

    expect(nav.replace).toHaveBeenLastCalledWith(
      `/leads?strategy=${STRATEGY}&status=verified`, { scroll: false });
    await waitFor(() =>
      expect(mockedForStrategy).toHaveBeenCalledWith(
        STRATEGY, expect.objectContaining({ status: "verified" })));
  });

  it("choosing All removes status from the URL", async () => {
    renderPage("status=contacted");
    await screen.findByText("Ada Example");

    await userEvent.click(screen.getByRole("button", { name: "All" }));

    expect(nav.replace).toHaveBeenLastCalledWith("/leads", { scroll: false });
    await waitFor(() =>
      expect(mockedAll).toHaveBeenCalledWith(expect.objectContaining({ status: undefined })));
  });

  it("keeps the URL in step when the campaign changes", async () => {
    renderPage("status=flagged");
    await screen.findByText("Ada Example");
    const select = screen.getByRole("combobox", { name: /filter by campaign/i });
    await screen.findByRole("option", { name: "Bolt Electrical" });

    await userEvent.selectOptions(select, OTHER);

    expect(nav.replace).toHaveBeenLastCalledWith(
      `/leads?strategy=${OTHER}&status=flagged`, { scroll: false });
    await waitFor(() =>
      expect(mockedForStrategy).toHaveBeenCalledWith(
        OTHER, expect.objectContaining({ status: "flagged" })));
  });

  it("says so when the strategy in the link cannot be loaded", async () => {
    mockedForStrategy.mockRejectedValue(new ApiError(404, "strategy not found"));
    renderPage(`strategy=${STRATEGY}&status=flagged`);
    expect(await screen.findByRole("alert")).toHaveTextContent("strategy not found");
  });
});
