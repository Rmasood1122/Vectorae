/** Admin > Users: is the address verified, was the onboarding email sent, and
 *  the two buttons that send one named customer an email
 *  (docs/features/onboarding-email.md). */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/admin", () => ({
  adminApi: {
    listUsers: vi.fn(), suspendUser: vi.fn(), unsuspendUser: vi.fn(),
    sendOnboardingEmail: vi.fn(), resendVerificationEmail: vi.fn(),
  },
}));
import { adminApi } from "@/lib/api/admin";
import { ApiError } from "@/lib/api/client";
import UsersPage from "@/app/(admin)/admin/users/page";

const base = {
  is_admin: false, is_suspended: false, plan: null, created_at: "2026-11-30T09:00:00Z",
  strategy_count: 0, active_campaign_count: 0, last_active_at: null, signup_ip: null,
  signup_country: null, declared_country: null, company_name: null, company_country: null,
};
const SENT = { ...base, id: "u-sent", email: "sent@example.com", email_verified: true,
  email_verified_at: "2026-11-30T09:05:00Z", onboarding_email_sent_at: "2026-12-01T09:30:00Z" };
const WAITING = { ...base, id: "u-waiting", email: "waiting@example.com", email_verified: true,
  email_verified_at: "2026-11-30T09:05:00Z", onboarding_email_sent_at: null };
const UNVERIFIED = { ...base, id: "u-unverified", email: "unverified@example.com",
  email_verified: false, email_verified_at: null, onboarding_email_sent_at: null };

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><UsersPage /></QueryClientProvider>);
}

async function rowOf(email: string) {
  return within((await screen.findByText(email)).closest("tr") as HTMLElement);
}

describe("Admin Users page: onboarding email", () => {
  beforeEach(() => {
    vi.mocked(adminApi.listUsers).mockReset().mockResolvedValue([SENT, WAITING, UNVERIFIED]);
    vi.mocked(adminApi.sendOnboardingEmail).mockReset();
    vi.mocked(adminApi.resendVerificationEmail).mockReset();
  });

  it("shows per account whether the address is verified and when the email was sent", async () => {
    renderPage();
    const sent = await rowOf("sent@example.com");
    expect(sent.getByText("Verified")).toBeInTheDocument();
    expect(sent.getByText(/^Sent /)).toHaveTextContent(
      new Date("2026-12-01T09:30:00Z").toLocaleString());
    const waiting = await rowOf("waiting@example.com");
    expect(waiting.getByText("Verified")).toBeInTheDocument();
    expect(waiting.getByText("Not sent")).toBeInTheDocument();
    const unverified = await rowOf("unverified@example.com");
    expect(unverified.getByText("Not verified")).toBeInTheDocument();
    expect(unverified.getByText("Not sent")).toBeInTheDocument();
  });

  it("sends the onboarding email to that one account and shows the server's answer", async () => {
    vi.mocked(adminApi.sendOnboardingEmail).mockResolvedValue({
      status: "sent", user_id: "u-waiting", sent_at: "2026-12-04T12:00:00Z",
      message: "Onboarding email sent.",
    });
    renderPage();
    const row = await rowOf("waiting@example.com");
    fireEvent.click(row.getByRole("button", { name: "Send onboarding email" }));

    expect(await row.findByText("Onboarding email sent.")).toBeInTheDocument();
    expect(adminApi.sendOnboardingEmail).toHaveBeenCalledTimes(1);
    expect(adminApi.sendOnboardingEmail).toHaveBeenCalledWith("u-waiting");
    // The list is read again, so the row shows the new "Sent" time.
    await waitFor(() => expect(adminApi.listUsers).toHaveBeenCalledTimes(2));
  });

  it("shows the server's reason when the account is not verified yet", async () => {
    const reason = "Not sent: this customer has not verified their email address yet. "
      + 'They must click the verification link first; "Resend verification email" sends them a new one.';
    vi.mocked(adminApi.sendOnboardingEmail).mockRejectedValue(
      new ApiError(409, reason, "onboarding_email_not_eligible"));
    renderPage();
    const row = await rowOf("unverified@example.com");
    fireEvent.click(row.getByRole("button", { name: "Send onboarding email" }));

    expect(await row.findByRole("alert")).toHaveTextContent(reason);
  });

  it("says when it was already sent instead of sending again", async () => {
    vi.mocked(adminApi.sendOnboardingEmail).mockResolvedValue({
      status: "already_sent", user_id: "u-sent", sent_at: "2026-12-01T09:30:00Z",
      message: "Already sent on 2026-12-01 09:30 UTC. It is sent once per account, so nothing was sent now.",
    });
    renderPage();
    const row = await rowOf("sent@example.com");
    fireEvent.click(row.getByRole("button", { name: "Send onboarding email" }));
    expect(await row.findByText(/Already sent on 2026-12-01 09:30 UTC/)).toBeInTheDocument();
  });

  it("resends the verification email only where there is something to verify", async () => {
    vi.mocked(adminApi.resendVerificationEmail).mockResolvedValue({
      status: "sent", user_id: "u-unverified",
      message: "Verification email sent. Only the link in this newest email works; earlier links are cancelled.",
    });
    renderPage();
    const verified = await rowOf("waiting@example.com");
    expect(verified.queryByRole("button", { name: "Resend verification email" })).toBeNull();
    const row = await rowOf("unverified@example.com");
    fireEvent.click(row.getByRole("button", { name: "Resend verification email" }));

    expect(await row.findByText(/Verification email sent\./)).toBeInTheDocument();
    expect(adminApi.resendVerificationEmail).toHaveBeenCalledWith("u-unverified");
    expect(adminApi.sendOnboardingEmail).not.toHaveBeenCalled();
  });

  it("falls back to a plain sentence when the request itself fails", async () => {
    vi.mocked(adminApi.resendVerificationEmail).mockRejectedValue(new Error(""));
    renderPage();
    const row = await rowOf("unverified@example.com");
    fireEvent.click(row.getByRole("button", { name: "Resend verification email" }));
    expect(await row.findByRole("alert")).toHaveTextContent("The request failed. Nothing was sent.");
  });
});
