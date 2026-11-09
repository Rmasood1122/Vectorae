/** The Doctor page: findings grouped by category with their fix, the repair
 *  button only for managers when something is auto-fixable, and the record of
 *  what the Doctor did. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/doctor", async (orig) => ({
  ...(await orig<typeof import("@/lib/api/doctor")>()),
  getDoctor: vi.fn(),
  runDoctorFixes: vi.fn(),
}));
import { getDoctor, runDoctorFixes, type DoctorReport } from "@/lib/api/doctor";
import DoctorPage from "@/app/(app)/doctor/page";

const stuck: DoctorReport = {
  checked_at: "2026-11-09T10:00:00Z",
  status: "critical",
  summary: { critical: 1, warning: 1, info: 0 },
  autofix_enabled: true,
  checks_failed: [],
  can_fix: true,
  findings: [
    { code: "pipeline_stuck", category: "leads", severity: "critical",
      title: "Research for “Fire ITM” has made no progress for 120 minutes.",
      detail: null, fix: "The Doctor restarts it automatically.", link: "/strategies/detail?id=s1",
      count: null, strategy_id: "s1", auto_fix: "resume_stuck_pipeline" },
    { code: "provider_paused_apollo", category: "limits", severity: "warning",
      title: "Apollo (lead search) is paused for about 4 more minute(s).",
      detail: null, fix: "Nothing to do: it resumes by itself.", link: null,
      count: null, strategy_id: null, auto_fix: null },
  ],
  actions: [],
};

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><DoctorPage /></QueryClientProvider>);
}

describe("Doctor page", () => {
  beforeEach(() => vi.clearAllMocks());

  it("groups findings by category with their fix", async () => {
    vi.mocked(getDoctor).mockResolvedValue(stuck);
    renderPage();
    expect(await screen.findByLabelText("Leads & research")).toHaveTextContent(/no progress/);
    expect(screen.getByLabelText("Limits")).toHaveTextContent(/resumes by itself/);
    expect(screen.getByRole("link", { name: "Fix this" })).toHaveAttribute(
      "href", "/strategies/detail?id=s1");
  });

  it("runs the repairs and shows what the Doctor did", async () => {
    vi.mocked(getDoctor).mockResolvedValue(stuck);
    vi.mocked(runDoctorFixes).mockResolvedValue({
      ...stuck, status: "warning", findings: [stuck.findings[1]],
      actions: [{ id: "a1", code: "resume_stuck_pipeline", outcome: "applied",
                  detail: "Restarted research for “Fire ITM”.", strategy_id: "s1",
                  created_at: "2026-11-09T10:01:00Z" }],
    });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /fix what can be fixed/i }));
    expect(await screen.findByLabelText("What the Doctor did")).toHaveTextContent(/Restarted/);
    await waitFor(() => expect(screen.queryByRole("button")).toBeNull());
  });

  it("hides the repair button from members who cannot run it", async () => {
    vi.mocked(getDoctor).mockResolvedValue({ ...stuck, can_fix: false });
    renderPage();
    await screen.findByLabelText("Leads & research");
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("says so when nothing is wrong", async () => {
    vi.mocked(getDoctor).mockResolvedValue({
      ...stuck, status: "healthy", findings: [], summary: { critical: 0, warning: 0, info: 0 },
    });
    renderPage();
    expect(await screen.findByRole("status")).toHaveTextContent(/Everything is working/);
  });
});
