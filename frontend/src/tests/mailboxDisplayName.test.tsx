/** Naming a custom SMTP mailbox from the Settings card
 *  (docs/features/mailbox-display-name.md).
 *
 *  The column existed, the send path read it, PATCH /smtp-accounts/{id}
 *  accepted it and SmtpAccountPatch declared it -- and nothing ever sent it.
 *  The card RENDERED `display_name` when present and offered no way to set
 *  one, so all nine mailboxes on the live account held null or "", and the
 *  copy generator was told no sender name at all.
 *
 *  The suggestion derived from the address is deliberately a SUGGESTION:
 *  "Carla" is right for carla@ and wrong for info@ or a shared box, so it is
 *  prefilled where a person can correct it and never written on their behalf.
 */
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
    patchSmtpAccount: vi.fn(),
    testSmtpAccount: vi.fn(),
    deleteSmtpAccount: vi.fn(),
    createSmtpAccount: vi.fn(),
  };
});

import {
  listSmtpAccounts,
  patchSmtpAccount,
  suggestedDisplayName,
  type SmtpAccount,
} from "@/lib/api/smtpAccounts";
import { SmtpAccountsCard } from "@/components/settings/SmtpAccountsCard";

const mockedList = vi.mocked(listSmtpAccounts);
const mockedPatch = vi.mocked(patchSmtpAccount);

function mailbox(id: string, email: string, display_name: string | null = null): SmtpAccount {
  return {
    id, email_address: email, display_name, smtp_host: "smtp.example.com",
    smtp_port: 587, smtp_username: email, use_tls: true, daily_limit: 25,
    is_active: true,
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

beforeEach(() => {
  vi.clearAllMocks();
  mockedPatch.mockImplementation(async (id, patch) =>
    ({ ...mailbox(id, "carla@toplines.online"), ...patch }) as SmtpAccount);
});

describe("suggestedDisplayName", () => {
  it("capitalises the local part", () => {
    expect(suggestedDisplayName("carla@toplines.online")).toBe("Carla");
    expect(suggestedDisplayName("brooks@toplines.online")).toBe("Brooks");
  });

  it("suggests nothing for a shared or role mailbox", () => {
    // "Info" and "Sales" are not people. A wrong name signed on real mail
    // is worse than no name, so these fall back to empty.
    for (const box of ["info@x.com", "sales@x.com", "hello@x.com",
                       "support@x.com", "team@x.com", "admin@x.com",
                       "noreply@x.com", "contact@x.com", "billing@x.com",
                       "office@x.com"]) {
      expect(suggestedDisplayName(box)).toBe("");
    }
  });

  it("splits a dotted local part into two names", () => {
    expect(suggestedDisplayName("carla.duggan@x.com")).toBe("Carla Duggan");
  });

  it("drops digits-only and one-letter local parts", () => {
    expect(suggestedDisplayName("a@x.com")).toBe("");
    expect(suggestedDisplayName("12345@x.com")).toBe("");
  });

  it("returns empty for anything that is not an address", () => {
    expect(suggestedDisplayName("")).toBe("");
    expect(suggestedDisplayName("not-an-address")).toBe("");
  });
});

describe("naming a mailbox", () => {
  it("offers a Name control on a mailbox with no name", async () => {
    mockedList.mockResolvedValue([mailbox("a", "carla@toplines.online")]);
    renderCard();
    expect(await screen.findByRole("button", { name: /name carla@/i })).toBeTruthy();
  });

  it("prefills the suggestion but does not save it by itself", async () => {
    mockedList.mockResolvedValue([mailbox("a", "carla@toplines.online")]);
    renderCard();
    await userEvent.click(await screen.findByRole("button", { name: /name carla@/i }));
    const field = await screen.findByLabelText(/display name/i);
    expect((field as HTMLInputElement).value).toBe("Carla");
    expect(mockedPatch).not.toHaveBeenCalled();
  });

  it("saves the name through the PATCH route", async () => {
    mockedList.mockResolvedValue([mailbox("a", "carla@toplines.online")]);
    renderCard();
    await userEvent.click(await screen.findByRole("button", { name: /name carla@/i }));
    await userEvent.click(await screen.findByRole("button", { name: /^save name$/i }));
    await waitFor(() => expect(mockedPatch).toHaveBeenCalledWith(
      "a", { display_name: "Carla" }));
  });

  it("a corrected name is what gets saved", async () => {
    mockedList.mockResolvedValue([mailbox("a", "info@toplines.online")]);
    renderCard();
    await userEvent.click(await screen.findByRole("button", { name: /name info@/i }));
    const field = await screen.findByLabelText(/display name/i);
    expect((field as HTMLInputElement).value).toBe("");
    await userEvent.type(field, "TopLine Media");
    await userEvent.click(screen.getByRole("button", { name: /^save name$/i }));
    await waitFor(() => expect(mockedPatch).toHaveBeenCalledWith(
      "a", { display_name: "TopLine Media" }));
  });

  it("refuses to save a blank name", async () => {
    mockedList.mockResolvedValue([mailbox("a", "info@toplines.online")]);
    renderCard();
    await userEvent.click(await screen.findByRole("button", { name: /name info@/i }));
    await userEvent.click(await screen.findByRole("button", { name: /^save name$/i }));
    await waitFor(() => expect(mockedPatch).not.toHaveBeenCalled());
  });

  it("Cancel writes nothing", async () => {
    mockedList.mockResolvedValue([mailbox("a", "carla@toplines.online")]);
    renderCard();
    await userEvent.click(await screen.findByRole("button", { name: /name carla@/i }));
    await userEvent.click(screen.getByRole("button", { name: /^cancel$/i }));
    expect(mockedPatch).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByLabelText(/display name/i)).toBeNull());
  });

  it("a mailbox that already has a name offers Rename, prefilled with it", async () => {
    mockedList.mockResolvedValue([mailbox("a", "carla@toplines.online", "Carla Duggan")]);
    renderCard();
    await userEvent.click(await screen.findByRole("button", { name: /rename carla@/i }));
    expect(((await screen.findByLabelText(/display name/i)) as HTMLInputElement).value)
      .toBe("Carla Duggan");
  });
});
