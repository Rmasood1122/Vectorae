/** BulkImportPanel is mounted on the strategy detail page and refreshes the strategy on success. */
import { describe, expect, it, vi } from "vitest";
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import fixture from "./fixtures/strategy-status.json";

const invalidateQueries = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  useSearchParams: () => new URLSearchParams("id=" + fixture.id),
}));
vi.mock("@tanstack/react-query", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@tanstack/react-query")>();
  return { ...actual, useQueryClient: () => ({ removeQueries: vi.fn(), invalidateQueries }) };
});
vi.mock("@/lib/api/hooks", () => ({
  useStrategy: () => ({ data: fixture, isLoading: false, error: null }),
}));
vi.mock("@/components/strategy/DeleteStrategyDialog", () => ({ DeleteStrategyDialog: () => null }));
vi.mock("@/components/strategy/ResumeStrategyButton", () => ({ ResumeStrategyButton: () => null }));
vi.mock("@/components/strategy/ReverifyStrategyButton", () => ({ ReverifyStrategyButton: () => null }));
vi.mock("@/components/strategy/StopStrategyButton", () => ({ StopStrategyButton: () => null }));
vi.mock("@/components/strategy/OverridePassesPanel", () => ({ OverridePassesPanel: () => null }));
vi.mock("@/components/strategy/OutreachPanel", () => ({ OutreachPanel: () => null }));
vi.mock("@/components/strategy/PipelineHealthCard", () => ({ PipelineHealthCard: () => null }));
vi.mock("@/components/strategy/AutopilotCard", () => ({ AutopilotCard: () => null }));
// The page now renders LeadRecoveryCard (GAP-UI-01). Like every other
// child card here it is stubbed, so these tests stay about the PAGE.
vi.mock("@/components/strategy/LeadRecoveryCard", () => ({ LeadRecoveryCard: () => null }));
vi.mock("@/components/strategy/BestTimeCard", () => ({ BestTimeCard: () => null }));
vi.mock("@/components/strategy/SendDiagnosticsPanel", () => ({ SendDiagnosticsPanel: () => null }));
vi.mock("@/components/strategy/BulkImportPanel", () => ({
  BulkImportPanel: ({ onImportSuccess }: { onImportSuccess?: () => void }) => (
    <button onClick={onImportSuccess}>bulk-import-panel</button>
  ),
}));

import StrategyDetailPage from "@/app/(app)/strategies/detail/page";

describe("StrategyDetailPage bulk import", () => {
  it("renders the bulk import panel", () => {
    render(<StrategyDetailPage />);
    expect(screen.getByText("bulk-import-panel")).toBeInTheDocument();
  });

  it("invalidates the strategy query after a successful import", () => {
    render(<StrategyDetailPage />);
    fireEvent.click(screen.getByText("bulk-import-panel"));
    expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ["strategy", fixture.id] });
  });
});
