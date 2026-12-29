/** The full mailbox test on the Settings card (docs/features/mailbox-round-trip-test.md).
 *  The server waits for nothing, so the page drives the test: what matters is
 *  that it goes on until a verdict, shows it, and stops when the page closes. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/client")>()),
  apiClient: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

import { ApiError, apiClient } from "@/lib/api/client";
import { mailboxTestDelay } from "@/lib/api/smtpAccounts";
import { SmtpAccountsCard } from "@/components/settings/SmtpAccountsCard";

const post = vi.mocked(apiClient.post);
const BASE = "/smtp-accounts/a/round-trip";
const running = (message: string) => ({ run_id: "r1", status: "running", message, warning: null });

async function openAndTest() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}><SmtpAccountsCard /></QueryClientProvider>,
  );
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Test on@example.com" }));
    await vi.advanceTimersByTimeAsync(0);
  });
  return view;
}
const wait = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

beforeEach(() => {
  vi.useFakeTimers();
  vi.clearAllMocks();
  vi.mocked(apiClient.get).mockResolvedValue([{
    id: "a", email_address: "on@example.com", display_name: null, smtp_host: "smtp.example.com",
    smtp_port: 587, smtp_username: "on@example.com", use_tls: true, daily_limit: 5,
    is_active: true,
  }]);
});
afterEach(() => vi.useRealTimers());

describe("Test on a mailbox", () => {
  it("goes on until the server says passed, and keeps the verdict and warning", async () => {
    post.mockResolvedValueOnce(running("Email sent."))
      .mockResolvedValueOnce(running("Gmail replied."))
      .mockResolvedValueOnce({
        run_id: "r1", status: "passed", message: "Mailbox works.", warning: "It was in Spam.",
      });
    await openAndTest();
    expect(screen.getByRole("status").textContent).toContain("Email sent.");
    expect(screen.queryByText(/Mailbox works/)).toBeNull();
    await wait(5000);
    expect(screen.getByRole("status").textContent).toContain("Gmail replied.");
    await wait(5000);
    expect(screen.getByRole("status").textContent).toBe("Mailbox works. It was in Spam.");
    await wait(60_000);
    expect(post.mock.calls.map((c) => c[0])).toEqual([BASE, `${BASE}/r1`, `${BASE}/r1`]);
  });

  it("shows a failure and offers the test again", async () => {
    post.mockResolvedValueOnce({
      run_id: null, status: "failed", message: "Vectorae cannot read replies.", warning: null,
    });
    await openAndTest();
    expect(screen.getByRole("status").textContent).toBe("Vectorae cannot read replies.");
    expect(screen.getByRole("button", { name: "Test on@example.com" }))
      .toHaveProperty("disabled", false);
  });

  it("shows a request that failed", async () => {
    post.mockRejectedValueOnce(new ApiError(503, "Try again in a minute."));
    await openAndTest();
    expect(screen.getByRole("status").textContent).toBe("Try again in a minute.");
  });

  it("stops when the page is closed", async () => {
    post.mockResolvedValue(running("Email sent."));
    const view = await openAndTest();
    view.unmount();
    await wait(60_000);
    expect(post).toHaveBeenCalledTimes(1);
  });

  it("slows down after a minute", () => {
    expect([mailboxTestDelay(0), mailboxTestDelay(11), mailboxTestDelay(12)])
      .toEqual([5000, 5000, 15000]);
  });
});
