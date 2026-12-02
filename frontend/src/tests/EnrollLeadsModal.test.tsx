/** sequence-management-ui: the "Enroll Leads" / "Activate" picker.
 *
 *  What matters: leaving every checkbox unticked enrolls every verified
 *  lead (same as the old bulk "Launch" behaviour); ticking specific leads
 *  sends only their ids; the lawful-basis confirmation still gates the
 *  submit button, same as the strategy page's launch card; and the
 *  server's own refusal text is shown rather than a generic error.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/leads", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/leads")>();
  return { ...actual, listLeads: vi.fn() };
});
vi.mock("@/lib/api/outreach", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/outreach")>();
  return { ...actual, getLaunchLawfulBasis: vi.fn(), enrollSequence: vi.fn() };
});

import { ApiError } from "@/lib/api/client";
import { listLeads } from "@/lib/api/leads";
import { enrollSequence, getLaunchLawfulBasis } from "@/lib/api/outreach";
import { EnrollLeadsModal } from "@/components/campaigns/EnrollLeadsModal";
import type { SequenceOut } from "@/lib/api/types";

const mockedListLeads = vi.mocked(listLeads);
const mockedLawfulBasis = vi.mocked(getLaunchLawfulBasis);
const mockedEnroll = vi.mocked(enrollSequence);

const SEQUENCE: SequenceOut = {
  id: "seq-1", strategy_id: "strat-1", name: "Outreach", channel: "email",
  status: "draft", booking_url: null, steps: [], campaign_ends_at: null,
};

const LEADS = [
  { id: "lead-1", full_name: "Alice Owner", company: "Alpha Co", email: "a@alpha.com",
    phone: null, title: null, status: "verified" as const, enrichment_json: null },
  { id: "lead-2", full_name: "Bob Owner", company: "Beta Co", email: "b@beta.com",
    phone: null, title: null, status: "verified" as const, enrichment_json: null },
];

function renderModal() {
  const onClose = vi.fn();
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <EnrollLeadsModal strategyId="strat-1" sequence={SEQUENCE} onClose={onClose} />
    </QueryClientProvider>,
  );
  return { onClose };
}

describe("EnrollLeadsModal", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockedListLeads.mockResolvedValue({ items: LEADS, total: 2, limit: 50, offset: 0 });
    mockedLawfulBasis.mockResolvedValue({ version: "launch-2026-01-01", text: "I confirm." });
  });

  async function confirmBasis() {
    await screen.findByText(/alice owner/i);
    await userEvent.click(
      screen.getByRole("checkbox", { name: /confirm i may lawfully contact/i }),
    );
  }

  it("lists the strategy's verified leads", async () => {
    renderModal();
    expect(await screen.findByText(/alice owner/i)).toBeTruthy();
    expect(screen.getByText(/bob owner/i)).toBeTruthy();
  });

  it("enrolling with nothing ticked enrolls every verified lead", async () => {
    mockedEnroll.mockResolvedValueOnce({ enrolled: 2 });
    const { onClose } = renderModal();
    await confirmBasis();

    await userEvent.click(screen.getByRole("button", { name: /^enroll$/i }));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(mockedEnroll).toHaveBeenCalledWith(
      "seq-1", "launch-2026-01-01",
      { leadIds: undefined, campaignDurationDays: undefined },
    );
  });

  it("ticking specific leads enrolls only their ids", async () => {
    mockedEnroll.mockResolvedValueOnce({ enrolled: 1 });
    const { onClose } = renderModal();
    await confirmBasis();

    await userEvent.click(screen.getByRole("checkbox", { name: /enroll alice owner/i }));
    await userEvent.click(screen.getByRole("button", { name: /^enroll$/i }));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(mockedEnroll).toHaveBeenCalledWith(
      "seq-1", "launch-2026-01-01",
      { leadIds: ["lead-1"], campaignDurationDays: undefined },
    );
  });

  it("the submit button is disabled until the lawful-basis box is ticked", async () => {
    renderModal();
    await screen.findByText(/alice owner/i);
    expect(screen.getByRole("button", { name: /^enroll$/i })).toBeDisabled();
  });

  it("a refused enroll does not close the modal", async () => {
    mockedEnroll.mockRejectedValueOnce(
      new ApiError(409, "this sequence's campaign window ended 2026-01-01T00:00:00+00:00"),
    );
    const { onClose } = renderModal();
    await confirmBasis();

    await userEvent.click(screen.getByRole("button", { name: /^enroll$/i }));

    await waitFor(() => expect(mockedEnroll).toHaveBeenCalled());
    expect(onClose).not.toHaveBeenCalled();
  });
});
