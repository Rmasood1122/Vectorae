/** Spam and reply rates: unknown reads as unknown, and a learned pattern is
 *  only called applied when the server says new emails follow it. */
import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/emailQuality", () => ({ getEmailQuality: vi.fn() }));

import { getEmailQuality, type EmailQuality } from "@/lib/api/emailQuality";
import {
  EmailQualityPanel, patternSummary, reasonLabel,
} from "@/components/analytics/overview/EmailQualityPanel";
import { sortTriggers, triggerTone } from "@/lib/sendReview";

function quality(over: Partial<EmailQuality> = {}): EmailQuality {
  return {
    window: { days: 30, start: "", end: "" },
    replies: { people_emailed: 200, human_replies: 6, human_reply_rate: 0.03,
               auto_replies: 10, auto_reply_rate: 0.05 },
    spam: { enabled: true, checked: 50, tagged: 4, tagged_rate: 0.08, fixed: 3, held: 1,
            top_reasons: [{ code: "phrase:act now", count: 3 }, { code: "shouting", count: 1 }],
            gmail_reported: null },
    patterns: { enabled: true, status: "insufficient", run_at: "2026-12-21T05:20:00+00:00",
                emails: 267, replies: 0, needs: { emails: 200, replies: 10 }, mature_days: 7,
                items: [], lift: null },
    ...over,
  };
}

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>
    <EmailQualityPanel days={30} strategyId="s1" /></QueryClientProvider>);
}

beforeEach(() => { vi.mocked(getEmailQuality).mockReset().mockResolvedValue(quality()); });

describe("EmailQualityPanel", () => {
  it("shows the rates with what each is a share of", async () => {
    renderPanel();
    expect(await screen.findByText("8.0%")).toBeInTheDocument();
    expect(screen.getByText("5.0%")).toBeInTheDocument();
    expect(screen.getByText("3.0%")).toBeInTheDocument();
    expect(screen.getByText("6 of 200 people emailed")).toBeInTheDocument();
    expect(screen.getByText(/Phrase “act now” \(3\), Words in capitals \(1\)/)).toBeInTheDocument();
    expect(getEmailQuality).toHaveBeenCalledWith(30, "s1");
  });

  it("never shows Gmail's missing rate as 0%", async () => {
    renderPanel();
    expect(await screen.findByText("Gmail has reported no rate for your domains"))
      .toBeInTheDocument();
    expect(screen.queryByText(/^0(\.0+)?%$/)).toBeNull();
  });

  it("says when there is not enough evidence, and with what numbers", async () => {
    renderPanel();
    expect(await screen.findByText(/267 emails and 0 human replies read.*at least 200/))
      .toBeInTheDocument();
  });

  it("marks what is used and what is removed", async () => {
    const item = { with_sent: 300, with_rate: 0.1, without_sent: 300, without_rate: 0.02,
                   p_value: 0.001 };
    vi.mocked(getEmailQuality).mockResolvedValue(quality({ patterns: {
      ...quality().patterns, status: "applied", items: [
        { key: "a", label: "Asks a question", action: "prefer", applied: true, ...item },
        { key: "b", label: "Stock opening line", action: "avoid", applied: true, ...item },
        { key: "c", label: "Carries a link", action: "prefer", applied: false, ...item }],
    } }));
    renderPanel();
    const row = async (name: string) =>
      within((await screen.findByRole("rowheader", { name })).closest("tr") as HTMLElement);
    expect((await row("Asks a question")).getByText("used in new emails")).toBeInTheDocument();
    expect((await row("Stock opening line")).getByText("removed in new emails"))
      .toBeInTheDocument();
    expect((await row("Carries a link")).queryByText(/in new emails/)).toBeNull();
  });

  it("shows a failed request as an error, not as empty rates", async () => {
    vi.mocked(getEmailQuality).mockRejectedValue(new Error("boom from the server"));
    renderPanel();
    expect(await screen.findByText(/boom from the server/)).toBeInTheDocument();
  });
});

describe("labels", () => {
  it("names a reason, and falls back to its code", () => {
    expect(reasonLabel("link_shortener")).toBe("Shortened link");
    expect(reasonLabel("new_rule")).toBe("new_rule");
  });
  it("explains a withdrawal", () => {
    expect(patternSummary({ ...quality().patterns, status: "withdrawn" }))
      .toMatch(/no longer applied/);
  });
  it("puts the spam gate first in the review queue", () => {
    const sorted = sortTriggers([
      { code: "prior_objection", label: "", detail: "" },
      { code: "spam_gate", label: "", detail: "" }]);
    expect(sorted[0].code).toBe("spam_gate");
    expect(triggerTone("spam_gate")).toBe("destructive");
  });
});
