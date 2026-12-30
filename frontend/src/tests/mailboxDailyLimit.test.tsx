/** One daily limit for every sending mailbox (docs/features/mailbox-daily-limit.md). */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const toast = vi.hoisted(() => vi.fn());
vi.mock("@/components/ui/toast", () => ({ useToast: () => toast }));
vi.mock("@/lib/api/smtpAccounts", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/smtpAccounts")>()),
  listSmtpAccounts: vi.fn(),
  patchSmtpAccount: vi.fn(),
}));

import { listSmtpAccounts, patchSmtpAccount, type SmtpAccount } from "@/lib/api/smtpAccounts";
import { SmtpAccountsCard } from "@/components/settings/SmtpAccountsCard";

const patch = vi.mocked(patchSmtpAccount);
const box = (id: string, daily_limit: number, is_active = true): SmtpAccount => ({
  id, email_address: `${id}@example.com`, display_name: id, smtp_host: "smtp.example.com",
  smtp_port: 587, smtp_username: id, use_tls: true, daily_limit, is_active,
});

async function setLimit(value: string) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <SmtpAccountsCard />
    </QueryClientProvider>,
  );
  await userEvent.type(await screen.findByLabelText(/emails a day, each sending mailbox/i), value);
  return screen.getByRole("button", { name: "Set limit" });
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(listSmtpAccounts).mockResolvedValue(
    [box("one", 25), box("two", 5), box("three", 10), box("off", 25, false)]);
  patch.mockImplementation(async (id, p) => ({ ...box(id, 25), ...p }) as SmtpAccount);
});

describe("one daily limit for every sending mailbox", () => {
  it("changes the sending mailboxes that differ, and sends nothing else", async () => {
    await userEvent.click(await setLimit("10"));
    await waitFor(() => expect(toast).toHaveBeenCalledWith(
      "Every sending mailbox is limited to 10 emails a day", "success"));
    expect(patch.mock.calls).toEqual([
      ["one", { daily_limit: 10 }], ["two", { daily_limit: 10 }]]);
  });

  it.each(["0", "51", "2.5"])("does not accept %s", async (value) => {
    expect(((await setLimit(value)) as HTMLButtonElement).disabled).toBe(true);
  });

  it("says where it stopped", async () => {
    patch.mockResolvedValueOnce(box("one", 10)).mockRejectedValueOnce(new Error("No answer."));
    await userEvent.click(await setLimit("10"));
    await waitFor(() => expect(toast).toHaveBeenCalledWith(
      expect.stringMatching(/two@example\.com: No answer\. 1 changed/), "error"));
  });
});
