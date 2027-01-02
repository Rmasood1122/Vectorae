/** The stored login of a custom mailbox can be seen and corrected
 *  (docs/features/mailbox-login-diagnosis.md). A wrong username looks exactly
 *  like a wrong password, and the card never showed it. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/smtpAccounts", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/smtpAccounts")>()),
  listSmtpAccounts: vi.fn(),
  patchSmtpAccount: vi.fn(),
}));

import {
  listSmtpAccounts, patchSmtpAccount, type SmtpAccount,
} from "@/lib/api/smtpAccounts";
import { SmtpAccountsCard } from "@/components/settings/SmtpAccountsCard";

const BOX = "sender@example.com";

function show(smtp_username: string, is_active = true) {
  const box: SmtpAccount = {
    id: "b", email_address: BOX, display_name: null, smtp_host: "smtp.example.com",
    smtp_port: 587, smtp_username, use_tls: true, daily_limit: 25, is_active,
  };
  vi.mocked(listSmtpAccounts).mockResolvedValue([box]);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <SmtpAccountsCard />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(patchSmtpAccount).mockResolvedValue({} as never);
});

describe("mailbox login", () => {
  it("shows a username that is not the address", async () => {
    show("s");
    expect(await screen.findByText('signs in as "s"')).toBeTruthy();
  });

  it("says nothing when the username is the address", async () => {
    show(BOX.toUpperCase());
    await screen.findByRole("button", { name: `Login of ${BOX}` });
    expect(screen.queryByText(/signs in as/)).toBeNull();
  });

  it.each([[true, `Login of ${BOX}`], [false, `Re-enter password for ${BOX}`]])(
    "corrects the username and keeps the password (active: %s)", async (active, button) => {
      show("s", active);
      await userEvent.click(await screen.findByRole("button", { name: button }));
      const save = screen.getByRole("button", { name: "Save login" });
      expect(save).toHaveProperty("disabled", true);
      const input = screen.getByLabelText(`Username for ${BOX}`);
      await userEvent.clear(input);
      await userEvent.type(input, BOX);
      await userEvent.click(save);
      await waitFor(() =>
        expect(patchSmtpAccount).toHaveBeenCalledWith("b", { smtp_username: BOX }));
      expect(await screen.findByText(/login saved/i)).toBeTruthy();
    });

  it("does not keep Cloudflare's username for the next provider", async () => {
    show(BOX);
    await userEvent.click(await screen.findByRole("button", { name: /Add account/i }));
    await userEvent.click(screen.getByRole("button", { name: "Cloudflare Email (API token)" }));
    expect(screen.getByLabelText(/SMTP username/)).toHaveProperty("value", "api_token");
    await userEvent.click(screen.getByRole("button", { name: "Custom" }));
    expect(screen.getByLabelText(/SMTP username/)).toHaveProperty("value", "");
  });

  it("asks the browser not to fill in the Vectorae sign-in", async () => {
    show(BOX);
    await userEvent.click(await screen.findByRole("button", { name: /Add account/i }));
    expect(screen.getByLabelText(/SMTP username/).getAttribute("autocomplete")).toBe("off");
    expect(screen.getByLabelText(/^(App )?password \*/i).getAttribute("autocomplete"))
      .toBe("new-password");
  });
});
