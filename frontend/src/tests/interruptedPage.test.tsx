/** Interrupted emails: did it go out? (docs/features/interrupted-emails.md) */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/interruptedSends", async (original) => ({
  ...(await original<typeof import("@/lib/api/interruptedSends")>()),
  interruptedApi: { list: vi.fn(), wentOut: vi.fn(), sendAgain: vi.fn() },
}));

import { InterruptedPage } from "@/components/interrupted/InterruptedPage";
import { NAV } from "@/components/shell/nav";
import { moreGroups } from "@/components/templates/pages";
import { interruptedApi, type InterruptedSend } from "@/lib/api/interruptedSends";

const mail = (over: Partial<InterruptedSend> = {}): InterruptedSend => ({
  message_id: "m1", state: "interrupted", explanation: "Sending stopped part-way.", may_have_gone_out: true,
  can_mark_went_out: true, can_send_again: true, lead_id: "l1", lead_name: "Sam Sample",
  lead_email: "sam@example.com", company: "Sample Co", strategy_id: "s1", sequence_id: "q1",
  sequence_name: "Roofers", channel: "email", step_no: 2, subject: "A question",
  mailbox: "me@example.com", stopped_at: "2026-12-28T09:00:00+00:00", detail: null, ...over,
});
const listed = (...items: InterruptedSend[]) => ({ items, total: items.length, limit: 200 });

function open() {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <InterruptedPage /></QueryClientProvider>);
}

beforeEach(() => {
  // jsdom has no modal dialogs.
  HTMLDialogElement.prototype.showModal = function open(this: HTMLDialogElement) { this.open = true; };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) { this.open = false; };
  for (const f of Object.values(interruptedApi)) vi.mocked(f).mockReset();
  vi.mocked(interruptedApi.list).mockResolvedValue(listed(mail()));
});

describe("InterruptedPage", () => {
  it("shows who, what, which mailbox and what is known", async () => {
    open();
    const card = await screen.findByRole("listitem");
    for (const text of ["Sam Sample", "A question", "me@example.com", "Sending stopped part-way.", "Step 2"]) {
      expect(card).toHaveTextContent(text);
    }
  });

  it("asks to check the Sent folder of that mailbox before sending again", async () => {
    vi.mocked(interruptedApi.sendAgain).mockResolvedValue({ message_id: "m1", status: "scheduled" });
    open();
    fireEvent.click(await screen.findByRole("button", { name: /^Send again/ }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent(/look in the Sent folder of me@example.com first/i);
    expect(dialog).toHaveTextContent(/twice/);
    expect(interruptedApi.sendAgain).not.toHaveBeenCalled();
    vi.mocked(interruptedApi.list).mockResolvedValue(listed());
    fireEvent.click(within(dialog).getByRole("button", { name: "Send again" }));
    await waitFor(() => expect(interruptedApi.sendAgain).toHaveBeenCalledWith("m1"));
    expect(await screen.findByText(/No email was interrupted/)).toBeInTheDocument();
  });

  it("records that it went out", async () => {
    vi.mocked(interruptedApi.wentOut).mockResolvedValue({ message_id: "m1", status: "sent" });
    open();
    fireEvent.click(await screen.findByRole("button", { name: /^It went out/ }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "It went out" }));
    await waitFor(() => expect(interruptedApi.wentOut).toHaveBeenCalledWith("m1"));
    expect(interruptedApi.sendAgain).not.toHaveBeenCalled();
  });

  it("does not ask about the Sent folder for an email that was refused each time", async () => {
    vi.mocked(interruptedApi.list).mockResolvedValue(listed(mail({
      state: "retries_used_up", may_have_gone_out: false, can_mark_went_out: false })));
    open();
    fireEvent.click(await screen.findByRole("button", { name: /^Send again/ }));
    expect(screen.queryByRole("button", { name: /^It went out/ })).not.toBeInTheDocument();
    expect(await screen.findByRole("dialog")).not.toHaveTextContent(/twice/);
  });

  it("keeps a refusal on the screen", async () => {
    vi.mocked(interruptedApi.sendAgain).mockRejectedValue(new Error("This email has just changed."));
    open();
    fireEvent.click(await screen.findByRole("button", { name: /^Send again/ }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Send again" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("This email has just changed.");
  });

  it("shows an error and no empty list when it cannot load", async () => {
    vi.mocked(interruptedApi.list).mockRejectedValue(new Error("Could not reach the server"));
    open();
    expect(await screen.findByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(screen.queryByText(/No email was interrupted/)).not.toBeInTheDocument();
  });

  it("is in the menu of the classic layout and of every template", () => {
    expect(NAV.map((n) => n.href)).toContain("/interrupted");
    const group = moreGroups().find((g) => g.items.some((i) => i.href === "/interrupted"));
    expect(group?.title).toBe("Results");
  });
});
