/** The feedback page and Admin > Product updates. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn(),
}));
vi.mock("@/lib/api/client", () => ({
  apiClient: api,
  api: (path: string, opts?: { method?: string; body?: unknown }) =>
    (opts?.method === "POST" ? api.post(path, opts.body) : api.get(path)),
}));

import FeedbackPage from "@/app/(app)/feedback/page";
import AdminProductUpdatesPage from "@/app/(admin)/admin/product-updates/page";

let answer: unknown;

function show(page: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}>{page}</QueryClientProvider>);
}

beforeEach(() => {
  Object.values(api).forEach((fn) => fn.mockReset());
  api.get.mockImplementation(async () => answer);
});

it("feedback is stored as a support ticket", async () => {
  api.post.mockResolvedValue({});
  show(<FeedbackPage />);
  fireEvent.click(screen.getByLabelText("Good"));
  fireEvent.change(screen.getByLabelText(/what works/i), { target: { value: "Lead research is fast." } });
  fireEvent.click(screen.getByRole("button", { name: "Send feedback" }));
  await screen.findByText("Thank you");
  expect(api.post).toHaveBeenCalledWith("/support/tickets",
    { subject: "Feedback: 4 of 5", body: "Lead research is fast." });
});

describe("Admin > Product updates", () => {
  beforeEach(() => {
    HTMLDialogElement.prototype.showModal = function () { this.open = true; };
    HTMLDialogElement.prototype.close = function () { this.open = false; };
    answer = { audience: 12, updates: [{ id: "u1", title: "Faster checks", changed_on: "2026-12-20",
      published_at: null, sent: 0, preview: "Hi," }] };
  });

  it("sends only after a confirmation that says how many people", async () => {
    api.post.mockResolvedValue({});
    show(<AdminProductUpdatesPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Send to everyone" }));
    expect(api.post).not.toHaveBeenCalled();
    screen.getByText("Send to 12 people?");
    fireEvent.click(screen.getAllByRole("button", { name: "Send to everyone" }).at(-1)!);
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/admin/product-updates/u1/publish"));
  });

  it("keeps Save draft off while a comparison has no source", async () => {
    show(<AdminProductUpdatesPage />);
    await screen.findByText("Faster checks");
    for (const label of ["Title", "What changed", "What it affects",
      "Better than the last version", "Weaker than the last version"]) {
      fireEvent.change(screen.getByLabelText(label), { target: { value: "x" } });
    }
    fireEvent.change(screen.getByLabelText("Changed on"), { target: { value: "2026-12-20" } });
    const save = screen.getByRole("button", { name: "Save draft" });
    expect(save).toHaveProperty("disabled", false);
    fireEvent.change(screen.getByLabelText(/better than competitors/i), { target: { value: "Cheaper" } });
    expect(save).toHaveProperty("disabled", true);
  });
});
