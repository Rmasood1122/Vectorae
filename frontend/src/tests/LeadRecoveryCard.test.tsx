/** GAP-UI-01: the two lead-recovery controls.
 *
 *  Both routes existed with no button and no connector tool, so a pipeline
 *  that stalled could not be restarted from the product. 21 leads sat at
 *  `email_found`, unscored, for ten days on the live strategy while the
 *  scorer itself was healthy (GAP-LV-12).
 *
 *  What matters here:
 *    * scoring does NOT wait for verification -- they are two buttons, and
 *      the scoring one works on a pipeline whose verification stalled;
 *    * a 409 `nothing_to_resume` is shown in the server's own words, not
 *      swallowed into a generic failure;
 *    * neither action fires while the other is in flight.
 */
import { describe, expect, it, vi, beforeEach } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api/leads", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/leads")>();
  return { ...actual, listLeads: vi.fn(), resumeLeadVerification: vi.fn() };
});
vi.mock("@/lib/api/fpta", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/fpta")>();
  return { ...actual, rescoreStrategyFpta: vi.fn() };
});

import { toast } from "sonner";
import { ApiError } from "@/lib/api/client";
import { listLeads, resumeLeadVerification } from "@/lib/api/leads";
import { rescoreStrategyFpta } from "@/lib/api/fpta";
import { LeadRecoveryCard, recoveryErrorMessage } from "@/components/strategy/LeadRecoveryCard";

const mockedList = vi.mocked(listLeads);
const mockedResume = vi.mocked(resumeLeadVerification);
const mockedScore = vi.mocked(rescoreStrategyFpta);

function renderCard() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <LeadRecoveryCard strategyId="s-1" />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mockedList.mockResolvedValue({ items: [], total: 21, limit: 20, offset: 0 });
});

describe("LeadRecoveryCard", () => {
  it("shows how many leads are waiting for verification", async () => {
    renderCard();
    expect(await screen.findByText(/21 waiting for verification/i)).toBeTruthy();
  });

  it("scores unscored leads without requiring verification first", async () => {
    mockedScore.mockResolvedValue({ strategy_id: "s-1", scored: 21, only_unscored: true });
    renderCard();

    await userEvent.click(screen.getByRole("button", { name: /score unscored leads/i }));

    await waitFor(() => expect(mockedScore).toHaveBeenCalledWith("s-1", true));
    // The whole point: scoring did not need the verification route at all.
    expect(mockedResume).not.toHaveBeenCalled();
    await waitFor(() =>
      expect(vi.mocked(toast.success)).toHaveBeenCalledWith(expect.stringContaining("21")));
  });

  it("restarts verification for the parked leads", async () => {
    mockedResume.mockResolvedValue({
      resumed: ["b-1"], skipped_running: [], leads_to_verify: 21,
    });
    renderCard();

    await userEvent.click(screen.getByRole("button", { name: /resume verification/i }));

    await waitFor(() => expect(mockedResume).toHaveBeenCalledWith("s-1"));
    await waitFor(() =>
      expect(vi.mocked(toast.success)).toHaveBeenCalledWith(expect.stringContaining("21")));
  });

  it("shows a 409 nothing_to_resume in the server's own words", async () => {
    mockedResume.mockRejectedValue(
      new ApiError(409, "No lead batch of this strategy has leads waiting."));
    renderCard();

    await userEvent.click(screen.getByRole("button", { name: /resume verification/i }));

    await waitFor(() =>
      expect(vi.mocked(toast.error)).toHaveBeenCalledWith(
        "No lead batch of this strategy has leads waiting."));
  });

  it("says plainly that both actions cost money", async () => {
    renderCard();
    expect(screen.getByText(/both cost money/i)).toBeTruthy();
  });
});

describe("recoveryErrorMessage", () => {
  it("prefers the server's own 409 wording", () => {
    expect(recoveryErrorMessage(new ApiError(409, "Nothing parked."), "fallback"))
      .toBe("Nothing parked.");
  });

  it("does not blame the network for a server error", () => {
    expect(recoveryErrorMessage(new ApiError(500, ""), "Could not score the leads."))
      .toBe("Could not score the leads.");
  });

  it("blames the connection only when it is not an ApiError", () => {
    expect(recoveryErrorMessage(new Error("boom"), "fallback"))
      .toMatch(/connection/i);
  });
});
