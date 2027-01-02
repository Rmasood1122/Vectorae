/** Inactive custom SMTP mailboxes on the Settings card
 *  (docs/features/inactive-mailboxes.md).
 *
 *  A live account had 36 mailboxes, all switched off, and the card showed
 *  none of them: the list route returned active rows only. What matters here:
 *    * a switched-off mailbox is SHOWN, in its own "Not sending" group;
 *    * "Switch back on" tests the stored login first and re-enables only when
 *      the test passes -- a mailbox whose login is still rejected would be
 *      retired again by its next send;
 *    * a duplicate of a mailbox that is already sending cannot be switched
 *      on (two active rows for one real mailbox double its daily limit);
 *    * the password typed into "Re-enter password" goes to the PATCH route
 *      and is never rendered back.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/smtpAccounts", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/smtpAccounts")>();
  return {
    ...actual,
    listSmtpAccounts: vi.fn(),
    patchSmtpAccount: vi.fn(),
    testSmtpAccount: vi.fn(),
    runMailboxTest: vi.fn(),
    deleteSmtpAccount: vi.fn(),
    createSmtpAccount: vi.fn(),
  };
});

import { ApiError } from "@/lib/api/client";
import {
  groupMailboxes,
  listSmtpAccounts,
  patchSmtpAccount,
  runMailboxTest,
  testSmtpAccount,
  type SmtpAccount,
} from "@/lib/api/smtpAccounts";
import { SmtpAccountsCard } from "@/components/settings/SmtpAccountsCard";

const mockedList = vi.mocked(listSmtpAccounts);
const mockedPatch = vi.mocked(patchSmtpAccount);
const mockedTest = vi.mocked(testSmtpAccount);

const REJECTED = "SMTP connection failed — check host, port, credentials and TLS setting";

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

async function notSending() {
  return screen.findByRole("region", { name: /not sending/i });
}

beforeEach(() => {
  vi.clearAllMocks();
  mockedPatch.mockImplementation(async (id, patch) => ({
    ...mailbox(id, "x@example.com", false), ...patch,
  }) as SmtpAccount);
});

describe("groupMailboxes", () => {
  it("splits active from inactive", () => {
    const g = groupMailboxes([
      mailbox("a", "a@example.com", true),
      mailbox("b", "b@example.com", false),
    ]);
    expect(g.active.map((a) => a.id)).toEqual(["a"]);
    expect(g.inactive.map((r) => r.account.id)).toEqual(["b"]);
    expect(g.inactive[0]).toMatchObject({ duplicate: false, blockedByActive: false });
  });

  it("marks an inactive row as a duplicate when another row shares its address", () => {
    const g = groupMailboxes([
      mailbox("a", "Same@Example.com", true),
      mailbox("b", " same@example.com ", false),
      mailbox("c", "other@example.com", false),
    ]);
    const byId = Object.fromEntries(g.inactive.map((r) => [r.account.id, r]));
    expect(byId.b).toMatchObject({ duplicate: true, blockedByActive: true });
    expect(byId.c).toMatchObject({ duplicate: false, blockedByActive: false });
  });

  it("does not block inactive duplicates while none of them is active", () => {
    const g = groupMailboxes([
      mailbox("a", "same@example.com", false),
      mailbox("b", "same@example.com", false),
    ]);
    expect(g.inactive.every((r) => r.duplicate && !r.blockedByActive)).toBe(true);
  });
});

describe("SmtpAccountsCard — inactive mailboxes", () => {
  it("asks the API for inactive mailboxes too", async () => {
    mockedList.mockResolvedValue([]);
    renderCard();
    await waitFor(() => expect(mockedList).toHaveBeenCalledWith({ includeInactive: true }));
  });

  it("shows a switched-off mailbox in a Not sending group with the plain explanation", async () => {
    mockedList.mockResolvedValue([
      mailbox("a", "on@example.com", true),
      mailbox("b", "off@example.com", false),
    ]);
    renderCard();

    const group = await notSending();
    expect(within(group).getByText("off@example.com")).toBeTruthy();
    expect(within(group).queryByText("on@example.com")).toBeNull();
    // Requirement changed (founder decision 2026-12-03, docs/features/
    // inactive-mailboxes.md): a removal now erases the mailbox and the server
    // no longer lists it, so "or when it is removed" left this sentence.
    expect(within(group).getByText(
      "This mailbox is switched off. Vectorae switches a mailbox off when its login is " +
      "rejected or when it is paused — it cannot tell which. A removed mailbox is not listed.",
    )).toBeTruthy();
    // One mailbox is still sending, so the nothing-can-send line is absent.
    expect(screen.queryByText(/No custom SMTP mailbox can send/)).toBeNull();
  });

  it("shows no Not sending group when every mailbox is active", async () => {
    mockedList.mockResolvedValue([mailbox("a", "on@example.com", true)]);
    renderCard();
    expect(await screen.findByText("on@example.com")).toBeTruthy();
    expect(screen.queryByRole("region", { name: /not sending/i })).toBeNull();
  });

  it("says nothing can send when zero mailboxes are active", async () => {
    mockedList.mockResolvedValue([
      mailbox("a", "off1@example.com", false),
      mailbox("b", "off2@example.com", false),
    ]);
    renderCard();
    expect(await screen.findByText(
      "No custom SMTP mailbox can send. Email will go from your connected Gmail if you have one.",
    )).toBeTruthy();
  });

  // Requirement changed (founder request 2026-12-29, docs/features/
  // mailbox-round-trip-test.md): Test on ANY mailbox runs the full test, where
  // it only tried the login. "Switch back on" still tries the login alone.
  it("Test runs the full test on a switched-off mailbox and leaves it off", async () => {
    mockedList.mockResolvedValue([mailbox("b", "off@example.com", false)]);
    vi.mocked(runMailboxTest).mockResolvedValue({
      run_id: null, status: "failed", message: "Vectorae cannot read replies", warning: null,
    });
    renderCard();

    await userEvent.click(await screen.findByRole("button", { name: "Test off@example.com" }));

    expect(await screen.findByText("Vectorae cannot read replies")).toBeTruthy();
    expect(vi.mocked(runMailboxTest).mock.calls[0][0]).toBe("b");
    expect(mockedTest).not.toHaveBeenCalled();
    expect(mockedPatch).not.toHaveBeenCalled();
  });

  it("Switch back on does NOT re-enable when the login test fails", async () => {
    mockedList.mockResolvedValue([mailbox("b", "off@example.com", false)]);
    mockedTest.mockRejectedValue(new ApiError(422, REJECTED));
    renderCard();

    await userEvent.click(
      await screen.findByRole("button", { name: "Switch off@example.com back on" }));

    expect(await screen.findByText(new RegExp(`Not switched on.*${REJECTED}`))).toBeTruthy();
    expect(mockedTest).toHaveBeenCalledWith("b");
    expect(mockedPatch).not.toHaveBeenCalled();
  });

  it("Switch back on does NOT re-enable when the test answers ok:false", async () => {
    mockedList.mockResolvedValue([mailbox("b", "off@example.com", false)]);
    mockedTest.mockResolvedValue({ ok: false, detail: "login refused" });
    renderCard();

    await userEvent.click(
      await screen.findByRole("button", { name: "Switch off@example.com back on" }));

    expect(await screen.findByText(/Not switched on.*login refused/)).toBeTruthy();
    expect(mockedPatch).not.toHaveBeenCalled();
  });

  it("Switch back on tests first, then re-enables when the test passes", async () => {
    mockedList.mockResolvedValue([mailbox("b", "off@example.com", false)]);
    mockedTest.mockResolvedValue({ ok: true });
    renderCard();

    await userEvent.click(
      await screen.findByRole("button", { name: "Switch off@example.com back on" }));

    await waitFor(() => expect(mockedPatch).toHaveBeenCalledWith("b", { is_active: true }));
    expect(mockedTest.mock.invocationCallOrder[0])
      .toBeLessThan(mockedPatch.mock.invocationCallOrder[0]);
  });

  it("marks a duplicate and offers no Switch back on while its twin is sending", async () => {
    mockedList.mockResolvedValue([
      mailbox("a", "same@example.com", true),
      mailbox("b", "same@example.com", false),
      mailbox("c", "other@example.com", false),
    ]);
    renderCard();

    const group = await notSending();
    expect(within(group).getAllByText("Duplicate")).toHaveLength(1);
    expect(within(group).queryByRole("button", { name: "Switch same@example.com back on" }))
      .toBeNull();
    expect(within(group).getByText(/already sending from this address/i)).toBeTruthy();
    // The non-duplicate keeps its switch; the duplicate can still be tested.
    expect(within(group).getByRole("button", { name: "Switch other@example.com back on" }))
      .toBeTruthy();
    expect(within(group).getByRole("button", { name: "Test same@example.com" }))
      .toBeTruthy();
  });

  // The form now also holds the username, so its button says "Save login"
  // (docs/features/mailbox-login-diagnosis.md). Only what changed is sent.
  it("Re-enter password PATCHes the password alone and never renders it", async () => {
    mockedList.mockResolvedValue([mailbox("b", "off@example.com", false)]);
    renderCard();

    await userEvent.click(
      await screen.findByRole("button", { name: "Re-enter password for off@example.com" }));
    const input = screen.getByLabelText("New password for off@example.com");
    expect(input.getAttribute("type")).toBe("password");
    await userEvent.type(input, "not-a-real-secret");
    await userEvent.click(screen.getByRole("button", { name: "Save login" }));

    await waitFor(() =>
      expect(mockedPatch).toHaveBeenCalledWith("b", { smtp_password: "not-a-real-secret" }));
    expect(await screen.findByText(/login saved/i)).toBeTruthy();
    // Saving a password does not test it and does not switch the mailbox on.
    expect(mockedTest).not.toHaveBeenCalled();
    expect(screen.queryByText("not-a-real-secret")).toBeNull();
    expect(screen.queryByDisplayValue("not-a-real-secret")).toBeNull();
  });

  it("does not send an empty password", async () => {
    mockedList.mockResolvedValue([mailbox("b", "off@example.com", false)]);
    renderCard();

    await userEvent.click(
      await screen.findByRole("button", { name: "Re-enter password for off@example.com" }));
    expect(screen.getByRole("button", { name: "Save login" }))
      .toHaveProperty("disabled", true);
    expect(mockedPatch).not.toHaveBeenCalled();
  });
});
