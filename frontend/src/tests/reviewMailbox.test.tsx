import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ReviewQueuePanel } from "@/components/campaigns/ReviewQueuePanel";
import { approveSendReview, listSendReviews } from "@/lib/api/sendReview";

vi.mock("@/lib/api/sendReview", () => ({
  listSendReviews: vi.fn(), approveSendReview: vi.fn(),
  bulkApproveSendReviews: vi.fn(), rejectSendReview: vi.fn(),
}));

const DANA = { id: "m1", email_address: "dana@example.com", display_name: "Dana" };
const KIM = { id: "m2", email_address: "kim@example.com", display_name: "Kim" };

function show(sender: object | null, status = "pending") {
  vi.mocked(listSendReviews).mockResolvedValue({
    total: 1, limit: 50, offset: 0, status, mailboxes: [DANA, KIM],
    items: [{
      id: "r1", message_id: "x1", status, triggers: [], subject: "Hello", body: "Hi\n\nDana",
      edited: false, channel: "email", step_no: 1, message_status: "awaiting_review",
      lead: { id: "l1", full_name: "Al", title: null, company: null, email: null },
      sender, decision_note: null, decided_at: null, decided_by_user_id: null, created_at: null,
    }],
  } as never);
  render(<QueryClientProvider client={new QueryClient()}><ReviewQueuePanel /></QueryClientProvider>);
}

describe("review tab: which mailbox sends", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(approveSendReview).mockResolvedValue({} as never);
  });

  it("shows the mailbox and approves without changing it", async () => {
    show({ ...DANA, state: "ready" });
    const select = await screen.findByLabelText("Send from");
    expect(select).toHaveDisplayValue("Dana <dana@example.com>");
    fireEvent.click(screen.getByRole("button", { name: "Approve & send" }));
    await waitFor(() => expect(approveSendReview).toHaveBeenCalledWith("r1", { note: undefined }));
  });

  it("sends from the mailbox the reviewer picks", async () => {
    show({ ...DANA, state: "ready" });
    fireEvent.change(await screen.findByLabelText("Send from"), { target: { value: "m2" } });
    expect(screen.getByText(/signature changes to this mailbox/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Approve & send" }));
    await waitFor(() => expect(approveSendReview).toHaveBeenCalledWith(
      "r1", { note: undefined, sender_account_id: "m2" }));
  });

  it("says when the mailbox is switched off", async () => {
    show({ id: "m9", email_address: "old@example.com", display_name: "Old", state: "off" });
    expect(await screen.findByLabelText("Send from")).toHaveDisplayValue("Choose a mailbox");
    expect(screen.getByText(/old@example.com, which is switched off/)).toBeInTheDocument();
  });

  it("names the mailbox on a decided email", async () => {
    show({ ...KIM, state: "ready" }, "approved");
    expect(await screen.findByText(/From Kim <kim@example.com>/)).toBeInTheDocument();
  });
});
