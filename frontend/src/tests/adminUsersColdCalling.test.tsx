/** Admin > Users: allow or revoke calling for one Growth account
 *  (docs/features/cold-calling-access.md). Scale has calling by plan and no
 *  other plan may have it, so the control is shown on Growth rows only. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/admin", () => ({
  adminApi: {
    listUsers: vi.fn(), suspendUser: vi.fn(), unsuspendUser: vi.fn(),
    sendOnboardingEmail: vi.fn(), resendVerificationEmail: vi.fn(),
    allowColdCalling: vi.fn(), revokeColdCalling: vi.fn(),
  },
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
import { toast } from "sonner";
import { adminApi } from "@/lib/api/admin";
import { ApiError } from "@/lib/api/client";
import UsersPage from "@/app/(admin)/admin/users/page";

const base = {
  is_admin: false, is_suspended: false, created_at: "2026-11-30T09:00:00Z",
  strategy_count: 0, active_campaign_count: 0, last_active_at: null, signup_ip: null,
  signup_country: null, declared_country: null, company_name: null, company_country: null,
  email_verified: true, email_verified_at: "2026-11-30T09:05:00Z",
  onboarding_email_sent_at: "2026-12-01T09:30:00Z", cold_calling_allowed: false,
};
const GROWTH = { ...base, id: "u-growth", email: "growth@example.com", plan: "growth" };
const GROWTH_ALLOWED = { ...base, id: "u-allowed", email: "allowed@example.com",
  plan: "growth", cold_calling_allowed: true };
const SCALE = { ...base, id: "u-scale", email: "scale@example.com", plan: "scale" };
// A flag left behind on a plan it gives nothing to: no control, no "Allowed".
const STARTER_FLAGGED = { ...base, id: "u-starter", email: "starter@example.com",
  plan: "starter", cold_calling_allowed: true };
const NO_PLAN = { ...base, id: "u-none", email: "none@example.com", plan: null };

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><UsersPage /></QueryClientProvider>);
}

async function rowOf(email: string) {
  return within((await screen.findByText(email)).closest("tr") as HTMLElement);
}

describe("Admin Users page: cold-calling access", () => {
  beforeEach(() => {
    vi.mocked(adminApi.listUsers).mockReset().mockResolvedValue(
      [GROWTH, GROWTH_ALLOWED, SCALE, STARTER_FLAGGED, NO_PLAN]);
    vi.mocked(adminApi.allowColdCalling).mockReset();
    vi.mocked(adminApi.revokeColdCalling).mockReset();
    vi.mocked(toast.success).mockReset();
    vi.mocked(toast.error).mockReset();
  });

  it("shows the current state and the matching button on Growth accounts", async () => {
    renderPage();
    const off = await rowOf("growth@example.com");
    expect(off.getByText("Calling not allowed")).toBeInTheDocument();
    expect(off.getByRole("button", { name: "Allow calling" })).toBeInTheDocument();
    expect(off.queryByRole("button", { name: "Revoke calling" })).toBeNull();

    const on = await rowOf("allowed@example.com");
    expect(on.getByText("Calling allowed")).toBeInTheDocument();
    expect(on.getByRole("button", { name: "Revoke calling" })).toBeInTheDocument();
    expect(on.queryByRole("button", { name: "Allow calling" })).toBeNull();
  });

  it("shows no control on any other plan, even with the flag set", async () => {
    renderPage();
    for (const email of ["scale@example.com", "starter@example.com", "none@example.com"]) {
      const row = await rowOf(email);
      expect(row.queryByRole("button", { name: "Allow calling" })).toBeNull();
      expect(row.queryByRole("button", { name: "Revoke calling" })).toBeNull();
      expect(row.queryByText("Calling allowed")).toBeNull();
      expect(row.queryByText("Calling not allowed")).toBeNull();
    }
  });

  it("allows calling for that one account, says so and reads the list again", async () => {
    vi.mocked(adminApi.allowColdCalling).mockResolvedValue({
      status: "allowed", user_id: "u-growth", cold_calling_allowed: true, changed: true,
    });
    renderPage();
    const row = await rowOf("growth@example.com");
    fireEvent.click(row.getByRole("button", { name: "Allow calling" }));

    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Calling allowed"));
    expect(adminApi.allowColdCalling).toHaveBeenCalledTimes(1);
    expect(adminApi.allowColdCalling).toHaveBeenCalledWith("u-growth");
    expect(adminApi.revokeColdCalling).not.toHaveBeenCalled();
    await waitFor(() => expect(adminApi.listUsers).toHaveBeenCalledTimes(2));
  });

  it("revokes calling for that one account", async () => {
    vi.mocked(adminApi.revokeColdCalling).mockResolvedValue({
      status: "revoked", user_id: "u-allowed", cold_calling_allowed: false, changed: true,
    });
    renderPage();
    const row = await rowOf("allowed@example.com");
    fireEvent.click(row.getByRole("button", { name: "Revoke calling" }));

    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Calling revoked"));
    expect(adminApi.revokeColdCalling).toHaveBeenCalledWith("u-allowed");
    expect(adminApi.allowColdCalling).not.toHaveBeenCalled();
    await waitFor(() => expect(adminApi.listUsers).toHaveBeenCalledTimes(2));
  });

  it("shows the server's own reason when the plan changed under the page", async () => {
    const reason = "Not allowed: this account is on the Starter plan. Calling can be "
      + "allowed for a Growth account only; Scale accounts have it already.";
    vi.mocked(adminApi.allowColdCalling).mockRejectedValue(
      new ApiError(409, reason, "cold_calling_plan_not_eligible"));
    renderPage();
    const row = await rowOf("growth@example.com");
    fireEvent.click(row.getByRole("button", { name: "Allow calling" }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(reason));
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("falls back to a plain sentence when the request itself fails", async () => {
    vi.mocked(adminApi.revokeColdCalling).mockRejectedValue(new Error(""));
    renderPage();
    const row = await rowOf("allowed@example.com");
    fireEvent.click(row.getByRole("button", { name: "Revoke calling" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
      "The request failed. Nothing was changed."));
  });
});
