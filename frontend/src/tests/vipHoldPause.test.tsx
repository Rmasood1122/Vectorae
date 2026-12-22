import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ReviewQueuePanel } from "@/components/campaigns/ReviewQueuePanel";
import { listSendReviews, pauseVipHold } from "@/lib/api/sendReview";

vi.mock("@/lib/api/sendReview", () => ({
  listSendReviews: vi.fn(), approveSendReview: vi.fn(), pauseVipHold: vi.fn(),
  bulkApproveSendReviews: vi.fn(), rejectSendReview: vi.fn(),
}));

function show(until: string | null) {
  vi.mocked(listSendReviews).mockResolvedValue({
    total: 0, limit: 50, offset: 0, status: "pending", mailboxes: [], items: [],
    vip_hold_paused_until: until,
  } as never);
  render(<QueryClientProvider client={new QueryClient()}><ReviewQueuePanel /></QueryClientProvider>);
}

describe("pausing the executive hold", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(pauseVipHold).mockResolvedValue({ vip_hold_paused_until: null });
  });

  it("asks before pausing for two days", async () => {
    show(null);
    fireEvent.click(await screen.findByRole("button", { name: "Pause for 2 days" }));
    expect(pauseVipHold).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Yes, pause for 2 days" }));
    await waitFor(() => expect(pauseVipHold).toHaveBeenCalledWith(2));
  });

  it("says when it comes back and can be switched on early", async () => {
    show("2026-12-24T22:00:00Z");
    expect(await screen.findByText(/send without approval until/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Switch on now" }));
    await waitFor(() => expect(pauseVipHold).toHaveBeenCalledWith(0));
  });
});
