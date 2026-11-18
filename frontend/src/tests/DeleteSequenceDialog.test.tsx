/** GAP-LV-06: deleting a duplicate sequence from the UI.
 *
 *  The behaviour that matters is the REFUSAL. A sequence that has already sent
 *  cannot be deleted -- those message rows are the record of what was mailed,
 *  and an unsubscribe complaint is answered from them. The server returns 409
 *  `sequence_has_sent_mail`; this dialog must show that in the server's own
 *  words and leave the dialog open, rather than swallowing it into a generic
 *  "something went wrong" that teaches the person nothing.
 */
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api/outreach", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/outreach")>();
  return { ...actual, deleteSequence: vi.fn() };
});

import { toast } from "sonner";
import { ApiError } from "@/lib/api/client";
import { deleteSequence } from "@/lib/api/outreach";
import { DeleteSequenceDialog } from "@/components/campaigns/DeleteSequenceDialog";

beforeAll(() => {
  // jsdom does not implement the modal half of <dialog>.
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
});

const mockedDelete = vi.mocked(deleteSequence);

function renderDialog() {
  const onClose = vi.fn();
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <DeleteSequenceDialog
        strategyId="s-1"
        sequenceId="seq-1"
        sequenceName="Outreach"
        open
        onClose={onClose}
      />
    </QueryClientProvider>,
  );
  return { onClose };
}

const deleteButton = () =>
  screen.getByRole("button", { name: /delete sequence|deleting/i });

describe("DeleteSequenceDialog", () => {
  beforeEach(() => vi.clearAllMocks());

  it("names the sequence, so you cannot delete the wrong duplicate", () => {
    renderDialog();
    expect(screen.getByText(/delete "outreach"\?/i)).toBeTruthy();
  });

  it("warns that queued messages go with it and that it cannot be undone", () => {
    renderDialog();
    expect(screen.getByText(/cannot be undone/i)).toBeTruthy();
    expect(screen.getByText(/still queued/i)).toBeTruthy();
  });

  it("deletes and closes on confirm", async () => {
    mockedDelete.mockResolvedValueOnce(undefined);
    const { onClose } = renderDialog();

    await userEvent.click(deleteButton());

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(mockedDelete).toHaveBeenCalledWith("seq-1");
    expect(toast.success).toHaveBeenCalledWith('Deleted "Outreach".');
  });

  it("shows the server's refusal for a sequence that has sent, and stays open",
     async () => {
    // api() flattens the server's {error, message} into (detail, code), so
    // this is the shape the dialog really receives.
    mockedDelete.mockRejectedValueOnce(
      new ApiError(
        409,
        "this sequence has already sent 3 message(s); deleting it would " +
          "destroy the record of what was sent. Pause it instead.",
        "sequence_has_sent_mail",
      ),
    );
    const { onClose } = renderDialog();

    await userEvent.click(deleteButton());

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/already sent 3 message/i);
    expect(alert.textContent).toMatch(/pause it instead/i);
    expect(onClose).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("cancel closes without deleting", async () => {
    const { onClose } = renderDialog();
    await userEvent.click(screen.getByRole("button", { name: /cancel/i }));
    expect(onClose).toHaveBeenCalled();
    expect(mockedDelete).not.toHaveBeenCalled();
  });
});
