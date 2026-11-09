/** Admin > Datasets page: the Import dataset button starts a URL import with
 *  TDLR prefilled, rows show their progress, and Resume appears only on a
 *  failed or stalled URL import. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

const api = vi.hoisted(() => ({
  list: vi.fn(), get: vi.fn(), importFromUrl: vi.fn(), upload: vi.fn(),
  resume: vi.fn(), setActive: vi.fn(), remove: vi.fn(),
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api/datasets", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/datasets")>();
  return { ...actual, datasetsApi: api };
});

import DatasetsPage from "@/app/(admin)/admin/datasets/page";
import { TDLR_URL } from "@/lib/api/datasets";

const OLD = new Date(Date.now() - 60 * 60_000).toISOString();

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <DatasetsPage />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  Object.values(api).forEach((fn) => fn.mockReset());
  api.list.mockResolvedValue({
    items: [
      { id: "a", name: "TDLR All Licenses", source_url: TDLR_URL, status: "importing",
        active: true, column_mapping: null, rows_seen: 250000, rows_imported: 180000,
        rows_skipped: 70000, error: null, created_at: OLD, finished_at: null,
        updated_at: OLD, resumable: true },
      { id: "b", name: "My list", source_url: "upload:b.csv", status: "ready", active: true,
        column_mapping: null, rows_seen: 10, rows_imported: 9, rows_skipped: 1, error: null,
        created_at: OLD, finished_at: OLD, updated_at: OLD, resumable: false },
    ],
  });
  api.importFromUrl.mockResolvedValue({ queued: true });
  api.resume.mockResolvedValue({ queued: true });
});

describe("Admin > Datasets", () => {
  it("lists imports with their progress", async () => {
    renderPage();
    expect(await screen.findByText("TDLR All Licenses")).toBeTruthy();
    expect(screen.getByText("180,000")).toBeTruthy();
    expect(screen.getByText("Stalled")).toBeTruthy();
    expect(screen.getByText("Ready")).toBeTruthy();
  });

  it("Import dataset starts a URL import with TDLR prefilled", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Import dataset" }));
    await waitFor(() =>
      expect(api.importFromUrl).toHaveBeenCalledWith("TDLR All Licenses", TDLR_URL));
  });

  it("Resume is offered only on the stalled URL import", async () => {
    renderPage();
    const resume = await screen.findAllByRole("button", { name: "Resume" });
    expect(resume).toHaveLength(1);
    fireEvent.click(resume[0]);
    await waitFor(() => expect(api.resume).toHaveBeenCalledWith("a"));
  });
});
