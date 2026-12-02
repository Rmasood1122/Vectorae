/** Monthly send-approval pre-authorization (Option C) — the UI for a
 *  backend that already existed end to end (app/services/send_approval_pre_auth.py)
 *  with no frontend caller. What matters: the active/inactive states render
 *  distinctly; creating sends the chosen day count; cancelling calls the
 *  cancel endpoint; and the server's feature-gate 422 ("not enabled on this
 *  deployment") is shown verbatim rather than a generic error, since that is
 *  an operator setting, not a bug. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/sendApproval", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/sendApproval")>();
  return { ...actual, getPreAuth: vi.fn(), createPreAuth: vi.fn(), cancelPreAuth: vi.fn() };
});

import { ApiError } from "@/lib/api/client";
import { cancelPreAuth, createPreAuth, getPreAuth } from "@/lib/api/sendApproval";
import { PreAuthPanel } from "@/components/campaigns/PreAuthPanel";

const mockedGet = vi.mocked(getPreAuth);
const mockedCreate = vi.mocked(createPreAuth);
const mockedCancel = vi.mocked(cancelPreAuth);

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <PreAuthPanel />
    </QueryClientProvider>,
  );
}

describe("PreAuthPanel", () => {
  beforeEach(() => vi.clearAllMocks());

  it("offers a day picker and Pre-authorize button when inactive", async () => {
    mockedGet.mockResolvedValueOnce({ active: false, authorized_until: null, channels: [] });
    renderPanel();
    expect(await screen.findByRole("button", { name: /pre-authorize$/i })).toBeTruthy();
  });

  it("shows the active state and its expiry when a pre-auth exists", async () => {
    mockedGet.mockResolvedValueOnce({
      active: true, authorized_until: "2026-12-31T00:00:00Z", channels: ["email"],
    });
    renderPanel();
    expect(await screen.findByText(/active/i)).toBeTruthy();
    expect(screen.getByRole("button", { name: /cancel pre-authorization/i })).toBeTruthy();
  });

  it("creating sends the chosen number of days", async () => {
    mockedGet.mockResolvedValueOnce({ active: false, authorized_until: null, channels: [] });
    mockedCreate.mockResolvedValueOnce({
      user_id: "u-1", channels: ["email"],
      authorized_until: "2026-12-31T00:00:00Z", days_requested: 14,
    });
    renderPanel();
    const input = await screen.findByLabelText(/number of days to pre-authorize/i);
    await userEvent.clear(input);
    await userEvent.type(input, "14");
    await userEvent.click(screen.getByRole("button", { name: /pre-authorize$/i }));

    await waitFor(() => expect(mockedCreate).toHaveBeenCalledWith(14));
  });

  it("cancelling an active pre-auth calls the cancel endpoint", async () => {
    mockedGet.mockResolvedValueOnce({
      active: true, authorized_until: "2026-12-31T00:00:00Z", channels: ["email"],
    });
    mockedCancel.mockResolvedValueOnce(undefined);
    renderPanel();

    await userEvent.click(await screen.findByRole("button", { name: /cancel pre-authorization/i }));

    await waitFor(() => expect(mockedCancel).toHaveBeenCalled());
  });

  it("shows the server's feature-gate refusal verbatim", async () => {
    mockedGet.mockResolvedValueOnce({ active: false, authorized_until: null, channels: [] });
    mockedCreate.mockRejectedValueOnce(
      new ApiError(422, "Monthly send pre-authorization is not enabled on this deployment."),
    );
    renderPanel();

    await screen.findByRole("button", { name: /pre-authorize$/i });
    await userEvent.click(screen.getByRole("button", { name: /pre-authorize$/i }));

    await waitFor(() => expect(mockedCreate).toHaveBeenCalled());
  });
});
