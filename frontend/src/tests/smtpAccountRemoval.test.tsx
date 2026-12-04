/** Removing a custom SMTP mailbox from the Settings card
 *  (docs/features/inactive-mailboxes.md, founder decision 2026-12-03).
 *
 *  A removal used to be a soft delete: the mailbox moved to "Not sending" and
 *  could be switched back on. It now ERASES the stored password, the server
 *  stops listing the mailbox, and it cannot come back. What matters here:
 *    * the confirmation says so BEFORE anything is sent, and declining it
 *      sends nothing;
 *    * the success message no longer says the mailbox moved to "Not sending";
 *    * a switched-off mailbox can be removed too (otherwise the password of a
 *      mailbox whose login was rejected could never be erased from the app);
 *    * the "Not sending" explanation no longer lists removal as a cause.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const toast = vi.fn();
vi.mock("@/components/ui/toast", () => ({ useToast: () => toast }));

vi.mock("@/lib/api/smtpAccounts", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/smtpAccounts")>();
  return {
    ...actual,
    listSmtpAccounts: vi.fn(),
    patchSmtpAccount: vi.fn(),
    testSmtpAccount: vi.fn(),
    deleteSmtpAccount: vi.fn(),
    createSmtpAccount: vi.fn(),
  };
});

import {
  deleteSmtpAccount,
  listSmtpAccounts,
  type SmtpAccount,
} from "@/lib/api/smtpAccounts";
import { SmtpAccountsCard } from "@/components/settings/SmtpAccountsCard";

const mockedList = vi.mocked(listSmtpAccounts);
const mockedDelete = vi.mocked(deleteSmtpAccount);

function mailbox(id: string, email: string, is_active: boolean): SmtpAccount {
  return {
    id, email_address: email, display_name: null, smtp_host: "smtp.example.com",
    smtp_port: 587, smtp_username: email, use_tls: true, daily_limit: 25, is_active,
  };
}

function renderCard() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <SmtpAccountsCard />
    </QueryClientProvider>,
  );
}

let confirmSpy: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  vi.clearAllMocks();
  mockedDelete.mockResolvedValue(undefined);
  confirmSpy = vi.spyOn(window, "confirm");
});

afterEach(() => {
  confirmSpy.mockRestore();
});

describe("SmtpAccountsCard — removing a mailbox", () => {
  it("says the password is erased and the mailbox cannot come back, before removing", async () => {
    mockedList.mockResolvedValue([mailbox("a", "on@example.com", true)]);
    confirmSpy.mockReturnValue(true);
    renderCard();

    await userEvent.click(await screen.findByRole("button", { name: "Remove on@example.com" }));

    const question = String(confirmSpy.mock.calls[0][0]);
    expect(question).toContain("on@example.com");
    expect(question).toMatch(/password is erased/i);
    expect(question).toMatch(/cannot be switched back on/i);
    expect(question).toMatch(/add it again/i);
    await waitFor(() => expect(mockedDelete).toHaveBeenCalledWith("a"));
  });

  it("sends nothing when the confirmation is declined", async () => {
    mockedList.mockResolvedValue([mailbox("a", "on@example.com", true)]);
    confirmSpy.mockReturnValue(false);
    renderCard();

    await userEvent.click(await screen.findByRole("button", { name: "Remove on@example.com" }));

    expect(confirmSpy).toHaveBeenCalledTimes(1);
    expect(mockedDelete).not.toHaveBeenCalled();
  });

  it("reports the removal without saying the mailbox moved to Not sending", async () => {
    mockedList.mockResolvedValue([mailbox("a", "on@example.com", true)]);
    confirmSpy.mockReturnValue(true);
    renderCard();

    await userEvent.click(await screen.findByRole("button", { name: "Remove on@example.com" }));

    await waitFor(() => expect(toast).toHaveBeenCalled());
    const [text, tone] = toast.mock.calls[0];
    expect(tone).toBe("success");
    expect(text).toMatch(/removed/i);
    expect(text).toMatch(/password was erased/i);
    expect(text).not.toMatch(/Not sending/);
    expect(text).not.toMatch(/switched off/i);
  });

  it("lets a switched-off mailbox be removed, with the same warning", async () => {
    mockedList.mockResolvedValue([mailbox("b", "off@example.com", false)]);
    confirmSpy.mockReturnValue(true);
    renderCard();

    const group = await screen.findByRole("region", { name: /not sending/i });
    await userEvent.click(within(group).getByRole("button", { name: "Remove off@example.com" }));

    expect(String(confirmSpy.mock.calls[0][0])).toMatch(/password is erased/i);
    await waitFor(() => expect(mockedDelete).toHaveBeenCalledWith("b"));
  });

  it("shows the server's refusal when a removal fails", async () => {
    mockedList.mockResolvedValue([mailbox("b", "off@example.com", false)]);
    mockedDelete.mockRejectedValue(new Error("SMTP account not found"));
    confirmSpy.mockReturnValue(true);
    renderCard();

    const group = await screen.findByRole("region", { name: /not sending/i });
    await userEvent.click(within(group).getByRole("button", { name: "Remove off@example.com" }));

    expect(await within(group).findByText("Not removed: SMTP account not found")).toBeTruthy();
  });

  it("no longer lists removal as a reason a mailbox is switched off", async () => {
    mockedList.mockResolvedValue([mailbox("b", "off@example.com", false)]);
    renderCard();

    const group = await screen.findByRole("region", { name: /not sending/i });
    const explanation = within(group).getByText(/This mailbox is switched off/);
    expect(explanation.textContent).not.toMatch(/when it is removed/);
    expect(explanation.textContent).toMatch(/removed mailbox is not listed/i);
  });
});
