/** Reply-inbox (IMAP) fields on the Settings SMTP form.
 *  Replies and bounces are read over IMAP (docs/features/inactive-mailboxes.md,
 *  GAP-OUT-19). Cloudflare Email Service cannot be read over IMAP, so its
 *  reply inbox must be a separate mailbox the user names. What matters:
 *    * a provider preset fills the IMAP host;
 *    * a blank IMAP host is sent as absent, never as an empty string;
 *    * a typed IMAP host and port are sent. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/smtpAccounts", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/smtpAccounts")>();
  return {
    ...actual,
    listSmtpAccounts: vi.fn(),
    createSmtpAccount: vi.fn(),
    patchSmtpAccount: vi.fn(),
    testSmtpAccount: vi.fn(),
    deleteSmtpAccount: vi.fn(),
  };
});

import { createSmtpAccount, listSmtpAccounts } from "@/lib/api/smtpAccounts";
import { SmtpAccountsCard } from "@/components/settings/SmtpAccountsCard";

const mockedList = vi.mocked(listSmtpAccounts);
const mockedCreate = vi.mocked(createSmtpAccount);

function renderCard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <SmtpAccountsCard />
    </QueryClientProvider>,
  );
}

async function openForm() {
  await userEvent.click(await screen.findByRole("button", { name: /Add account/i }));
}

beforeEach(() => {
  vi.clearAllMocks();
  mockedList.mockResolvedValue([] as never);
  mockedCreate.mockResolvedValue({} as never);
});

describe("reply inbox (IMAP) fields", () => {
  it("a Zoho preset fills the IMAP host", async () => {
    renderCard();
    await openForm();
    await userEvent.click(screen.getByRole("button", { name: "Zoho Mail" }));

    expect(screen.getByLabelText(/Reply inbox host/)).toHaveValue("imap.zoho.com");
  });

  it("the Cloudflare preset leaves the reply inbox blank for the user to name", async () => {
    renderCard();
    await openForm();
    await userEvent.click(screen.getByRole("button", { name: "Cloudflare Email (API token)" }));

    expect(screen.getByLabelText(/Reply inbox host/)).toHaveValue("");
  });

  it("a blank reply inbox is sent as absent", async () => {
    renderCard();
    await openForm();
    await userEvent.click(screen.getByRole("button", { name: "Cloudflare Email (API token)" }));
    await userEvent.type(screen.getByLabelText("From address *"), "welcome@market.toplinesmedia.com");
    await userEvent.type(screen.getByLabelText("Password *"), "tok-123");

    await userEvent.click(screen.getByRole("button", { name: /Connect account/i }));

    await waitFor(() => expect(mockedCreate).toHaveBeenCalledTimes(1));
    expect(mockedCreate.mock.calls[0][0].imap_host).toBeUndefined();
  });

  it("a typed reply inbox host and port are sent", async () => {
    renderCard();
    await openForm();
    await userEvent.click(screen.getByRole("button", { name: "Cloudflare Email (API token)" }));
    await userEvent.type(screen.getByLabelText("From address *"), "welcome@market.toplinesmedia.com");
    await userEvent.type(screen.getByLabelText("Password *"), "tok-123");
    await userEvent.type(screen.getByLabelText(/Reply inbox host/), "imap.example-inbox.com");

    await userEvent.click(screen.getByRole("button", { name: /Connect account/i }));

    await waitFor(() => expect(mockedCreate).toHaveBeenCalledTimes(1));
    expect(mockedCreate.mock.calls[0][0]).toMatchObject({
      imap_host: "imap.example-inbox.com",
      imap_port: 993,
    });
  });
});
