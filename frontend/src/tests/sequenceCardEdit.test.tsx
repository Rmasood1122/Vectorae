/** SequenceCard: the Edit button, and that the editor costs nothing until it
 *  is pressed.
 *
 *  The card is rendered once per sequence on the Campaigns page. If the
 *  editor it carries fetched anything at mount, every card on that page would
 *  pay for it on load -- and `campaignsPage.test.tsx` stubs `fetch` and
 *  asserts the exact calls the page makes, so an extra one would surface
 *  there as an unrelated failure. The editor reads the sequence it is handed
 *  and nothing else; this pins that, so a later change cannot regress it
 *  quietly.
 */
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const { toast } = vi.hoisted(() => ({ toast: vi.fn() }));
vi.mock("@/components/ui/toast", () => ({ useToast: () => toast }));
// Panels with requests of their own, not under test here -- the same
// stand-ins campaignsPage.test.tsx uses.
vi.mock("@/components/campaigns/SequenceReviewPanel", () => ({
  SequenceReviewPanel: () => null,
}));
vi.mock("@/components/campaigns/AutoEnroll", () => ({
  AutoEnrollStatus: () => null,
  AutoEnrollSwitch: () => null,
}));

import type { SequenceOut } from "@/lib/api/types";
import { SequenceCard } from "@/components/campaigns/SequenceCard";

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
});

const BRIEF = "Open on the licence renewal window. One question, no claim.";

const SEQUENCE: SequenceOut = {
  id: "seq-1",
  strategy_id: "strat-1",
  name: "Outreach",
  channel: "email",
  status: "active",
  booking_url: null,
  steps: [{
    step_no: 1,
    template: BRIEF,
    variant: "A",
    delay_days: 0,
    channel: "email",
    followup_enabled: true,
    followup_delay_hours: 72,
  }],
};

function renderCard() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  render(
    <QueryClientProvider client={client}>
      <SequenceCard
        strategyId="strat-1"
        sequence={SEQUENCE}
        isRunning={false}
        onRun={vi.fn()}
        onEnroll={vi.fn()}
        onDelete={vi.fn()}
      />
    </QueryClientProvider>,
  );
  return { fetchSpy };
}

describe("SequenceCard", () => {
  beforeEach(() => vi.clearAllMocks());

  it("makes no request when the card is merely rendered, and none when the editor "
     + "is opened", async () => {
    const { fetchSpy } = renderCard();

    // The card itself.
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).toBeNull();

    await userEvent.click(
      screen.getByRole("button", { name: "Edit sequence Outreach" }),
    );

    // The editor is open and still has asked the server for nothing: it reads
    // the sequence it was handed.
    expect(screen.getByRole("dialog", { name: /edit sequence/i })).toBeTruthy();
    expect(fetchSpy).not.toHaveBeenCalled();
    fetchSpy.mockRestore();
  });

  it("does not render the editor until Edit is pressed, so the brief is not in the "
     + "DOM twice", async () => {
    const { fetchSpy } = renderCard();

    // The card lists the step but not its brief; nothing is editable yet.
    expect(screen.queryByLabelText("Brief")).toBeNull();

    await userEvent.click(
      screen.getByRole("button", { name: "Edit sequence Outreach" }),
    );

    const brief = screen.getByLabelText("Brief") as HTMLTextAreaElement;
    expect(brief.value).toBe(BRIEF);
    fetchSpy.mockRestore();
  });
});
