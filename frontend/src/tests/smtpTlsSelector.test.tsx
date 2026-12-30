/** Encryption selector and Cloudflare preset on the Settings SMTP form
 *  (app/services/cloudflare_smtp.py, docs/features/cloudflare-smtp-connect.md).
 *
 *  The form always sent `use_tls: true` (STARTTLS), so implicit-TLS hosts such
 *  as Cloudflare on port 465 could not be connected from the UI. What matters:
 *    * the Cloudflare preset fills host, port 465, implicit TLS and `api_token`;
 *    * the selector changes what is submitted, and a normal preset keeps STARTTLS;
 *    * the submitted body carries the chosen encryption. */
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

describe("SMTP encryption selector", () => {
  it("defaults to STARTTLS, as before", async () => {
    renderCard();
    await openForm();

    expect(screen.getByLabelText("Encryption")).toHaveValue("starttls");
  });

  it("the Cloudflare preset fills host, port 465, implicit TLS and api_token", async () => {
    renderCard();
    await openForm();

    await userEvent.click(screen.getByRole("button", { name: "Cloudflare Email (API token)" }));

    expect(screen.getByLabelText("SMTP host *")).toHaveValue("smtp.mx.cloudflare.net");
    expect(screen.getByLabelText("Port")).toHaveValue(465);
    expect(screen.getByLabelText("Encryption")).toHaveValue("implicit");
    expect(screen.getByLabelText("SMTP username *")).toHaveValue("api_token");
  });

  it("a normal preset goes back to STARTTLS on 587", async () => {
    renderCard();
    await openForm();
    await userEvent.click(screen.getByRole("button", { name: "Cloudflare Email (API token)" }));

    await userEvent.click(screen.getByRole("button", { name: "Gmail (App Password)" }));

    expect(screen.getByLabelText("Encryption")).toHaveValue("starttls");
    expect(screen.getByLabelText("Port")).toHaveValue(587);
  });

  it("submits use_tls=false when implicit TLS is chosen", async () => {
    renderCard();
    await openForm();
    await userEvent.click(screen.getByRole("button", { name: "Cloudflare Email (API token)" }));
    await userEvent.type(screen.getByLabelText("From address *"), "ops@example.com");
    await userEvent.type(screen.getByLabelText("Password *"), "tok-123");

    await userEvent.click(screen.getByRole("button", { name: /Connect|Save|Add/i }));

    await waitFor(() => expect(mockedCreate).toHaveBeenCalledTimes(1));
    expect(mockedCreate.mock.calls[0][0]).toMatchObject({
      smtp_host: "smtp.mx.cloudflare.net",
      smtp_port: 465,
      smtp_username: "api_token",
      use_tls: false,
    });
  });
});

/** Typing the From address one key at a time used to leave only its first
 *  letter in the username, so the server refused every login (SMTP 535). */
describe("SMTP username follows the From address", () => {
  const from = () => screen.getByLabelText("From address *");
  const username = () => screen.getByLabelText("SMTP username *");

  it("submits the whole typed address as the username", async () => {
    renderCard();
    await openForm();
    await userEvent.type(from(), "tiffany@example.com");
    await userEvent.type(screen.getByLabelText("App password *"), "pw-123");

    await userEvent.click(screen.getByRole("button", { name: "Connect account" }));

    await waitFor(() => expect(mockedCreate).toHaveBeenCalledTimes(1));
    expect(mockedCreate.mock.calls[0][0]).toMatchObject({
      email_address: "tiffany@example.com",
      smtp_username: "tiffany@example.com",
    });
  });

  it("follows a correction to the address", async () => {
    renderCard();
    await openForm();
    await userEvent.type(from(), "tifany@example.com");
    await userEvent.clear(from());
    await userEvent.type(from(), "tiffany@example.com");

    expect(username()).toHaveValue("tiffany@example.com");
  });

  it("never overwrites a username the user typed", async () => {
    renderCard();
    await openForm();
    await userEvent.type(username(), "login-7");
    await userEvent.type(from(), "tiffany@example.com");

    expect(username()).toHaveValue("login-7");
  });

  it("keeps a preset's own username", async () => {
    renderCard();
    await openForm();
    await userEvent.click(screen.getByRole("button", { name: "Cloudflare Email (API token)" }));
    await userEvent.type(from(), "ops@example.com");

    expect(username()).toHaveValue("api_token");
  });
});
