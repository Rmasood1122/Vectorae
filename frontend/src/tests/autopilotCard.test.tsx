/** The Autopilot card's channel choice (founder request 2026-11-19: Autopilot
 *  must work on email only). Email only is the default; the text shown and
 *  confirmed is the chosen mode's own; changing the mode clears the tick. */
import { describe, expect, it, vi, beforeEach } from "vitest";
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import type { AutopilotView } from "@/lib/autopilot";

const setAutopilot = vi.fn();
let view: AutopilotView;

vi.mock("@/lib/api/autopilot", () => ({
  getAutopilot: () => Promise.resolve(view),
  setAutopilot: (...args: unknown[]) => setAutopilot(...args),
  setAutopilotTemplate: vi.fn(),
}));
vi.mock("@/lib/api/campaigns", () => ({ listTemplates: () => Promise.resolve({ templates: [] }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { AutopilotCard } from "@/components/strategy/AutopilotCard";

const ALL_TEXT = "I confirm ... by email, LinkedIn and WhatsApp ...";
const EMAIL_TEXT = "I confirm ... by email ... Autopilot contacts them by email only.";

function offView(gaps: AutopilotView["approval_gaps"] = { all: null, email: null }): AutopilotView {
  return {
    available: true, approval_gap: gaps?.all ?? null, approval_gaps: gaps, enabled: false,
    channel_mode: "all", state: "off", state_reason: null, channels: {},
    confirmed_at: null, text_version: null, launched_at: null, can_change: true,
    lawful_basis: {
      version: "autopilot-lawful-basis-2026-10-12", text: ALL_TEXT, label: "When research finishes",
      modes: {
        all: { version: "autopilot-lawful-basis-2026-10-12", text: ALL_TEXT, label: "x" },
        email: { version: "autopilot-lawful-basis-email-2026-11-19", text: EMAIL_TEXT, label: "x" },
      },
    },
  };
}

function renderCard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}><AutopilotCard strategyId="s1" /></QueryClientProvider>,
  );
}

describe("AutopilotCard channel choice", () => {
  beforeEach(() => {
    setAutopilot.mockReset();
    view = offView();
  });

  it("defaults to email only and confirms the email text", async () => {
    setAutopilot.mockResolvedValue({ ...offView(), enabled: true, channel_mode: "email" });
    renderCard();
    expect(await screen.findByText(EMAIL_TEXT)).toBeTruthy();
    expect(screen.queryByText(ALL_TEXT)).toBeNull();
    expect((screen.getByLabelText(/Email only/) as HTMLInputElement).checked).toBe(true);
    fireEvent.click(screen.getByLabelText(/Confirm I have a lawful basis/));
    fireEvent.click(screen.getByRole("button", { name: "Turn on Autopilot" }));
    await waitFor(() => expect(setAutopilot).toHaveBeenCalledTimes(1));
    expect(setAutopilot.mock.calls[0]).toEqual(["s1", {
      enabled: true, lawful_basis_confirmed: true,
      lawful_basis_text_version: "autopilot-lawful-basis-email-2026-11-19",
      channel_mode: "email",
    }]);
  });

  it("switching the mode shows that mode's text and clears the tick", async () => {
    renderCard();
    await screen.findByText(EMAIL_TEXT);
    const box = screen.getByLabelText(/Confirm I have a lawful basis/) as HTMLInputElement;
    fireEvent.click(box);
    expect(box.checked).toBe(true);
    fireEvent.click(screen.getByLabelText(/Email, LinkedIn and WhatsApp/));
    expect(screen.getByText(ALL_TEXT)).toBeTruthy();
    const again = screen.getByLabelText(/Confirm I have a lawful basis/) as HTMLInputElement;
    expect(again.checked).toBe(false);
    expect(screen.getByRole("button", { name: "Turn on Autopilot" })).toHaveProperty("disabled", true);
  });

  it("warns about approval only for the mode being chosen", async () => {
    view = offView({ all: "Autopilot needs daily send approval ... off for linkedin, whatsapp",
                     email: null });
    renderCard();
    await screen.findByText(EMAIL_TEXT);
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.click(screen.getByLabelText(/Email, LinkedIn and WhatsApp/));
    expect(screen.getByRole("alert").textContent).toContain("linkedin, whatsapp");
  });

  it("shows the channels a running Autopilot uses", async () => {
    view = { ...offView(), enabled: true, channel_mode: "email", state: "launched",
             state_reason: "Running on email." };
    renderCard();
    expect(await screen.findByText("Channels: Email only")).toBeTruthy();
  });
});
