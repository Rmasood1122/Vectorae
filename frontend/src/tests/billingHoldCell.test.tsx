/** Admin > Users, the Billing column (docs/features/billing-hold.md).
 *
 *  Two things this file exists to pin, both of which a reasonable-looking
 *  implementation gets wrong:
 *
 *    1. A hold reads as "payment stopped", NOT as a suspension, and the row's
 *       Suspend button is a separate control. Conflating them is the defect the
 *       whole feature exists to avoid.
 *    2. `still_charging` is shown. When Stripe refused the pause the hold
 *       exists and the card is STILL being debited; an operator who reads
 *       "held" and walks away believes the money stopped when it did not.
 */
import { describe, expect, it, vi, beforeAll, beforeEach } from "vitest";
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const toastError = vi.fn();
const toastSuccess = vi.fn();
vi.mock("sonner", () => ({
  toast: { error: (m: string) => toastError(m), success: (m: string) => toastSuccess(m) },
  Toaster: () => null,
}));

vi.mock("@/lib/api/admin", () => ({
  adminApi: {
    listUsers: vi.fn(),
    suspendUser: vi.fn(),
    unsuspendUser: vi.fn(),
    allowColdCalling: vi.fn(),
    revokeColdCalling: vi.fn(),
    sendOnboardingEmail: vi.fn(),
    resendVerificationEmail: vi.fn(),
    placeBillingHold: vi.fn(),
    releaseBillingHold: vi.fn(),
    getBillingHold: vi.fn(),
  },
}));
import { adminApi } from "@/lib/api/admin";
import UsersPage from "@/app/(admin)/admin/users/page";

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><UsersPage /></QueryClientProvider>);
}

const account = (billing_hold: unknown = null) => ({
  id: "u1",
  email: "customer@example.com",
  is_admin: false,
  is_suspended: false,
  plan: "growth",
  created_at: "2026-11-01T00:00:00Z",
  strategy_count: 1,
  active_campaign_count: 0,
  last_active_at: null,
  signup_ip: null,
  signup_country: null,
  declared_country: null,
  company_name: null,
  company_country: null,
  email_verified: true,
  onboarding_email_sent_at: null,
  cold_calling_allowed: false,
  billing_hold,
});

const liveHold = {
  hold_id: "h1",
  reason: "founder asked",
  access_until: "2027-01-20T00:00:00Z",
  on_expiry: "notify" as const,
  charging_stopped: true,
  expired: false,
  stripe_paused: true,
  still_charging: false,
  stripe_error: null,
};

// jsdom implements neither (the repo's other Modal tests stub them the same way).
beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
});

beforeEach(() => {
  vi.clearAllMocks();
});

describe("Admin > Users: billing hold", () => {
  it("an account with no hold offers Stop payment and reads as charging", async () => {
    vi.mocked(adminApi.listUsers).mockResolvedValue([account()] as never);

    renderPage();

    expect(await screen.findByText("customer@example.com")).toBeInTheDocument();
    expect(screen.getByText("Charging")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Stop payment" })).toBeInTheDocument();
  });

  it("placing a hold sends the reason, days and expiry action", async () => {
    vi.mocked(adminApi.listUsers).mockResolvedValue([account()] as never);
    vi.mocked(adminApi.placeBillingHold).mockResolvedValue({
      status: "held", user_id: "u1", hold_id: "h1",
      access_until: "2027-01-20T00:00:00Z", on_expiry: "notify",
      stripe_paused: true, still_charging: false, stripe_error: null,
    } as never);

    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Stop payment" }));

    fireEvent.change(screen.getByLabelText("Reason"), {
      target: { value: "founder asked" },
    });
    fireEvent.change(screen.getByLabelText("Days the account keeps working"), {
      target: { value: "30" },
    });
    // The submit button inside the dialog, not the cell's opener.
    const submits = screen.getAllByRole("button", { name: "Stop payment" });
    fireEvent.click(submits[submits.length - 1]);

    await waitFor(() => expect(adminApi.placeBillingHold).toHaveBeenCalledWith(
      "u1", { reason: "founder asked", days: 30, on_expiry: "notify" }));
  });

  it("refuses to submit without a reason", async () => {
    vi.mocked(adminApi.listUsers).mockResolvedValue([account()] as never);

    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Stop payment" }));
    const submits = screen.getAllByRole("button", { name: "Stop payment" });
    fireEvent.click(submits[submits.length - 1]);

    expect(adminApi.placeBillingHold).not.toHaveBeenCalled();
  });

  it("a day count outside 1-365 is refused and says so", async () => {
    vi.mocked(adminApi.listUsers).mockResolvedValue([account()] as never);

    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Stop payment" }));
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "r" } });
    fireEvent.change(screen.getByLabelText("Days the account keeps working"), {
      target: { value: "400" },
    });

    expect(screen.getByRole("alert")).toHaveTextContent(
      "Enter a whole number of days between 1 and 365.");
    const submits = screen.getAllByRole("button", { name: "Stop payment" });
    fireEvent.click(submits[submits.length - 1]);
    expect(adminApi.placeBillingHold).not.toHaveBeenCalled();
  });

  it("a held account reads as payment stopped, not as suspended", async () => {
    vi.mocked(adminApi.listUsers).mockResolvedValue([account(liveHold)] as never);

    renderPage();

    expect(await screen.findByText("Payment stopped")).toBeInTheDocument();
    expect(screen.getByText("founder asked")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Resume payment" })).toBeInTheDocument();
    // The account itself is NOT suspended, and its own control still says so.
    expect(screen.getByText("Active")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Suspend" })).toBeInTheDocument();
  });

  it("SHOWS that the card is still being charged when Stripe refused the pause",
    async () => {
      vi.mocked(adminApi.listUsers).mockResolvedValue([account({
        ...liveHold, stripe_paused: false, still_charging: true,
        stripe_error: "StripeError: card network down",
      })] as never);

      renderPage();

      const warning = await screen.findByRole("alert");
      expect(warning).toHaveTextContent("still being charged");
      expect(warning).toHaveTextContent("card network down");
    });

  it("warns instead of congratulating when the placed hold did not pause Stripe",
    async () => {
      vi.mocked(adminApi.listUsers).mockResolvedValue([account()] as never);
      vi.mocked(adminApi.placeBillingHold).mockResolvedValue({
        status: "held", user_id: "u1", hold_id: "h1",
        access_until: "2027-01-20T00:00:00Z", on_expiry: "notify",
        stripe_paused: false, still_charging: true,
        stripe_error: "StripeError: card network down",
      } as never);

      renderPage();
      fireEvent.click(await screen.findByRole("button", { name: "Stop payment" }));
      fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "r" } });
      const submits = screen.getAllByRole("button", { name: "Stop payment" });
      fireEvent.click(submits[submits.length - 1]);

      await waitFor(() => expect(toastError).toHaveBeenCalledWith(
        expect.stringContaining("still being charged")));
      expect(toastSuccess).not.toHaveBeenCalled();
    });

  it("releasing the hold calls the release route", async () => {
    vi.mocked(adminApi.listUsers).mockResolvedValue([account(liveHold)] as never);
    vi.mocked(adminApi.releaseBillingHold).mockResolvedValue({
      status: "released", user_id: "u1", hold_id: "h1",
      stripe_resumed: true, stripe_error: null, still_paused: false,
    } as never);

    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Resume payment" }));

    await waitFor(() => expect(adminApi.releaseBillingHold).toHaveBeenCalledWith("u1"));
    await waitFor(() => expect(toastSuccess).toHaveBeenCalledWith("Payment resumed"));
  });

  it("warns when a release did not resume collection in Stripe", async () => {
    vi.mocked(adminApi.listUsers).mockResolvedValue([account(liveHold)] as never);
    vi.mocked(adminApi.releaseBillingHold).mockResolvedValue({
      status: "released", user_id: "u1", hold_id: "h1", stripe_resumed: false,
      stripe_error: "StripeError: down", still_paused: true,
    } as never);

    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Resume payment" }));

    await waitFor(() => expect(toastError).toHaveBeenCalledWith(
      expect.stringContaining("not being charged yet")));
    expect(toastSuccess).not.toHaveBeenCalled();
  });

  it("an expired hold says the window ended and still offers resume", async () => {
    vi.mocked(adminApi.listUsers).mockResolvedValue([account({
      ...liveHold, charging_stopped: false, expired: true,
    })] as never);

    renderPage();

    expect(await screen.findByText("Hold expired")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Resume payment" })).toBeInTheDocument();
  });

  it("a hold set to suspend at the end says so on the row", async () => {
    vi.mocked(adminApi.listUsers).mockResolvedValue([account({
      ...liveHold, on_expiry: "suspend",
    })] as never);

    renderPage();

    expect(await screen.findByText(
      "Set to suspend the account when the window ends.")).toBeInTheDocument();
  });
});
