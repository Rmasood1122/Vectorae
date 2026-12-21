/** "Manually verify imported leads" (docs/features/bulk-import-manual-verify.md,
 *  "Bulk action").
 *
 *  What matters here:
 *    * the first press is a PREVIEW (`dry_run: true`) and changes nothing;
 *    * the apply needs a non-blank reason, and sends the exact count the
 *      person was shown, so a count that moved is refused by the server;
 *    * a verifier result that is not clean is stated before confirming;
 *    * the button sits on the strategy page's Stuck leads card. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api/leads", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/leads")>();
  return { ...actual, listLeads: vi.fn(), verifyImportedLeads: vi.fn(),
           resumeLeadVerification: vi.fn() };
});
vi.mock("@/lib/api/fpta", () => ({ rescoreStrategyFpta: vi.fn() }));

import { ApiError } from "@/lib/api/client";
import { listLeads, verifyImportedLeads } from "@/lib/api/leads";
import { LeadRecoveryCard } from "@/components/strategy/LeadRecoveryCard";

const mockedList = vi.mocked(listLeads);
const mockedVerify = vi.mocked(verifyImportedLeads);

function renderCard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <LeadRecoveryCard strategyId="s1" />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mockedList.mockResolvedValue({ items: [], total: 0 } as never);
});

describe("Manually verify imported leads", () => {
  it("sits on the Stuck leads card beside Score and Resume", () => {
    renderCard();
    expect(screen.getByRole("button", { name: "Manually verify imported leads" }))
      .toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Score unscored leads" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Resume verification" })).toBeInTheDocument();
  });

  it("the first press is a preview that changes nothing", async () => {
    mockedVerify.mockResolvedValueOnce({
      dry_run: true, eligible: 4, by_status: { flagged: 4 }, without_clean_verdict: 0,
    });
    renderCard();

    await userEvent.click(screen.getByRole("button", { name: "Manually verify imported leads" }));

    expect(mockedVerify).toHaveBeenCalledTimes(1);
    expect(mockedVerify).toHaveBeenCalledWith("s1", { dry_run: true });
    expect(await screen.findByText(/declares 4 imported leads verified/)).toBeInTheDocument();
  });

  it("states how many leads lack a clean verifier result before confirming", async () => {
    mockedVerify.mockResolvedValueOnce({
      dry_run: true, eligible: 3, by_status: { flagged: 3 }, without_clean_verdict: 2,
    });
    renderCard();

    await userEvent.click(screen.getByRole("button", { name: "Manually verify imported leads" }));

    expect(await screen.findByText(/2 of them have no clean verifier result/))
      .toBeInTheDocument();
  });

  it("keeps the confirm button off until a reason is typed", async () => {
    mockedVerify.mockResolvedValueOnce({
      dry_run: true, eligible: 2, by_status: { email_found: 2 }, without_clean_verdict: 0,
    });
    renderCard();
    await userEvent.click(screen.getByRole("button", { name: "Manually verify imported leads" }));

    const confirm = await screen.findByRole("button", { name: "Verify 2" });
    expect(confirm).toBeDisabled();
    await userEvent.type(screen.getByLabelText(/Why are you verifying them/), "uploaded by me");
    expect(confirm).toBeEnabled();
  });

  it("applies with the reason and the exact count the person was shown", async () => {
    mockedVerify
      .mockResolvedValueOnce({
        dry_run: true, eligible: 2, by_status: { flagged: 2 }, without_clean_verdict: 0,
      })
      .mockResolvedValueOnce({
        dry_run: false, verified: 2, run_id: "r1", without_clean_verdict: 0,
      });
    renderCard();
    await userEvent.click(screen.getByRole("button", { name: "Manually verify imported leads" }));
    await userEvent.type(await screen.findByLabelText(/Why are you verifying them/),
                         "I uploaded these");
    await userEvent.click(screen.getByRole("button", { name: "Verify 2" }));

    await waitFor(() => expect(mockedVerify).toHaveBeenCalledTimes(2));
    expect(mockedVerify).toHaveBeenLastCalledWith("s1", {
      dry_run: false, reason: "I uploaded these", expected_count: 2,
    });
  });

  it("shows the server's refusal when the count has moved", async () => {
    mockedVerify
      .mockResolvedValueOnce({
        dry_run: true, eligible: 2, by_status: { flagged: 2 }, without_clean_verdict: 0,
      })
      .mockRejectedValueOnce(new ApiError(
        409,
        "3 leads are now eligible, not the 2 you confirmed. Nothing was changed.",
        "bulk_verify_count_changed",
      ));
    renderCard();
    await userEvent.click(screen.getByRole("button", { name: "Manually verify imported leads" }));
    await userEvent.type(await screen.findByLabelText(/Why are you verifying them/), "ok");
    await userEvent.click(screen.getByRole("button", { name: "Verify 2" }));

    const { toast } = await import("sonner");
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(vi.mocked(toast.error).mock.calls[0][0])
      .toContain("3 leads are now eligible");
  });
});
