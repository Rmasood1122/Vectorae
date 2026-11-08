/** Admin > Clients: meeting counts, payment status and meeting details per client. */
import { describe, expect, it, vi, beforeEach } from "vitest";
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/admin", () => ({
  adminApi: {
    listClients: vi.fn(), getClient: vi.fn(), issueClientInvoice: vi.fn(),
    markClientInvoicePaid: vi.fn(), voidClientInvoice: vi.fn(),
  },
}));
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams("id=c1"),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { adminApi } from "@/lib/api/admin";
import ClientsPage from "@/app/(admin)/admin/clients/page";
import ClientDetailPage from "@/app/(admin)/admin/clients/detail/page";

function renderWith(Page: React.ComponentType) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><Page /></QueryClientProvider>);
}

const invoice = {
  id: "i1", client_id: "c1", period: "2026-07", amount_cents: 30000, currency: "USD",
  meetings_count: 2, status: "issued" as const, reference: "INV-7",
  issued_at: "2026-08-01T00:00:00Z", due_at: "2026-08-15T00:00:00Z", paid_at: null,
  voided_at: null, note: null, overdue: true,
};

const summary = {
  id: "c1", name: "Blaze Safety", status: "active", agency_email: "agency@test.dev",
  contact_name: null, contact_email: null, billing_email: "ap@blaze.test",
  billing_reference: null, currency: "USD", monthly_fee_cents: 0,
  per_meeting_fee_cents: 15000,
  meetings: { total_booked: 7, booked: 2, completed: 3, cancelled: 1, no_show: 1 },
  payment: {
    status: "overdue" as const, label: "Payment overdue", currency: "USD",
    invoiced_cents: 30000, paid_cents: 0, outstanding_cents: 30000, unpaid_invoices: 1,
    overdue_invoices: 1,
    months_to_invoice: [{ period: "2026-08", billable_meetings: 3, retainer_cents: 0,
                          per_meeting_fee_cents: 15000, suggested_amount_cents: 45000,
                          currency: "USD" }],
    last_invoice: invoice,
  },
};

const detail = {
  ...summary,
  invoices: [invoice],
  generated_at: "2026-09-16T12:00:00Z",
  meeting_rows: [
    { id: "booking:1", source: "calendar" as const, lead_id: "l1",
      prospect_name: "Ada Lovelace", prospect_email: "ada@prospect.test", company: "Ada Co",
      start_at: "2026-09-20T15:00:00Z", end_at: null, booked_at: "2026-09-10T10:00:00Z",
      status: "cancelled" as const, title: null, meeting_url: null },
    { id: "calendly:2", source: "calendly" as const, lead_id: "l2",
      prospect_name: "Grace Hopper", prospect_email: "grace@prospect.test", company: null,
      start_at: null, end_at: null, booked_at: "2026-09-02T08:00:00Z",
      status: "no_show" as const, title: null, meeting_url: null },
  ],
};

beforeEach(() => vi.clearAllMocks());

describe("Admin Clients overview", () => {
  it("shows each client's meeting counts and payment status", async () => {
    vi.mocked(adminApi.listClients).mockResolvedValue([summary]);
    renderWith(ClientsPage);
    expect(await screen.findByText("Blaze Safety")).toBeInTheDocument();
    expect(screen.getByText("7")).toBeInTheDocument();
    expect(screen.getByText("Payment overdue")).toBeInTheDocument();
    expect(screen.getByText("To invoice: 2026-08")).toBeInTheDocument();
  });

  it("says so when there are no clients", async () => {
    vi.mocked(adminApi.listClients).mockResolvedValue([]);
    renderWith(ClientsPage);
    expect(await screen.findByText("No clients yet.")).toBeInTheDocument();
  });
});

describe("Admin client dashboard", () => {
  it("lists every meeting with prospect, email, time and status", async () => {
    vi.mocked(adminApi.getClient).mockResolvedValue(detail);
    renderWith(ClientDetailPage);
    expect(await screen.findByText("Ada Lovelace")).toBeInTheDocument();
    expect(screen.getByText("ada@prospect.test")).toBeInTheDocument();
    expect(screen.getByText("grace@prospect.test")).toBeInTheDocument();
    expect(screen.getAllByText("Cancelled").length).toBeGreaterThan(0);
    expect(screen.getAllByText("No-show").length).toBeGreaterThan(0);
    expect(screen.getByText(/Time not known/)).toBeInTheDocument();
    expect(screen.getByText("Total booked")).toBeInTheDocument();
    expect(screen.getByText("Mark paid")).toBeInTheDocument();
  });

  it("filters meetings by status through the API", async () => {
    vi.mocked(adminApi.getClient).mockResolvedValue(detail);
    renderWith(ClientDetailPage);
    fireEvent.change(await screen.findByLabelText("Filter by status"),
                     { target: { value: "cancelled" } });
    await waitFor(() =>
      expect(adminApi.getClient).toHaveBeenLastCalledWith("c1", "cancelled"));
  });

  it("records an invoice prefilled from the suggested month", async () => {
    vi.mocked(adminApi.getClient).mockResolvedValue(detail);
    vi.mocked(adminApi.issueClientInvoice).mockResolvedValue({ ...invoice, id: "i2" });
    renderWith(ClientDetailPage);
    fireEvent.click(await screen.findByText("Record invoice"));
    fireEvent.click(screen.getByText("Save"));
    await waitFor(() => expect(adminApi.issueClientInvoice).toHaveBeenCalledWith(
      "c1", { period: "2026-08", amount_cents: 45000, meetings_count: 3 }));
  });

  it("marks an invoice paid", async () => {
    vi.mocked(adminApi.getClient).mockResolvedValue(detail);
    vi.mocked(adminApi.markClientInvoicePaid).mockResolvedValue({ ...invoice, status: "paid" });
    renderWith(ClientDetailPage);
    fireEvent.click(await screen.findByText("Mark paid"));
    await waitFor(() => expect(adminApi.markClientInvoicePaid).toHaveBeenCalledWith("c1", "i1"));
  });
});
